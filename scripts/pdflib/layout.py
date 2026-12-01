"""Layout model: furniture removal, column detection, reading order, paragraphs.

The pipeline deliberately treats *text lines* as the atomic unit rather than the
reader's blocks.  Every candidate backend (MuPDF, pdfminer, poppler) segments
blocks differently and none of those segmentations matches paragraph boundaries
in a research paper, so blocks are re-derived here from line geometry.  That is
what makes the reading order stable across backends.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

from .util import (bbox_union, clean_text, cy, dehyphenate, is_cjk, mode_of,
                   norm_key, rnd, squash)

# --------------------------------------------------------------------------- #
# 1. line extraction
# --------------------------------------------------------------------------- #

BOLD_FLAG = 16      # pymupdf span flag bit
ITALIC_FLAG = 2
SUPER_FLAG = 1


def _spans_to_text(spans: list[dict], stats: dict[str, Any]) -> str:
    """Join spans, inserting explicit ``^{}`` / ``_{}`` markers for offsets.

    Deciding super- vs subscript from the *span baseline* rather than from box
    heights is what keeps ``d_model`` and ``x^2`` distinguishable after the text
    layer has already lost the font-level offset information.  Adjacent spans of
    the same offset are merged first: MuPDF splits a single subscript such as
    ``pos,2i`` into several spans, and marking each one separately produces
    ``_{pos,}_{2i}`` instead of ``_{pos,2i}``.
    """
    if not spans:
        return ""
    sizes = [s["size"] for s in spans]
    base_size = max(sizes)
    base = next((s for s in spans if s["size"] >= base_size - 0.05), spans[0])
    base_y = base.get("origin_y", base["bbox"][3])

    def kind_of(sp: dict) -> str:
        if sp["size"] >= base_size * 0.93:
            return "base"
        dy = sp.get("origin_y", sp["bbox"][3]) - base_y
        if dy <= -base_size * 0.06:
            return "sup"
        if dy >= base_size * 0.06:
            return "sub"
        return "base"

    groups: list[dict] = []
    for sp in spans:
        t = sp["text"]
        if not t or not t.strip():
            continue
        k = kind_of(sp)
        if groups and groups[-1]["kind"] == k and \
                sp["bbox"][0] - groups[-1]["x1"] < base_size * 0.7:
            groups[-1]["spans"].append(sp)
            groups[-1]["x1"] = sp["bbox"][2]
        else:
            groups.append({"kind": k, "spans": [sp], "x1": sp["bbox"][2]})

    parts: list[str] = []
    prev_end_x: float | None = None
    for g in groups:
        inner = ""
        prev_x1 = None
        for sp in g["spans"]:
            t = sp["text"]
            if prev_x1 is not None:
                p = inner[-1:] if inner else ""
                q = t[:1]
                if p and q and not p.isspace() and not q.isspace():
                    if is_cjk(p) or is_cjk(q):
                        pass
                    elif q in ",.;:!?)]}%\u2019\u201d\u00b7":
                        pass
                    elif p in "([{\u201c\u2018":
                        pass
                    elif (sp["bbox"][0] - prev_x1) > max(1.2, sp["size"] * 0.26):
                        t = " " + t
            inner += t
            prev_x1 = sp["bbox"][2]
        if g["kind"] == "sup" and len(inner.strip()) <= 24:
            inner = "^{" + inner.strip() + "}"
            stats["has_super"] = True
        elif g["kind"] == "sub" and len(inner.strip()) <= 24:
            inner = "_{" + inner.strip() + "}"
            stats["has_sub"] = True
        gx0 = g["spans"][0]["bbox"][0]
        if parts and prev_end_x is not None and inner:
            join_gap = gx0 - prev_end_x
            if join_gap > max(1.2, g["spans"][0]["size"] * 0.3):
                inner = " " + inner
        parts.append(inner)
        prev_end_x = prev_x1 if prev_x1 is not None else gx0
    return "".join(parts)


def extract_lines(page: dict) -> list[dict]:
    """Flatten a page's spans into line records with typographic attributes.

    A reader's "line" sometimes holds two visual columns at the same baseline
    (poppler does this whenever its block analysis fails, and MuPDF does it on
    some table pages).  Any span gap wider than ``2.2 x font size`` is treated as
    a column break and the line is split there, because no orthographic word
    spacing reaches that width.  Without this the page would look single-column
    with pathologically long lines.
    """
    out: list[dict] = []
    # Only readers that may hand back one "line" holding several visual columns
    # need the repair below.  MuPDF/pdfplumber already separate columns, and
    # splitting their lines would shred table rows for no benefit.
    repair = page.get("source") not in ("pymupdf", "pdfplumber")
    for blk in page.get("blocks", []):
        for ln in blk.get("lines", []):
            spans = [s for s in ln.get("spans", []) if s["text"].strip()]
            if not spans:
                continue
            direction = tuple(ln.get("dir", (1, 0)) or (1, 0))
            med = sorted(s["size"] for s in spans)[len(spans) // 2]
            groups: list[list[dict]] = [[spans[0]]]
            for prev, cur in zip(spans, spans[1:]):
                gap = cur["bbox"][0] - prev["bbox"][2]
                if repair and gap > max(med * 2.2, 14.0):
                    groups.append([cur])
                else:
                    groups[-1].append(cur)
            for grp in groups:
                stats: dict[str, Any] = {}
                text = _spans_to_text(grp, stats)
                text = squash(text) if not is_cjk(text) else re.sub(r"[ \t]+", " ", text).strip()
                if not text:
                    continue
                weights = [max(1, len(s["text"])) for s in grp]
                size = sum(s["size"] * w for s, w in zip(grp, weights)) / sum(weights)
                bold = any((s["flags"] & BOLD_FLAG) or re.search(r"bold|black|heavy|semib", s["font"], re.I)
                           for s in grp)
                italic = any((s["flags"] & ITALIC_FLAG) or re.search(r"italic|oblique", s["font"], re.I)
                             for s in grp)
                fonts = sorted({s["font"] for s in grp if s["font"]})
                bad = any(s.get("bad_glyph") for s in grp)
                bb = [min(s["bbox"][0] for s in grp), min(s["bbox"][1] for s in grp),
                      max(s["bbox"][2] for s in grp), max(s["bbox"][3] for s in grp)]
                out.append({
                    "page": page["index"], "bbox": [rnd(v) for v in bb],
                    "text": text, "size": round(size, 2), "bold": bool(bold),
                    "italic": bool(italic), "font": fonts[0] if fonts else "",
                    "fonts": fonts, "dir": list(direction), "bad_glyph": bad,
                    "has_super": bool(stats.get("has_super")),
                    "has_sub": bool(stats.get("has_sub")),
                    "n_chars": len(text),
                })
    return out


# --------------------------------------------------------------------------- #
# 2. page furniture (running heads, footers, page numbers, rotated stamps)
# --------------------------------------------------------------------------- #

_PAGENUM_RE = re.compile(
    r"^(?:page\s*)?(?:[ivxlcdm]{1,7}|\d{1,4})(?:\s*(?:/|of)\s*(?:[ivxlcdm]{1,7}|\d{1,4}))?$"
    r"|^\d{1,4}\s*$", re.I)


def is_rotated(direction) -> bool:
    """True only for genuinely rotated text.

    MuPDF reports direction vectors with float noise (``(1.0, 0.008)``), so an
    exact comparison against ``(1, 0)`` classifies an entire paper as a sidebar.
    A real 90-degree stamp has ``|dy| >= 0.2``.
    """
    try:
        dx, dy = float(direction[0]), float(direction[1])
    except Exception:
        return False
    return abs(dy) > 0.2 or dx < 0.7


def detect_furniture(pages: dict[int, list[dict]], page_sizes: dict[int, tuple[float, float]],
                     log) -> dict[str, Any]:
    """Identify running headers/footers by cross-page repetition.

    A line is furniture when it sits in the top/bottom band of *the actual page
    box* and its digit-normalised form repeats on several pages, or when it is a
    bare page number.  Rotated lines (arXiv side stamps) are furniture too.
    """
    n_pages = len(pages)
    band = 0.075
    counts: dict[str, int] = {}
    for pno, lines in pages.items():
        ph = page_sizes.get(pno, (612.0, 792.0))[1]
        for ln in lines:
            y0, y1 = ln["bbox"][1], ln["bbox"][3]
            if y1 <= ph * band + 6 or y0 >= ph * (1 - band) - 6:
                k = norm_key(ln["text"])
                if not k:
                    continue
                counts[k] = counts.get(k, 0) + 1
    need = 2 if n_pages >= 3 else max(2, n_pages)
    if n_pages >= 6:
        need = max(3, int(round(n_pages * 0.35)))
    repeated = {k for k, c in counts.items() if c >= need}

    furniture: list[dict] = []
    kept: dict[int, list[dict]] = {}
    for pno, lines in pages.items():
        keep = []
        ph = page_sizes.get(pno, (612.0, 792.0))[1] or 792.0
        top, bot = ph * band + 6, ph * (1 - band) - 6
        for ln in lines:
            y0, y1 = ln["bbox"][1], ln["bbox"][3]
            txt = ln["text"].strip()
            k = norm_key(txt)
            role = None
            in_margin = (y1 <= top) or (y0 >= bot)
            short = ln["n_chars"] <= 120
            if is_rotated(ln.get("dir", (1, 0))):
                role = "rotated_sidebar"
            elif in_margin and _PAGENUM_RE.match(txt):
                role = "page_number" if not (k and k in repeated) else "footer"
            elif in_margin and short and k and k in repeated:
                role = "header" if y1 <= top else "footer"
            if role:
                furniture.append({"page": pno, "role": role, "text": txt,
                                  "bbox": ln["bbox"]})
                log.info("furniture", f"p{pno} {role}: {txt[:60]}")
            else:
                keep.append(ln)
        kept[pno] = keep
    return {"lines": kept, "items": furniture, "repeated": sorted(repeated)}


def strip_watermarks(lines: list[dict], page_w: float) -> list[dict]:
    """Remove very light large heading-like stamps that cover most of a page."""
    out = []
    for ln in lines:
        w = ln["bbox"][2] - ln["bbox"][0]
        if w > page_w * 0.92 and ln["n_chars"] < 40:
            continue
        out.append(ln)
    return out


# --------------------------------------------------------------------------- #
# 3. column detection
# --------------------------------------------------------------------------- #

def _coverage(x0s: Iterable[float], x1s: Iterable[float], lo: float, hi: float,
              step: float = 1.0) -> list[bool]:
    n = max(1, int((hi - lo) / step) + 1)
    cov = [False] * n
    for a, b in zip(x0s, x1s):
        i0 = max(0, int((a - lo) / step))
        i1 = min(n - 1, int((b - lo) / step))
        for i in range(i0, i1 + 1):
            cov[i] = True
    return cov


def detect_columns(lines: list[dict], page_w: float, body_size: float) -> dict[str, Any]:
    """Find vertical gutters from the union of *column-width* line boxes.

    Union coverage over every line fails the moment the title or a full-width
    figure banner exists: one spanning line paints the gutter solid and the page
    looks single-column.  Gutters are therefore searched in the coverage of the
    narrow lines only, and the resulting split is then scored by how many lines
    actually align with it.
    """
    if not lines:
        return {"n": 1, "gutters": [], "bands": [[0.0, page_w]], "content": [0.0, page_w]}
    xs0 = [l["bbox"][0] for l in lines]
    xs1 = [l["bbox"][2] for l in lines]
    lo, hi = min(xs0), max(xs1)
    if hi - lo < 20:
        return {"n": 1, "gutters": [], "bands": [[lo, hi]], "content": [lo, hi]}
    W = hi - lo

    narrow = [l for l in lines if (l["bbox"][2] - l["bbox"][0]) < W * 0.75
              and l["n_chars"] >= 8]
    single = {"n": 1, "gutters": [], "bands": [[rnd(lo), rnd(hi)]],
              "content": [rnd(lo), rnd(hi)]}
    if len(narrow) < max(5, len(lines) * 0.28):
        return single

    cov = _coverage([l["bbox"][0] for l in narrow], [l["bbox"][2] for l in narrow],
                    lo, hi, 1.0)
    min_gap = max(6.0, page_w * 0.014)
    runs, start = [], None
    for i, c in enumerate(cov):
        if not c and start is None:
            start = i
        elif c and start is not None:
            runs.append((start, i - 1)); start = None
    if start is not None:
        runs.append((start, len(cov) - 1))

    gutters: list[tuple[float, float]] = []
    for a, b in runs:
        gx0, gx1 = lo + a, lo + b + 1
        if gx1 - gx0 < min_gap:
            continue
        if gx0 <= lo + min_gap or gx1 >= hi - min_gap:
            continue
        left_n = sum(1 for l in narrow if l["bbox"][2] <= gx0 + 2)
        right_n = sum(1 for l in narrow if l["bbox"][0] >= gx1 - 2)
        if left_n >= 3 and right_n >= 3:
            gutters.append((gx0, gx1))
    merged: list[tuple[float, float]] = []
    for g in sorted(gutters):
        if merged and g[0] - merged[-1][1] < 2:
            merged[-1] = (merged[-1][0], max(merged[-1][1], g[1]))
        else:
            merged.append(g)
    merged = merged[:3]
    candidates: list[list[tuple[float, float]]] = []
    if merged:
        candidates.append(merged)

    def bands_for(gs):
        bands, cur = [], lo
        for gx0, gx1 in gs:
            bands.append([cur, gx0]); cur = gx1
        bands.append([cur, hi])
        return bands

    # fallback: a single gutter from the largest horizontal separation of line
    # centres.  Survives one stray wide line (a centred equation, a stamp) that
    # would otherwise paint the zero-run gutter solid.
    by_c = sorted(narrow, key=lambda l: (l["bbox"][0] + l["bbox"][2]) / 2.0)
    n = len(by_c)
    for k in range(max(2, int(n * 0.18)), min(n - 1, int(n * 0.82)) + 1):
        left, right = by_c[:k], by_c[k:]
        mx1 = max(l["bbox"][2] for l in left)
        mn0 = min(l["bbox"][0] for l in right)
        if mn0 - mx1 < max(4.0, W * 0.02):
            continue
        candidates.append([(mx1, mn0)])

    best = None
    for cand in candidates:
        cand = _prune_gutters(cand, lines, bands_for)
        if not cand:
            continue
        sc = _align_score(lines, bands_for(cand), cand)
        if best is None or sc > best[0] + 1e-9:
            best = (sc, cand)
    if best is None or best[0] < 0.62:
        return single
    cand = best[1]
    bands = bands_for(cand)
    if _align_score(narrow, bands, cand) < 0.55:
        return single
    # A real text column is (mostly) filled by its lines.  Table pages also
    # produce tall white gaps between column groups, but their "lines" are short
    # cells, so require both bands to be substantially filled before believing a
    # split -- this is what keeps a single-column paper with wide tables from
    # being reported as two-column.
    if _column_fullness(narrow, bands) < 0.35:
        return single
    return {"n": len(cand) + 1, "gutters": [[rnd(a), rnd(b)] for a, b in cand],
            "bands": [[rnd(a), rnd(b)] for a, b in bands], "content": [rnd(lo), rnd(hi)]}


def _column_fullness(narrow: list[dict], bands: list[list[float]]) -> float:
    """Smallest per-band fraction of lines that fill >= 55% of the band width."""
    scores = []
    for b0, b1 in bands:
        w = max(1.0, b1 - b0)
        sel = [l for l in narrow
               if l["bbox"][0] >= b0 - 4 and l["bbox"][2] <= b1 + 4]
        if len(sel) < 3:
            return 0.0
        full = sum(1 for l in sel if (l["bbox"][2] - l["bbox"][0]) >= w * 0.55)
        scores.append(full / len(sel))
    return min(scores) if scores else 0.0


def _prune_gutters(cand: list[tuple[float, float]], lines: list[dict], bands_for
                   ) -> list[tuple[float, float]]:
    """Drop gutters from the right while the split stops explaining the lines."""
    cand = [g for g in cand if g[1] - g[0] >= 1.0]
    while len(cand) > 1:
        if _align_score(lines, bands_for(cand), cand) < 0.62:
            cand = cand[:-1]
        else:
            break
    return cand


def _align_score(lines: list[dict], bands: list[list[float]],
                 gutters: list[tuple[float, float]]) -> float:
    """Fraction of lines that sit cleanly inside one band (or span all of them)."""
    if not lines:
        return 0.0
    ok = 0
    tol = 4.0
    for l in lines:
        x0, x1 = l["bbox"][0], l["bbox"][2]
        if any(x0 < g0 - 1.5 and x1 > g1 + 1.5 for g0, g1 in gutters):
            ok += 1
            continue
        for b0, b1 in bands:
            if x0 >= b0 - tol and x1 <= b1 + tol:
                ok += 1
                break
    return ok / len(lines)


def assign_columns(lines: list[dict], geom: dict[str, Any]) -> None:
    bands = geom["bands"]
    gut = geom["gutters"]
    widths = [b[1] - b[0] for b in bands]
    med_w = sorted(widths)[len(widths) // 2] if widths else 0.0
    for ln in lines:
        x0, x1 = ln["bbox"][0], ln["bbox"][2]
        w = x1 - x0
        col = None
        c = (x0 + x1) / 2.0
        for i, (b0, b1) in enumerate(bands):
            if b0 - 2 <= c <= b1 + 2:
                col = i
                break
        if col is None:
            col = 0
        spans_gutter = any(x0 < g0 - 1.5 and x1 > g1 + 1.5 for g0, g1 in gut)
        if geom["n"] > 1 and (spans_gutter or (med_w and w > med_w * 1.45)):
            ln["col"] = "span"
        else:
            ln["col"] = col
        ln["colw"] = round(widths[col], 2) if col < len(widths) else round(w, 2)


# --------------------------------------------------------------------------- #
# 4. reading order
# --------------------------------------------------------------------------- #

def order_lines(lines: list[dict], geom: dict[str, Any]) -> list[dict]:
    """Band-based reading order.

    Full-width (spanning) lines split the page into horizontal bands.  Inside a
    band content is read column by column; the spanning line itself is read in
    place.  This is the rule that keeps abstracts, wide tables and figure banners
    from being interleaved into the wrong column.
    """
    span = [l for l in lines if l["col"] == "span"]
    span.sort(key=lambda l: (l["bbox"][1], l["bbox"][0]))
    bands: list[list[float]] = []
    for ln in span:
        y0, y1 = ln["bbox"][1], ln["bbox"][3]
        if bands and y0 <= bands[-1][1] + 1.5:
            bands[-1][1] = max(bands[-1][1], y1)
        else:
            bands.append([y0, y1])

    segments: list[dict[str, Any]] = []
    cur = 0.0
    for b in bands:
        if b[0] > cur + 0.5:
            segments.append({"kind": "flow", "y": [cur, b[0]]})
        segments.append({"kind": "band", "y": [b[0], b[1]]})
        cur = b[1]
    segments.append({"kind": "flow", "y": [cur, 1e9]})

    for i, s in enumerate(segments):
        s["idx"] = i

    def seg_of(ln: dict) -> int:
        c = (ln["bbox"][1] + ln["bbox"][3]) / 2.0
        for s in segments:
            if s["y"][0] - 0.5 <= c < s["y"][1]:
                return s["idx"]
        return len(segments) - 1

    for ln in lines:
        ln["seg"] = seg_of(ln)
        ln["colrank"] = -1 if ln["col"] == "span" else int(ln["col"])
    lines.sort(key=lambda l: (l["seg"], l["colrank"], round(l["bbox"][1], 1), l["bbox"][0]))
    return lines


# --------------------------------------------------------------------------- #
# 5. paragraph grouping
# --------------------------------------------------------------------------- #

_SENT_END = re.compile(r"[.!?\u3002\uff01\uff1f:;]\s*$")
_BULLET = re.compile(r"^\s*(?:[\u2022\u25cf\u25aa\u25e6\u2023\u2043\u00b7\-*\u2219]|\(?\d{1,2}[.)]|\(?[a-z][.)])\s+")

MATH_SET = set("=+\u2212\u00d7\u00f7\u00b1\u2213\u2211\u220f\u222b\u221a\u221e\u2248"
               "\u2260\u2264\u2265\u2208\u2202\u2207\u2192\u2190\u2194\u21d2\u00b7"
               "\u2032\u03b1\u03b2\u03b3\u03b4\u03b5\u03b8\u03bb\u03bc\u03c0\u03c3"
               "\u03c4\u03c6\u03c8\u03c9\u0394\u0398\u039b\u03a3\u03a6\u03a8\u03a9"
               "\u2200\u2203\u00ac\u2227\u2228\u2295\u22c5\u2217~^")
EQ_NUM_END = re.compile(r"\(\s*\d{1,3}(?:\.\d{1,2})?[a-z]?\s*\)\s*$")
EQNO_ONLY = re.compile(r"^\(\s*\d{1,3}(?:\.\d{1,2})?[a-z]?\s*\)$")
EQ_SIGN = re.compile(r"[=\u2248\u221d\u2243\u2245\u2192\u21d2]")


def mark_math_lines(lines: list[dict], geom: dict[str, Any]) -> int:
    """Flag centred, operator-dense lines: the signature of a display formula."""
    bands = geom["bands"]
    n = 0
    for ln in lines:
        ln["is_math"] = False
        if ln["col"] == "span" or ln["n_chars"] > 220:
            continue
        col = ln["col"] if isinstance(ln["col"], int) else 0
        if col >= len(bands):
            continue
        b0, b1 = bands[col]
        w = max(1.0, b1 - b0)
        t = ln["text"]
        math_n = sum(1 for ch in t if ch in MATH_SET)
        centered = abs((ln["bbox"][0] + ln["bbox"][2]) / 2.0 - (b0 + b1) / 2.0) < w * 0.13
        has_sign = bool(EQ_SIGN.search(t))
        num_end = bool(EQ_NUM_END.search(t))
        words = len(re.findall(r"[A-Za-z\u4e00-\u9fff]{3,}", t))
        line_w = ln["bbox"][2] - ln["bbox"][0]
        if EQNO_ONLY.match(t.strip()):
            # a bare "(12)" in the right margin is an equation number, not prose
            ln["is_math"] = True
            n += 1
        elif num_end and math_n >= 1 and words <= 8:
            ln["is_math"] = True
            n += 1
        elif (centered and math_n >= 2 and has_sign and words <= 9
              and ln["n_chars"] <= 110 and line_w < w * 0.94):
            ln["is_math"] = True
            n += 1
    return n


def group_paragraphs(lines: list[dict], body_size: float, log) -> list[dict]:
    paras: list[dict] = []
    cur: list[dict] = []

    def flush() -> None:
        nonlocal cur
        if not cur:
            return
        text = ""
        for i, ln in enumerate(cur):
            if i == 0:
                text = ln["text"]
            else:
                prev = cur[i - 1]
                newpara = cur[i]
                same_flow = (_vertical_gap(prev, newpara) < max(1.5, newpara["size"] * 0.55)
                            and prev["col"] == newpara["col"])
                text = dehyphenate(text, newpara["text"]) if same_flow else text + "\n" + newpara["text"]
        cur_ = cur
        cur = []
        if not text.strip():
            return
        bb = cur_[0]["bbox"]
        for ln in cur_[1:]:
            bb = bbox_union(bb, ln["bbox"])
        sizes = [l["size"] for l in cur_]
        paras.append({
            "page": cur_[0]["page"], "bbox": [rnd(v) for v in bb], "text": text,
            "lines": cur_, "col": cur_[0]["col"], "seg": cur_[0]["seg"],
            "size": round(mode_of(sizes, 0.4), 2), "sizes": sizes,
            "bold_ratio": sum(1 for l in cur_ if l["bold"]) / len(cur_),
            "italic_ratio": sum(1 for l in cur_ if l["italic"]) / len(cur_),
            "all_caps": bool(len(text) < 90 and re.search(r"[A-Z]{3}", text)
                             and not re.search(r"[a-z]", text)),
            "n_chars": sum(l["n_chars"] for l in cur_),
            "bad_glyph": any(l["bad_glyph"] for l in cur_),
            "dir": cur_[0]["dir"],
            "is_equation": (bool(cur_ and any(l.get("is_math") for l in cur_))
                            and (sum(1 for l in cur_ if l.get("is_math")) * 2
                                 >= len(cur_) or len(cur_) <= 2)),
        })

    prev = None
    for ln in lines:
        if prev is None:
            cur = [ln]; prev = ln; continue
        new_para = False
        gap = _vertical_gap(prev, ln)
        pitch = max(prev["size"], ln["size"])
        if ln["page"] != prev["page"]:
            new_para = True
        elif ln["col"] != prev["col"]:
            new_para = True
        elif ln["seg"] != prev["seg"]:
            new_para = True
        elif ln.get("is_math") or prev.get("is_math"):
            new_para = True
        elif ln["bbox"][1] < prev["bbox"][1] - 1.0:
            new_para = True
        elif gap > max(2.0, pitch * 0.62):
            new_para = True
        elif abs(ln["size"] - prev["size"]) > 0.9:
            new_para = True
        elif ln["bold"] != prev["bold"] and ln["bold"]:
            new_para = True
        elif _SENT_END.search(prev["text"]) and ln["bbox"][0] - cur[0]["bbox"][0] > pitch * 1.1:
            new_para = True
        elif _BULLET.match(ln["text"]):
            new_para = True
        elif len(prev["text"]) < 0.6 * _typical_width(cur) and gap > pitch * 0.35:
            new_para = True
        if new_para:
            flush()
            cur = [ln]
        else:
            cur.append(ln)
        prev = ln
    flush()

    # cross-page continuation: same column, previous page ends without a full stop
    for i in range(1, len(paras)):
        a, b = paras[i - 1], paras[i]
        if b["page"] == a["page"] + 1 and b["col"] == a["col"]:
            tail = a["text"].rstrip()
            if tail and not _SENT_END.search(tail) and b["text"][:1].islower():
                b["continues_from"] = {"page": a["page"], "bbox": a["bbox"]}
    for i, p in enumerate(paras):
        p["id"] = f"p{p['page']}b{i:03d}"
        p["order"] = i
    return paras

def _typical_width(cur: list[dict]) -> float:
    if not cur:
        return 0.0
    ws = sorted((l["bbox"][2] - l["bbox"][0]) for l in cur)
    return ws[len(ws) // 2]


def _vertical_gap(a: dict, b: dict) -> float:
    return b["bbox"][1] - a["bbox"][3]


# --------------------------------------------------------------------------- #
# 6. page-level driver
# --------------------------------------------------------------------------- #

def normalise_rotated_page(pg: dict, lines: list[dict], log) -> None:
    """Un-rotate pages whose content is drawn sideways.

    Some PDFs place landscape figures or an appendix page rotated by 90 degrees
    without setting ``/Rotate``.  MuPDF then reports every line direction as
    ``(0, +-1)``.  Dropping those lines as "sidebars" would delete whole appendix
    pages, so a page where a *majority* of lines are rotated is transposed back
    into upright coordinates instead.  A genuine marginal stamp stays a minority
    and is still removed as furniture.
    """
    if len(lines) < 4:
        return
    rot = sum(1 for l in lines if is_rotated(l["dir"]))
    if rot < 0.5 * len(lines):
        return
    W, H = pg["w"], pg["h"]
    for l in lines:
        x0, y0, x1, y1 = l["bbox"]
        l["bbox"] = [rnd(y0), rnd(W - x1), rnd(y1), rnd(W - x0)]
        l["dir"] = [1.0, 0.0]
    pg.setdefault("original_size", [W, H])
    pg["w"], pg["h"] = H, W
    pg["rotated_layout"] = True
    log.info("rotated_page", f"p{pg['index']}: content drawn at 90 deg, transposed "
                             f"{len(lines)} lines", rotated=rot)


_EQNO_RE = re.compile(r"^\(\s*(\d{1,3}(?:\.\d{1,2})?[a-z]?)\s*\)$")


def attach_equation_numbers(paras: list[dict]) -> list[dict]:
    """Reattach the ``(12)`` tag that sits in the right margin to its formula.

    Publishers typeset the number as its own text run at the column edge, so it
    arrives as a separate paragraph.  Without this merge every formula would be
    reported as "unnumbered" and the paper's equation numbering would look broken.
    """
    drop: set[int] = set()
    for i, p in enumerate(paras):
        m = _EQNO_RE.match(p["text"].strip())
        if not m or len(p["text"].strip()) > 8:
            continue
        best, best_d = None, 1e9
        for j, q in enumerate(paras):
            if j == i or q["page"] != p["page"]:
                continue
            if not (q.get("is_equation") or ("=" in q["text"] and q["n_chars"] < 260)):
                continue
            if (q["text"].strip() + " " + p["text"].strip()).find(p["text"].strip()) < 0:
                continue
            d = abs(cy(q["bbox"]) - cy(p["bbox"]))
            if d < best_d and d <= max(16.0, p["size"] * 1.6):
                best_d, best = d, q
        if best is not None:
            best["text"] = best["text"].rstrip() + " " + p["text"].strip()
            best["eq_number"] = m.group(1)
            best["is_equation"] = True
            drop.add(i)
    return [p for i, p in enumerate(paras) if i not in drop]


def analyse_pages(pages: list[dict], log) -> dict[str, Any]:
    all_lines: dict[int, list[dict]] = {}
    for pg in pages:
        lines = extract_lines(pg)
        normalise_rotated_page(pg, lines, log)
        lines = strip_watermarks(lines, pg["w"])
        all_lines[pg["index"]] = lines

    sizes: list[float] = []
    for lines in all_lines.values():
        for ln in lines:
            sizes.extend([ln["size"]] * max(1, ln["n_chars"]))
    body_size = mode_of(sizes, 0.5) or 10.0

    page_sizes = {pg["index"]: (pg["w"], pg["h"]) for pg in pages}
    furn = detect_furniture(all_lines, page_sizes, log)
    pages_lines = furn["lines"]

    # column geometry per page
    geometries: dict[int, dict[str, Any]] = {}
    math_lines = 0
    for pg in pages:
        lines = pages_lines.get(pg["index"], [])
        g = detect_columns(lines, pg["w"], body_size)
        assign_columns(lines, g)
        geometries[pg["index"]] = g
        math_lines += mark_math_lines(lines, g)
        log.info("columns", f"p{pg['index']}: {g['n']} column(s)",
                 gutters=g["gutters"], lines=len(lines))

    ordered: list[dict] = []
    for pg in pages:
        lines = pages_lines.get(pg["index"], [])
        ordered.extend(order_lines(lines, geometries[pg["index"]]))

    paras = group_paragraphs(ordered, body_size, log)
    paras = attach_equation_numbers(paras)
    for i, p in enumerate(paras):
        p["id"] = f"p{p['page']}b{i:03d}"
        p["order"] = i

    return {
        "body_size": round(body_size, 2),
        "geometries": {k: v for k, v in geometries.items()},
        "furniture": furn["items"],
        "paragraphs": paras,
        "lines": ordered,
        "n_columns_max": max((g["n"] for g in geometries.values()), default=1),
        "n_math_lines": math_lines,
    }
