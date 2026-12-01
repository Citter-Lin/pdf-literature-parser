#!/usr/bin/env python3
"""selftest -- prove the parser works on this machine, without a paper.

    python3 scripts/selftest.py               # build a synthetic 2-column paper, parse it, assert
    python3 scripts/selftest.py --pdf x.pdf   # parse a real PDF and print a compact report
    python3 scripts/selftest.py --keep        # keep the synthetic PDF for inspection

The synthetic file is generated with PyMuPDF when available.  It deliberately
contains the five structures the skill claims to handle: a running head, a footer
page number, two text columns, a ruled table with a two-line header, a numbered
display formula with a subscript, and a figure caption.  If PyMuPDF is missing the
test degrades to the "--pdf" path.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from pdflib import backends  # noqa: E402
from pdflib.pipeline import parse_document  # noqa: E402
from pdflib.util import Log  # noqa: E402

LOREM = ("Consistent gradient variance is the property that lets a shuffled reader "
         "recover the original order of a paragraph after the columns have been "
         "separated, because every line keeps its own baseline and left edge.")


def build_synthetic(path: str) -> bool:
    try:
        import pymupdf
    except Exception:
        return False
    W, H = 612, 792
    doc = pymupdf.open()
    for pageno in (1, 2):
        page = doc.new_page(width=W, height=H)
        # running head + footer page number
        page.insert_text((108, 44), "Journal of Reproducible Parsing 12 (2024) 1-9",
                         fontsize=8, fontname="helv")
        page.insert_text((300, 760), str(pageno), fontsize=9, fontname="helv")
        if pageno == 1:
            page.insert_text((108, 110), "A Synthetic Paper for Parser Self-Test",
                             fontsize=17, fontname="hebo")
            page.insert_text((108, 140), "Ada Lovelace, Alan Turing",
                             fontsize=10, fontname="helv")
            page.insert_text((108, 156), "Analytical Engine Laboratory",
                             fontsize=9, fontname="helv")
            page.insert_text((108, 186), "Abstract", fontsize=11, fontname="hebo")
            y = 206
            for i in range(0, 3):
                page.insert_text((108, y), LOREM[i * 100:(i + 1) * 100], fontsize=9)
                y += 13
            body_top = 250
        else:
            body_top = 70
        # two columns of body text
        col_x = (108, 330)
        title_y = body_top
        page.insert_text((col_x[0], title_y), "2 Method", fontsize=12, fontname="hebo")
        page.insert_text((col_x[1], title_y), "3 Results", fontsize=12, fontname="hebo")
        for c in (0, 1):
            y = title_y + 20
            for i in range(14):
                page.insert_text((col_x[c], y), LOREM[(i * 37 + c * 13) % 60:
                                                     (i * 37 + c * 13) % 60 + 46],
                                 fontsize=9)
                y += 13
        # ruled table with a two-line header (page 2 only)
        if pageno == 2:
            tx, ty, cw, rh = 108, 470, 90, 14
            rows = [["Setting", "Head", "d_model", "Score"],
                    ["base", "8", "512", "27.3"],
                    ["large", "16", "1024", "28.4"]]
            for r, row in enumerate(rows):
                for c, cell in enumerate(row):
                    page.insert_text((tx + c * cw + 2, ty + r * rh + 10), cell, fontsize=8)
                page.draw_line(pymupdf.Point(tx, ty + r * rh),
                               pymupdf.Point(tx + 4 * cw, ty + r * rh), width=0.6)
            page.draw_line(pymupdf.Point(tx, ty + len(rows) * rh),
                           pymupdf.Point(tx + 4 * cw, ty + len(rows) * rh), width=0.6)
            for c in range(5):
                page.draw_line(pymupdf.Point(tx + c * cw, ty),
                               pymupdf.Point(tx + c * cw, ty + len(rows) * rh), width=0.6)
            page.insert_text((108, ty + len(rows) * rh + 16),
                             "Table 1: Self-test table with a ruled grid.",
                             fontsize=8)
            # numbered display formula with a subscript
            page.insert_text((200, ty + len(rows) * rh + 50),
                             "lrate = d", fontsize=10)
            page.insert_text((262, ty + len(rows) * rh + 54), "model", fontsize=7)
            page.insert_text((296, ty + len(rows) * rh + 50),
                             "\u00b7 min(step, 4000), (7)", fontsize=10)
            page.insert_text((108, ty + len(rows) * rh + 84),
                             "Figure 1: A caption that must not be read as body.",
                             fontsize=8)
    doc.save(path)
    doc.close()
    return True


def assert_synthetic(doc: dict) -> list[str]:
    fails: list[str] = []
    meta = doc["meta"]
    if "Synthetic" not in (meta.get("title") or ""):
        fails.append(f"title not recovered (got {meta.get('title')!r})")
    if not meta.get("authors"):
        fails.append("authors not recovered")
    if len(meta.get("authors") or []) < 2:
        fails.append(f"expected 2 authors, got {meta.get('authors')}")
    heads = [f for f in doc["furniture"] if f["role"] in ("header", "footer", "page_number")]
    if not heads:
        fails.append("running head / page number not detected as furniture")
    txt = "\n".join(p["text"] for p in doc["paragraphs"])
    if "Journal of Reproducible Parsing" in txt:
        fails.append("running head leaked into the body stream")
    two_col = any(g["n"] >= 2 for g in doc["geometry"].values())
    if not two_col:
        fails.append("two-column layout not detected on any page")
    if not doc["tables"]:
        fails.append("ruled table not detected")
    else:
        t = doc["tables"][0]
        if t["n_rows"] < 3 or t["n_cols"] < 3:
            fails.append(f"table too small: {t['n_rows']}x{t['n_cols']}")
    if not doc["formulas"]:
        fails.append("display formula not detected")
    if not doc["figures"]:
        fails.append("figure caption not detected")
    return fails


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--pdf", default=None)
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    log = Log()
    env = backends.available_backends()
    print("environment: " + ", ".join(f"{k}={v}" for k, v in env.items()))

    if args.pdf:
        doc = parse_document(args.pdf, log=log, workdir=tempfile.mkdtemp())
        report = {
            "pdf": args.pdf, "backend": doc["backend"], "pages": doc["n_pages"],
            "title": doc["meta"].get("title"), "authors": doc["meta"].get("authors"),
            "sections": len(doc["sections"]), "tables": len(doc["tables"]),
            "figures": len(doc["figures"]), "formulas": len(doc["formulas"]),
            "references": len(doc["references"]),
            "furniture": len(doc["furniture"]),
            "n_columns_max": doc["n_columns_max"],
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    tmpdir = tempfile.mkdtemp(prefix="pdfharness-selftest-")
    pdf = os.path.join(tmpdir, "synthetic.pdf")
    if not build_synthetic(pdf):
        print("[selftest] PyMuPDF not available: cannot build the synthetic fixture.\n"
              "[selftest] re-run with --pdf /path/to/paper.pdf to test the real path.")
        return 2
    print(f"[selftest] synthetic fixture: {pdf}")
    doc = parse_document(pdf, log=log, workdir=tmpdir, enable_ocr=False)
    fails = assert_synthetic(doc)
    summary = {
        "backend": doc["backend"], "pages": doc["n_pages"],
        "title": doc["meta"].get("title"), "authors": doc["meta"].get("authors"),
        "furniture": len(doc["furniture"]),
        "n_columns_max": doc["n_columns_max"],
        "sections": len(doc["sections"]), "tables": len(doc["tables"]),
        "figures": len(doc["figures"]), "formulas": len(doc["formulas"]),
        "paragraphs": len(doc["paragraphs"]),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if fails:
        print("\n[selftest] FAILED:")
        for f in fails:
            print("  - " + f)
        return 1
    print("\n[selftest] OK: title, authors, furniture, two columns, table, formula, "
          "figure all recovered.")
    if not args.keep:
        try:
            import shutil
            shutil.rmtree(tmpdir, ignore_errors=True)
        except Exception:
            pass
    else:
        print(f"[selftest] fixture kept at {pdf}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
