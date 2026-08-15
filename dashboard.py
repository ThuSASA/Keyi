"""Generate a zero-dependency single-file HTML dashboard from clusters.json.

Usage:
  python dashboard.py --clusters clusters.json --out dashboard.html \
      [--research research.md] [--title "书名 / Translation"]

The HTML embeds all data as JSON and renders client-side with vanilla JS:
stat cards, a cluster bar chart, a whole-book distribution strip, a
strictness switcher (gist / standard / literal) that re-filters everything,
and collapsible cluster sections with side-by-side source/translation and
quote highlighting. The optional research markdown is rendered statically.
"""
import argparse
import html
import json
import re

MD_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")


def strip_lead_heading(text):
    """Drop a leading markdown heading so prose blocks never repeat the
    rubric title rendered outside the box."""
    return re.sub(r"^\s*#{1,4}[^\n]*\n+", "", text.strip(), count=1)


def md_to_html(text):
    """Minimal markdown: #/##/### headings, **bold**, *italic*, links,
    - lists, blank-line paragraphs."""
    out, in_list = [], False

    def inline(s):
        s = html.escape(s)
        s = MD_LINK.sub(r'<a href="\2" target="_blank">\1</a>', s)
        s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", s)
        return s

    for block in re.split(r"\n\s*\n", text.strip()):
        lines = block.strip().splitlines()
        if not lines:
            continue
        m = re.match(r"^(#{1,4})\s+(.*)", lines[0])
        if m and len(lines) == 1:
            lvl = min(len(m.group(1)) + 1, 5)
            out.append(f"<h{lvl}>{inline(m.group(2))}</h{lvl}>")
            continue
        if all(re.match(r"^\s*[-*]\s+", ln) for ln in lines):
            items = "".join(
                f"<li>{inline(re.sub(r'^\\s*[-*]\\s+', '', ln))}</li>"
                for ln in lines)
            out.append(f"<ul>{items}</ul>")
            continue
        out.append(f"<p>{inline(' '.join(lines))}</p>")
    return "\n".join(out)


TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>%%TITLE%% · 译文对照看板</title>
<style>
:root {
  --paper: #f4efe4; --paper-deep: #ece5d3; --ink: #26211a;
  --ink-soft: #5b5347; --rubric: #8e2f22; --rubric-soft: #b4553f;
  --gold: #9a7b2d; --line: #cfc4ab; --card: #faf6ec;
  --serif: "Palatino Linotype", "Book Antiqua", Palatino, "Noto Serif SC",
           "Source Han Serif SC", Georgia, "Songti SC", SimSun, serif;
}
* { box-sizing: border-box; margin: 0; }
html { scroll-behavior: smooth; }
body {
  background: var(--paper); color: var(--ink); font-family: var(--serif);
  line-height: 1.65; font-size: 16px;
  background-image:
    radial-gradient(ellipse at 15% -5%, rgba(154,123,45,.10), transparent 55%),
    repeating-linear-gradient(0deg, transparent 0 2px, rgba(38,33,26,.012) 2px 4px);
}
.page { max-width: 1080px; margin: 0 auto; padding: 0 28px 90px; }

/* ---- masthead ---- */
header { padding: 56px 0 26px; border-bottom: 3px double var(--rubric); }
.over { letter-spacing: .42em; font-size: .72rem; color: var(--rubric);
  text-transform: uppercase; }
h1 { font-size: clamp(1.9rem, 4.2vw, 3rem); font-weight: 600;
  letter-spacing: .02em; margin: 10px 0 6px; }
.sub { color: var(--ink-soft); font-style: italic; }
.meta-line { margin-top: 14px; font-size: .82rem; color: var(--ink-soft);
  display: flex; gap: 1.6em; flex-wrap: wrap; }
.meta-line b { color: var(--ink); font-weight: 600; }

/* ---- stat cards ---- */
.stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px,1fr));
  gap: 14px; margin: 34px 0 8px; }
.stat { background: var(--card); border: 1px solid var(--line);
  border-top: 3px solid var(--rubric); padding: 14px 16px 12px;
  box-shadow: 2px 3px 0 rgba(38,33,26,.06); }
.stat .n { font-size: 2rem; font-weight: 700; line-height: 1.1;
  font-variant-numeric: tabular-nums; }
.stat .l { font-size: .74rem; letter-spacing: .18em; color: var(--ink-soft);
  margin-top: 3px; }
.stat.warn .n { color: var(--rubric); }

/* ---- strictness ---- */
.strictbar { margin: 30px 0 6px; display: flex; align-items: baseline;
  gap: 18px; flex-wrap: wrap; }
.strictbar .cap { font-size: .78rem; letter-spacing: .3em; color: var(--rubric); }
.seg { display: inline-flex; border: 1px solid var(--rubric); }
.seg label { padding: 7px 20px; cursor: pointer; font-size: .88rem;
  border-right: 1px solid var(--rubric); user-select: none;
  transition: background .15s, color .15s; }
.seg label:last-child { border-right: 0; }
.seg input { display: none; }
.seg input:checked + span { }
.seg label:has(input:checked) { background: var(--rubric); color: var(--paper); }
.strict-note { font-size: .8rem; color: var(--ink-soft); font-style: italic; }

/* ---- section headers ---- */
h2.rubric { margin: 46px 0 16px; font-size: 1.15rem; letter-spacing: .24em;
  color: var(--rubric); font-weight: 600; display: flex; align-items: center;
  gap: 14px; }
h2.rubric::after { content: ""; flex: 1; border-bottom: 1px solid var(--line); }

/* ---- charts ---- */
.chart { max-width: 640px; }
.chart h3 { font-size: .82rem; letter-spacing: .2em; color: var(--ink-soft);
  margin-bottom: 10px; font-weight: 600; }
.bar-row { display: grid; grid-template-columns: 9.5em 1fr 2.6em;
  align-items: center; gap: 8px; margin: 5px 0; font-size: .86rem; }
.bar-row .lbl { text-align: right; white-space: nowrap; overflow: hidden;
  text-overflow: ellipsis; }
.bar-track { background: #e5dcc6; height: 16px; position: relative;
  border: 1px solid var(--line); }
.bar-fill { display: block; height: 100%; background: var(--rubric);
  transition: width .5s cubic-bezier(.2,.7,.3,1); }
.bar-row .cnt { font-variant-numeric: tabular-nums; color: var(--ink);
  font-size: .84rem; font-weight: 600; }

/* ---- distribution strip ---- */
.strip { display: flex; gap: 2px; margin-top: 8px; }
.strip .cell { flex: 1; height: 26px; background: var(--paper-deep);
  position: relative; }
.strip .cell[data-n="1"] { background: #d9a08c; }
.strip .cell[data-n="2"] { background: #c1633f; }
.strip .cell.hot { background: var(--rubric); }
.strip .cell:hover::after { content: attr(data-tip); position: absolute;
  bottom: 32px; left: 50%; transform: translateX(-50%); background: var(--ink);
  color: var(--paper); font-size: .72rem; padding: 3px 9px; white-space: nowrap;
  z-index: 5; }
.strip-cap { font-size: .74rem; color: var(--ink-soft); margin-top: 6px;
  display: flex; justify-content: space-between; }

/* ---- research ---- */
.research { background: var(--card); border: 1px solid var(--line);
  padding: 30px 36px; box-shadow: 3px 4px 0 rgba(38,33,26,.06); }
.research h2, .research h3, .research h4 { color: var(--rubric);
  margin: 20px 0 8px; font-weight: 600; }
.research h2:first-child, .research h3:first-child { margin-top: 0; }
.research p { margin: 9px 0; text-align: justify; }
.research a { color: var(--rubric); }
.research ul { margin: 8px 0 8px 1.4em; }
.research > p:first-of-type::first-letter { font-size: 2.6em; float: left;
  line-height: .85; padding: 4px 8px 0 0; color: var(--rubric); }

/* ---- clusters ---- */
details.cluster { border: 1px solid var(--line); background: var(--card);
  margin: 12px 0; box-shadow: 2px 3px 0 rgba(38,33,26,.05); }
details.cluster > summary { cursor: pointer; padding: 13px 20px; list-style: none;
  display: flex; align-items: baseline; gap: 14px; }
details.cluster > summary::-webkit-details-marker { display: none; }
details.cluster > summary::before { content: "❧"; color: var(--rubric);
  transition: transform .2s; display: inline-block; }
details.cluster[open] > summary::before { transform: rotate(90deg); }
summary .cname { font-weight: 700; font-size: 1.02rem; }
summary .ccount { font-size: .78rem; color: var(--paper);
  background: var(--rubric); padding: 1px 10px; border-radius: 10px; }
summary .cbar { flex: 1; }
.issue { border-top: 1px dashed var(--line); padding: 18px 22px; }
.issue-head { display: flex; gap: 10px; align-items: baseline; flex-wrap: wrap;
  margin-bottom: 10px; font-size: .78rem; }
.chip { border: 1px solid var(--line); padding: 1px 9px; color: var(--ink-soft);
  letter-spacing: .06em; }
.chip.major { border-color: var(--rubric); color: var(--rubric); font-weight: 700; }
.chip.low { border-color: var(--gold); color: var(--gold); }
.chip.ref { background: var(--ink); color: var(--paper); border-color: var(--ink); }
.duo { display: grid; grid-template-columns: 1fr 1fr; gap: 0;
  border: 1px solid var(--line); }
@media (max-width: 760px) { .duo { grid-template-columns: 1fr; } }
.duo > div { padding: 12px 16px; font-size: .92rem; }
.duo .src { border-right: 1px solid var(--line); background: var(--paper-deep); }
@media (max-width: 760px) { .duo .src { border-right: 0;
  border-bottom: 1px solid var(--line); } }
.duo .cap { display: block; font-size: .68rem; letter-spacing: .3em;
  color: var(--ink-soft); margin-bottom: 6px; }
mark { background: rgba(142,47,34,.18); color: inherit; padding: 0 2px;
  border-bottom: 2px solid var(--rubric); }
.expl { margin-top: 10px; font-size: .9rem; }
.expl::before { content: "按："; color: var(--rubric); font-weight: 700; }
.rej { margin-top: 6px; font-size: .8rem; color: var(--gold); font-style: italic; }
.empty { padding: 40px; text-align: center; color: var(--ink-soft);
  font-style: italic; }
footer { margin-top: 70px; padding-top: 18px; border-top: 3px double var(--rubric);
  font-size: .78rem; color: var(--ink-soft); display: flex;
  justify-content: space-between; flex-wrap: wrap; gap: 8px; }
@media (prefers-reduced-motion: no-preference) {
  header, .stats, .strictbar, .chart, .research, #clusters
  { animation: rise .5s cubic-bezier(.2,.7,.3,1) both; }
  .stats { animation-delay: .06s; } .strictbar { animation-delay: .12s; }
  .chart { animation-delay: .18s; } .research { animation-delay: .22s; }
  #clusters { animation-delay: .26s; }
  @keyframes rise { from { opacity: 0; transform: translateY(10px); } }
}
</style>
</head>
<body>
<div class="page">
<header>
  <div class="over">Collatio · 译文对照报告</div>
  <h1>%%TITLE%%</h1>
  <div class="sub">%%SUBTITLE%%</div>
  <div class="meta-line" id="metaline"></div>
</header>

<div class="stats" id="stats"></div>

<div class="strictbar">
  <span class="cap">显示范围</span>
  <span class="seg" id="strictseg">
    <label><input type="radio" name="strict" value="gist"><span>宽松</span></label>
    <label><input type="radio" name="strict" value="standard" checked><span>适中</span></label>
    <label><input type="radio" name="strict" value="literal"><span>苛刻</span></label>
  </span>
  <span class="strict-note" id="strictnote"></span>
</div>

<h2 class="rubric">定量统计</h2>
<div class="chart"><h3>错误模式聚类</h3><div id="chart-cluster"></div></div>
<div class="chart" style="margin-top:26px; max-width:none"><h3>全书分布</h3>
  <div class="strip" id="strip"></div>
  <div class="strip-cap"><span>卷首</span><span>卷末</span></div>
</div>

%%RESEARCH_SECTION%%

%%ANALYSIS_SECTION%%

<h2 class="rubric">全部发现条目</h2>
<div id="clusters"></div>

<footer>
  <span>translation-audit · 机器辅助对照，条目请以人工核对为准</span>
  <span id="footmeta"></span>
</footer>
</div>

<script>
const DATA = %%DATA%%;

const NOTES = {
  gist: "宽松档对译文宽容，只显示重查确认的严重误译。",
  standard: "适中档显示全部重查确认的条目，严重误译与微小误译都在。",
  literal: "苛刻档宁多勿漏，连重查驳回的值得商榷条目也一并列出，供读者自行判断。"
};
const TYPE_ZH = { reversal:"意义颠倒", referent:"指代错误", lexical:"词义错误",
  omission:"漏译", addition:"增译", other:"其他" };

function esc(s){ const d=document.createElement("div");
  d.textContent=s==null?"":s; return d.innerHTML; }

function visible(strict){
  return DATA.issues.filter(i =>
    strict==="gist" ? (i.confidence==="confirmed" && i.severity==="major")
    : strict==="standard" ? i.confidence==="confirmed"
    : true);
}

function highlight(text, quote){
  let h = esc(text);
  if (quote){
    const q = esc(quote).trim();
    if (q && h.includes(q)) h = h.split(q).join("<mark>"+q+"</mark>");
  }
  return h;
}

function bars(el, counts, total){
  el.innerHTML = "";
  const entries = Object.entries(counts).sort((a,b)=>b[1]-a[1]);
  for (const [k,v] of entries){
    const pct = total ? 100*v/total : 0;
    el.insertAdjacentHTML("beforeend",
      `<div class="bar-row"><span class="lbl" title="${esc(k)}">${esc(k)}</span>
       <span class="bar-track" title="占全部条目 ${pct.toFixed(1)}%"><span
       class="bar-fill"
       style="width:${pct.toFixed(1)}%"></span></span>
       <span class="cnt">${v}</span></div>`);
  }
  if (!entries.length) el.innerHTML = '<div class="empty">此档下无条目</div>';
}

function render(){
  const strict = document.querySelector('input[name=strict]:checked').value;
  document.getElementById("strictnote").textContent = NOTES[strict];
  const iss = visible(strict);
  document.querySelectorAll(".analysis").forEach(d => {
    d.hidden = d.dataset.strict !== strict;
  });
  const nSeg = DATA.stats.segments;
  // stat cards
  const all = DATA.issues;
  const cards = [
    [nSeg, "切片总数", ""],
    [all.filter(i=>i.confidence==="confirmed"&&i.severity==="major").length,
      "严重误译", "warn"],
    [all.filter(i=>i.confidence==="confirmed"&&i.severity==="minor").length,
      "微小误译", ""],
    [all.filter(i=>i.confidence==="low").length, "值得商榷", ""],
  ];
  document.getElementById("stats").innerHTML = cards.map(([n,l,c])=>
    `<div class="stat ${c}"><div class="n">${esc(String(n))}</div>
     <div class="l">${esc(l)}</div></div>`).join("");

  // chart
  const byCluster = {};
  for (const i of iss){
    byCluster[i.cluster||"未归类"] = (byCluster[i.cluster||"未归类"]||0)+1;
  }
  bars(document.getElementById("chart-cluster"), byCluster, iss.length);

  // distribution strip
  const strip = document.getElementById("strip");
  const perSeg = {};
  for (const i of iss) perSeg[i.pair] = (perSeg[i.pair]||0)+1;
  let cells = "";
  for (let s=0; s<nSeg; s++){
    const n = perSeg[s]||0;
    const seg = DATA.segments[String(s)];
    const ref = seg && seg.ref ? seg.ref : "#"+s;
    cells += `<span class="cell${n>2?" hot":""}" data-n="${Math.min(n,2)}"
      data-tip="${esc(ref)}：${n} 条"></span>`;
  }
  strip.innerHTML = cells;

  // cluster sections
  const wrap = document.getElementById("clusters");
  wrap.innerHTML = "";
  const order = Object.entries(byCluster).sort((a,b)=>b[1]-a[1]);
  for (const [label] of order){
    const items = iss.filter(i=>(i.cluster||"未归类")===label);
    const body = items.map(i=>{
      const seg = DATA.segments[String(i.pair)]||{source:"",translation:""};
      const sevZh = i.severity==="major"?"严重":"微小";
      return `<div class="issue">
        <div class="issue-head">
          <span class="chip ref">${esc(i.ref||("段 "+i.pair))}</span>
          <span class="chip ${i.severity}">${sevZh}</span>
          <span class="chip">${esc(TYPE_ZH[i.type]||"其他")}</span>
          ${i.confidence==="low"?'<span class="chip low">值得商榷</span>':""}
        </div>
        <div class="duo">
          <div class="src"><span class="cap">原文</span>
            ${highlight(seg.source, i.source_quote)}</div>
          <div><span class="cap">译文</span>
            ${highlight(seg.translation, i.translation_quote)}</div>
        </div>
        <div class="expl">${esc(i.explanation)}</div>
        ${i.confidence==="low"&&i.reject_reason?
          `<div class="rej">重查意见：${esc(i.reject_reason)}</div>`:""}
      </div>`;
    }).join("");
    wrap.insertAdjacentHTML("beforeend",
      `<details class="cluster"><summary>
        <span class="cname">${esc(label)}</span>
        <span class="ccount">${items.length}</span><span class="cbar"></span>
       </summary>${body}</details>`);
  }
  if (!order.length)
    wrap.innerHTML = '<div class="empty">此档下没有发现条目。</div>';

  document.getElementById("metaline").innerHTML =
    `<span>切片 <b>${nSeg}</b></span>
     <span>当前显示条目 <b>${iss.length}</b></span>
     <span>审计模型 <b>${esc(DATA.meta.audit_model||"—")}</b></span>
     <span>重查模型 <b>${esc(DATA.meta.verify_model||"—")}</b></span>`;
  document.getElementById("footmeta").textContent =
    "生成于 " + (DATA.meta.generated_at||"");
}

document.getElementById("strictseg").addEventListener("change", render);
render();
</script>
</body>
</html>
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--clusters", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--research")
    ap.add_argument("--analysis",
                    help="JSON file {gist,standard,literal: markdown} — "
                         "per-strictness 校对发现 analysis")
    ap.add_argument("--title", default="译文校勘")
    ap.add_argument("--subtitle", default="源文与通行译本逐段比对结果")
    args = ap.parse_args()

    with open(args.clusters, encoding="utf-8") as f:
        data = json.load(f)
    data.setdefault("meta", {})
    from datetime import date
    data["meta"].setdefault("generated_at", date.today().isoformat())

    research_html = ""
    if args.research:
        with open(args.research, encoding="utf-8") as f:
            research_html = (
                '<h2 class="rubric">历史考据与定性分析</h2>'
                f'<div class="research">{md_to_html(strip_lead_heading(f.read()))}</div>'
            )

    analysis_html = ""
    if args.analysis:
        with open(args.analysis, encoding="utf-8") as f:
            versions = json.load(f)
        blocks = "".join(
            f'<div class="research analysis" data-strict="{k}" hidden>'
            f"{md_to_html(strip_lead_heading(versions[k]))}</div>"
            for k in ("gist", "standard", "literal") if versions.get(k)
        )
        if blocks:
            analysis_html = (
                '<h2 class="rubric">校对发现</h2>' + blocks
            )

    page = (
        TEMPLATE
        .replace("%%TITLE%%", html.escape(args.title))
        .replace("%%SUBTITLE%%", html.escape(args.subtitle))
        .replace("%%RESEARCH_SECTION%%", research_html)
        .replace("%%ANALYSIS_SECTION%%", analysis_html)
        .replace("%%DATA%%", json.dumps(data, ensure_ascii=False)
                 .replace("</", "<\\/"))
    )
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(page)
    print(f"dashboard -> {args.out}")


if __name__ == "__main__":
    main()
