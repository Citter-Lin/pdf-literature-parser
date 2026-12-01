"""Artifact writers: Markdown / JSONL / HTML / CSV / evidence index.

Every emitted text keeps an explicit locator of the form ``[p<page> <id>]`` so a
reader (human or agent) can jump from any sentence back to a page + block box.
The locator grammar is documented in ``references/output_schema.md``.
"""

from __future__ import annotations

import os
from typing import Any

from .util import bbox_out, rnd, squash, write_json, write_text

LOCATOR = "[p{page} {pid}]"


def esc_md_cell(s: str) -> str:
    return (s or "").replace("|", "\\|").replace("\n", " ")


def _loc(p: dict) -> str:
    return LOCATOR.format(page=p["page"], pid=p.get("id", "?"))


# --------------------------------------------------------------------------- #
# document.md -- the primary reading-order artefact
# --------------------------------------------------------------------------- #

def document_markdown(doc: dict) -> str:
    L: list[str] = []
    meta = doc.get("meta", {})
    L.append(f"<!-- pdfharness {doc['schema']} | backend={doc['backend']} "
             f"| pages={doc['n_pages']} -->")
    L.append("")
    if meta.get("title"):
        L.append(f"# {meta['title']}")
        L.append("")
    if meta.get("authors"):
        L.append("**Authors:** " + "; ".join(meta["authors"][:20]))
        if meta.get("title_bbox"):
            L.append("")
    if meta.get("affiliations"):
        L.append("**Affiliations:** " + " / ".join(meta["affiliations"][:8]))
        L.append("")
    if meta.get("abstract"):
        L.append("## Abstract")
        L.append("")
        L.append(meta["abstract"])
        L.append("")
    cur_page = None
    cur_sec = None
    for p in doc["paragraphs"]:
        if p["page"] != cur_page:
            L.append("")
            L.append(f"<!-- page {p['page']} -->")
            L.append(f"### — page {p['page']} —")
            L.append("")
            cur_page = p["page"]
        role = p["role"]
        if role == "heading":
            lvl = min(5, max(2, p["level"] + 1))
            L.append("")
            L.append(f"{'#' * lvl} {p['text']} {_loc(p)}")
            L.append("")
            cur_sec = p["id"]
            continue
        if role == "reference":
            L.append(f"- {p['text']} {_loc(p)}")
            continue
        if role == "caption_figure":
            L.append(f"**{squash(p['text'])}** {_loc(p)}")
            L.append("")
            continue
        if role == "caption_table":
            L.append(f"**{squash(p['text'])}** {_loc(p)}")
            L.append("")
            continue
        if role == "footnote":
            L.append(f"> \u2020 {squash(p['text'])} {_loc(p)}")
            L.append("")
            continue
        if role == "equation":
            L.append("")
            L.append(f"```math\n{p['text']}\n``` {_loc(p)}")
            L.append("")
            continue
        if role == "list_item":
            L.append(f"- {squash(p['text'])} {_loc(p)}")
            L.append("")
            continue
        L.append(f"{p['text']} {_loc(p)}")
        L.append("")
    return "\n".join(L)


# --------------------------------------------------------------------------- #
# blocks.jsonl -- one JSON object per block, greppable evidence store
# --------------------------------------------------------------------------- #

def blocks_jsonl(doc: dict) -> str:
    tabs_by_page: dict[int, list[dict]] = {}
    for t in doc.get("tables", []):
        tabs_by_page.setdefault(t["page"], []).append(t)
    figs_by_page: dict[int, list[dict]] = {}
    for f in doc.get("figures", []):
        figs_by_page.setdefault(f["page"], []).append(f)
    out = []
    for p in doc["paragraphs"]:
        rec = {
            "id": p["id"], "page": p["page"], "bbox": p["bbox"],
            "col": p["col"], "role": p["role"], "level": p.get("level", 0),
            "section_id": p.get("section_id"),
            "text": p["text"], "size": p["size"],
            "bold": p["bold_ratio"] > 0.6, "italic": p["italic_ratio"] > 0.6,
            "order": p["order"], "n_chars": p["n_chars"],
            "role_why": p.get("role_why", []),
            "bad_glyph": p.get("bad_glyph", False),
        }
        if p.get("continues_from"):
            rec["continues_from"] = p["continues_from"]
        if p.get("ocr_conf") is not None:
            rec["ocr_conf"] = p["ocr_conf"]
        for t in tabs_by_page.get(p["page"], []):
            if _overlap(p["bbox"], t["bbox"]) > 0.5:
                rec.setdefault("tables", []).append(t["id"])
        out.append(rec)
    for t in doc.get("tables", []):
        out.append({"id": t["id"], "page": t["page"], "bbox": t["bbox"],
                    "role": "table", "text": t.get("caption", ""),
                    "n_rows": t["n_rows"], "n_cols": t["n_cols"],
                    "artifact": f"tables/{t['id']}.md"})
    for f in doc.get("figures", []):
        out.append({"id": f["id"], "page": f["page"], "bbox": f["caption_bbox"],
                    "role": "figure", "text": f["caption"],
                    "artifact": "figures.json"})
    out.sort(key=lambda r: (r["page"], r["bbox"][1], r["bbox"][0]))
    return "\n".join(_json_line(r) for r in out) + "\n"


def _json_line(obj: Any) -> str:
    import json
    return json.dumps(obj, ensure_ascii=False)


def _overlap(a, b) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    inter = w * h
    area = max(1e-6, (a[2] - a[0]) * (a[3] - a[1]))
    return inter / area


# --------------------------------------------------------------------------- #
# sections.md
# --------------------------------------------------------------------------- #

def sections_markdown(doc: dict) -> str:
    L = ["# Section outline", ""]
    L.append(f"Document: {doc['meta'].get('title') or '(untitled)'}")
    L.append(f"Pages: {doc['n_pages']}   Sections: {len(doc['sections'])}")
    L.append("")
    L.append("| id | level | number | title | pages | paragraphs |")
    L.append("|---|---|---|---|---|---|")
    for s in doc["sections"]:
        L.append(f"| {s['id']} | {s['level']} | {esc_md_cell(s['number']) or '—'} "
                 f"| {esc_md_cell(s['title'])} | {s['page_start']}–{s['page_end']} "
                 f"| {len(s['para_ids'])} |")
    L.append("")
    L.append("## Title tree")
    L.append("")
    by_id = {s["id"]: s for s in doc["sections"]}
    for s in doc["sections"]:
        L.append("  " * (s["level"] - 1) + f"- {s['title']}  (p{s['page_start']})")
    return "\n".join(L)


# --------------------------------------------------------------------------- #
# tables
# --------------------------------------------------------------------------- #

def write_tables(doc: dict, out_dir: str) -> list[dict]:
    tdir = os.path.join(out_dir, "tables")
    os.makedirs(tdir, exist_ok=True)
    index = ["# Tables", ""]
    manifest = []
    for t in doc.get("tables", []):
        base = os.path.join(tdir, t["id"])
        header = [
            f"<!-- table {t['id']} source={t.get('source')} "
            f"pages={t['pages']} bbox={t['bbox']} -->",
            "",
            f"## {t['id']}  (page {t['page']}"
            + (f", continues on p{t['pages'][1:]}" if len(t["pages"]) > 1 else "") + ")",
            "",
        ]
        if t.get("caption"):
            header += [f"**Caption:** {t['caption']}", ""]
        header += [f"Locator: `[p{t['page']} {t['id']}]`  rows={t['n_rows']} "
                   f"cols={t['n_cols']} header_rows={t['header_rows']}", ""]
        write_text(base + ".md", "\n".join(header) + "\n" + t["markdown"] + "\n")
        write_text(base + ".html", t["html"] + "\n")
        write_text(base + ".csv", t["csv"])
        write_json(base + ".json", {k: t[k] for k in
                                    ("id", "page", "pages", "bbox", "n_rows", "n_cols",
                                     "header_rows", "caption", "caption_bbox", "grid",
                                     "source", "quality")})
        manifest.append({"id": t["id"], "page": t["page"], "pages": t["pages"],
                         "rows": t["n_rows"], "cols": t["n_cols"],
                         "artifacts": [f"tables/{t['id']}.md", f"tables/{t['id']}.html",
                                       f"tables/{t['id']}.csv", f"tables/{t['id']}.json"]})
        index += [f"### {t['id']} — p{t['page']}", "",
                  (t.get("caption") or "_(no caption recovered)_"), "",
                  f"rows={t['n_rows']} cols={t['n_cols']} source={t.get('source')}", "",
                  "```", t["markdown"][:1800], "```", ""]
    write_text(os.path.join(tdir, "index.md"),
               f"# Tables ({len(manifest)})\n\n" + "\n".join(index))
    return manifest


# --------------------------------------------------------------------------- #
# figures / formulas / references / furniture
# --------------------------------------------------------------------------- #

def figures_markdown(doc: dict) -> str:
    L = ["# Figures", ""]
    for f in doc.get("figures", []):
        L.append(f"## {f['label']} — p{f['page']}")
        L.append("")
        L.append(f"caption bbox: `{f['caption_bbox']}`")
        if f.get("graphic_bbox"):
            L.append(f"graphic bbox: `{f['graphic_bbox']['bbox']}` "
                     f"kind={f['graphic_bbox']['kind']}")
        else:
            L.append("graphic bbox: _not recoverable from this backend_")
        L.append("")
        L.append(f["caption"])
        L.append("")
    if not doc.get("figures"):
        L.append("_no figure captions detected_")
    return "\n".join(L)


def formulas_markdown(doc: dict) -> str:
    L = ["# Display formulas", "",
         "Sub/superscripts recovered from span geometry are written `^{...}` / `_{...}`.",
         ""]
    for e in doc.get("formulas", []):
        L.append(f"## ({e['number'] or '?'}) — p{e['page']}")
        L.append("")
        L.append("```")
        L.append(e["text"])
        L.append("```")
        if e.get("greek_symbols"):
            L.append("greek: " + " ".join(e["greek_symbols"]))
        L.append(f"bbox: `{e['bbox']}`  para: `{e['para']}`")
        L.append("")
    if not doc.get("formulas"):
        L.append("_no numbered display formulas detected_")
    return "\n".join(L)


def references_markdown(doc: dict) -> str:
    L = ["# References", ""]
    for r in doc.get("references", []):
        L.append(f"**[{r['marker']}]** {r['text']}  ")
        L.append(f"`[p{r['page']} {r['para_ids'][0]}]`")
        L.append("")
    if not doc.get("references"):
        L.append("_no reference list detected_")
    return "\n".join(L)


def furniture_json(doc: dict) -> dict:
    items = doc.get("furniture", [])
    return {
        "count": len(items),
        "by_role": _count_by(items, "role"),
        "items": items,
        "note": ("running heads, footers, page numbers and rotated side stamps are "
                 "removed from the body stream and recorded here instead"),
    }


def _count_by(items: list[dict], key: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for it in items:
        k = str(it.get(key, "?"))
        out[k] = out.get(k, 0) + 1
    return out


# --------------------------------------------------------------------------- #
# evidence index -- claim -> locator
# --------------------------------------------------------------------------- #

def evidence_index(doc: dict) -> dict:
    idx: dict[str, dict] = {}
    for p in doc["paragraphs"]:
        idx[p["id"]] = {
            "page": p["page"], "bbox": p["bbox"], "col": p["col"],
            "role": p["role"], "section_id": p.get("section_id"),
            "kind": "paragraph",
            "locator": _loc(p),
            "chars": p["n_chars"],
        }
    for t in doc.get("tables", []):
        idx[t["id"]] = {"page": t["page"], "bbox": t["bbox"], "kind": "table",
                        "locator": f"[p{t['page']} {t['id']}]",
                        "rows": t["n_rows"], "cols": t["n_cols"],
                        "artifact": f"tables/{t['id']}.md"}
    for f in doc.get("figures", []):
        idx[f["id"]] = {"page": f["page"], "bbox": f["caption_bbox"], "kind": "figure",
                        "locator": f"[p{f['page']} {f['id']}]",
                        "label": f["label"]}
    for e in doc.get("formulas", []):
        idx[e["id"]] = {"page": e["page"], "bbox": e["bbox"], "kind": "formula",
                        "locator": f"[p{e['page']} {e['id']}]",
                        "number": e["number"]}
    return {"schema": "pdfharness-evidence/1", "locator_grammar":
            "[p<page> <id>]; <id> is a paragraph/table/figure/formula id present here",
            "count": len(idx), "entries": idx}


# --------------------------------------------------------------------------- #
# page text dump (debug + human cross-check)
# --------------------------------------------------------------------------- #

def page_texts(doc: dict) -> str:
    L = []
    for p in doc["paragraphs"]:
        L.append(f"[[page {p['page']} | {p['id']} | col={p['col']} | role={p['role']}]]")
        L.append(p["text"])
        L.append("")
    return "\n".join(L)
