#!/usr/bin/env python3
"""parse_case -- turn one PDF case directory into a citable structured bundle.

Usage
-----
    python3 scripts/parse_case.py --input /input --out /app/output
    python3 scripts/parse_case.py --input /input --out ./out --pdf paper.pdf --no-ocr
    python3 scripts/parse_case.py --input /input --out ./out --answers answers.json

Outputs (under ``--out``)
-------------------------
    result.json              contract-shaped result (case_id, status, evidence, ...)
    parsed/document.json     full structural parse (blocks, sections, tables, ...)
    parsed/document.md       reading-order Markdown with [p<page> <id>] locators
    parsed/blocks.jsonl      one JSON block per line -- greppable evidence
    parsed/sections.md       section outline + title tree
    parsed/tables/*          md/html/csv/json per table + index.md
    parsed/figures.json      figure captions and recovered graphic boxes
    parsed/formulas.md       numbered display formulas with sub/superscripts
    parsed/references.md     reference list with page locators
    parsed/furniture.json    removed running heads / footers / page numbers
    parsed/pages.txt         page-by-page text dump
    evidence/index.json      every id -> page + bbox (cite-check source)
    qa/qa_report.json|md     self-check report
    run.json                 environment, backend, timings, warnings
    report.md                human-readable run summary

Exit codes: 0 ok, 2 input problem (missing case/pdf), 3 parse failure,
            4 partial result written.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from pdflib import backends, emit, qa as qamod, structure  # noqa: E402
from pdflib.pipeline import parse_document  # noqa: E402
from pdflib.util import (Log, read_json, sha256_file, squash, write_json,  # noqa: E402
                         write_text)

PDF_EXTS = (".pdf",)
CONTRACT_KEYS = ("output_contract", "outputs", "expected_output",
                 "expected_outputs", "output_schema", "contract")


# --------------------------------------------------------------------------- #
# input resolution
# --------------------------------------------------------------------------- #

def find_case_json(inp: str) -> str | None:
    for name in ("case.json", "input.json", "task_case.json"):
        p = os.path.join(inp, name)
        if os.path.isfile(p):
            return p
    hits = sorted(glob.glob(os.path.join(inp, "**", "case.json"), recursive=True))
    return hits[0] if hits else None


def find_task_md(inp: str) -> str | None:
    for name in ("task.md", "TASK.md", "instruction.md", "README.md"):
        p = os.path.join(inp, name)
        if os.path.isfile(p):
            return p
    hits = sorted(glob.glob(os.path.join(inp, "**", "task.md"), recursive=True))
    return hits[0] if hits else None


def _strings(obj, out: list[str]) -> None:
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            _strings(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _strings(v, out)


def find_pdf(inp: str, case: dict | None, override: str | None, log: Log) -> str | None:
    if override:
        return override if os.path.isabs(override) else os.path.abspath(override)
    if case:
        cands: list[str] = []
        _strings(case, cands)
        for s in cands:
            if s.lower().endswith(".pdf"):
                for base in (inp, os.path.dirname(inp), os.getcwd()):
                    p = s if os.path.isabs(s) else os.path.join(base, s)
                    if os.path.isfile(p):
                        return p
    hits = sorted(glob.glob(os.path.join(inp, "**", "*.pdf"), recursive=True))
    hits += sorted(glob.glob(os.path.join(inp, "**", "*.PDF"), recursive=True))
    if not hits:
        for sib in ("/input", "./input"):
            if os.path.isdir(sib) and os.path.abspath(sib) != os.path.abspath(inp):
                hits += sorted(glob.glob(os.path.join(sib, "**", "*.pdf"), recursive=True))
    if not hits:
        return None
    if len(hits) > 1:
        hits.sort(key=lambda p: (-os.path.getsize(p), p))
        log.warn("multiple_pdfs", f"{len(hits)} PDFs found; using the largest",
                 chosen=hits[0], others=hits[1:6])
    return hits[0]


def _prepare_out(out: str) -> None:
    for sub in ("parsed/tables", "qa", "evidence", "work/render"):
        os.makedirs(os.path.join(out, sub), exist_ok=True)


# --------------------------------------------------------------------------- #
# questions from task.md
# --------------------------------------------------------------------------- #

_Q_PATTERNS = [
    re.compile(r"^\s*(?:\d{1,2}[.)]|[-*\u2022])\s+(.{6,240})$"),
    re.compile(r"^\s*(?:Q\d{1,2}[:.)])\s*(.{6,240})$", re.I),
    re.compile(r"^(.{6,240}[?\uff1f])\s*$"),
]


def extract_questions(task_md: str, log: Log) -> list[dict]:
    """Best-effort list of explicit questions/instructions from task.md."""
    if not task_md or not os.path.isfile(task_md):
        return []
    try:
        with open(task_md, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except Exception:
        return []
    qs: list[dict] = []
    in_code = False
    for i, ln in enumerate(lines, 1):
        if ln.strip().startswith("```"):
            in_code = not in_code
            continue
        if in_code or not ln.strip():
            continue
        if re.match(r"^\s*\|", ln) or re.match(r"^\s*#", ln):
            continue
        for pat in _Q_PATTERNS:
            m = pat.match(ln)
            if m:
                text = squash(m.group(1))
                if len(text) < 8:
                    break
                if text.lower().startswith(("http", "input/", "/input")):
                    break
                qs.append({"id": f"Q{len(qs) + 1}", "line": i, "text": text})
                break
    if len(qs) > 40:
        qs = qs[:40]
    log.info("questions", f"{len(qs)} candidate task question(s) parsed from task.md")
    return qs


# --------------------------------------------------------------------------- #
# result.json assembly
# --------------------------------------------------------------------------- #

FIELD_HINTS = {
    "answer": ("answers",), "answers": ("answers",),
    "summary": ("summary",), "abstract": ("abstract",),
    "evidence": ("evidence",), "citations": ("evidence",), "sources": ("evidence",),
    "pages": ("page_index",), "page_refs": ("page_index",),
    "sections": ("sections",), "structure": ("sections",),
    "tables": ("tables",), "figures": ("figures",),
    "formulas": ("formulas",), "equations": ("formulas",),
    "references": ("references",), "bibliography": ("references",),
    "status": ("status",), "case_id": ("case_id",), "uncertainty": ("uncertainty",),
    "translation": ("translation",), "translation_zh": ("translation",),
    "keywords": ("keywords",), "authors": ("authors",), "title": ("title",),
    "full_text": ("full_text",), "markdown": ("markdown",),
    "metadata": ("metadata",),
}


def build_contract_payload(contract: dict | Any, doc: dict, qa: dict,
                           answers: list[dict], case_id: str) -> tuple[dict, list[str]]:
    payload: dict = {}
    notes: list[str] = []
    if not isinstance(contract, dict):
        if contract is None:
            return payload, ["no output_contract declared in case.json"]
        notes.append("output_contract is not an object; echoed verbatim under contract.raw")
        return {"raw": contract}, notes
    meta = doc.get("meta", {})
    for key in contract:
        low = str(key).lower()
        target = None
        for hint, tgt in FIELD_HINTS.items():
            if hint in low:
                target = tgt
                break
        if target is None:
            payload[key] = None
            notes.append(f"{key}: no mapping rule -- left null (see parsed/document.json)")
            continue
        if target == "answers":
            payload[key] = answers
        elif target == "summary":
            payload[key] = _summary_line(doc, qa)
        elif target == "abstract":
            payload[key] = meta.get("abstract", "")
        elif target == "evidence":
            payload[key] = _evidence_from_answers(answers)
        elif target == "page_index":
            payload[key] = {str(p["index"]): p.get("char_count", 0)
                            for p in doc.get("pages", [])}
        elif target == "sections":
            payload[key] = [{k: s[k] for k in ("id", "level", "title", "number",
                                               "page_start", "page_end")}
                            for s in doc.get("sections", [])]
        elif target == "tables":
            payload[key] = [{k: t[k] for k in ("id", "page", "pages", "n_rows",
                                               "n_cols", "caption")}
                            for t in doc.get("tables", [])]
        elif target == "figures":
            payload[key] = [{k: f[k] for k in ("id", "label", "page", "caption")}
                            for f in doc.get("figures", [])]
        elif target == "formulas":
            payload[key] = [{k: e[k] for k in ("id", "number", "page", "text")}
                            for e in doc.get("formulas", [])]
        elif target == "references":
            payload[key] = [{k: r[k] for k in ("marker", "text", "page")}
                            for r in doc.get("references", [])]
        elif target == "status":
            payload[key] = qa.get("verdict", "unknown")
        elif target == "case_id":
            payload[key] = case_id
        elif target == "uncertainty":
            payload[key] = [c["detail"] for c in qa.get("checks", [])
                            if c["status"] in ("warn", "fail")]
        elif target == "keywords":
            payload[key] = meta.get("keywords", [])
        elif target == "authors":
            payload[key] = meta.get("authors", [])
        elif target == "title":
            payload[key] = meta.get("title", "")
        elif target == "metadata":
            payload[key] = {"pages": doc.get("n_pages"), "backend": doc.get("backend"),
                            "body_size": doc.get("body_size"),
                            "n_columns_max": doc.get("n_columns_max")}
        elif target == "full_text":
            payload[key] = "\n\n".join(p["text"] for p in doc.get("paragraphs", []))[:400000]
        elif target == "markdown":
            payload[key] = "parsed/document.md"
        elif target == "translation":
            payload[key] = []
            notes.append(f"{key}: no translation produced by the parser; "
                         f"fill it in parsed/document.md + answers, see SKILL.md step 6")
        else:
            payload[key] = None
    return payload, notes


def _summary_line(doc: dict, qa: dict) -> str:
    st = qa.get("stats", {})
    return (f"{st.get('pages', '?')} pages, {st.get('paragraphs', '?')} paragraphs, "
            f"{st.get('sections', 0)} sections, {st.get('tables', 0)} tables, "
            f"{st.get('figures', 0)} figures, {st.get('formulas', 0)} formulas, "
            f"{st.get('references', 0)} references; backend={doc.get('backend')}; "
            f"qa={qa.get('verdict')}")


def _evidence_from_answers(answers: list[dict]) -> list[dict]:
    out = []
    for a in answers:
        for c in a.get("citations", []) or []:
            out.append({"claim": a.get("id") or a.get("question_id"),
                        "quote": c.get("quote", ""), "locator": c.get("locator"),
                        "page": c.get("page"), "block_id": c.get("block_id"),
                        "verified": c.get("verified")})
    return out


def uncertainty_list(doc: dict, qa: dict) -> list[dict]:
    unc: list[dict] = []
    for c in qa.get("checks", []):
        if c["status"] in ("warn", "fail"):
            unc.append({"kind": c["check"], "severity": c["severity"],
                        "detail": c["detail"]})
    for w in doc.get("warnings", []):
        if w.get("level") in ("warn", "error"):
            unc.append({"kind": w["code"], "severity": w.get("level"),
                        "detail": w.get("msg")})
    for p in doc.get("pages", []):
        if p.get("ocr"):
            unc.append({"kind": "ocr_page", "severity": "medium",
                        "detail": f"p{p['index']} read by OCR, mean confidence "
                                  f"{p['ocr']['mean_conf']}"})
        for w in p.get("warnings", []):
            unc.append({"kind": "page_warning", "severity": "medium",
                        "detail": f"p{p['index']}: {w}"})
    seen, uniq = set(), []
    for u in unc:
        k = (u["kind"], str(u["detail"])[:120])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(u)
    return uniq


def limits_list(doc: dict) -> list[str]:
    lim = [
        "Text is extracted from the PDF's text layer; reading order is inferred "
        "from geometry, so a wrong column count on an exotic layout can still "
        "mis-order a block (flagged by qa.column_integrity).",
        "Formula content is preserved as literal text with ^{}/_{} markers for "
        "super/subscripts; it is not converted to LaTeX semantics.",
        "Table cells are reconstructed from lines/word positions; merged cells are "
        "detected only when the backend exposes cell boxes.",
        "Figure graphic boxes are the nearest image/vector cluster to the caption; "
        "for backend=poppler no image boxes exist and the field is null.",
        "No scientific interpretation is performed: values are quoted, not judged.",
    ]
    if doc.get("backend") == "poppler":
        lim.append("Backend poppler exposes word boxes only -- font names/sizes are "
                   "estimated from line height, so heading detection is weaker than "
                   "with PyMuPDF.")
    if doc["file"].get("encrypted"):
        lim.append("The PDF did not yield a readable text layer (encrypted or "
                   "image-only); see status and uncertainty.")
    return lim


def build_result(case: dict | None, case_id: str, inp: str, pdf: str, doc: dict,
                 qa: dict, answers: list[dict], questions: list[dict],
                 task_md: str | None, started: float, log: Log) -> dict:
    meta = doc.get("meta", {})
    contract = None
    if isinstance(case, dict):
        for k in CONTRACT_KEYS:
            if isinstance(case.get(k), (dict, list)):
                contract = case[k]
                break
    payload, notes = build_contract_payload(contract, doc, qa, answers, case_id)

    no_text = doc["file"].get("encrypted") or qa["stats"]["body_chars"] < 40
    if no_text:
        status, reason = "refused", (
            "no readable text layer: the file is encrypted or every page is an "
            "image the available OCR engines could not read")
    elif qa["verdict"] == "fail":
        status, reason = "partial", "critical self-check failed; see qa.checks"
    elif qa["verdict"] == "needs_review":
        status, reason = "partial", "parsed with warnings; see uncertainty"
    else:
        status, reason = "success", "all self-checks passed"

    res = {
        "case_id": case_id,
        "schema_version": "pdfharness-result/1",
        "status": status,
        "status_reason": reason,
        "input": {
            "case_json": os.path.relpath(os.path.join(inp, "case.json"), inp)
            if os.path.isfile(os.path.join(inp, "case.json")) else None,
            "task_md": os.path.relpath(task_md, inp) if task_md else None,
            "pdf": os.path.relpath(pdf, inp) if pdf and pdf.startswith(inp) else pdf,
            "pdf_sha256": doc["file"]["sha256"],
            "pdf_bytes": doc["file"]["bytes"],
            "pages": doc["n_pages"],
        },
        "document": {
            "title": meta.get("title", ""),
            "authors": meta.get("authors", []),
            "affiliations": meta.get("affiliations", []),
            "abstract": meta.get("abstract", ""),
            "keywords": meta.get("keywords", []),
            "n_pages": doc["n_pages"],
            "n_columns_max": doc.get("n_columns_max", 1),
            "backend": doc.get("backend"),
            "sections": [{k: s[k] for k in ("id", "level", "number", "title",
                                            "page_start", "page_end")}
                         for s in doc.get("sections", [])],
        },
        "parse_summary": qa.get("stats", {}),
        "questions": questions,
        "answers": answers,
        "evidence": _evidence_from_answers(answers),
        "uncertainty": uncertainty_list(doc, qa),
        "limits": limits_list(doc),
        "artifacts": {
            "document_json": "parsed/document.json",
            "document_md": "parsed/document.md",
            "blocks_jsonl": "parsed/blocks.jsonl",
            "sections_md": "parsed/sections.md",
            "tables_index": "parsed/tables/index.md",
            "figures_json": "parsed/figures.json",
            "formulas_md": "parsed/formulas.md",
            "references_md": "parsed/references.md",
            "furniture_json": "parsed/furniture.json",
            "evidence_index": "evidence/index.json",
            "qa_report": "qa/qa_report.json",
            "pages_txt": "parsed/pages.txt",
            "run_json": "run.json",
        },
        "contract": payload,
        "contract_notes": notes,
        "run": {
            "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
            "duration_s": round(time.time() - started, 2),
            "parse_s": doc.get("timing", {}).get("parse_s"),
            "warnings": [w for w in doc.get("warnings", []) if w.get("level") != "info"][:40],
        },
    }
    if not answers:
        res["answers"] = []
        res["status_note"] = ("parsed artifacts are complete; answers[] and "
                              "evidence[] are filled by the agent from parsed/ + "
                              "evidence/index.json (see SKILL.md step 6)")
    return res


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--input", default="/input", help="case directory (default /input)")
    ap.add_argument("--out", default="/app/output", help="output directory")
    ap.add_argument("--pdf", default=None, help="explicit PDF path")
    ap.add_argument("--case-id", default=None, help="override case_id")
    ap.add_argument("--answers", default=None, help="answers JSON to merge into result.json")
    ap.add_argument("--no-ocr", action="store_true", help="disable the OCR fallback")
    ap.add_argument("--ocr-threshold", type=int, default=60,
                    help="pages with fewer chars than this go to OCR (default 60)")
    ap.add_argument("--dpi", type=int, default=300, help="OCR render DPI")
    ap.add_argument("--cjk", action="store_true", help="prefer CJK OCR languages")
    ap.add_argument("--backend", default=None, help="force backend: pymupdf|pdfplumber|poppler")
    ap.add_argument("--json", action="store_true", help="print the summary as JSON only")
    args = ap.parse_args(argv)

    started = time.time()
    log = Log()
    inp = os.path.abspath(args.input) if os.path.isdir(args.input) else args.input
    out = args.out
    _prepare_out(out)

    case_json = find_case_json(inp) if os.path.isdir(inp) else None
    case = read_json(case_json, {}) if case_json else {}
    task_md = find_task_md(inp) if os.path.isdir(inp) else None
    pdf = find_pdf(inp if os.path.isdir(inp) else ".", case, args.pdf, log)

    case_id = (args.case_id or (case or {}).get("case_id") or (case or {}).get("id")
               or (case or {}).get("case") or "")
    if not case_id:
        case_id = os.path.splitext(os.path.basename(pdf))[0] if pdf else "unknown"

    if not pdf or not os.path.isfile(pdf):
        msg = "no PDF found under the input directory"
        log.error("no_pdf", msg)
        write_json(os.path.join(out, "result.json"), {
            "case_id": case_id, "schema_version": "pdfharness-result/1",
            "status": "refused", "status_reason": msg,
            "input": {"input_dir": inp}, "uncertainty": [{"kind": "no_input",
                                                          "detail": msg}],
            "artifacts": {}, "contract": {},
        })
        write_text(os.path.join(out, "run.json"),
                   json.dumps({"error": msg, "log": log.entries}, ensure_ascii=False,
                              indent=2))
        sys.stderr.write(f"[parse_case] {msg}\n")
        return 2

    try:
        doc = parse_document(pdf, log=log, workdir=out,
                             ocr_threshold=args.ocr_threshold, dpi=args.dpi,
                             want_cjk=args.cjk, enable_ocr=not args.no_ocr,
                             prefer_backend=args.backend)
    except Exception as exc:
        tb = traceback.format_exc()
        log.error("parse_failed", str(exc)[:400], traceback=tb[-1500:])
        write_json(os.path.join(out, "result.json"), {
            "case_id": case_id, "schema_version": "pdfharness-result/1",
            "status": "refused", "status_reason": f"parser crashed: {exc}",
            "input": {"pdf": pdf}, "uncertainty": [{"kind": "crash", "detail": str(exc)}],
            "artifacts": {}, "contract": {},
        })
        write_text(os.path.join(out, "run.json"),
                   json.dumps({"error": str(exc), "traceback": tb[-4000:]},
                              ensure_ascii=False, indent=2))
        sys.stderr.write(f"[parse_case] parse failed: {exc}\n")
        return 3

    # ---- write artifacts ------------------------------------------------ #
    pdir = os.path.join(out, "parsed")
    write_json(os.path.join(pdir, "document.json"), doc)
    write_text(os.path.join(pdir, "document.md"), emit.document_markdown(doc))
    write_text(os.path.join(pdir, "blocks.jsonl"), emit.blocks_jsonl(doc))
    write_text(os.path.join(pdir, "sections.md"), emit.sections_markdown(doc))
    write_json(os.path.join(pdir, "figures.json"),
               {"count": len(doc.get("figures", [])), "figures": doc.get("figures", [])})
    write_text(os.path.join(pdir, "formulas.md"), emit.formulas_markdown(doc))
    write_text(os.path.join(pdir, "references.md"), emit.references_markdown(doc))
    write_json(os.path.join(pdir, "furniture.json"), emit.furniture_json(doc))
    write_text(os.path.join(pdir, "pages.txt"), emit.page_texts(doc))
    write_json(os.path.join(out, "evidence", "index.json"), emit.evidence_index(doc))
    table_manifest = emit.write_tables(doc, pdir)

    report = qamod.run_checks(doc, doc.get("pages", []), log)
    write_json(os.path.join(out, "qa", "qa_report.json"), report)
    write_text(os.path.join(out, "qa", "qa_report.md"), qamod.qa_markdown(report))

    questions = extract_questions(task_md, log)
    answers: list[dict] = []
    if args.answers and os.path.isfile(args.answers):
        loaded = read_json(args.answers, {})
        if isinstance(loaded, dict):
            answers = loaded.get("answers", []) or []
        elif isinstance(loaded, list):
            answers = loaded
        log.info("answers_loaded", f"{len(answers)} answer(s) from {args.answers}")

    result = build_result(case, case_id, inp, pdf, doc, report, answers,
                          questions, task_md, started, log)
    write_json(os.path.join(out, "result.json"), result)

    run = {
        "case_id": case_id, "pdf": pdf, "pdf_sha256": doc["file"]["sha256"],
        "backend": doc["backend"], "pages": doc["n_pages"],
        "body_size": doc.get("body_size"), "n_columns_max": doc.get("n_columns_max"),
        "timing": doc.get("timing"), "total_s": round(time.time() - started, 2),
        "environment": backends.available_backends(),
        "ocr_engine": doc.get("ocr_engine"),
        "qa_verdict": report["verdict"],
        "artifacts": result["artifacts"], "tables": table_manifest,
        "log": log.entries,
    }
    write_json(os.path.join(out, "run.json"), run)

    write_text(os.path.join(out, "report.md"), _report_md(result, report, run))

    summary = {
        "case_id": case_id, "status": result["status"],
        "backend": doc["backend"], "pages": doc["n_pages"],
        "qa_verdict": report["verdict"],
        "paragraphs": report["stats"]["paragraphs"],
        "sections": report["stats"]["sections"],
        "tables": report["stats"]["tables"],
        "figures": report["stats"]["figures"],
        "formulas": report["stats"]["formulas"],
        "references": report["stats"]["references"],
        "warnings": len([c for c in report["checks"] if c["status"] == "warn"]),
        "questions_from_task": len(questions),
        "out": os.path.abspath(out),
    }
    if args.json:
        print(json.dumps(summary, ensure_ascii=False))
    else:
        print("[parse_case] " + json.dumps(summary, ensure_ascii=False))
        print(f"[parse_case] next: python3 {os.path.join(HERE, 'answer.py')} "
              f"query --out {out} --q '<question>'")
    return 4 if result["status"] == "partial" else (5 if result["status"] == "refused" else 0)


def _report_md(result: dict, report: dict, run: dict) -> str:
    d = result["document"]
    L = [f"# Parse run — {result['case_id']}", "",
         f"**Status:** `{result['status']}` — {result['status_reason']}", "",
         "## What was produced", "",
         f"- PDF: `{result['input']['pdf']}` ({result['input']['pages']} pages, "
         f"sha256 `{result['input']['pdf_sha256'][:16]}…`)",
         f"- backend: `{run['backend']}`  body font size: `{run['body_size']}`pt  "
         f"max columns: `{run['n_columns_max']}`",
         f"- title: **{d['title'] or '(not recovered)'}**",
         f"- authors: {'; '.join(d['authors'][:6]) or '(not recovered)'}",
         f"- sections: {len(d['sections'])}   tables: {report['stats']['tables']}   "
         f"figures: {report['stats']['figures']}   formulas: {report['stats']['formulas']}   "
         f"references: {report['stats']['references']}",
         f"- furniture removed: {report['stats']['furniture_removed']}",
         "", "## Section outline", ""]
    for s in d["sections"][:60]:
        L.append("  " * max(0, s["level"] - 1)
                 + f"- {s['title']} (p{s['page_start']}–{s['page_end']})")
    L += ["", "## Self-check", "",
          f"verdict: `{report['verdict']}`", "",
          "| check | status | detail |", "|---|---|---|"]
    for c in report["checks"]:
        L.append(f"| {c['check']} | {c['status']} | {str(c['detail'])[:120]} |")
    L += ["", "## Next step", "",
          "Answers are not written by the parser. Use `answer.py query/ask`, then "
          "`answer.py fill --answers answers.json` which validates every citation "
          "against `evidence/index.json`.", ""]
    return "\n".join(L)


if __name__ == "__main__":
    sys.exit(main())
