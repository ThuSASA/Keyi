"""Cluster-label mistranslation findings from an audit pairs.jsonl.

Reads the checkpoint JSONL produced by audit.py (last line per index wins),
flattens confirmed issues (and rejected ones as low-confidence), then asks a
cheap model to assign each finding a short Chinese category label. Batches are
sent sequentially so the label vocabulary grows and gets reused instead of
fragmenting. Output: clusters.json with issues, clusters, and local stats —
the data file consumed by dashboard.py.

Usage:
  python classify.py --jsonl pairs.jsonl --out clusters.json \
      --model claude-sonnet-4-6 [--use-default-key] [--batch 30]
"""
import argparse
import collections
import json
import re
import sys

from audit import Client, ZH_STYLE, norm_issue, parse_json, resolve_creds

CLASSIFY_SYS = (
    "You are categorizing mistranslation findings from an audit of a book "
    "translation. For each numbered finding, assign ONE short Chinese "
    "category label (2-10 个字) naming the error pattern, e.g. 词义误取, "
    "人称/指代错误, 否定颠倒, 漏译, 增译, 时态错误, 法律术语归化, 语气弱化. "
    "Labels must be pure Chinese: no Latin letters, no digits. "
    "STRONGLY prefer reusing a label from the EXISTING LABELS list when the "
    "finding fits it; invent a new label only when none fits. Reply with "
    'JSON only: {"labels": [{"i": <finding index>, "label": "..."}]}'
)

MERGE_SYS = (
    "You are consolidating category labels for mistranslation findings. "
    "Merge synonymous or near-duplicate Chinese labels into at most "
    "{n} canonical labels, keeping the clearest name for each group. Every "
    "input label must map to exactly one canonical label. Reply with JSON "
    'only: {{"mapping": {{"<input label>": "<canonical label>", ...}}}}'
)

TRANSLATE_SYS = (
    "Translate each numbered translation-audit note into concise scholarly "
    "Chinese. Keep quoted source-language words (Greek, Latin, etc.) in "
    "their original script but gloss them in Chinese; translate everything "
    'else. Reply with JSON only: {"zh": [{"i": <index>, "text": "<中文>"}]}\n'
    + ZH_STYLE
)


def sinicize(client, issues, batch_size=20):
    todo = [i for i in issues
            if i["explanation"] and not re.search(r"[一-鿿]",
                                                  i["explanation"])]
    if not todo:
        return
    for start in range(0, len(todo), batch_size):
        batch = todo[start:start + batch_size]
        listing = "\n".join(f"{k}. {iss['explanation']}"
                            for k, iss in enumerate(batch))
        for _ in range(2):
            try:
                reply = client.chat(TRANSLATE_SYS, listing, max_tokens=2000)
                got = {d["i"]: str(d["text"])
                       for d in parse_json(reply).get("zh", [])
                       if isinstance(d, dict) and isinstance(d.get("i"), int)
                       and d.get("text")}
                for k, iss in enumerate(batch):
                    if k in got:
                        iss["explanation"] = got[k]
                break
            except (ValueError, json.JSONDecodeError, RuntimeError):
                continue
    print(f"sinicized {len(todo)} non-Chinese explanation(s)")


def load_pairs(path):
    latest = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            if "i" in d:
                latest[d["i"]] = d
    return [latest[i] for i in sorted(latest)]


def flatten_issues(pairs):
    issues, segments = [], {}
    last_ref = ""
    for p in pairs:
        audit = p.get("audit") or {}
        conf = audit.get("issues", []) if audit.get("verdict") == "error" \
            else []
        rej = audit.get("rejected_issues", [])
        m = re.search(r"\[([^\]\s]{0,11}\d[^\]\s]{0,11})\]", p.get("source", ""))
        if m:
            last_ref = m.group(1)
        if not conf and not rej:
            continue
        ref = p.get("ref") or last_ref
        segments[str(p["i"])] = {
            "ref": ref,
            "source": p.get("source", ""),
            "translation": p.get("translation", ""),
        }
        for iss, confidence in [(i, "confirmed") for i in conf] + \
                               [(i, "low") for i in rej]:
            norm_issue(iss)
            issues.append({
                "id": len(issues),
                "pair": p["i"],
                "ref": ref,
                "type": iss.get("type", "other"),
                "severity": iss.get("severity", "minor"),
                "confidence": confidence,
                "source_quote": iss.get("source_quote", ""),
                "translation_quote": iss.get("translation_quote", ""),
                "explanation": iss.get("explanation", ""),
                "reject_reason": iss.get("reject_reason", ""),
            })
    return issues, segments


def classify(client, issues, batch_size):
    labels = []  # running vocabulary, insertion-ordered
    for start in range(0, len(issues), batch_size):
        batch = issues[start:start + batch_size]
        listing = "\n".join(
            f"{k}. [{iss['type']}/{iss['severity']}] "
            f"`{iss['source_quote'][:80]}` -> `{iss['translation_quote'][:80]}`"
            f": {iss['explanation'][:200]}"
            for k, iss in enumerate(batch)
        )
        user = (
            f"EXISTING LABELS: {json.dumps(labels, ensure_ascii=False)}\n\n"
            f"FINDINGS:\n{listing}"
        )
        assigned = {}
        for _ in range(2):
            try:
                reply = client.chat(CLASSIFY_SYS, user, max_tokens=1500)
                assigned = {
                    d["i"]: str(d["label"]).strip()
                    for d in parse_json(reply).get("labels", [])
                    if isinstance(d, dict) and isinstance(d.get("i"), int)
                    and d.get("label")
                }
                break
            except (ValueError, json.JSONDecodeError, RuntimeError):
                continue
        for k, iss in enumerate(batch):
            label = assigned.get(k, "未归类")
            if re.search(r"[A-Za-z0-9]", label):
                label = "未归类"
            iss["cluster"] = label
            if label not in labels and label != "未归类":
                labels.append(label)
        done = min(start + batch_size, len(issues))
        print(f"classified {done}/{len(issues)} ({len(labels)} labels)")
    return labels


def consolidate(client, issues, labels, max_labels=12):
    if len(labels) <= max_labels:
        return labels
    mapping = {}
    for _ in range(2):
        try:
            reply = client.chat(
                MERGE_SYS.format(n=max_labels),
                "LABELS: " + json.dumps(labels, ensure_ascii=False),
                max_tokens=1500,
            )
            mapping = {
                str(k): str(v).strip()
                for k, v in parse_json(reply).get("mapping", {}).items()
                if v
            }
            break
        except (ValueError, json.JSONDecodeError, RuntimeError):
            continue
    if not mapping:
        return labels
    for iss in issues:
        iss["cluster"] = mapping.get(iss["cluster"], iss["cluster"])
    merged = []
    for lab in labels:
        canon = mapping.get(lab, lab)
        if canon not in merged:
            merged.append(canon)
    print(f"consolidated {len(labels)} -> {len(merged)} labels")
    return merged


def build_stats(issues, pairs):
    by = lambda key: dict(collections.Counter(i[key] for i in issues))
    n_seg = len(pairs)
    statuses = collections.Counter(
        p.get("status", "?") for p in pairs)
    return {
        "segments": n_seg,
        "segments_flagged": len({i["pair"] for i in issues
                                 if i["confidence"] == "confirmed"}),
        "issues_confirmed": sum(1 for i in issues
                                if i["confidence"] == "confirmed"),
        "issues_low_confidence": sum(1 for i in issues
                                     if i["confidence"] == "low"),
        "by_cluster": by("cluster"),
        "by_type": by("type"),
        "by_severity": dict(collections.Counter(
            i["severity"] for i in issues if i["confidence"] == "confirmed")),
        "align_status": dict(statuses),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--jsonl", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--model", default="claude-sonnet-4-6")
    ap.add_argument("--batch", type=int, default=30)
    ap.add_argument("--api-key")
    ap.add_argument("--base-url")
    ap.add_argument("--use-default-key", action="store_true")
    args = ap.parse_args()

    pairs = load_pairs(args.jsonl)
    if not pairs:
        sys.exit(f"no pairs found in {args.jsonl}")
    issues, segments = flatten_issues(pairs)
    print(f"{len(pairs)} pairs, {len(issues)} findings to classify")

    if issues:
        key, base = resolve_creds(args)
        client = Client(key, base, args.model)
        labels = classify(client, issues, args.batch)
        labels = consolidate(client, issues, labels)
        sinicize(client, issues)
    else:
        labels = []

    clusters = [
        {"label": lab,
         "issue_ids": [i["id"] for i in issues if i["cluster"] == lab]}
        for lab in labels
    ]
    unlabeled = [i["id"] for i in issues if i.get("cluster") == "未归类"]
    if unlabeled:
        clusters.append({"label": "未归类", "issue_ids": unlabeled})
    for c in clusters:
        c["count"] = len(c["issue_ids"])
    clusters.sort(key=lambda c: -c["count"])

    out = {
        "meta": {
            **(pairs[0].get("meta") or {}),
            "source_jsonl": args.jsonl,
            "classify_model": args.model if issues else None,
        },
        "issues": issues,
        "segments": segments,
        "clusters": clusters,
        "stats": build_stats(issues, pairs),
    }
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(f"{len(issues)} findings in {len(clusters)} clusters -> {args.out}")


if __name__ == "__main__":
    main()
