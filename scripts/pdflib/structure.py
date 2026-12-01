"""Document structure: roles, headings, sections, captions, formulas, refs, meta.

Everything here works on the ordered paragraph list produced by ``layout``.  The
output is deliberately *literal*: every role decision also records the rule that
produced it (``why``) so a reviewer can audit the classification instead of
trusting it.
"""

from __future__ import annotations

import re
from typing import Any

from .layout import is_rotated
from .util import cx, dehyphenate, norm_key, rnd, squash

# --------------------------------------------------------------------------- #
# vocabulary
# --------------------------------------------------------------------------- #

TOP_LEVEL_NAMES = {
    "abstract", "introduction", "background", "related work", "related works",
    "method", "methods", "methodology", "approach", "materials and methods",
    "model", "models", "architecture", "experiments", "experiment",
    "experimental setup", "experimental results", "results", "results and discussion",
    "discussion", "analysis", "evaluation", "conclusion", "conclusions",
    "concluding remarks", "summary", "references", "bibliography",
    "acknowledgment", "acknowledgments", "acknowledgements", "acknowledgement",
    "appendix", "appendices", "supplementary material", "supplementary materials",
    "limitations", "future work", "funding", "author contributions",
    "conflict of interest", "data availability", "abbreviations",
    "摘要", "引言", "绪论", "前言", "方法", "实验结果", "结论", "参考文献", "致谢",
    "相关工作", "研究背景", "讨论", "附录",
}

REFERENCES_NAMES = {"references", "bibliography", "literature cited", "参考文献"}
APPENDIX_NAMES = {"appendix", "appendices", "supplementary material",
                  "supplementary materials", "附录"}
ABSTRACT_NAMES = {"abstract", "摘要", "summary"}

NUMBER_RE = re.compile(
    r"^\s*(?:(?:chapter|section|part)\s+)?"
    r"(?:\d{1,2}(?:\.\d{1,2}){0,3}\.?"
    r"|[A-Z](?:\.\d{1,2}){0,2}\."
    r"|[IVXLC]{1,6}\."
    r"|第\s*[0-9一二三四五六七八九十]+\s*[章节部分])"
    r"(?=\s|$)"
)
HAS_LETTER = re.compile(r"[A-Za-z\u4e00-\u9fff\u0400-\u04ff]")
BULLET_RE = re.compile(r"^\s*(?:[\u2022\u25cf\u25aa\u25e6\u2023\u2043\u00b7\u2219]|\(?\d{1,2}[.)]|\(?[a-z][.)])\s+")
FIGURE_CAP_RE = re.compile(
    r"^\s*(?:F\s*i\s*g\s*(?:ure)?\.?|FIGURE|Fig\.)\s*"
    r"((?:[SVA]?\d{1,3})(?:[A-Za-z])?(?:\s*(?:[.\-\u2013:]|\(\w\))\s*|\s*:\s*|\s+))",
    re.I)
EQUATION_NUM_RE = re.compile(r"^(?P<body>.*?)\s{0,6}\((?P<num>\d{1,3}(?:\.\d{1,2})?[a-z]?)\)\s*$")
GREEK_RE = re.compile("[\u0370-\u03ff\u1f00-\u1fff]")
MATH_CHARS = set("=+\u2212\u00d7\u00f7\u00b1\u2213\u2211\u220f\u222b\u221a\u221e"
                 "\u2248\u2260\u2264\u2265\u226a\u226b\u2208\u2209\u2202\u2207"
                 "\u2192\u2190\u2194\u21d2\u00b7\u2032\u2033\u00b0\u2030\u20d7"
                 "\u2220\u22a5\u2225\u2261\u221d\u03b1\u03b2\u03b3\u03b4\u03b5"
                 "\u03b8\u03bb\u03bc\u03c0\u03c3\u03c4\u03c6\u03c8\u03c9\u0394"
                 "\u0398\u039b\u03a3\u03a6\u03a8\u03a9\u2200\u2203\u00ac\u2227"
                 "\u2228\u2295\u2297\u22c5\u2217")
AFFIL_WORDS = re.compile(
    r"\b(universit(?:y|e|at|aet)|institut|department|dept\.|laborator(?:y|ies)|"
    r"college|school of|faculty|academy|centre|center for|research center|"
    r"hospital|corporation|inc\.|ltd\.?|gmbh|labs?\b|google|microsoft|meta ai|"
    r"openai|deepmind|nvidia|baidu|tencent|alibaba|tsinghua|peking|zhejiang|"
    r"大学|学院|研究所|研究院|实验室|公司)\b", re.I)
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
SUP_MARK_RE = re.compile(r"[\u2217\u2020\u2021\u00a7\u00b6\u2605\u2720*#\u00b9\u00b2\u00b3\u2070-\u209c]")
_NAME_SEQ = re.compile(r"[A-Z][a-z\u00c0-\u024f'\u2019\-]+\s+(?:[A-Z]\.\s+)*"
                       r"[A-Z][a-z\u00c0-\u024f'\u2019\-]+")
LIST_MARK_RE = re.compile(r"^\s*(?:\(?\d{1,2}[.)]|\(?[a-z][.)]|[\u2022\u25cf\u25aa\u25e6])\s+\S")


# --------------------------------------------------------------------------- #
# heading detection
# --------------------------------------------------------------------------- #

def _first_line(text: str) -> str:
    return text.split("\n", 1)[0].strip()


def _name_key(text: str) -> str:
    t = _first_line(text)
    t = NUMBER_RE.sub("", t, count=1)
    t = re.sub(r"^[\s.:\u2014\u2013-]+", "", t)
    t = re.sub(r"\s*[:.]\s*$", "", t)
    return norm_key(t)


def heading_score(p: dict, body_size: float, max_size: float) -> tuple[int, list[str]]:
    text = p["text"]
    first = _first_line(text)
    words = len(first.split())
    s = 0
    why: list[str] = []
    if p["size"] >= body_size * 1.18:
        s += 3; why.append("size+3")
    elif p["size"] >= body_size * 1.06:
        s += 2; why.append("size+2")
    elif p["size"] <= body_size * 0.92:
        s -= 1; why.append("size-1")
    if p["bold_ratio"] > 0.66:
        s += 2; why.append("bold+2")
    if words <= 14:
        s += 1; why.append("short+1")
    if not first.endswith((".", ",", ";", "\u3002", "\uff0c")):
        s += 1; why.append("no-final-punct+1")
    if NUMBER_RE.match(first):
        s += 3; why.append("numbered+3")
    if first.isupper() and 3 <= len(first) <= 80 and re.search(r"[A-Z]{3}", first):
        s += 1; why.append("caps+1")
    if _name_key(first) in TOP_LEVEL_NAMES:
        s += 3; why.append("known-name+3")
    if p["n_chars"] > 140:
        s -= 3; why.append("long-3")
    if text.count("\n") > 1:
        s -= 2; why.append("multiline-2")
    if BULLET_RE.match(first):
        s -= 3; why.append("bullet-3")
    if first.endswith(("?", "\uff1f")) and words > 6:
        s -= 1; why.append("question-1")
    if not HAS_LETTER.search(first):
        s -= 8; why.append("no-letters-8")
    if len(first) < 3:
        s -= 6; why.append("too-short-6")
    digits = sum(1 for ch in first if ch.isdigit())
    if first and digits / len(first) > 0.28:
        s -= 5; why.append("digit-heavy-5")
    if len(re.findall(r"\u00b1|\d+\.\d+", first)) >= 3:
        s -= 5; why.append("numeric-table-row-5")
    return s, why


def _level_for(p: dict, body_size: float, max_size: float) -> int:
    first = _first_line(p["text"])
    m = NUMBER_RE.match(first)
    if m:
        num = m.group(0).strip()
        depth = len(re.findall(r"\d+", num))
        if depth:
            return min(4, depth)
        if re.match(r"^[IVXLC]+\.", num):
            return 1
        if re.match(r"^[A-Z]\.", num):
            return 1
        return 1
    if _name_key(first) in TOP_LEVEL_NAMES:
        return 1
    if p["size"] >= body_size * 1.45:
        return 1
    if p["size"] >= body_size * 1.18:
        return 2
    return 2


# --------------------------------------------------------------------------- #
# role assignment
# --------------------------------------------------------------------------- #

def classify(paragraphs: list[dict], body_size: float, page_heights: dict[int, float],
             log) -> None:
    max_size = max((p["size"] for p in paragraphs), default=body_size)
    refs_started = False
    abstract_pending = False
    appendix = False

    for p in paragraphs:
        text = p["text"]
        first = _first_line(text)
        key = _name_key(first)
        ph = page_heights.get(p["page"], 792.0)
        y_rel = p["bbox"][1] / max(1.0, ph)
        sc, why = heading_score(p, body_size, max_size)

        p["role"] = "body"
        p["role_why"] = []
        p["level"] = 0

        if len(re.sub(r"[^\w\u4e00-\u9fff]", "", text)) < 2:
            p["role"] = "fragment"
            p["role_why"] = ["fewer-than-2-alphanumeric"]
            p["in_appendix"] = appendix
            continue

        if is_rotated(p.get("dir", (1, 0))):
            p["role"] = "rotated_sidebar"
            p["role_why"] = ["direction"]

        elif FIGURE_CAP_RE.match(first) and len(first) > 8 and p["n_chars"] < 1500:
            p["role"] = "caption_figure"
            p["role_why"] = ["figure-caption-regex"]

        elif _looks_like_table_caption(first) and p["n_chars"] < 1500:
            p["role"] = "caption_table"
            p["role_why"] = ["table-caption-regex"]

        elif (p["size"] <= body_size * 0.97 and len(first) >= 6
              and first[:1] in "\u2217\u2020\u2021*#\u00a7\u00b6"
              and (refs_started is False)):
            p["role"] = "footnote"
            p["role_why"] = ["starts-with-footnote-mark"]

        elif refs_started and not (sc >= 5 and p["size"] >= body_size * 1.1):
            p["role"] = "reference"

        elif key in REFERENCES_NAMES and sc >= 3:
            p["role"] = "heading"; p["level"] = 1
            p["role_why"] = ["references-heading"] + why
            refs_started = True

        elif key in APPENDIX_NAMES and sc >= 2:
            p["role"] = "heading"; p["level"] = 1
            p["role_why"] = ["appendix-heading"] + why
            appendix = True

        elif key in ABSTRACT_NAMES and sc >= 2:
            p["role"] = "heading"; p["level"] = 1
            p["role_why"] = ["abstract-heading"] + why
            abstract_pending = True

        elif (p.get("is_equation") and p["n_chars"] <= 260
              and p["size"] <= body_size * 1.32):
            p["role"] = "equation"
            p["role_why"] = ["layout-marked math line"]

        elif (p["size"] <= body_size * 0.94 and y_rel >= 0.78
              and p["n_chars"] <= 700 and len(text.strip()) >= 6
              and not NUMBER_RE.match(first)
              and key not in TOP_LEVEL_NAMES):
            p["role"] = "footnote"
            p["role_why"] = ["small-and-low-on-page"]

        elif sc >= 4 and p["n_chars"] <= 220:
            p["role"] = "heading"
            p["level"] = _level_for(p, body_size, max_size)
            p["role_why"] = [f"score={sc}"] + why
            abstract_pending = False

        elif p.get("is_equation") and p["n_chars"] <= 260:
            p["role"] = "equation"
            p["role_why"] = ["layout-marked math line"]

        elif abstract_pending and p["size"] >= body_size * 0.95:
            p["role"] = "abstract"
            p["role_why"] = ["after-abstract-heading"]
            # abstract continues until a heading appears
        elif p["size"] < body_size * 0.80 and p["n_chars"] < 45:
            p["role"] = "figure_label"
            p["role_why"] = ["small-short-label-inside-a-graphic"]
        elif FIGURE_CAP_RE.match(first) and len(first) > 8:
            p["role"] = "caption_figure"
            p["role_why"] = ["figure-caption-regex"]
        elif _looks_like_table_caption(first):
            p["role"] = "caption_table"
            p["role_why"] = ["table-caption-regex"]
        elif p["size"] < body_size * 0.9 and y_rel > 0.62 and p["n_chars"] < 500:
            p["role"] = "footnote"
            p["role_why"] = ["small-and-low-on-page"]
        elif LIST_MARK_RE.match(first) and p["n_chars"] < 400:
            p["role"] = "list_item"
            p["role_why"] = ["list-marker"]
        elif _is_display_equation(p, body_size, ph):
            p["role"] = "equation"
            p["role_why"] = ["centered-math-line"]

        if p["role"] == "body" and abstract_pending:
            p["role"] = "abstract"

        if p["role"] in ("caption_figure", "caption_table") and p["n_chars"] > 1200:
            p["role"] = "body"
            p["role_why"].append("caption-too-long")

        p["in_appendix"] = appendix
        # a *different* heading closes the abstract block; the abstract heading
        # itself obviously must not
        if p["role"] == "heading" and "abstract-heading" not in p["role_why"]:
            abstract_pending = False


def _looks_like_table_caption(first: str) -> bool:
    m = re.match(r"^\s*(?:T\s*a\s*b\s*l\s*e|TABLE|Tab\.)\s*[SVA]?\d", first, re.I)
    return bool(m) and len(first) > 8


def _is_display_equation(p: dict, body_size: float, page_h: float) -> bool:
    text = p["text"]
    if len(text) > 220 or "\n" in text:
        return False
    math_n = sum(1 for ch in text if ch in MATH_CHARS)
    if math_n < 2:
        return False
    ratio = math_n / max(1, len(text))
    if ratio < 0.045:
        return False
    if EQUATION_NUM_RE.match(text):
        return True
    ends_open = text.rstrip().endswith((",", "=", "+", "-", "\u2212", "/"))
    words = len(re.findall(r"[A-Za-z\u4e00-\u9fff]{3,}", text))
    return words <= 8 and (ratio > 0.09 or ends_open)


# --------------------------------------------------------------------------- #
# sections
# --------------------------------------------------------------------------- #

def build_sections(paragraphs: list[dict]) -> list[dict]:
    sections: list[dict] = []
    stack: list[dict] = []
    intro_open = False
    for p in paragraphs:
        if p["role"] == "fragment":
            continue
        if p["role"] == "heading":
            node = {
                "id": f"S{len(sections) + 1:02d}",
                "level": p["level"], "title": _first_line(p["text"]),
                "number": _number_token(_first_line(p["text"])),
                "page_start": p["page"], "page_end": p["page"],
                "para_ids": [], "children": [],
                "title_bbox": p["bbox"], "title_para": p["id"],
            }
            while stack and stack[-1]["level"] >= node["level"]:
                stack.pop()
            if stack:
                stack[-1]["children"].append(node["id"])
            sections.append(node)
            stack.append(node)
            intro_open = False
            continue
        target = stack[-1] if stack else None
        if target is None:
            intro_open = True
            p["section_id"] = None
            continue
        target["para_ids"].append(p["id"])
        target["page_end"] = max(target["page_end"], p["page"])
        p["section_id"] = target["id"]
    for s in sections:
        s.pop("children", None) if False else None
    return sections


def _number_token(first: str) -> str:
    m = NUMBER_RE.match(first)
    return m.group(0).strip() if m else ""


def section_tree(sections: list[dict]) -> list[dict]:
    """Rebuild the parent/child links after all nodes exist."""
    by_id = {s["id"]: s for s in sections}
    for s in sections:
        s["children"] = []
    roots = []
    stack = []
    for s in sections:
        while stack and by_id[stack[-1]]["level"] >= s["level"]:
            stack.pop()
        if stack:
            by_id[stack[-1]]["children"].append(s["id"])
        else:
            roots.append(s["id"])
        stack.append(s["id"])
    return roots


# --------------------------------------------------------------------------- #
# figures
# --------------------------------------------------------------------------- #

def extract_figures(paragraphs: list[dict], pages: list[dict], log) -> list[dict]:
    figs: list[dict] = []
    by_page: dict[int, list[dict]] = {}
    for pg in pages:
        by_page[pg["index"]] = pg
    for p in paragraphs:
        if p["role"] != "caption_figure":
            continue
        m = FIGURE_CAP_RE.match(_first_line(p["text"]))
        num = re.sub(r"[^0-9A-Za-z]", "", (m.group(1) if m else "") or "")
        label = f"Figure {num}" if num else "Figure ?"
        pg = by_page.get(p["page"])
        panel = _nearest_graphics(p, pg)
        figs.append({
            "id": f"F{len(figs) + 1}",
            "label": label,
            "page": p["page"],
            "caption": p["text"],
            "caption_bbox": p["bbox"],
            "caption_para": p["id"],
            "graphic_bbox": panel,
            "has_embedded_image": bool(panel and panel.get("image_boxes")),
        })
    return figs


def _nearest_graphics(p: dict, pg: dict | None) -> dict | None:
    if not pg:
        return None
    cands = []
    for im in pg.get("images", []):
        cands.append({"kind": "image", "bbox": im["bbox"]})
    if pg.get("drawings"):
        bb = None
        for d in pg["drawings"]:
            r = [d["x0"], d["y0"], d["x1"], d["y1"]]
            bb = r if bb is None else [min(bb[0], r[0]), min(bb[1], r[1]),
                                       max(bb[2], r[2]), max(bb[3], r[3])]
        if bb:
            cands.append({"kind": "vector", "bbox": bb})
    best = None
    best_d = 1e9
    for c in cands:
        b = c["bbox"]
        if min(b[2], p["bbox"][2]) - max(b[0], p["bbox"][0]) <= 0:
            continue
        d = p["bbox"][1] - b[3] if b[3] <= p["bbox"][1] + 2 else b[1] - p["bbox"][3]
        if 0 <= d < best_d:
            best_d, best = d, c
    if best is None:
        return None
    return {"kind": best["kind"], "bbox": best["bbox"],
            "image_boxes": [c["bbox"] for c in cands if c["kind"] == "image"]}


# --------------------------------------------------------------------------- #
# formulas
# --------------------------------------------------------------------------- #

EQ_TAIL_RE = re.compile(r"\((?P<num>\d{1,3}(?:\.\d{1,2})?[a-z]?)\)\s*$")


def extract_formulas(paragraphs: list[dict], log) -> list[dict]:
    out: list[dict] = []
    for p in paragraphs:
        if p["role"] == "heading":
            continue
        raw = squash(p["text"])
        m = EQ_TAIL_RE.search(raw)
        is_eq = p["role"] == "equation"
        if not is_eq and not m:
            continue
        if not is_eq and len(raw) > 300:
            continue
        num = (m.group("num") if m else "") or str(p.get("eq_number") or "")
        body = raw[:m.start()].strip() if m else raw
        if len(body) < 3:
            continue
        greek = GREEK_RE.findall(body)
        out.append({
            "id": f"E{len(out) + 1}",
            "number": num,
            "page": p["page"],
            "bbox": p["bbox"],
            "para": p["id"],
            "text": body,
            "raw": p["text"],
            "greek_symbols": sorted(set(greek)),
            "has_subscript": "_{" in body,
            "has_superscript": "^{" in body,
            "numbered": bool(num),
        })
    return out


# --------------------------------------------------------------------------- #
# references
# --------------------------------------------------------------------------- #

_REF_SPLIT = re.compile(r"^\s*(?:\[(\d{1,3})\]|(\d{1,3})[.)]\s|[\[\(]?[A-Z][a-z]+,\s)")
_YEAR_RE = re.compile(r"\b(19|20)\d{2}[a-z]?\b")

# entry starts seen in the wild, in decreasing confidence
_REF_START_PATTERNS = [
    re.compile(r"^\[\s*\d{1,3}\s*\]"),                                  # [12]
    re.compile(r"^\d{1,3}\.\s+[A-Z\u00c0-\u024f]"),                     # 12. Author
    re.compile(r"^[A-Z][A-Za-z'\u00c0-\u024f\-]+,\s*(?:[A-Z]\.|[A-Z][a-z]+)"),  # Vaswani, A.
    re.compile(r"^[A-Z][A-Za-z'\u00c0-\u024f\-]+\s+[A-Z]\.(?:\s*[A-Z]\.)?"),   # Vaswani A.
    re.compile(r"^[A-Z][A-Za-z'\u00c0-\u024f\-]+\s+[A-Z][a-z]+,\s"),     # Hu Edward,
    re.compile(r"^[A-Z]{2,},\s"),                                       # ACM,
]


def split_references(paragraphs: list[dict], log) -> list[dict]:
    """Split the reference region into entries.

    Line granularity is used, not paragraph granularity: reference lists are the
    one place where paragraph grouping is guaranteed to be wrong, because hanging
    indents and uniform leading make every entry look like a continuation.
    """
    region = [p for p in paragraphs if p["role"] == "reference"]
    if not region:
        return []
    lines: list[dict] = []
    for p in region:
        for ln in p.get("lines", []):
            t = (ln.get("text") or "").strip()
            if t:
                lines.append({"text": t, "bbox": ln["bbox"], "size": ln["size"],
                              "page": p["page"], "para": p["id"]})
    if not lines:
        return []
    margin = min(l["bbox"][0] for l in lines)

    starts: list[int] = []
    for i, l in enumerate(lines):
        t = l["text"]
        if any(pat.match(t) for pat in _REF_START_PATTERNS):
            starts.append(i)
        elif starts and l["bbox"][0] > margin + l["size"] * 1.6 and t[:1].isupper() \
                and _YEAR_RE.search(lines[i - 1]["text"]) \
                and lines[i - 1]["text"].rstrip().endswith((".", ")", "\u201d", "\u2019", "/")):
            # hanging indent directly after an entry that visibly ended (year/period)
            starts.append(i)
    if len(starts) < 2:
        # fall back to whatever paragraph-level segmentation exists
        refs = []
        for p in region:
            refs.append(_mk_ref([p], len(refs) + 1))
        if len(refs) == 1 and len(refs[0]["text"]) > 800:
            log.warn("references_unsplit",
                     "reference region found but entry boundaries are ambiguous")
        return refs

    if starts[0] != 0:
        starts = [0] + starts
    entries = []
    for a, b in zip(starts, starts[1:] + [len(lines)]):
        chunk = lines[a:b]
        if not chunk:
            continue
        entries.append(chunk)
    refs = []
    for chunk in entries:
        text = squash(" ".join(l["text"] for l in chunk))
        if len(text) < 12:
            continue
        m = re.match(r"^\s*(?:\[(\d{1,3})\]|(\d{1,3})[.)])\s*", text)
        marker = (m.group(1) or m.group(2)) if m else str(len(refs) + 1)
        if m:
            text = text[m.end():]
        refs.append({
            "index": len(refs) + 1, "marker": marker, "text": text,
            "page": chunk[0]["page"], "bbox": chunk[0]["bbox"],
            "para_ids": sorted({l["para"] for l in chunk}),
            "year": (m2.group(0) if (m2 := _YEAR_RE.search(text)) else ""),
        })
    return refs


def _mk_ref(buf: list[dict], idx: int) -> dict:
    text = " ".join(b["text"] for b in buf)
    text = squash(text)
    m = re.match(r"^\s*(?:\[(\d{1,3})\]|(\d{1,3})[.)])\s*", text)
    num = (m.group(1) or m.group(2)) if m else ""
    if m:
        text = text[m.end():]
    return {
        "index": idx, "marker": num or str(idx), "text": text,
        "page": buf[0]["page"], "bbox": buf[0]["bbox"],
        "para_ids": [b["id"] for b in buf],
        "year": (m2.group(0) if (m2 := _YEAR_RE.search(text)) else ""),
    }


# --------------------------------------------------------------------------- #
# metadata
# --------------------------------------------------------------------------- #

def extract_meta(paragraphs: list[dict], doc_meta: dict, body_size: float,
                 pages: list[dict], log) -> dict:
    """Title / authors / affiliations read from page 1 *lines*.

    Working at line level matters: publisher PDFs frequently place the author row
    and the affiliation row inside one MuPDF block, so paragraph granularity
    merges names with institutions and then loses both.
    """
    meta = {"title": doc_meta.get("title") or "", "authors": [], "affiliations": [],
            "emails": [], "abstract": "", "keywords": [], "source": {}}
    p1 = [p for p in paragraphs if p["page"] == 1]
    lines: list[dict] = []
    for p in p1:
        for ln in p.get("lines", []):
            t = (ln.get("text") or "").strip()
            if not t:
                continue
            lines.append({"bbox": ln["bbox"], "size": ln["size"], "text": t,
                          "bold": ln["bold"], "italic": ln["italic"],
                          "para": p["id"], "role": p["role"]})
    if not lines:
        return meta
    lines.sort(key=lambda l: (round(l["bbox"][1], 1), l["bbox"][0]))
    max_size = max(l["size"] for l in lines)

    # ---- title: the tallest run near the top ------------------------------ #
    starts = [i for i, l in enumerate(lines) if l["size"] >= max_size * 0.92]
    title_idx: list[int] = []
    if starts:
        i0 = starts[0]
        title_idx = [i0]
        for j in range(i0 + 1, min(len(lines), i0 + 5)):
            prev = lines[title_idx[-1]]
            cur = lines[j]
            if cur["size"] >= max_size * 0.88 and cur["bbox"][1] - prev["bbox"][3] < max_size * 1.4:
                title_idx.append(j)
            else:
                break
    if title_idx:
        title = lines[title_idx[0]]["text"]
        for i in title_idx[1:]:
            title = dehyphenate(title, lines[i]["text"])
        meta["title"] = squash(title)
        meta["title_bbox"] = lines[title_idx[0]]["bbox"]
        meta["title_size"] = max_size
        meta["source"]["title"] = f"largest font run on page 1 ({max_size:.1f}pt)"
        y_after = lines[title_idx[-1]]["bbox"][3]
    else:
        y_after = lines[0]["bbox"][1]

    # ---- authors then affiliations --------------------------------------- #
    name_re = re.compile(r"^[A-Z\u00c0-\u024f][\w.'\-\u00c0-\u024f]*"
                         r"(?:\s+[A-Z\u00c0-\u024f][\w.'\-\u00c0-\u024f]*){1,3}$")
    for l in lines:
        if l["bbox"][1] <= y_after - 1:
            continue
        if l["bbox"][1] - y_after > max_size * 14:
            break
        """
        Author rows are person names separated by commas/superscript marks and
        are *not* institution strings; affiliation rows are the opposite.
        """
        txt = re.sub(SUP_MARK_RE, "", l["text"]).strip()
        txt = re.sub(r"[\d,;]+$", "", txt).strip()
        is_affil = bool(AFFIL_WORDS.search(l["text"])) or bool(EMAIL_RE.search(l["text"]))
        toks = [t for t in re.split(r",|;|\band\b", txt) if t.strip()]
        nameish = [t for t in toks if name_re.match(t.strip())]
        if not is_affil and len(nameish) >= max(1, len(toks) * 0.6) and len(meta["authors"]) < 30:
            meta["authors"].extend(squash(t.strip()) for t in nameish)
            meta["source"].setdefault("authors", "name-shaped rows under the title")
            if "author_bbox" not in meta:
                meta["author_bbox"] = l["bbox"]
            continue
        if is_affil and len(meta["affiliations"]) < 8:
            meta["affiliations"].append(squash(l["text"]))
            meta["emails"].extend(EMAIL_RE.findall(l["text"]))
    if not meta["authors"]:
        band = [l for l in lines if y_after - 1 < l["bbox"][1] < y_after + max_size * 7.0]
        rows: dict[int, list[dict]] = {}
        for l in band:
            rows.setdefault(int(round(l["bbox"][1] / 3.0)), []).append(l)
        for k in sorted(rows)[:5]:
            row = sorted(rows[k], key=lambda l: l["bbox"][0])
            txt = " ".join(l["text"] for l in row)
            cleaned = re.sub(SUP_MARK_RE, " ", txt)
            names = _NAME_SEQ.findall(cleaned)
            if len(names) >= 2:
                meta["authors"] = [squash(n) for n in names]
                meta["source"]["authors"] = ("capitalised name sequence in the "
                                             "author band of page 1")
                meta["author_bbox"] = row[0]["bbox"]
                break
    if not meta["authors"]:
        for p in p1[:6]:
            m = re.search(r"([A-Z][\w.\-]+\s+[A-Z][\w.\-]+(?:\s*,\s*|\s+and\s+)[A-Z][\w.\-]+\s+[A-Z][\w.\-]+)",
                          p["text"])
            if m:
                meta["authors"] = [squash(a) for a in re.split(r",|\band\b", m.group(1)) if squash(a)]
                meta["source"]["authors"] = "fallback regex over page-1 text"
                break
    meta["emails"] = sorted(set(meta["emails"]))[:12]

    if doc_meta.get("title") and not meta["title"]:
        meta["title"] = doc_meta["title"]
    if not meta["abstract"]:
        parts = []
        for p in paragraphs:
            if p["role"] == "abstract":
                parts.append(p["text"])
                if len(" ".join(parts)) > 6000:
                    break
            elif parts:
                break
        meta["abstract"] = squash(" ".join(parts))
    for p in paragraphs[:40]:
        m = re.search(r"(?:keywords?|key words|\u5173\u952e\u8bcd)\s*[:\uff1a]\s*(.+)",
                      p["text"], re.I)
        if m:
            meta["keywords"] = [squash(s) for s in re.split(r"[,;]", m.group(1)) if squash(s)]
            break
    return meta
