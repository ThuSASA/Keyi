"""Translation audit engine: align source/translation, flag clear mistranslations.

Pipeline:
  1. Slice source text into segments (blank-line paragraphs; tiny ones merged).
  2. Sequential alignment: a cursor tracks the end of the previous matched span
     in the translation. For each source segment, an LLM picks "the span ends
     at sentence N" from a numbered sentence window starting at the cursor.
     Inline [ref] anchors (e.g. Stephanus pages), when present in both texts,
     correct large cursor drift deterministically.
  3. Parallel audit (cheap model): issues typed and graded major/minor.
  4. Parallel verification (stronger model): only confirmed issues survive;
     rejected ones are kept as low-confidence for "literal" strictness.
  5. Markdown report filtered by --strictness; JSONL checkpoint enables
     --resume for long books.

API key resolution (in order):
  --api-key ARG > env TRANSLATION_AUDIT_API_KEY >
  (--use-default-key -> ~/.claude/settings.json env.ANTHROPIC_API_KEY)
Without any of these the script exits with code 3 so the caller can ask the
user whether the default key from settings.json may be used.
"""
import argparse
import json
import os
import re
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

SETTINGS = os.path.expanduser("~/.claude/settings.json")
PROMPT_VERSION = "6"

ZH_STYLE = (
    "STYLE CONTRACT for every Chinese string you output (explanations, "
    "reasons):\n"
    "- 简体中文 only; never traditional characters, never Taiwan/HK usage. "
    "Say 原文 and 译文; the word 源文 is forbidden.\n"
    "- Quote marks: Chinese curly quotes “” only; never 「」 "
    "and never ASCII quotes. Inside JSON string values this is mandatory: "
    "an unescaped ASCII quote there breaks the JSON.\n"
    "- Proper names in their standard Chinese forms (达尔文, not Darwin).\n"
    "- A quoted foreign word must be followed immediately by a Chinese gloss, "
    "like natura（“自然”）. Never explain a foreign word in English.\n"
    "- Short declarative sentences. No parenthetical asides except glosses. "
    "No English sentences.\n"
    "Bad examples, each forbidden:\n"
    "- lapis = a stone\n"
    "- 源文中的否定被丢失\n"
    "- 「翻译」\n"
)

ALIGN_SYS = (
    "You align a source-language text with its translation. You are given one "
    "source segment and a NUMBERED list of consecutive sentences from the "
    "translation. The list starts where the previous segment's translation "
    "ended and usually extends beyond this segment's translation. Reply with "
    "JSON only:\n"
    '{"found": true, "last": N} — N is the number of the LAST listed sentence '
    "that still belongs to the translation of this source segment;\n"
    '{"found": false} — if the listed sentences do NOT contain the '
    "translation of this segment (the translation may have omitted this "
    "passage entirely, e.g. censorship cuts or abridgment). No other text."
)

AUDIT_SYS = (
    "You are a strict translation auditor comparing a source segment with its "
    "published translation. Flag ONLY clear, demonstrable mistranslations:\n"
    "- meaning reversed or negation lost/added\n"
    "- wrong referent, wrong speaker, wrong person/number/tense changing the sense\n"
    "- wrong lexical sense (a word rendered as a different concept)\n"
    "- substantive content omitted, or content added that changes meaning\n"
    "Do NOT flag: free/idiomatic rendering, word order, style, archaic diction, "
    "explicitation of pronouns or historical context (e.g. supplying a title or "
    "clarifying a referent correctly), logically equivalent rephrasing, "
    "defensible scholarly interpretations, minor emphasis shifts, or text cut "
    "off at the very beginning/end of the segment (alignment boundary "
    "artifacts).\n"
    "If the translation clearly comes from a DIFFERENT part of the work (not a "
    'translation of this segment at all), reply {"verdict": "misaligned"}.\n'
    "Grade each issue: severity \"major\" = the reader receives a wrong idea "
    "(reversal, wrong referent, substantive omission/addition); severity "
    "\"minor\" = a demonstrable lexical inaccuracy that does not overturn the "
    "overall point.\n"
    "If unsure, do not flag. Reply with JSON only:\n"
    '{"verdict": "ok"} or\n'
    '{"verdict": "error", "issues": [{"source_quote": "...", '
    '"translation_quote": "...", "explanation": "<concise, in Chinese>", '
    '"type": "reversal|referent|lexical|omission|addition", '
    '"severity": "major|minor"}]}\n' + ZH_STYLE
)

VERIFY_SYS = (
    "You are a senior bilingual reviewer double-checking candidate "
    "mistranslation reports produced by an UNRELIABLE first-pass auditor. The "
    "auditor sometimes misquotes the source, makes false lexicographic claims, "
    "or flags renderings that are actually correct. For EACH candidate issue, "
    "verify independently against the source and translation given:\n"
    "1. the quoted source text really says what the auditor claims it says;\n"
    "2. the auditor's linguistic claim (word sense, morphology, referent) is "
    "itself correct;\n"
    "3. the published translation actually commits the error, rather than "
    "being a free but faithful rendering.\n"
    "CONFIRM only if all three hold and any competent scholar of both "
    "languages would acknowledge the translation is wrong (reversed meaning, "
    "wrong referent, wrong lexical sense, substantive omission/addition). "
    "REJECT: defensible renderings, standard explicitation, logically "
    "equivalent rephrasing, stylistic freedom, philological quibbles, "
    "boundary artifacts. When in doubt, REJECT.\n"
    'Reply with JSON only, reasoning briefly in "reason" BEFORE deciding:\n'
    '{"decisions": [{"i": <issue index>, "reason": "<brief check result, '
    'in Chinese>", "confirm": true|false}]}\n' + ZH_STYLE
)


def load_default_creds():
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            env = json.load(f).get("env", {})
        return env.get("ANTHROPIC_API_KEY"), env.get("ANTHROPIC_BASE_URL")
    except OSError:
        return None, None


def resolve_creds(args):
    key = args.api_key or os.environ.get("TRANSLATION_AUDIT_API_KEY")
    base = args.base_url
    if not key and args.use_default_key:
        key, dbase = load_default_creds()
        base = base or dbase
    if not key:
        print(
            "NO_API_KEY: no API key provided. Pass --api-key, set "
            "TRANSLATION_AUDIT_API_KEY, or (after confirming with the user) "
            "rerun with --use-default-key to use ~/.claude/settings.json.",
            file=sys.stderr,
        )
        sys.exit(3)
    if not base:
        base = os.environ.get("ANTHROPIC_BASE_URL") or load_default_creds()[1] \
            or "https://api.anthropic.com"
    return key, base.rstrip("/")


class Client:
    def __init__(self, key, base, model):
        self.key, self.base, self.model = key, base, model
        self.lock = threading.Lock()
        self.in_tokens = self.out_tokens = self.calls = 0

    def chat(self, system, user, max_tokens=1000):
        body = json.dumps(
            {
                "model": self.model,
                "max_tokens": max_tokens,
                "system": system,
                "messages": [{"role": "user", "content": user}],
            },
            ensure_ascii=True,
        ).encode()
        req = urllib.request.Request(
            self.base + "/v1/messages",
            data=body,
            headers={
                "x-api-key": self.key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
        )
        last = None
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=180) as r:
                    d = json.loads(r.read().decode("utf-8"))
                u = d.get("usage", {})
                with self.lock:
                    self.calls += 1
                    self.in_tokens += u.get("input_tokens", 0)
                    self.out_tokens += u.get("output_tokens", 0)
                return "".join(
                    c.get("text", "") for c in d.get("content", [])
                )
            except Exception as e:  # noqa: BLE001 - retry any transport error
                last = e
                time.sleep(2**attempt)
        raise RuntimeError(f"API failed after retries: {last}")


class Checkpoint:
    """Append-only JSONL: one line per pair state; last line per index wins."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()

    def load(self):
        state = {}
        if self.path and os.path.exists(self.path):
            with open(self.path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        p = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    state[p["i"]] = p
        return state

    def write(self, pair):
        if not self.path:
            return
        with self.lock:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(pair, ensure_ascii=False) + "\n")

    def compact(self, pairs):
        if not self.path:
            return
        with open(self.path, "w", encoding="utf-8") as f:
            for p in sorted(pairs, key=lambda x: x["i"]):
                f.write(json.dumps(p, ensure_ascii=False) + "\n")


def repair_json(s):
    """Curl unescaped ASCII quotes inside string values so the JSON parses.
    A quote is structural iff the previous non-space char is one of {[:,
    or the next non-space char is one of :,}]. Models writing Chinese
    explanations often quote with ASCII marks, which breaks json.loads."""
    out, opened = [], False
    for k, ch in enumerate(s):
        if ch != '"' or (k and s[k - 1] == "\\"):
            out.append(ch)
            continue
        prev = next((c for c in reversed(s[:k]) if not c.isspace()), "")
        nxt = next((c for c in s[k + 1:] if not c.isspace()), "")
        if prev in "{[:," or nxt in ":,}]":
            out.append(ch)
        else:
            out.append("”" if opened else "“")
            opened = not opened
    return "".join(out)


def parse_json(text):
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError(f"no JSON in reply: {text[:200]!r}")
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return json.loads(repair_json(m.group(0)))


ISSUE_TYPES = ("reversal", "referent", "lexical", "omission", "addition")


def norm_issue(iss):
    """Force type/severity into the fixed enums so no raw model output
    (e.g. 'minor', 'referent|omission') ever reaches reports or the UI."""
    t = "other"
    for part in str(iss.get("type") or "").split("|"):
        if part.strip().lower() in ISSUE_TYPES:
            t = part.strip().lower()
            break
    iss["type"] = t
    if iss.get("severity") not in ("major", "minor"):
        iss["severity"] = "minor"
    return iss


def slice_segments(text, min_len=120, max_len=1600):
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    segs, buf = [], ""
    for p in paras:
        buf = (buf + "\n" + p).strip() if buf else p
        if len(buf) >= min_len:
            segs.append(buf)
            buf = ""
    if buf:
        if segs:
            segs[-1] += "\n" + buf
        else:
            segs.append(buf)
    out = []
    for s in segs:
        while len(s) > max_len:
            cut = s.rfind(". ", 0, max_len)
            cut = cut if cut > max_len // 3 else max_len
            out.append(s[:cut + 1].strip())
            s = s[cut + 1:].strip()
        out.append(s)
    return out


def sentence_spans(text):
    spans = []
    for m in re.finditer(r"[^.!?;]+[.!?;]*(?:['’”\"])?\s*", text):
        if m.group(0).strip():
            spans.append((m.start(), m.end()))
    return spans


def anchor_correct(seg, trans, cursor, expected, log, idx):
    """If the segment opens with a [ref] anchor that also exists in the
    translation, snap large cursor drift to the sentence containing it."""
    m = re.search(r"\[([^\]\s]{0,11}\d[^\]\s]{0,11})\]", seg[:120])
    if not m:
        return cursor
    marker = f"[{m.group(1)}]"
    lo = max(0, cursor - max(600, expected))
    hi = min(len(trans), cursor + max(600, expected) * 2)
    region = trans[lo:hi]
    if region.count(marker) == 1:
        p = lo + region.index(marker)
    elif trans.count(marker) == 1:
        # unique in the whole translation: safe to snap across any distance,
        # e.g. when the source edition lacks a long passage the translation has
        p = trans.index(marker)
    else:
        return cursor
    if abs(p - cursor) <= 250:
        return cursor
    sent_start = trans.rfind(". ", max(0, p - 400), p)
    corrected = sent_start + 2 if sent_start != -1 else p
    log(f"align {idx + 1}: anchor {marker} corrected cursor "
        f"{cursor} -> {corrected}")
    return corrected


def align_one(client, seg, trans, cursor, ratio, log, idx):
    expected = max(int(len(seg) * ratio), 80)
    cursor = anchor_correct(seg, trans, cursor, expected, log, idx)
    end_abs, status, notfound = None, "estimated", 0
    for attempt in range(3):
        win_len = (int(expected * 2.5) + 600) * (attempt + 1)
        window = trans[cursor:cursor + win_len]
        sents = sentence_spans(window)
        if not sents:
            # translation exhausted: nothing left for this segment
            return cursor, cursor, "omitted"
        listing = "\n".join(
            f"{k + 1}: {window[a:b].strip()}"
            for k, (a, b) in enumerate(sents)
        )
        reply = client.chat(
            ALIGN_SYS,
            f"SOURCE SEGMENT:\n{seg}\n\nTRANSLATION SENTENCES:\n{listing}",
            max_tokens=100,
        )
        try:
            d = parse_json(reply)
        except ValueError:
            continue
        if not d.get("found"):
            # explicit "not here": grow the window once to rule out drift;
            # a second explicit miss means the passage was never translated
            notfound += 1
            if notfound >= 2 or cursor + win_len >= len(trans):
                return cursor, cursor, "omitted"
            continue
        if not isinstance(d.get("last"), int):
            continue
        n = min(max(d["last"], 1), len(sents))
        # span may continue past the window: retry with a larger one
        if n >= len(sents) and cursor + win_len < len(trans):
            continue
        span_len = sents[n - 1][1]
        if not 0.25 * expected <= span_len <= 2.5 * expected + 300:
            continue
        end_abs, status = cursor + span_len, "matched"
        break
    if end_abs is None:
        # snap the length estimate to the nearest sentence boundary
        window = trans[cursor:cursor + expected * 2 + 300]
        sents = sentence_spans(window)
        span_len = min(
            (s[1] for s in sents), key=lambda e: abs(e - expected),
            default=expected,
        )
        end_abs = min(cursor + span_len, len(trans))
    return cursor, end_abs, status


def audit_pair(client, pair, ckpt):
    if not pair["translation"].strip():
        # deterministic: aligner established there is no translated text
        pair["audit"] = {
            "verdict": "error", "verified": True,
            "issues": [{
                "type": "omission", "severity": "major",
                "source_quote": pair["source"][:100],
                "translation_quote": "",
                "explanation": "整段无对应译文。对齐器扩窗复查后仍未在译文中"
                               "找到本段内容，判定为删节或节译，程序自动记录。",
            }],
            "rejected_issues": [],
        }
        pair["stage"] = "verified"
        ckpt.write(pair)
        return
    d = {"verdict": "parse_error"}
    for _ in range(2):
        reply = client.chat(
            AUDIT_SYS,
            f"SOURCE:\n{pair['source']}\n\nTRANSLATION:\n{pair['translation']}",
            max_tokens=1500,
        )
        try:
            d = parse_json(reply)
            for iss in d.get("issues", []) or []:
                if isinstance(iss, dict):
                    norm_issue(iss)
            break
        except (ValueError, json.JSONDecodeError):
            d = {"verdict": "parse_error", "raw": reply[:500]}
    pair["audit"] = d
    pair["stage"] = "audited"
    ckpt.write(pair)
    return pair


def quote_in(quote, text):
    return bool(quote) and " ".join(quote.split()) in " ".join(text.split())


def verify_pair(client, pair, ckpt):
    issues = pair["audit"].get("issues", [])
    pre_rejected = []
    checked = []
    for iss in issues:
        if quote_in(iss.get("source_quote", ""), pair["source"]):
            checked.append(iss)
        else:
            iss["reject_reason"] = "引文未见于原文段落，程序自动否决。"
            pre_rejected.append(iss)
    if not checked:
        pair["audit"]["rejected_issues"] = pre_rejected
        pair["audit"]["issues"] = []
        pair["audit"]["verdict"] = "ok"
    else:
        listing = "\n".join(
            f"{k}. [{iss.get('type')}] source `{iss.get('source_quote', '')}` "
            f"-> translation `{iss.get('translation_quote', '')}`: "
            f"{iss.get('explanation', '')}"
            for k, iss in enumerate(checked)
        )
        try:
            reply = client.chat(
                VERIFY_SYS,
                f"SOURCE:\n{pair['source']}\n\n"
                f"TRANSLATION:\n{pair['translation']}\n\n"
                f"CANDIDATE ISSUES:\n{listing}",
                max_tokens=800,
            )
            decisions = {
                d.get("i"): d
                for d in parse_json(reply).get("decisions", [])
                if isinstance(d, dict)
            }
        except (ValueError, json.JSONDecodeError, RuntimeError) as e:
            pair["audit"]["verify_failed"] = str(e)[:200]
            ckpt.write(pair)
            return pair
        kept, rejected = [], pre_rejected
        for k, iss in enumerate(checked):
            d = decisions.get(k, {})
            if d.get("confirm") is True:
                kept.append(iss)
            else:
                reason = d.get("reason") or "复核未确认"
                iss["reject_reason"] = str(reason)[:300]
                rejected.append(iss)
        pair["audit"]["rejected_issues"] = rejected
        pair["audit"]["issues"] = kept
        if not kept:
            pair["audit"]["verdict"] = "ok"
    pair["audit"]["verified"] = True
    pair["stage"] = "verified"
    ckpt.write(pair)
    return pair


def visible_issues(pair, strictness):
    """Issues to display at the given strictness level."""
    audit = pair.get("audit", {})
    confirmed = audit.get("issues", []) if audit.get("verdict") == "error" \
        else []
    if strictness == "gist":
        return [i for i in confirmed if i.get("severity") == "major"]
    if strictness == "standard":
        return confirmed
    low = [dict(i, low_confidence=True)
           for i in audit.get("rejected_issues", [])]
    return confirmed + low


def report(pairs, path, strictness, clients):
    est = [p for p in pairs if p.get("status") == "estimated"]
    omitted = [p for p in pairs if p.get("status") == "omitted"]
    perr = [p for p in pairs if p.get("audit", {}).get("verdict") == "parse_error"]
    mis = [p for p in pairs if p.get("audit", {}).get("verdict") == "misaligned"]
    shown = [(p, visible_issues(p, strictness)) for p in pairs]
    shown = [(p, iss) for p, iss in shown if iss]
    lines = ["# Translation Audit Report", ""]
    lines.append(f"- strictness: {strictness}; segments: {len(pairs)}; "
                 f"flagged: {len(shown)}; misaligned: {len(mis)}; "
                 f"alignment-estimated: {len(est)}; "
                 f"omitted-in-translation: {len(omitted)}; "
                 f"parse errors: {len(perr)}")
    for name, c in clients.items():
        if c:
            lines.append(f"- {name} [{c.model}]: {c.calls} calls "
                         f"(in {c.in_tokens} / out {c.out_tokens} tok)")
    lines.append("")
    for p, issues in shown:
        anchor = re.search(r"\[([^\]]{1,12})\]", p["source"])
        ref = f" (ref {anchor.group(1)})" if anchor else ""
        lines.append(f"## Segment {p['i'] + 1}{ref}")
        for iss in issues:
            lc = " (low confidence)" if iss.get("low_confidence") else ""
            lines.append(f"- **{iss.get('type', '?')}/"
                         f"{iss.get('severity', '?')}**{lc}: "
                         f"{iss.get('explanation', '')}")
            lines.append(f"  - source: `{iss.get('source_quote', '')}`")
            lines.append(f"  - translation: `{iss.get('translation_quote', '')}`")
        lines.append("")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return len(shown)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True)
    ap.add_argument("--translation", required=True)
    ap.add_argument("--out", default="audit_report.md")
    ap.add_argument("--jsonl", default=None,
                    help="checkpoint + result cache (required for --resume)")
    ap.add_argument("--resume", action="store_true",
                    help="skip stages already recorded in --jsonl")
    ap.add_argument("--strictness", default="standard",
                    choices=["gist", "standard", "literal"],
                    help="report filter only — no extra API cost to change")
    ap.add_argument("--model", default="claude-sonnet-4-6")
    ap.add_argument("--align-model", default=None)
    ap.add_argument("--verify-model", default="claude-fable-5",
                    help="stronger model that re-checks flagged segments; "
                         "'none' disables verification")
    ap.add_argument("--api-key", default=None)
    ap.add_argument("--base-url", default=None)
    ap.add_argument("--use-default-key", action="store_true")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--start", type=int, default=0, help="first segment index")
    ap.add_argument("--limit", type=int, default=0, help="0 = all")
    args = ap.parse_args()

    key, base = resolve_creds(args)
    audit_client = Client(key, base, args.model)
    align_client = Client(key, base, args.align_model or args.model)
    verify_client = None
    if args.verify_model and args.verify_model.lower() != "none":
        verify_client = Client(key, base, args.verify_model)

    src = open(args.source, encoding="utf-8").read()
    trans = open(args.translation, encoding="utf-8").read()
    trans = re.sub(r"\s+", " ", trans)
    all_segs = slice_segments(src)
    ratio = len(trans) / max(sum(len(s) for s in all_segs), 1)
    end = args.start + args.limit if args.limit else len(all_segs)
    segs = list(enumerate(all_segs))[args.start:end]
    print(f"{len(segs)} segments to process "
          f"(indices {args.start}..{args.start + len(segs) - 1})")

    ckpt = Checkpoint(args.jsonl)
    state = ckpt.load() if args.resume else {}
    if state:
        print(f"resume: {len(state)} segment(s) found in checkpoint")

    def log(msg):
        print(msg, flush=True)

    meta = {"prompt_version": PROMPT_VERSION, "align_model": align_client.model,
            "audit_model": audit_client.model,
            "verify_model": verify_client.model if verify_client else None}

    # --- phase 1: sequential alignment (cursor-based) ---
    pairs, cursor = [], None
    for idx, seg in segs:
        prev = state.get(idx)
        if prev and prev.get("stage") in ("aligned", "audited", "verified"):
            pairs.append(prev)
            cursor = prev["t_end"]
            continue
        if cursor is None:
            cursor = 0 if idx == 0 else None
        if cursor is None:
            sys.exit(f"cannot resume: segment {idx} has no aligned "
                     f"predecessor in checkpoint")
        t_start, t_end, status = align_one(
            align_client, seg, trans, cursor, ratio, log, idx)
        pair = {"i": idx, "source": seg,
                "translation": trans[t_start:t_end], "status": status,
                "t_start": t_start, "t_end": t_end, "stage": "aligned",
                "meta": meta}
        ckpt.write(pair)
        pairs.append(pair)
        cursor = t_end
        log(f"align {idx + 1}/{args.start + len(segs)} [{status}] "
            f"cursor={cursor}")

    # --- phase 2: parallel audit ---
    todo = [p for p in pairs if p["stage"] == "aligned"]
    print(f"auditing {len(todo)} segment(s)")
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        list(ex.map(lambda p: audit_pair(audit_client, p, ckpt), todo))

    # --- phase 3: parallel verification of flagged segments ---
    if verify_client:
        flagged = [p for p in pairs
                   if p.get("audit", {}).get("verdict") == "error"
                   and not p["audit"].get("verified")]
        print(f"verifying {len(flagged)} flagged segment(s) "
              f"with {verify_client.model}")
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            list(ex.map(lambda p: verify_pair(verify_client, p, ckpt),
                        flagged))

    ckpt.compact(pairs)
    n = report(pairs, args.out, args.strictness,
               {"align": align_client, "audit": audit_client,
                "verify": verify_client})
    print(f"done: {n} segment(s) flagged at strictness={args.strictness} "
          f"-> {args.out}")


if __name__ == "__main__":
    main()
