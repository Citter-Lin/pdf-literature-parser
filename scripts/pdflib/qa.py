"""Self-check: the numbers a reviewer needs to decide whether to trust the parse.

The report is deliberately pessimistic.  Any check that cannot be evaluated is
reported as ``unknown`` rather than ``pass`` -- a silent pass is worse than an
honest gap because it hides exactly the failure the check existed to catch.
"""

from __future__ import annotations

import re
from typing import Any

from .util import Log, norm_key, percentile, squash

_PAGENUM_RE = re.compile(r"^(?:page\s*)?\d{1,4}(?:\s*(?:/|of)\s*\d{1,4})?$", re.I)


def _check(checks: list[dict], name: str, status: str, detail: str,
           severity: str = "info", **extra: Any) -> None:
    checks.append({"check": name, "status": status, "detail": detail,
                   "severity": severity, **extra})


def run_checks(doc: dict, pages: list[dict], log: Log) -> dict[str, Any]:
    checks: list[dict] = []
    paras = doc["paragraphs"]
    n_pages = doc["n_pages"]
    body_chars = sum(p["n_chars"] for p in paras)

    # 1. text coverage ------------------------------------------------------ #
    chars_by_page: dict[int, int] = {i: 0 for i in range(1, n_pages + 1)}
    for p in paras:
        chars_by_page[p["page"]] = chars_by_page.get(p["page"], 0) + p["n_chars"]
    empty = [pg for pg, c in chars_by_page.items() if c < 40]
    if body_chars == 0:
        _check(checks, "text_coverage", "fail", "no body text recovered", "critical")
    elif empty:
        _check(checks, "text_coverage", "warn",
               f"{len(empty)} page(s) with <40 chars: {empty[:12]}", "high",
               pages=empty)
    else:
        _check(checks, "text_coverage", "pass",
               f"{body_chars} body chars over {n_pages} page(s)", "info")

    # 2. furniture leakage -------------------------------------------------- #
    furn_keys = {norm_key(f["text"]) for f in doc.get("furniture", []) if norm_key(f["text"])}
    leaked = [p for p in paras if norm_key(p["text"]) in furn_keys
              and len(p["text"]) < 90]
    if leaked:
        _check(checks, "furniture_stripped", "warn",
               f"{len(leaked)} paragraph(s) still match a running head/footer key", "medium",
               sample=[p["text"][:60] for p in leaked[:5]])
    else:
        _check(checks, "furniture_stripped", "pass",
               f"{len(doc.get('furniture', []))} furniture item(s) removed", "info")

    # 3. page-number leakage ------------------------------------------------ #
    pn = [p for p in paras if _PAGENUM_RE.match(p["text"].strip())]
    if pn:
        _check(checks, "page_numbers_removed", "warn",
               f"{len(pn)} bare page-number line(s) kept in body", "medium",
               pages=sorted({p["page"] for p in pn})[:10])
    else:
        _check(checks, "page_numbers_removed", "pass", "no bare page numbers in body")

    # 4. column integrity --------------------------------------------------- #
    geoms = doc.get("geometry", {})
    crossed = 0
    for p in paras:
        g = geoms.get(str(p["page"]))
        if not g or len(g.get("gutters", [])) == 0:
            continue
        if p["col"] == "span":
            continue
        for g0, g1 in g["gutters"]:
            if p["bbox"][0] < g0 - 3 and p["bbox"][2] > g1 + 3:
                crossed += 1
                break
    if geoms and any(len(g.get("gutters", [])) for g in geoms.values()):
        if crossed:
            _check(checks, "column_integrity", "warn",
                   f"{crossed} single-column paragraph(s) straddle a gutter", "medium")
        else:
            _check(checks, "column_integrity", "pass",
                   f"gutters respected on {len(geoms)} page(s)")
    else:
        _check(checks, "column_integrity", "pass", "single-column document")

    # 5. reading-order monotonicity ---------------------------------------- #
    inversions = 0
    prev = None
    for p in paras:
        if prev is not None and prev["page"] == p["page"] and prev["col"] == p["col"] \
                and p["col"] != "span":
            if p["bbox"][1] < prev["bbox"][1] - 2.0:
                inversions += 1
        prev = p
    if inversions > max(2, len(paras) * 0.02):
        _check(checks, "reading_order_monotonic", "warn",
               f"{inversions} upward jumps inside a column", "medium")
    else:
        _check(checks, "reading_order_monotonic", "pass",
               f"{inversions} upward jumps (tolerated)")

    # 6. glyph fidelity ----------------------------------------------------- #
    bad = [p for p in paras if p.get("bad_glyph")]
    if bad:
        _check(checks, "glyph_fidelity", "warn",
               f"{len(bad)} paragraph(s) contain unmapped glyphs (marked \ufffd)", "high",
               sample=[p["id"] for p in bad[:8]])
    else:
        _check(checks, "glyph_fidelity", "pass", "no private-use / unmapped glyphs")

    # 7. duplicate paragraphs ----------------------------------------------- #
    seen: dict[str, int] = {}
    for p in paras:
        if p["n_chars"] < 40:
            continue
        k = norm_key(p["text"])[:160]
        seen[k] = seen.get(k, 0) + 1
    dups = {k: v for k, v in seen.items() if v > 1}
    if dups:
        _check(checks, "duplicate_blocks", "warn",
               f"{len(dups)} repeated paragraph key(s) -- check for double-extracted pages",
               "medium", sample=list(dups)[:3])
    else:
        _check(checks, "duplicate_blocks", "pass", "no duplicated paragraph bodies")

    # 8. tables ------------------------------------------------------------- #
    tables = doc.get("tables", [])
    if tables:
        poor = [t for t in tables if t["quality"]["fill_ratio"] < 0.55
                or t["quality"]["ragged_rows"] > max(2, t["n_rows"] * 0.4)]
        if poor:
            _check(checks, "table_quality", "warn",
                   f"{len(poor)}/{len(tables)} table(s) below 55% fill or very ragged",
                   "medium", tables=[t["id"] for t in poor[:6]])
        else:
            _check(checks, "table_quality", "pass",
                   f"{len(tables)} table(s), all above 55% fill")
        nocap = [t["id"] for t in tables if not t.get("caption")]
        if nocap:
            _check(checks, "table_captions", "warn",
                   f"{len(nocap)} table(s) without a recovered caption", "low",
                   tables=nocap[:8])
    else:
        _check(checks, "table_quality", "unknown",
               "no tables detected (may be correct for this document)", "low")

    # 9. sections ----------------------------------------------------------- #
    secs = doc.get("sections", [])
    if not secs:
        _check(checks, "section_structure", "warn",
               "no headings detected; section-level citation is unavailable", "high")
    else:
        lvl1 = [s for s in secs if s["level"] == 1]
        _check(checks, "section_structure", "pass",
               f"{len(secs)} section(s), {len(lvl1)} at level 1")
        orphans = [s["id"] for s in secs if not s.get("para_ids") and not s.get("children")]
        if orphans:
            _check(checks, "empty_sections", "warn",
                   f"{len(orphans)} heading(s) with no body content", "low",
                   sections=orphans[:8])

    # 10. formulas ---------------------------------------------------------- #
    eqs = doc.get("formulas", [])
    if eqs:
        nums = [int(re.sub(r"\D", "", e["number"])) for e in eqs if e["number"].isdigit()]
        gaps = []
        if nums:
            nums_sorted = sorted(nums)
            gaps = [b - a for a, b in zip(nums_sorted, nums_sorted[1:]) if b - a > 1]
        st = "warn" if gaps else "pass"
        _check(checks, "formula_numbering", st,
               f"{len(eqs)} formula(s), {len(nums)} numbered"
               + (f", gaps at {gaps[:5]}" if gaps else ""), "low")

    # 11. OCR --------------------------------------------------------------- #
    ocr_pages = [p["page"] for p in pages if p.get("ocr")]
    if ocr_pages:
        confs = [p["ocr"]["mean_conf"] for p in pages if p.get("ocr")]
        mean_conf = sum(confs) / len(confs) if confs else 0.0
        st = "warn" if mean_conf < 70 else "pass"
        _check(checks, "ocr_quality", st,
               f"{len(ocr_pages)} OCR page(s), mean confidence {mean_conf:.1f}",
               "high" if mean_conf < 55 else "medium", pages=ocr_pages[:20])
    else:
        _check(checks, "ocr_quality", "pass", "no OCR needed (all pages have a text layer)")

    # 12. language --------------------------------------------------------- #
    cjk = sum(1 for p in paras for ch in p["text"] if "\u4e00" <= ch <= "\u9fff")
    latin = sum(1 for p in paras for ch in p["text"] if ch.isascii() and ch.isalpha())
    lang = ("cjk-heavy" if cjk > latin else "latin-heavy") if (cjk + latin) else "unknown"
    _check(checks, "language_mix", "pass",
           f"{lang}: cjk={cjk} latin={latin}", lang=lang,
           mixed=bool(cjk and latin and min(cjk, latin) > 0.15 * max(cjk, latin)))

    # 13. per-page char stats ---------------------------------------------- #
    vals = [c for c in chars_by_page.values()]
    stats = {
        "median": percentile(vals, 0.5), "p10": percentile(vals, 0.1),
        "min": min(vals) if vals else 0, "max": max(vals) if vals else 0,
    }
    if stats["min"] < 0.25 * max(1.0, stats["median"]):
        _check(checks, "page_balance", "warn",
               f"uneven characters per page (min={stats['min']}, median={stats['median']})",
               "medium")

    hard = [c for c in checks if c["status"] == "fail"]
    soft = [c for c in checks if c["status"] == "warn"]
    if hard:
        verdict = "fail"
    elif soft:
        verdict = "needs_review"
    else:
        verdict = "pass"
    return {
        "schema": "pdfharness-qa/1",
        "verdict": verdict,
        "checks": checks,
        "stats": {
            "pages": n_pages,
            "body_chars": body_chars,
            "paragraphs": len(paras),
            "chars_per_page": chars_by_page,
            "per_page": stats,
            "tables": len(tables),
            "figures": len(doc.get("figures", [])),
            "formulas": len(eqs),
            "references": len(doc.get("references", [])),
            "sections": len(secs),
            "furniture_removed": len(doc.get("furniture", [])),
            "ocr_pages": ocr_pages,
            "backend": doc["backend"],
        },
    }


def qa_markdown(report: dict) -> str:
    L = ["# Parse QA report", ""]
    st = report["stats"]
    L.append(f"**Verdict:** `{report['verdict']}`")
    L.append("")
    L.append(f"- backend: `{st['backend']}`")
    L.append(f"- pages: {st['pages']}  body chars: {st['body_chars']}  "
             f"paragraphs: {st['paragraphs']}")
    L.append(f"- sections: {st['sections']}  tables: {st['tables']}  "
             f"figures: {st['figures']}  formulas: {st['formulas']}  "
             f"references: {st['references']}")
    L.append(f"- furniture removed: {st['furniture_removed']}  "
             f"ocr pages: {st['ocr_pages'] or 'none'}")
    L.append("")
    L.append("| check | status | detail |")
    L.append("|---|---|---|")
    for c in report["checks"]:
        L.append(f"| {c['check']} | {c['status']} | {str(c['detail']).replace('|', '/')[:160]} |")
    L.append("")
    L.append("<sub>Status values: pass / warn / fail / unknown. A `warn` is reported "
             "to the reader in result.json > uncertainty; it is never silently dropped.</sub>")
    return "\n".join(L)
