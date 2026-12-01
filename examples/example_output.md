# Example output (ILLUSTRATIVE — not a result for any real case)

This is what the skill produces for a 15-page, single-column preprint, trimmed for
length. Numbers here come from one local run and are shown only to explain the
shape and the level of detail; they are **not** a benchmark and must not be quoted
as one.

## 1. Console summary

```
[parse_case] {"case_id": "two-column", "status": "partial", "backend": "pymupdf",
 "pages": 15, "qa_verdict": "needs_review", "paragraphs": 200, "sections": 33,
 "tables": 5, "figures": 4, "formulas": 7, "references": 43, "warnings": 5,
 "questions_from_task": 0, "out": "/app/output"}
```

Exit code 4 → parsed, but the QA report has warnings, so `status` is `partial`.

## 2. `qa/qa_report.md` (excerpt)

```
**Verdict:** `needs_review`

| check | status | detail |
|---|---|---|
| text_coverage | pass | 38649 body chars over 15 page(s) |
| furniture_stripped | warn | 4 paragraph(s) still match a running head/footer key |
| column_integrity | pass | single-column document |
| reading_order_monotonic | pass | 0 upward jumps |
| glyph_fidelity | pass | no private-use / unmapped glyphs |
| table_quality | pass | 5 table(s), all above 55% fill |
| formula_numbering | pass | 7 formula(s), 2 numbered |
| ocr_quality | pass | no OCR needed (all pages have a text layer) |
```

## 3. `parsed/document.md` (excerpt)

```markdown
# Attention Is All You Need

**Authors:** Ashish Vaswani; Noam Shazeer; Niki Parmar; Jakob Uszkoreit
**Affiliations:** Google Brain / Google Research

## Abstract

The dominant sequence transduction models are based on complex recurrent or
convolutional neural networks… [p1 p1b006]

<!-- page 5 -->
### — page 5 —

MultiHead(Q, K, V ) = Concat(head_{1}, ..., head_{h})W^{O} [p4 p4b034]

Where the projections are parameter matrices W^{Q} … [p5 p5b069]
```

Note the subscripts: `head_{1}` is a subscript marker, produced by comparing span
baselines; a naive extractor returns `head1`.

## 4. `parsed/sections.md` (excerpt)

```
| id | level | number | title | pages | paragraphs |
|---|---|---|---|---|---|
| S04 | 1 | 1 | Introduction | 2–2 | 4 |
| S06 | 1 | 3 | Model Architecture | 2–3 | 4 |
| S09 | 3 | 3.2.1 | Scaled Dot-Product Attention | 4–4 | 6 |
```

## 5. `parsed/tables/T03.md` (excerpt)

```markdown
## T03  (page 8)

**Caption:** Table 2: The Transformer achieves better BLEU scores than previous
state-of-the-art models on the English-to-German and English-to-French newstest2014
tests, while using a small training cost.

Locator: `[p8 T03]`  rows=9  cols=7  header_rows=1

| Model | BLEU EN-DE | BLEU EN-FR | Params | Train cost | …
| --- | --- | --- | --- | --- | …
| ByteNet | 23.75 | 39.2 | — | — | …
```

## 6. `evidence/index.json` (excerpt)

```json
{"count": 243,
 "entries": {
   "p4b034": {"page": 4, "bbox": [187.0, 146.0, 411.0, 158.0], "col": 0,
              "role": "equation", "kind": "paragraph", "locator": "[p4 p4b034]"},
   "T03":    {"page": 8, "bbox": [108.0, 412.0, 504.0, 690.0], "kind": "table",
              "locator": "[p8 T03]", "rows": 9, "cols": 7,
              "artifact": "tables/T03.md"}
 }}
```

## 7. `result.json` (excerpt)

```jsonc
{
  "case_id": "two-column",
  "status": "partial",
  "status_reason": "parsed with warnings; see uncertainty",
  "parse_summary": {"pages": 15, "paragraphs": 200, "sections": 33, "tables": 5,
                    "figures": 4, "formulas": 7, "references": 43},
  "uncertainty": [
    {"kind": "furniture_stripped", "severity": "medium",
     "detail": "4 paragraph(s) still match a running head/footer key"},
    {"kind": "table_captions", "severity": "low",
     "detail": "1 table(s) without a recovered caption"}
  ],
  "contract": {"case_id": "two-column", "summary": "15 pages, 200 paragraphs, …"}
}
```

## 8. After answering

```bash
python3 scripts/answer.py fill --out /app/output --answers answers.json
```

```
{"merged": 6, "problems": 0, "result": "/app/output/result.json"}
```

If a quote did not match:

```
[answer] citation problems (use --allow-unverified to merge anyway):
  - Q2: quote not found verbatim in the cited block
```
