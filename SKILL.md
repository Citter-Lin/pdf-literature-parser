---
name: pdf-literature-parser
description: >
  Layout-faithful parsing of scientific PDFs into citable structure. Use whenever a
  case hands you a research paper PDF (or a task.md + case.json that points at one)
  and asks you to read it, extract text, reconstruct columns / tables / sections /
  formulas / references, translate a section, or answer questions that must cite a
  page. Produces parsed/document.md, blocks.jsonl, tables/*, formulas.md,
  references.md, an evidence index, a QA self-check and a contract-shaped
  result.json. Handles two-column and multi-column layouts, running heads/footers,
  cross-page tables, superscript/subscript formulas and scanned (image-only) pages
  through an OCR fallback.
license: MIT
---

# PDF literature parser

A deterministic parser plus an evidence-retrieval loop for scientific PDFs. You run
two small Python scripts; everything else (reading, judging, answering) stays with
you. Nothing here guesses: every extracted block carries a page and a bounding box,
and every citation you write is machine-checked before it is accepted.

## When to use

Use this skill when **any** of the following is true:

- `/input/case.json` and `task.md` exist and a `.pdf` sits somewhere under `/input`.
- The task says read / parse / extract / translate / summarise a paper, table,
  formula list, or reference list.
- The answer is graded on *fidelity to the source*: page numbers, section numbers,
  table values, exact wording, formula symbols.
- The PDF may be two-column, may have running heads, may be a scan, may have
  cross-page tables.

Do **not** use it for born-digital Word/HTML sources, or when the task only asks for
a summary with no provenance requirement.

## 60-second call

```bash
python3 <SKILL_DIR>/scripts/parse_case.py --input /input --out /app/output
# then, per question:
python3 <SKILL_DIR>/scripts/answer.py query --out /app/output --q "…the question…"
```

`<SKILL_DIR>` is the directory holding this `SKILL.md` (typically
`/skills/weekly-skill`). The scripts have no dependency on the current directory.

Required: Python 3.8+. Optional but recommended, in this order of preference:
`pymupdf`, `pdfplumber`, `poppler-utils` (`pdftotext`/`pdftoppm`), `tesseract`.
The parser degrades automatically; run `parse_case.py` first and read the
`backend` field in its summary to learn what you actually got.

## Workflow (follow in order)

### 1. Identify the material and the questions

```bash
ls -R /input | head -50
cat /input/case.json
cat /input/task.md
```

Write down, before parsing: how many questions, which of them ask for values
(numbers, parameters), which ask for structure (sections, tables, formulas), which
ask for statements that must be quoted. `parse_case.py` also extracts the
question-shaped lines from `task.md` into `result.json.questions` — use that as a
cross-check, not as the truth.

### 2. Parse

```bash
python3 <SKILL_DIR>/scripts/parse_case.py --input /input --out /app/output
```

Useful flags: `--no-ocr` (fast, text-layer only), `--dpi 400` (dense small print),
`--cjk` (Chinese/Japanese OCR languages), `--backend poppler` (force a backend),
`--pdf PATH` (when several PDFs exist and the largest is not the right one).

The summary line it prints is the contract for step 3:

```
[parse_case] {"case_id": …, "status": …, "backend": "pymupdf", "pages": 15,
              "qa_verdict": "needs_review", "paragraphs": 200, "sections": 33,
              "tables": 5, "figures": 4, "formulas": 7, "references": 43, …}
```

Exit code 0 = clean, 4 = parsed with warnings, 3 = parser crashed, 2 = no input.
On 2/3 **stop and report the failure** — do not hand-write a parse.

### 3. Read the QA report before trusting anything

```bash
cat /app/output/qa/qa_report.md
```

`verdict` is `pass`, `needs_review` or `fail`. Every `warn` row must be copied into
`result.json.uncertainty` — a warning you do not surface is a silent fabrication.
The checks that matter most:

| check | what a `warn` means for you |
|---|---|
| `text_coverage` | some page has almost no text: it is a scan and OCR failed, or it is a figure page |
| `column_integrity` | a paragraph crosses a column gutter: re-read that block in `parsed/document.md` before quoting it |
| `reading_order_monotonic` | blocks jumped upwards inside a column: quote by locator, not by flow |
| `table_quality` | a reconstructed table has empty/ragged cells: do not quote its numbers as exact |
| `glyph_fidelity` | unmapped glyphs (`\ufffd`) exist: quote with the gap marked, never repaired |
| `ocr_quality` | OCR mean confidence < 70: treat every number as unverified |
| `formula_numbering` | gaps in equation numbering: some formulas were merged or missed |

### 4. Work from the artefacts, not from the PDF

| file | use it for |
|---|---|
| `parsed/document.md` | the whole paper in reading order, each block ending with `[p3 p3b012]` |
| `parsed/blocks.jsonl` | one JSON object per block: id, page, bbox, column, role, text |
| `parsed/sections.md` | the section tree with page ranges — use it to cite "§3.2" |
| `parsed/tables/Tnn.md` / `.html` / `.csv` | a table with row/column structure; `.json` has cell bboxes |
| `parsed/formulas.md` | numbered display formulas, superscripts as `^{…}`, subscripts as `_{…}` |
| `parsed/figures.json` | figure captions + the graphic box they belong to |
| `parsed/references.md` | reference list with markers and page locators |
| `parsed/furniture.json` | what was removed as running head/footer — evidence that it is *not* body |
| `evidence/index.json` | the authority for every locator: `id → page + bbox + kind` |

For anything that needs multiple passages, use retrieval instead of scrolling:

```bash
python3 <SKILL_DIR>/scripts/answer.py query --out /app/output --q "learning rate warmup" --topk 6 --text
python3 <SKILL_DIR>/scripts/answer.py section --out /app/output --title "3.2 Attention"
python3 <SKILL_DIR>/scripts/answer.py page --out /app/output --n 5
```

### 5. Answer with citations

Write `answers.json` (schema in `references/output_schema.md`):

```json
{"answers": [
  {"id": "Q1",
   "question": "What is the dimension of the model?",
   "answer": "d_model = 512 (Section 3).",
   "citations": [
     {"locator": "[p5 p5b069]",
      "quote": "we use learned embeddings to convert the input tokens"}
   ]}
]}
```

Rules that are checked mechanically:

- `locator` must be `[p<page> <block_id>]`, and the block id must exist in
  `evidence/index.json`. Inventing a page number fails.
- `quote` must appear verbatim (whitespace-normalised) in that block. If the quote
  is not there, the citation is marked `verified: false` and the merge is refused.
- One citation per atomic claim. A number without a citation counts as unverified.
- When the paper does not report something, say so explicitly — write
  `"answer": "not reported in the paper"` with the search evidence you used
  (e.g. the section list you checked). Never fill a gap with a plausible value.

### 6. Merge and verify

```bash
python3 <SKILL_DIR>/scripts/answer.py fill --out /app/output --answers answers.json
```

This validates every citation, writes `result.json.answers` / `.evidence`, and sets
`status: partial` plus `citation_problems` if anything failed. Re-run until it
exits 0 or until every remaining problem is a genuine "paper does not say" case.

### 7. Final self-review

- `result.json.status` is one of `success` / `partial` / `refused` and matches the
  QA verdict. `partial` **must** name its limits in `limits` and `uncertainty`.
- `case_id` is present and equals `case_id` from `/input/case.json`.
- Every `output_contract` key from `case.json` exists in `result.json.contract`.
- No number in `answers` lacks a citation.
- If the PDF was a scan and OCR confidence was low, say so in the answer text
  itself, not only in `uncertainty`.

## Output contract

`result.json` is always written; its top-level keys are stable:

```
case_id, schema_version, status, status_reason,
input{pdf, pdf_sha256, pages}, document{title, authors, abstract, sections, …},
parse_summary, questions, answers, evidence, uncertainty, limits,
artifacts, contract, contract_notes, run
```

`contract` echoes `case.json.output_contract` key by key when that object exists.
Keys with no mapping rule are set to `null` and listed in `contract_notes` — read
that list, then fill the value from the artefacts and record what you did.

## Failure handling

| symptom | action |
|---|---|
| `no PDF found` (exit 2) | `find /input -iname '*.pdf'`; pass `--pdf`. If there is genuinely none, refuse with that reason. |
| `status: refused`, `status_reason` mentions encrypted | the PDF needs a password. Do not brute force and do not fabricate: report `refused` with `uncertainty.kind = "encrypted_pdf"`. |
| `backend: poppler` and no tables | the image has no PyMuPDF; tables then come from the geometric path only. Say so in `limits`. |
| `ocr_quality` warn, or `ocr_failed` | render one page (`--dpi 400`) and read it yourself if the page matters; otherwise mark the affected answers uncertain. |
| empty `sections` | headings are visually indistinguishable (or the scan has none). Cite by page + block id only, and say that section-level citation was unavailable. |
| a table is obviously mangled | read the page image yourself and quote the caption + the specific cells you used; mark the table `quality` in your answer. |
| everything fails | write `result.json` with `status: "refused"`, the exact exception, and the artefacts that do exist. A partial honest result beats a fabricated complete one. |

## Design notes (why the output looks like this)

- **Line-level, not block-level.** Every reader segments blocks differently; the
  parser re-derives blocks from text lines so the reading order is identical
  whichever backend produced the text.
- **Band-based reading order.** Full-width lines (title, abstract, figure banners)
  split the page into horizontal bands; inside a band the columns are read in
  order. This is what stops a two-column paper from being read as interleaved
  half-sentences.
- **Furniture by repetition.** A line repeated in the top/bottom margin across
  pages is a running head; a bare number there is a page number. Both are moved to
  `parsed/furniture.json` instead of being deleted, so the exclusion is auditable.
- **Super/subscript from baselines.** Span size alone is unreliable; the parser
  compares span baselines against the line's dominant baseline.
- **Citations are checked, not trusted.** `answer.py fill` refuses to merge an
  answer whose quote is not in the cited block.

## Limits (state these when they bite)

- Reading order is a geometric inference. Multi-column pages with uneven column
  heights, or text that wraps around figures, can be mis-ordered; the QA check
  flags it but does not fix it.
- Formula output preserves symbols and offsets as literal text (`^{}`/`_{}`); it is
  not converted to semantic LaTeX and nested offsets are flattened.
- Merged table cells are recovered only when the backend exposes cell boxes
  (PyMuPDF/pdfplumber). With poppler the geometric path reconstructs a grid from
  word positions and will split a merged cell into two.
- Vector figures without an embedded image get a bounding box but no content.
- Charts are not read as data; only their captions and boxes are reported.

More detail: `references/reading_order.md`, `references/tables.md`,
`references/formulas.md`, `references/ocr.md`, `references/output_schema.md`,
`references/troubleshooting.md`.
