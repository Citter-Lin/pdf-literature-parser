"""End-to-end pipeline: open -> extract -> (OCR) -> layout -> structure -> tables.

The public function is :func:`parse_document`.  It returns a plain dict that is
JSON-serialisable (``_native`` handles are dropped before returning) so callers
can dump it directly as ``document.json``.
"""

from __future__ import annotations

import os
import re
import time
from typing import Any

from . import backends, emit, layout, ocr as ocrmod, structure, tables
from .util import (SCHEMA, Log, bbox_union, clean_text, rnd, sha256_file, squash,
                   write_json)

DEFAULT_OCR_CHARS = 60          # below this many chars a page is treated as scanned
DEFAULT_RENDER_DPI = 300


def _needs_ocr(page: dict, threshold: int) -> bool:
    if page["char_count"] >= threshold:
        return False
    # a page can have a text layer but almost no glyphs: a full-page figure
    if page["char_count"] >= 40 and page["char_count"] / max(1, page["w"] * page["h"]) > 4e-4:
        return False
    return True


def _ocr_page(pdf_path: str, page: dict, workdir: str, eng: dict, log: Log,
              dpi: int) -> dict | None:
    idx0 = page["index"] - 1
    png = backends.render_page_png(pdf_path, idx0, os.path.join(workdir, "render"), dpi)
    if not png:
        log.warn("ocr_no_render", f"p{page['index']}: cannot rasterise page; skipped")
        return None
    prep = ocrmod.prepare(png)
    langs = ocrmod.pick_langs(eng.get("langs", []),
                              want_cjk=bool(eng.get("want_cjk", False)))
    words = ocrmod.run_ocr(prep, langs, log, psm=3, engine_info=eng)
    if not words:
        log.warn("ocr_empty", f"p{page['index']}: OCR returned no words")
        return None
    words = ocrmod.postprocess(words, log)
    # image pixels -> PDF points
    try:
        from PIL import Image
        im = Image.open(prep)
        iw, ih = im.size
    except Exception:
        iw, ih = page["w"] * dpi / 72.0, page["h"] * dpi / 72.0
    sx = page["w"] / max(1.0, iw)
    sy = page["h"] / max(1.0, ih)
    lines = ocrmod.words_to_lines(words, scale=1.0)
    for ln in lines:
        b = ln["bbox"]
        ln["bbox"] = [rnd(b[0] * sx), rnd(b[1] * sy), rnd(b[2] * sx), rnd(b[3] * sy)]
    mean_conf = sum(w.get("conf", 100.0) for w in words) / max(1, len(words))
    page["ocr"] = {"engine": "ocr", "words": len(words), "langs": langs,
                   "mean_conf": round(mean_conf, 1), "dpi": dpi, "image": prep}
    return lines


def _install_ocr_lines(page: dict, lines: list[dict]) -> None:
    page["blocks"] = [{
        "type": "text", "bbox": ln["bbox"],
        "lines": [{"bbox": ln["bbox"], "dir": [1, 0],
                   "spans": [{"text": ln["text"], "bbox": ln["bbox"],
                              "size": ln["size"], "font": "ocr", "flags": 0,
                              "bad_glyph": False}]}],
    } for ln in lines]
    page["char_count"] = sum(len(ln["text"]) for ln in lines)
    page["raw_text"] = "\n".join(ln["text"] for ln in lines)


def parse_document(path: str, log: Log | None = None, workdir: str = ".",
                   ocr_threshold: int = DEFAULT_OCR_CHARS, dpi: int = DEFAULT_RENDER_DPI,
                   want_cjk: bool = False, enable_ocr: bool = True,
                   prefer_backend: str | None = None) -> dict:
    log = log or Log()
    t_start = time.time()
    avail = backends.available_backends()
    log.info("backends", "available: " + ", ".join(k for k, v in avail.items() if v),
             detail=avail)

    pdf_path = path
    encrypted = False
    try:
        pdoc = backends.PdfDoc(pdf_path, log, prefer=prefer_backend)
    except Exception as exc:
        log.error("open_failed", f"cannot open PDF: {exc}")
        raise
    if pdoc.encrypted:
        dec = backends.try_decrypt(pdf_path, log)
        if dec:
            pdf_path = dec
            pdoc.close()
            pdoc = backends.PdfDoc(pdf_path, log, prefer=prefer_backend)
            pdoc.encrypted = False
        else:
            encrypted = True

    info = backends.pdfinfo(path)
    pages: list[dict] = []
    eng = ocrmod.probe(log) if enable_ocr else {"engines": [], "langs": []}
    eng["want_cjk"] = want_cjk

    n = min(pdoc.n_pages, 600)
    log.info("open", f"{n} page(s) via {pdoc.backend}",
             backend=pdoc.backend, encrypted=encrypted)
    for i in range(n):
        try:
            pg = pdoc.page(i)
        except Exception as exc:
            log.warn("page_read_failed", f"p{i + 1}: {exc}")
            pg = backends.new_page(i + 1, 612, 792, "error")
        if encrypted and pg["char_count"] == 0:
            # nothing readable: keep the page so the gap is visible downstream
            pg["warnings"].append("encrypted_or_unreadable")
        if enable_ocr and not encrypted and _needs_ocr(pg, ocr_threshold):
            log.info("ocr_trigger", f"p{i + 1}: only {pg['char_count']} chars, OCR")
            lines = _ocr_page(path, pg, workdir, eng, log, dpi)
            if lines:
                _install_ocr_lines(pg, lines)
            else:
                pg["warnings"].append("ocr_failed")
        try:
            pg["_native"] = pdoc._pdf[i] if pdoc.backend in ("pymupdf", "pdfplumber") and pdoc._pdf is not None else None
        except Exception:
            pg["_native"] = None
        pages.append(pg)

    if encrypted and all(p["char_count"] < 5 for p in pages):
        log.error("encrypted_pdf", "every page is unreadable (password protected)")
        return _empty_doc(path, pdoc, log, info, encrypted=True)

    # ---- layout --------------------------------------------------------- #
    lay = layout.analyse_pages(pages, log)
    body_size = lay["body_size"]
    paragraphs = lay["paragraphs"]
    page_heights = {p["index"]: p["h"] for p in pages}

    # ---- structure ------------------------------------------------------ #
    structure.classify(paragraphs, body_size, page_heights, log)
    sections = structure.build_sections(paragraphs)
    roots = structure.section_tree(sections)
    figures = structure.extract_figures(paragraphs, pages, log)
    formulas = structure.extract_formulas(paragraphs, log)
    references = structure.split_references(paragraphs, log)
    meta = structure.extract_meta(paragraphs, pdoc.meta, body_size, pages, log)

    # ---- tables --------------------------------------------------------- #
    ordered_lines = lay["lines"]
    by_page: dict[int, list[dict]] = {}
    for ln in ordered_lines:
        by_page.setdefault(ln["page"], []).append(ln)
    all_tables: list[dict] = []
    for pg in pages:
        try:
            ts = tables.detect_tables(pg, paragraphs, by_page.get(pg["index"], []),
                                      pdoc.backend, body_size, log)
        except Exception as exc:
            log.warn("table_failed", f"p{pg['index']}: {exc}")
            ts = []
        for t in ts:
            t["page"] = pg["index"]
        all_tables.extend(ts)
    all_tables = tables.merge_continuations(all_tables, log)
    final_tables = [tables.finalise_table(t, pdoc.meta) for t in all_tables]
    for i, t in enumerate(final_tables):
        t["id"] = f"T{i + 1:02d}"

    # ---- assemble ------------------------------------------------------- #
    for pg in pages:
        pg.pop("_native", None)
        pg.pop("blocks", None)      # line-level data already materialised
    doc = {
        "schema": SCHEMA,
        "backend": pdoc.backend,
        "file": {
            "path": os.path.basename(path),
            "sha256": sha256_file(path),
            "bytes": os.path.getsize(path),
            "pages": n,
            "declared_pages": info.get("pages", ""),
            "encrypted": bool(encrypted or pdoc.encrypted),
        },
        "n_pages": n,
        "meta": meta,
        "pdf_meta": pdoc.meta,
        "body_size": body_size,
        "geometry": {str(k): v for k, v in lay["geometries"].items()},
        "paragraphs": paragraphs,
        "sections": sections,
        "section_roots": roots,
        "tables": final_tables,
        "figures": figures,
        "formulas": formulas,
        "references": references,
        "furniture": lay["furniture"],
        "pages": pages,
        "warnings": log.entries,
        "timing": {"parse_s": round(time.time() - t_start, 2)},
        "ocr_engine": {k: eng.get(k) for k in ("engines", "langs")},
        "n_columns_max": lay["n_columns_max"],
    }
    return doc


def _empty_doc(path: str, pdoc, log: Log, info: dict, encrypted: bool) -> dict:
    return {
        "schema": SCHEMA, "backend": pdoc.backend,
        "file": {"path": os.path.basename(path), "sha256": sha256_file(path),
                 "bytes": os.path.getsize(path), "pages": pdoc.n_pages,
                 "encrypted": bool(encrypted)},
        "n_pages": pdoc.n_pages, "meta": {}, "pdf_meta": pdoc.meta,
        "body_size": 10.0, "geometry": {}, "paragraphs": [], "sections": [],
        "section_roots": [], "tables": [], "figures": [], "formulas": [],
        "references": [], "furniture": [], "pages": [],
        "warnings": log.entries, "timing": {"parse_s": 0.0},
        "ocr_engine": {}, "n_columns_max": 1,
    }
