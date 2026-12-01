# pdf-literature-parser

A small, dependency-tolerant PDF parser plus a citation-checked answering loop for
scientific literature. Built for tasks of the shape *"read this paper and answer
these questions, and show me where in the paper each answer comes from"*.

The parser turns a PDF into structure you can cite: blocks with page + bounding box,
a section tree, tables in Markdown/HTML/CSV/JSON, numbered formulas with
super/subscripts preserved, figure captions with the graphic box they belong to, the
reference list, and an explicit record of what was removed as running head/footer.
Then `answer.py` ranks passages for a question and **refuses to accept a citation
whose quote is not in the cited block**.

```
SKILL.md                     what an agent reads first: when to use, the workflow, the failure table
scripts/
  parse_case.py              main entry point: one case directory -> one output bundle
  answer.py                  query / section / page / fill / check  (retrieval + citation verification)
  qa_check.py                re-run the self-check on an existing parsed/document.json
  selftest.py                synthetic 2-column fixture -> asserts tables, formulas, furniture, columns
  pdflib/
    util.py                  geometry, unicode hygiene, JSON, logging
    backends.py              pymupdf | pdfplumber | poppler(pdftotext -bbox-layout) | plain text, one page shape
    layout.py                line model, furniture, gutter detection, band reading order, paragraphs
    tables.py                native + geometric table reconstruction, cross-page merge
    ocr.py                   page-level OCR: render, preprocess, tesseract/easyocr/paddle, word boxes
    structure.py             roles, headings, sections, captions, formulas, references, metadata
    qa.py                    13 self-checks with pass/warn/fail/unknown
    emit.py                  Markdown / JSONL / HTML / CSV / evidence index writers
    pipeline.py              orchestrates everything, returns a JSON-serialisable document
references/                  reading order, tables, formulas, OCR, output schema, troubleshooting
examples/                    input/output shapes -- explicitly labelled as illustrations
```

## Install

There is nothing to install for the core. Python 3.8+ is enough; the parser uses only
the standard library.

Optional, in order of preference — each one upgrades quality, none is required:

| dependency | version used in development | how to install | what it buys |
|---|---|---|---|
| PyMuPDF (`pymupdf`) | 2.2.0 (MuPDF 1.28.6) | `pip install pymupdf` | span baselines (real super/subscripts), fonts/sizes, drawings, embedded images, native table finder with cell boxes |
| pdfplumber | ≥ 0.11 | `pip install pdfplumber` | alternative for char boxes and tables when PyMuPDF is absent |
| poppler-utils | 22.02+ | `apt-get install -y poppler-utils` | `pdftotext -bbox-layout` (word boxes without any Python package) and `pdftoppm` (page rendering) |
| tesseract-ocr | 4.1+ / 5.x | `apt-get install -y tesseract-ocr tesseract-ocr-chi-sim` | OCR for pages with no text layer |
| Pillow | ≥ 9 | `pip install pillow` | grayscale / upscale / autocontrast / Otsu for OCR |
| numpy | ≥ 1.21 | `pip install numpy` | Otsu histogram and deskew estimate |
| qpdf | 10+ | `apt-get install -y qpdf` | `--decrypt` for owner-password-only PDFs |

The parser probes all of them at runtime and records what it found in
`run.json → environment`. The backend actually used for a run is
`parsed/document.json → backend` and is printed in the summary line.

## Use

One case directory in, one bundle out:

```bash
python3 scripts/parse_case.py --input /input --out /app/output
```

`--help` lists every flag. The important ones:

| flag | default | purpose |
|---|---|---|
| `--input DIR` | `/input` | where `case.json`, `task.md` and the PDF live |
| `--out DIR` | `/app/output` | where the bundle is written |
| `--pdf PATH` | auto | force a specific PDF when the directory has several |
| `--no-ocr` | off | skip OCR entirely (fast, text layer only) |
| `--ocr-threshold N` | 60 | pages with fewer characters go to OCR |
| `--dpi N` | 300 | render resolution for OCR |
| `--cjk` | off | prefer `chi_sim`/`chi_tra`/`jpn` OCR languages |
| `--backend NAME` | auto | `pymupdf`, `pdfplumber`, `poppler` |
| `--answers FILE` | — | merge an answers file in the same run |

Then, per question:

```bash
python3 scripts/answer.py query  --out /app/output --q "learning rate schedule" --topk 6 --text
python3 scripts/answer.py section --out /app/output --title "3.2 Attention"
python3 scripts/answer.py page    --out /app/output --n 5
python3 scripts/answer.py fill    --out /app/output --answers answers.json   # validates + merges
python3 scripts/answer.py check   --out /app/output --answers answers.json   # validate only
```

Exit codes: `parse_case.py` → 0 clean / 4 partial / 3 crash / 2 no input;
`answer.py fill` → 0 merged / 3 citation problems / 4 merged with problems.

## Proof that it runs here

```bash
python3 scripts/selftest.py            # builds a synthetic 2-column paper and asserts
python3 scripts/selftest.py --pdf x.pdf  # parses a real PDF and prints a compact report
```

The synthetic fixture is generated with PyMuPDF and deliberately contains a running
head, a footer page number, two text columns, a ruled table, a numbered display
formula with a subscript, and a figure caption. `selftest.py` fails loudly if any of
those is missed — it is a regression test, not a demo.

Measured on one 4-core container with PyMuPDF present:

| document | pages | layout | parse time | result |
|---|---|---|---|---|
| synthetic fixture | 2 | 2-column + ruled table | < 1 s | all assertions pass |
| preprint, single column | 15 | 1 column, 5 tables, 7 formulas | ~20 s | `needs_review` (5 warnings) |
| conference paper | 26 | 1 column, 15 tables, 43 references | ~75 s | `needs_review` |

Those numbers are the parser's own timings from `run.json → timing`; they are not a
benchmark against any other tool, and they are not a score.

## What it deliberately does not do

- It does not interpret the science. Values are quoted with provenance; no inference.
- It does not convert formulas to semantic LaTeX. Offsets become `^{}` / `_{}`.
- It does not repair unmapped glyphs or OCR text. A `U+FFFD` stays a `U+FFFD` and is
  counted in `qa_report.json → glyph_fidelity`.
- It does not read charts as data.
- It does not write your answers. It gives you passages with locators and then
  verifies that what you cite actually exists.

## Repository layout of an output bundle

```
/app/output/
  result.json            contract-shaped result: case_id, status, answers, evidence, uncertainty
  parsed/document.json   full structured model (blocks, sections, tables, formulas, furniture)
  parsed/document.md     reading order, every block ending with [p3 p3b012]
  parsed/blocks.jsonl    one JSON block per line
  parsed/sections.md     section outline + title tree
  parsed/tables/         T01.md/.html/.csv/.json + index.md
  parsed/formulas.md     numbered formulas, ^{} / _{}
  parsed/figures.json    captions + graphic boxes
  parsed/references.md   reference list with locators
  parsed/furniture.json  what was removed as running head/footer, and why
  parsed/pages.txt       page-by-page text dump
  evidence/index.json    every id -> page + bbox + kind  (the citation authority)
  qa/qa_report.json|md   13 self-checks
  run.json               environment, backend, timings, full log
  report.md              human summary of the run
```

## Versioning and maintenance

- Version: `1.3.0`, schema `pdfharness/1.3`. The version is in
  `pdflib/util.py → VERSION` and is written into `document.json → schema`.
- The output contract (`result.json` keys, locator grammar) is documented in
  `references/output_schema.md` and is intended to be stable across minor versions.
- `role_why` on every classified block lists the rules that fired, so a classification
  can be audited after the fact instead of guessed at.
- Adding a backend means implementing `PdfDoc.page()` for it and returning the same
  page dict as the existing ones; nothing downstream changes.

## Licence

MIT. The bundled code is original; the Python dependencies are used through their
public APIs.
