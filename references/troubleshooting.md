# Troubleshooting

Work top-down; each entry is a symptom you can see in a terminal.

## `[parse_case] no PDF found under the input directory` (exit 2)

The parser looks at strings inside `case.json` that end in `.pdf`, then at
`**/*.pdf` under `--input`, then at the largest PDF it found.

```bash
find /input -iname '*.pdf' -printf '%s %p\n' | sort -rn | head
python3 scripts/parse_case.py --input /input --out /app/output --pdf /input/some.pdf
```

If there is genuinely no PDF, the run is `refused` with that reason — correct output,
not a failure to fix.

## `status: refused`, reason mentions encryption

`pymupdf` sets `needs_pass` or poppler reports `Encrypted: yes`. The parser tries
`qpdf --decrypt` when available (owner-password-only files decrypt, user-password
files do not).

Do not brute force, and do not write a summary from the title alone. Write
`status: "refused"`, `uncertainty: [{kind: "encrypted_pdf"}]`, and stop.

## Everything is single-column but the paper is two-column

Check `run.json → n_columns_max`. If it is 1:

1. Look at `parsed/document.json → geometry[<page>]`. `gutters: []` with a wide
   `content` range means the coverage step found no zero-run wide enough.
2. Ask whether the page really is single-column. Preprint layouts (arXiv v1 of many
   papers) genuinely are. Render page 2 and look:

   ```bash
   python3 -c "import pymupdf;pymupdf.open('/input/p.pdf')[1].get_pixmap(dpi=110).save('/tmp/p2.png')"
   ```
3. If it is genuinely two-column, the usual cause is that too few lines are narrow
   enough (`width < 0.75 × content_width`). Very short-lined columns (poetry, tables
   of contents) fail this. Workaround: quote by locator and page, and note the
   limitation — the paragraph text itself is still correct, only the order between
   columns may be wrong.

## Reading order looks interleaved

`qa_report.json → checks[reading_order_monotonic]` is `warn`, or you can see
`left-column sentence` followed by `right-column sentence` in `document.md`.

Cause: an undetected spanning line split the page into the wrong bands. Confirm with
`answer.py page --out … --n N` (columns are labelled), then decide whether the
affected claim is still safe to quote. The text of a single block is never wrong —
only its position in the sequence.

## A heading was classified as body (or the reverse)

Every paragraph carries `role_why`. Open `parsed/blocks.jsonl`, find the id, read
`role_why`. Typical patterns:

| role_why | situation | fix in a downstream use |
|---|---|---|
| `score=6 … numbered+3` | correct | — |
| `score=3 … size+2 bold+2 short+1` | heading without a number and only 1.06× body size | treat as level 2 |
| `long-3` | a genuine heading that is a full sentence | quote it as a heading anyway, cite the bbox |
| `digit-heavy-5`, `numeric-table-row-5` | a table row that looked like a heading | correct, it is a table row |

If a whole class is wrong for your document (e.g. every heading is ALL CAPS at body
size), say so in `limits` — do not silently rename sections in your answer.

## Table cells are in the wrong column

`source: geometric-xcluster` means positions, not rules, were used. Causes:

- the first column's cells wrap onto two lines → the row splits; the second line
  becomes a row of its own.
- a merged header cell spans columns → its text lands in the left-most column only.

Recovery: render the page, read the specific cells you need, and quote them with the
table's locator plus a note that the table was reconstructed. `T01.json → quality`
tells you how bad it is before you look.

## `\ufffd` appears in the text

An unmapped glyph: the font's encoding is broken or the glyph is in a private-use
area. It cannot be recovered from the text layer. Options, in order:

1. Report it as-is. `qa_report.json → checks[glyph_fidelity]` lists the block ids.
2. Render and read the character yourself if it is critical (a Greek letter in a
   formula, a unit symbol).
3. Never substitute a guess.

## OCR produced garbage

Check `run.json → ocr_engine.engines`. Empty means no engine was found and the pages
were left with their (probably empty) text layer — that must appear in
`uncertainty` as `ocr_failed`.

If an engine exists but quality is poor:

```bash
python3 scripts/parse_case.py --input /input --out /app/output --dpi 400
python3 scripts/parse_case.py --input /input --out /app/output --cjk   # CJK text
```

`--no-ocr` is the opposite: skip OCR for speed when you know the text layer is good.

## Parse is too slow

Rough timings on a 4-core container, 26-page two-column paper:

| backend | time |
|---|---|
| pymupdf | 20–80 s |
| pdfplumber | 40–150 s |
| poppler | 10–30 s |
| + OCR on every page | +4–8 s per page |

The dominant cost is the native table finder. It is only called with the expensive
`text` strategy when the page already shows a tabular region for cheap. If you need
speed: `--no-ocr`, and accept `source: geometric-xcluster` tables.

## `answer.py fill` refuses to merge

Read the printed problems. Three shapes:

- `unknown locator 'p12b99'` — that block id does not exist. The bug is in the
  locator, not the quote: copy an id out of `parsed/blocks.jsonl` or
  `evidence/index.json`.
- `quote not found verbatim in the cited block` — you paraphrased. Either quote
  exactly (whitespace differences are fine) or drop the quote and keep the locator
  (`"verified": "locator-only"`).
- `no citation -- an uncited claim cannot be复核` — add a citation or move the claim
  to `uncertainty`.

`--allow-unverified` exists for "paper does not report this" answers; it is recorded
in `citation_problems` either way.

## The result contradicts the paper

Re-read the cited block in `parsed/document.md`. If the block is wrong, re-render the
page. If the block is right and your answer was wrong, fix the answer — do not
adjust the locator to a block that says what you wanted.
