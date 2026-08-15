"""对中文产出文本做确定性文风检查。

扫描 research.md、analysis.json、clusters.json 中用户可见的中文字段，
逐条定位报告五类违规与一类警告：

- 台湾引号 「」『』
- 英文直引号
- 常见繁体字
- 误用词，如 源文
- 链接以外连续三个及以上英文单词，括号内首现原文除外
- 未附中文释义的孤立外文词，仅警告，不影响退出码

有违规时退出码为 1，否则为 0。

用法:
  python lint_zh.py research.md analysis.json clusters.json
"""
import argparse
import json
import re
import sys

FORBIDDEN_QUOTES = "「」『』"

BAD_WORDS = {
    "源文": "原文",
}

# 常见繁体字，均有不同的简体写法
TRAD_CHARS = set(
    "為東車馬鳥魚龍風雲電見貝頁門問間開關陽陰雞鴨蝦麼們個這說話語讀寫記論"
    "譯詞誤請誰謝變讓議證識護資賽質貴買賣費貼銀錢銅鐵鋼錄鏡長時書畫當點黨"
    "學覺舉興舊難雙觀歡權勸樹樣橋機檢條傑僅從眾優傳傷億儀體聽廳廣場壓廠歷"
    "曆厲縣團圓國圖園處備復麗醫區匯華協單對導將專尋層屬歲島峽帥帶幫幹並幾"
    "廢張彈強歸綠紅純紗納級紀紙紋線練組細織終絕統繼續維綜編緣縮萬與叢"
    "絲亂雲亞產畝進遠違連遲邊達過運還這選遺郵鄉鄰鄭釀採釋裡製襲訊"
    "託訓議訪設許訴註評詐詔詞詩詳誇誠誤誦課誼調談請諸諾謀謂謙講謝譜譯議"
    "護讀變讓豈豐負財貢貧貨販貪貫責貳賢賬賓賜賞賦賺購贈趕趙趨躍軌軍軟輕"
    "輛輪輸轉輯錯鍵鎖鎮鏈開閉閃閱闊闡陣陳陸隊階隨隱雖離雜難靜韓頂頃項順須"
    "頑頓頗領頻頭顆題額顏願顯饑飯飲飽餓餘館駐騎驗驚骯髒鬥鬧魯鮮麥黃點齊齒"
)

LINK_RE = re.compile(r"\[[^\]]*\]\([^)]*\)|https?://\S+")
CODE_RE = re.compile(r"`[^`]*`")
PAREN_RE = re.compile(r"（[^）]*）|\([^)]*\)")
ENG_RUN_RE = re.compile(
    r"[A-Za-z][A-Za-z'’-]*(?:\s+[A-Za-z][A-Za-z'’-]*){2,}")
FOREIGN_TOKEN_RE = re.compile(
    r"[A-Za-zͰ-Ͽἀ-῿]"
    r"[A-Za-zͰ-Ͽἀ-῿'’-]*")
CJK_RE = re.compile(r"[一-鿿]")


def excerpt(text, pos, width=30):
    s = max(0, pos - width // 2)
    return text[s:s + width].replace("\n", " ")


def check_text(text, where, findings):
    if not CJK_RE.search(text):
        return
    for ch in FORBIDDEN_QUOTES:
        for m in re.finditer(re.escape(ch), text):
            findings.append(
                ("违规", where, f"台湾引号 {ch}", excerpt(text, m.start())))
    for m in re.finditer(r'"', text):
        findings.append(
            ("违规", where, "英文直引号 \"", excerpt(text, m.start())))
    for m in re.finditer(r"(?<![A-Za-z])'|'(?![A-Za-z])", text):
        findings.append(
            ("违规", where, "英文直引号 '", excerpt(text, m.start())))
    trad = sorted({c for c in text if c in TRAD_CHARS})
    for c in trad:
        pos = text.index(c)
        findings.append(("违规", where, f"繁体字 {c}", excerpt(text, pos)))
    for bad, good in BAD_WORDS.items():
        for m in re.finditer(bad, text):
            findings.append(
                ("违规", where, f"误用词 {bad}，应作 {good}",
                 excerpt(text, m.start())))

    stripped = CODE_RE.sub(" ", LINK_RE.sub(" ", text))
    no_paren = PAREN_RE.sub(" ", stripped)
    for m in ENG_RUN_RE.finditer(no_paren):
        findings.append(
            ("违规", where, "连续英文", m.group(0)[:60]))

    paren_spans = [(m.start(), m.end())
                   for m in PAREN_RE.finditer(stripped)]
    for m in FOREIGN_TOKEN_RE.finditer(stripped):
        tok = m.group(0)
        if len(tok) < 2:
            continue
        if any(a <= m.start() < b for a, b in paren_spans):
            continue
        tail = stripped[m.end():m.end() + 24]
        glossed = re.match(r"\s*[（(“\"]", tail) and CJK_RE.search(tail)
        preceded = CJK_RE.search(stripped[max(0, m.start() - 12):m.start()])
        if not glossed and preceded:
            findings.append(
                ("警告", where, f"外文词 {tok} 未见紧随的中文释义",
                 excerpt(stripped, m.start())))


def lint_markdown(path, findings):
    with open(path, encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            check_text(line.rstrip("\n"), f"{path}:{lineno}", findings)


def lint_json(path, findings):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict) and "issues" in data:
        for iss in data.get("issues", []):
            iid = iss.get("id", "?")
            for field in ("explanation", "reject_reason", "cluster"):
                val = iss.get(field)
                if val:
                    check_text(val, f"{path}:issues[{iid}].{field}",
                               findings)
        for c in data.get("clusters", []):
            lab = c.get("label", "")
            check_text(lab, f"{path}:clusters[{lab}]", findings)
            if re.search(r"[A-Za-z0-9]", lab):
                findings.append(
                    ("违规", f"{path}:clusters[{lab}]",
                     "聚类标签含拉丁字母或数字", lab))
    elif isinstance(data, dict):
        for key, val in data.items():
            if isinstance(val, str):
                check_text(val, f"{path}:{key}", findings)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    args = ap.parse_args()

    findings = []
    for path in args.files:
        if path.lower().endswith(".json"):
            lint_json(path, findings)
        else:
            lint_markdown(path, findings)

    n_viol = sum(1 for f in findings if f[0] == "违规")
    n_warn = len(findings) - n_viol
    for level, where, rule, ctx in findings:
        print(f"[{level}] {where}  {rule}  …{ctx}…")
    print(f"共 {n_viol} 条违规，{n_warn} 条警告")
    sys.exit(1 if n_viol else 0)


if __name__ == "__main__":
    main()
