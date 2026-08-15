"""Extract paragraph-segmented plain text from a Perseus TEI XML file.

Output: one paragraph per block, blank-line separated. Stephanus (or other)
milestone refs are kept inline as [ref] anchors so audit reports can cite them.

Usage: python tei2txt.py input.xml output.txt
"""
import re
import sys
import xml.etree.ElementTree as ET

TEI_NS = "{http://www.tei-c.org/ns/1.0}"


def local(tag):
    return tag.rsplit("}", 1)[-1]


def para_text(p):
    parts = []

    def walk(el):
        if local(el.tag) == "note":
            if el.tail:
                parts.append(el.tail)
            return
        if local(el.tag) == "milestone":
            n = el.get("n")
            if n:
                parts.append(f" [{n}] ")
        elif local(el.tag) == "label":
            if el.text:
                parts.append(el.text.strip() + " ")
            for c in el:
                walk(c)
            if el.tail:
                parts.append(el.tail)
            return
        if el.text:
            parts.append(el.text)
        for c in el:
            walk(c)
        if el.tail:
            parts.append(el.tail)

    walk(p)
    text = "".join(parts)
    return re.sub(r"\s+", " ", text).strip()


def main(src, dst):
    tree = ET.parse(src)
    root = tree.getroot()
    body = root.find(f".//{TEI_NS}body")
    if body is None:
        body = root.find(".//body")
    if body is None:
        sys.exit("no <body> found")
    paras = []
    for p in body.iter():
        if local(p.tag) in ("p", "l", "head"):
            t = para_text(p)
            if t:
                paras.append(t)
    with open(dst, "w", encoding="utf-8") as f:
        f.write("\n\n".join(paras) + "\n")
    print(f"{len(paras)} paragraphs -> {dst}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
