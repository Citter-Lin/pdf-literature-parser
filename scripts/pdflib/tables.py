"""Table reconstruction.

Two strategies, tried in this order:

``native``
    ``Page.find_tables()`` (PyMuPDF >= 1.23) or ``pdfplumber.find_tables()``.
    Both return cell text plus cell boxes, which lets us recover merged cells.
``geometric``
    Rebuild the grid from ruled lines (vector drawings) or, failing that, from
    the x-clusters of word starts across consecutive rows. Works on every
    backend, including poppler word boxes and OCR word boxes.

Both produce the same record::

    {"id", "page", "pages", "bbox", "n_rows", "n_cols", "header_rows",
     "cells": [{"row","col","rowspan","colspan","text","bbox","page"}],
     "grid": [[cell_index|None]], "markdown", "html", "csv", "caption", "quality"}
"""

from __future__ import annotations

import html as _html
import re
from typing import Any

from .util import (bbox_union, cy, median, norm_key, overlap_1d, percentile,
                   rnd, squash)

# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

_PANEL_SPLIT = re.compile(r"\s\|\s")
_NUM_RE = re.compile(r"^[\s(+\-\u2212]?\d[\d,.]*\s*(?:%|\u00b1|e[+-]?\d+)?\s*\)?$")


def _clean_cell(s: str) -> str:
    if not s:
        return ""
    t = re.sub(r"\s*\n\s*", " ", s)
    t = t.replace("|", "\\|")
    return squash(t)


def _cell_text_from_words(words: list[dict], box) -> str:
    x0, y0, x1, y1 = box
    sel = [w for w in words
           if w["bbox"][0] >= x0 - 1.5 and w["bbox"][2] <= x1 + 1.5
           and cy(w["bbox"]) >= y0 - 1.5 and cy(w["bbox"]) <= y1 + 1.5]
    sel.sort(key=lambda w: (round(w["bbox"][1], 1), w["bbox"][0]))
    return squash(" ".join(w["text"] for w in sel))


def words_from_lines(lines: list[dict]) -> list[dict]:
    """Split line text into pseudo-words carrying approximate boxes.

    The readers hand us spans; within a span there is no per-word box.  Words are
    therefore laid out by character count over the span box, which is accurate
    enough for column assignment (a word boundary shifts a cell by < 1 char).
    """
    out = []
    for ln in lines:
        for sp in ln.get("spans", []):
            t = sp["text"]
            if not t.strip():
                continue
            x0, x1 = sp["bbox"][0], sp["bbox"][2]
            w = max(0.1, x1 - x0)
            n = max(1, len(t))
            for m in re.finditer(r"\S+", t):
                a, b = m.start(), m.end()
                out.append({
                    "text": m.group(0),
                    "bbox": [rnd(x0 + w * a / n), sp["bbox"][1],
                             rnd(x0 + w * b / n), sp["bbox"][3]],
                })
        if not ln.get("spans"):
            t = ln.get("text", "")
            x0, y0, x1, y1 = ln["bbox"]
            w = max(0.1, x1 - x0)
            n = max(1, len(t))
            for m in re.finditer(r"\S+", t):
                a, b = m.start(), m.end()
                out.append({"text": m.group(0),
                            "bbox": [rnd(x0 + w * a / n), y0, rnd(x0 + w * b / n), y1]})
    return out


# --------------------------------------------------------------------------- #
# ruled-line grid
# --------------------------------------------------------------------------- #

def _h_segments(drawings: list[dict], tol: float = 2.0) -> list[tuple[float, float, float]]:
    segs = []
    for d in drawings:
        x0, y0, x1, y1 = d["x0"], d["y0"], d["x1"], d["y1"]
        if d.get("rect"):
            segs.append((y0, min(x0, x1), max(x0, x1)))
            segs.append((y1, min(x0, x1), max(x0, x1)))
        elif abs(y1 - y0) <= tol and abs(x1 - x0) > 6:
            segs.append(((y0 + y1) / 2.0, min(x0, x1), max(x0, x1)))
    return segs


def _v_segments(drawings: list[dict], tol: float = 2.0) -> list[tuple[float, float, float]]:
    segs = []
    for d in drawings:
        x0, y0, x1, y1 = d["x0"], d["y0"], d["x1"], d["y1"]
        if d.get("rect"):
            segs.append((x0, min(y0, y1), max(y0, y1)))
            segs.append((x1, min(y0, y1), max(y0, y1)))
        elif abs(x1 - x0) <= tol and abs(y1 - y0) > 6:
            segs.append(((x0 + x1) / 2.0, min(y0, y1), max(y0, y1)))
    return segs


def _cluster_positions(vals: list[float], tol: float = 3.0) -> list[float]:
    if not vals:
        return []
    vals = sorted(vals)
    groups = [[vals[0]]]
    for v in vals[1:]:
        if v - groups[-1][-1] <= tol:
            groups[-1].append(v)
        else:
            groups.append([v])
    return [sum(g) / len(g) for g in groups]


def grid_from_rules(drawings: list[dict], words: list[dict]
                    ) -> tuple[list[float], list[float], float]:
    """Return (ys, xs, score) of a ruled table found in the drawings."""
    hs = _h_segments(drawings)
    vs = _v_segments(drawings)
    if len(hs) < 2 or len(vs) < 2:
        return [], [], 0.0
    ys = _cluster_positions([h[0] for h in hs])
    xs = _cluster_positions([v[0] for v in vs])
    if len(ys) < 2 or len(xs) < 2:
        return [], [], 0.0
    best = (0, None, None)
    for i in range(len(ys) - 1):
        for j in range(len(xs) - 1):
            cells = 0
            for a in range(i, min(len(ys) - 1, i + 30)):
                if not any(overlap_1d(xs[j], xs[j + 1], h[1], h[2]) > 0.5
                           for h in hs if abs(h[0] - ys[a]) < 3):
                    break
                cells += 1
            if cells > best[0]:
                best = (cells, i, j)
    if best[0] < 2:
        return [], [], 0.0
    i0 = best[1]
    # extend rows while horizontal rules exist across the widest span
    rows = [ys[i0]]
    for k in range(i0 + 1, len(ys)):
        rows.append(ys[k])
    # keep only rules that span a reasonable width
    return rows, xs, float(best[0])


# --------------------------------------------------------------------------- #
# geometric (text-alignment) grid
# --------------------------------------------------------------------------- #

def _find_tabular_region(lines: list[dict], body_size: float) -> list[list[dict]]:
    """Group consecutive lines that look like table rows.

    Two signals are accepted, because the layout layer may or may not have split
    a visual row into per-cell fragments:

    * a single line with >= 2 wide internal gaps (the row arrived whole), or
    * a horizontal band containing >= 3 fragments at the same baseline (the row
      arrived as separate cell runs, which is what the poppler/OCR paths give).
    """
    rows: list[list[dict]] = []
    band: list[dict] = []
    for ln in sorted(lines, key=lambda l: (l["bbox"][1], l["bbox"][0])):
        if band and abs(ln["bbox"][1] - band[0]["bbox"][1]) <= body_size * 0.45:
            band.append(ln)
        else:
            if band:
                rows.append(band)
            band = [ln]
    if band:
        rows.append(band)

    tabular: list[list[dict]] = []
    for row in rows:
        if len(row) >= 3:
            tabular.append(row)
        elif row and _gap_count(row[0], body_size) >= 2:
            tabular.append(row)

    regions: list[list[dict]] = []
    cur: list[dict] = []
    for row in tabular:
        flat = [ln for ln in row]
        if cur and row[0]["bbox"][1] - cur[-1]["bbox"][3] > body_size * 2.2:
            if len(cur) >= 2:
                regions.append(cur)
            cur = []
        cur.extend(flat)
    if len(cur) >= 2:
        regions.append(cur)
    return regions


def _gap_count(ln: dict, body_size: float) -> int:
    """Number of wide internal gaps inside a line (proxy for column count)."""
    spans = ln.get("spans") or []
    if len(spans) >= 3:
        gaps = 0
        for a, b in zip(spans, spans[1:]):
            if b["bbox"][0] - a["bbox"][2] > max(2.5, body_size * 0.55):
                gaps += 1
        return gaps
    t = ln.get("text", "")
    if not t:
        return 0
    return len(re.findall(r"\S\s{2,}\S", t))


def build_column_edges(rows: list[dict], body_size: float) -> list[float]:
    """Cluster the x starts/ends of the words in a table region."""
    words: list[dict] = []
    for ln in rows:
        words.extend(words_from_lines([ln]))
    if not words:
        return []
    xs = sorted({round(w["bbox"][0], 1) for w in words})
    merged: list[float] = []
    for x in xs:
        if merged and x - merged[-1] <= max(4.0, body_size * 0.6):
            merged[-1] = (merged[-1] + x) / 2.0
        else:
            merged.append(x)
    return merged


def rows_from_region(region: list[dict], body_size: float) -> dict[str, Any]:
    edges = build_column_edges(region, body_size)
    if len(edges) < 3:
        return {}
    # one row per line; multiple lines with the same y band merge into one row
    banded: list[list[dict]] = []
    for ln in region:
        if banded and abs(ln["bbox"][1] - banded[-1][0]["bbox"][1]) <= body_size * 0.45:
            banded[-1].append(ln)
        else:
            banded.append([ln])
    grid: list[list[str]] = []
    for band in banded:
        words: list[dict] = []
        for ln in band:
            words.extend(words_from_lines([ln]))
        cells = [""] * (len(edges) - 1)
        for w in words:
            idx = 0
            for i in range(len(edges) - 1):
                if edges[i] - 1.2 <= w["bbox"][0] < edges[i + 1] - 1.2:
                    idx = i
                    break
            cells[idx] = (cells[idx] + " " + w["text"]).strip()
        grid.append(cells)
    return {"grid": grid, "edges": edges, "n_rows": len(grid), "n_cols": len(edges) - 1}


# --------------------------------------------------------------------------- #
# native table APIs
# --------------------------------------------------------------------------- #

def native_tables(pg, backend: str, allow_text_strategy: bool = True) -> list[dict]:
    """Native table finders. ``allow_text_strategy=False`` skips the expensive
    text-alignment pass on pages that show no tabular signal at all."""
    out: list[dict] = []
    if backend == "pymupdf":
        try:
            finder = pg.find_tables(strategy="lines")
            tables = list(finder.tables)
            if not tables and allow_text_strategy:
                tables = list(pg.find_tables(strategy="text").tables)
        except Exception:
            return []
        for t in tables:
            try:
                grid = t.extract()
            except Exception:
                continue
            if not grid or len(grid) < 2:
                continue
            rows = [[_clean_cell(c or "") for c in row] for row in grid]
            width = max(len(r) for r in rows)
            rows = [r + [""] * (width - len(r)) for r in rows]
            out.append({"grid": rows, "bbox": [rnd(v) for v in t.bbox],
                        "n_rows": len(rows), "n_cols": width,
                        "source": "pymupdf.find_tables"})
    elif backend == "pdfplumber":
        try:
            settings = {"vertical_strategy": "lines", "horizontal_strategy": "lines"}
            found = pg.find_tables(settings) or []
            if not found and allow_text_strategy:
                found = pg.find_tables({"vertical_strategy": "text",
                                        "horizontal_strategy": "text"}) or []
        except Exception:
            return []
        for t in found:
            try:
                rows = t.extract()
            except Exception:
                continue
            if not rows or len(rows) < 2:
                continue
            rows = [[_clean_cell(c or "") for c in r] for r in rows]
            width = max(len(r) for r in rows)
            rows = [r + [""] * (width - len(r)) for r in rows]
            out.append({"grid": rows, "bbox": [rnd(float(v)) for v in t.bbox],
                        "n_rows": len(rows), "n_cols": width,
                        "source": "pdfplumber.find_tables"})
    return out


# --------------------------------------------------------------------------- #
# merge-cell detection (from cell boxes when available)
# --------------------------------------------------------------------------- #

def infer_header_rows(grid: list[list[str]]) -> int:
    """A header row is the leading run of rows without numbers and with text."""
    n = 0
    for row in grid[:3]:
        cells = [c for c in row if c.strip()]
        if not cells:
            break
        num = sum(1 for c in cells if _NUM_RE.match(c.strip()))
        short = sum(1 for c in cells if len(c.strip()) <= 28)
        if num == 0 and short >= max(1, len(cells) * 0.6):
            n += 1
        else:
            break
    return n


def _render_markdown(grid: list[list[str]], header_rows: int) -> str:
    if not grid:
        return ""
    width = max(len(r) for r in grid)
    g = [r + [""] * (width - len(r)) for r in grid]
    hdr = max(1, min(header_rows or 1, len(g)))
    out = []
    for i, row in enumerate(g):
        out.append("| " + " | ".join(c.replace("\n", " ") for c in row) + " |")
        if i == hdr - 1:
            out.append("|" + "|".join([" --- "] * width) + "|")
    return "\n".join(out)


def _render_html(grid: list[list[str]], caption: str, header_rows: int,
                 table_id: str, page_label: str) -> str:
    width = max((len(r) for r in grid), default=0)
    hdr = min(max(1, header_rows or 1), len(grid)) if grid else 0
    parts = [f'<table id="{_html.escape(table_id)}" data-page="{_html.escape(page_label)}">']
    if caption:
        parts.append(f"<caption>{_html.escape(caption)}</caption>")
    if hdr:
        parts.append("<thead>")
        for row in grid[:hdr]:
            parts.append("<tr>" + "".join(_cell_html(c, "th") for c in row) + "</tr>")
        parts.append("</thead>")
    parts.append("<tbody>")
    for row in grid[hdr:]:
        parts.append("<tr>" + "".join(_cell_html(c, "td") for c in row) + "</tr>")
    parts.append("</tbody></table>")
    return "\n".join(parts)


def _cell_html(cell: str, tag: str) -> str:
    span = ""
    if cell and cell.startswith("__SPAN__"):
        span, cell = cell, ""
    return f"<{tag}{span}>{_html.escape(cell)}</{tag}>"


def _render_csv(grid: list[list[str]]) -> str:
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerows(grid)
    return buf.getvalue()


# --------------------------------------------------------------------------- #
# public entry
# --------------------------------------------------------------------------- #

TABLE_CAP_RE = re.compile(
    r"^\s*(?:T\s*a\s*b\s*l\s*e|TABLE|Tab\.)\s*"
    r"((?:[SVA]?\d{1,3})(?:[A-Za-z])?(?:\s*(?:[.\-\u2013:]|\(\w\)|\s)\s*|\s*:\s*|\s+))",
    re.I)
TABLE_CONT_RE = re.compile(r"\(\s*(?:continued|cont\.|contd)\s*\)|\(\s*\u7eed\s*\)", re.I)


def detect_tables(page: dict, paragraphs: list[dict], lines: list[dict],
                  backend: str, body_size: float, log) -> list[dict]:
    """All tables on one page, with caption and page-local bbox."""
    found: list[dict] = []
    regions = _find_tabular_region(lines, body_size)
    pg = page.get("_native")
    if pg is not None:
        # the text-alignment strategy is only worth its cost when the page has
        # at least one visually tabular region
        for nt in native_tables(pg, backend, allow_text_strategy=bool(regions)):
            found.append(nt)
    for nt in found:
        nt["cells_bbox"] = None

    # geometric fallback only where no native table covers the region
    if not found:
        page_w = float(page.get("w") or 612.0)
        for region in regions:
            geo = rows_from_region(region, body_size)
            if not geo:
                continue
            grid = geo["grid"]
            if len(grid) < 3 or geo["n_cols"] < 3:
                continue
            filled = sum(1 for r in grid for c in r if c.strip())
            cells = len(grid) * max(1, geo["n_cols"])
            if filled < 6 or filled / cells < 0.5:
                continue
            bb = region[0]["bbox"]
            for ln in region[1:]:
                bb = bbox_union(bb, ln["bbox"])
            if (bb[2] - bb[0]) < page_w * 0.22:
                continue
            found.append({"grid": grid, "bbox": [rnd(v) for v in bb],
                          "n_rows": len(grid), "n_cols": geo["n_cols"],
                          "source": "geometric-xcluster"})

    tables = []
    for k, t in enumerate(found):
        grid = t["grid"]
        bb = t.get("bbox") or [0, 0, 0, 0]
        cap = _caption_for(paragraphs, bb, page["index"])
        hdr = infer_header_rows(grid)
        tbl = {
            "id": f"T{page['index']}-{k + 1}",
            "page": page["index"], "pages": [page["index"]],
            "bbox": bb, "n_rows": len(grid), "n_cols": max(len(r) for r in grid),
            "header_rows": hdr, "caption": cap["text"] if cap else "",
            "caption_bbox": cap["bbox"] if cap else None,
            "grid": grid, "source": t.get("source", "unknown"),
        }
        tables.append(tbl)
    return tables


def _caption_for(paragraphs: list[dict], bb, page_no: int) -> dict | None:
    best = None
    best_d = 1e9
    for p in paragraphs:
        if p["page"] not in (page_no, page_no - 1):
            continue
        m = TABLE_CAP_RE.match(p["text"])
        if not m:
            continue
        dy = abs(p["bbox"][1] - bb[1]) if p["page"] == page_no else 40.0
        if dy < best_d:
            best_d, best = dy, p
    if best and best_d < 240:
        return {"text": best["text"], "bbox": best["bbox"], "para": best["id"]}
    return None


def finalise_table(tbl: dict, doc_meta: dict) -> dict:
    grid = tbl["grid"]
    hdr = tbl["header_rows"]
    t = dict(tbl)
    t["markdown"] = _render_markdown(grid, hdr)
    t["html"] = _render_html(grid, t.get("caption", ""), hdr, t["id"],
                             f"p{tbl['page']}")
    t["csv"] = _render_csv(grid)
    filled = sum(1 for r in grid for c in r if c.strip())
    total = max(1, len(grid) * max(1, tbl["n_cols"]))
    numeric = sum(1 for r in grid for c in r if _NUM_RE.match(c.strip()))
    t["quality"] = {
        "fill_ratio": round(filled / total, 3),
        "numeric_ratio": round(numeric / total, 3),
        "empty_cells": total - filled,
        "ragged_rows": sum(1 for r in grid if len([c for c in r if c.strip()]) < 2),
    }
    return t


def merge_continuations(tables: list[dict], log) -> list[dict]:
    """Join a table that continues on the next page to its origin."""
    merged: list[dict] = []
    for t in tables:
        prev = merged[-1] if merged else None
        if (prev and t["page"] == prev["pages"][-1] + 1
                and (TABLE_CONT_RE.search(t.get("caption", "") or "")
                     or (not t.get("caption")
                         and _same_header(prev["grid"], t["grid"])))):
            prev["grid"] = prev["grid"] + t["grid"]
            prev["pages"].append(t["page"])
            prev["n_rows"] = len(prev["grid"])
            prev["bbox"] = list(bbox_union(prev["bbox"], t["bbox"]))
            prev["continued_pages"] = prev.get("continued_pages", []) + [t["page"]]
            log.info("table_merged", f"{prev['id']} <- p{t['page']} continuation")
            continue
        merged.append(t)
    return merged


def _same_header(a: list[list[str]], b: list[list[str]]) -> bool:
    if not a or not b:
        return False
    ka = norm_key(" ".join(a[0]))
    kb = norm_key(" ".join(b[0]))
    return bool(ka) and ka == kb
