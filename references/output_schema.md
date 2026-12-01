# Output schema

Two artefacts matter to a grader: `result.json` (the contract shape) and
`evidence/index.json` (the authority that makes citations checkable). Everything
else is supporting material.

## Locator grammar

```
[p<page> <id>]
```

`<page>` is the 1-based physical page of the PDF (not the printed page number).
`<id>` is a paragraph id (`p<page>b<nnn>`), a table id (`T01`), a figure id (`F1`) or
a formula id (`E3`). Every id in the bundle resolves in `evidence/index.json`, which
carries page, bbox, kind and the locator string.

Printed page numbers and physical page numbers differ whenever the paper has a
cover, an arXiv stamp or front matter. The parser always reports **physical** pages
so a locator is unambiguous; if you need the printed number, read it from the page
text (`parsed/pages.txt`).

## result.json

```jsonc
{
  "case_id": "…",                     // from case.json, or the PDF basename
  "schema_version": "pdfharness-result/1",
  "status": "success|partial|refused",
  "status_reason": "…",
  "input": {
    "case_json": "case.json", "task_md": "task.md", "pdf": "paper.pdf",
    "pdf_sha256": "…", "pdf_bytes": 1234567, "pages": 15
  },
  "document": {
    "title": "…", "authors": ["…"], "affiliations": ["…"],
    "abstract": "…", "keywords": ["…"],
    "n_pages": 15, "n_columns_max": 2, "backend": "pymupdf",
    "sections": [{"id":"S04","level":1,"number":"1","title":"Introduction",
                  "page_start":2,"page_end":2}]
  },
  "parse_summary": {"pages":15,"body_chars":38649,"paragraphs":200,"sections":33,
                    "tables":5,"figures":4,"formulas":7,"references":43,
                    "furniture_removed":11,"ocr_pages":[]},
  "questions": [{"id":"Q1","line":12,"text":"…"}],   // heuristically parsed from task.md
  "answers": [{
    "id": "Q1", "question": "…", "answer": "…",
    "citations": [{"locator":"[p5 p5b069]","quote":"…","verified":true,
                   "page":5,"block_id":"p5b069","bbox":[108,203,303,216]}]
  }],
  "evidence": [{"claim":"Q1","quote":"…","locator":"[p5 p5b069]",
                "page":5,"block_id":"p5b069","verified":true}],
  "uncertainty": [{"kind":"column_integrity","severity":"medium","detail":"…"}],
  "limits": ["…"],
  "artifacts": {"document_md":"parsed/document.md", "…":"…"},
  "contract": {"…": "one key per case.json output_contract key"},
  "contract_notes": ["keyX: no mapping rule -- left null"],
  "run": {"started_utc":"…","duration_s":31.2,"parse_s":28.4,"warnings":[…]},
  "citation_problems": ["Q2: quote not found verbatim in the cited block"]
}
```

`status` rules:

| status | when |
|---|---|
| `success` | QA verdict `pass` — every check passed |
| `partial` | QA verdict `needs_review` or `fail`, **or** a citation failed verification |
| `refused` | no readable text layer (encrypted, or a scan OCR could not read) |

A `partial` result without entries in `uncertainty` and `limits` is treated as an
unexplained result.

## answers.json

```jsonc
{"answers": [
  {"id": "Q1",
   "question": "…",
   "answer": "…",
   "confidence": "high|medium|low",
   "citations": [{"locator": "[p5 p5b069]", "quote": "verbatim substring"}],
   "derivation": "optional: how you combined several passages"},
  {"id": "Q3",
   "question": "What is the learning rate at 10k steps?",
   "answer": "not reported in the paper",
   "citations": [{"locator": "[p7 p7b088]", "quote": "We used the Adam optimizer"}],
   "searched": ["§5.3 Training", "Table 3", "Appendix B"]}
]}
```

Rules the checker enforces:

1. `locator` must resolve in `evidence/index.json`.
2. `quote` must be a whitespace-normalised substring of the cited block's text
   (first 80 characters are used when a long quote fails, and the citation is then
   marked `verified: true` with a note).
3. An answer with no citation is a problem (`no citation`), because it cannot be
   re-checked.

`answer.py fill` writes `citation_problems` and downgrades `status` to `partial` if
any citation fails. `--allow-unverified` merges anyway; use it only for
"paper does not report this" answers whose citation points at the nearest
supporting statement.

## evidence/index.json

```jsonc
{"schema": "pdfharness-evidence/1",
 "locator_grammar": "[p<page> <id>]; …",
 "count": 243,
 "entries": {
   "p5b069": {"page":5,"bbox":[108,203,303,216],"col":0,"role":"body",
              "section_id":"S09","kind":"paragraph","locator":"[p5 p5b069]",
              "chars":321},
   "T03":    {"page":8,"bbox":[108,412,504,690],"kind":"table","locator":"[p8 T03]",
              "rows":9,"cols":7,"artifact":"tables/T03.md"}
 }}
```

## parsed/document.json

The full internal model. Only these fields are stable enough to rely on:

```
schema, backend, file{path,sha256,bytes,pages,encrypted}, n_pages, meta, pdf_meta,
body_size, geometry{page → {n, gutters, bands, content}}, paragraphs[],
sections[], section_roots[], tables[], figures[], formulas[], references[],
furniture[], pages[], warnings[], timing, ocr_engine, n_columns_max
```

Each paragraph: `id, page, bbox, text, lines[], col, seg, size, sizes, bold_ratio,
italic_ratio, all_caps, n_chars, bad_glyph, dir, is_equation, role, role_why,
level, section_id, in_appendix, order`.

`role_why` lists the rules that fired (`"size+2"`, `"bold+2"`, `"numbered+3"`), so a
classification can be argued with instead of guessed about.

## run.json

```jsonc
{"case_id":"…","pdf":"…","pdf_sha256":"…","backend":"pymupdf","pages":15,
 "body_size":9.96,"n_columns_max":1,"timing":{"parse_s":19.4},"total_s":21.7,
 "environment":{"pymupdf":true,"pdfplumber":false,"pdftotext":false,…},
 "ocr_engine":{"engines":[],"langs":[]},"qa_verdict":"needs_review",
 "artifacts":{…},"tables":[…],"log":[{"level":"info","code":"columns",…}]}
```

`environment` is the record of what the pinned image actually provided for this run;
quote it when explaining a quality difference between environments.
