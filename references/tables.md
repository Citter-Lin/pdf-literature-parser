# Tables: reconstruction, merges, cross-page continuation

## Two strategies, in order

### 1. Native (`source: pymupdf.find_tables` / `pdfplumber.find_tables`)

Tried first because it is the only path that knows about **cell boxes**, which is
what makes merged cells detectable.

- `pymupdf`: `page.find_tables(strategy="lines")`; if that finds nothing and the
  page shows at least one visually tabular region, `strategy="text"` is tried.
  The text strategy is deliberately *conditional* — it is the slowest call in the
  pipeline and running it on every prose page multiplies parse time several-fold
  for no gain.
- `pdfplumber`: `lines` strategies first, then `text`/`text`.

Each table is emitted with its bbox, a rectangular grid of strings, and the reader
name. Blank cells stay blank — they are never filled from a neighbouring row.

### 2. Geometric (`source: geometric-xcluster`)

Used when no native table finder exists (poppler backend, OCR pages).

1. **Region finding.** Consecutive lines with ≥2 wide internal gaps
   (`≥ max(2.5pt, 0.55 × body size)`) form a candidate region; a vertical gap
   larger than `2.2 × body size` closes it; fewer than 2 lines is discarded.
2. **Column edges.** All word boxes in the region contribute their `x0`; values
   within `max(4pt, 0.6 × body size)` are merged. Fewer than 3 edges → not a table.
3. **Rows.** Lines whose `y0` differ by ≤ `0.45 × body size` are one row (needed for
   two-line cell headers).
4. **Cells.** Each word goes to the column whose `[edge_i, edge_{i+1})` contains its
   `x0`; cell text is the words joined in reading order.
5. **Filters.** At least 4 non-empty cells, or the region is discarded as prose.

## Header detection

`header_rows` = the leading run of rows (max 3) in which

- no cell is a pure number (`^[\s(+\-−]?\d[\d,.]*\s*(%|±|e±\d+)?\)?$`), and
- at least 60% of non-empty cells are ≤ 28 characters.

That header is rendered as `<thead>` in HTML and repeated as the second Markdown row.
A wrong header guess is cosmetic only: no cell content depends on it.

## Cross-page continuation

A table continues on the next page when

- it starts on the page right after the previous table's last page, **and**
- its caption contains `(continued)` / `(cont.)` / `(续)`, **or**
- it has no caption of its own **and** its first row normalises to the same key as
  the previous table's first row (`norm_key`: lowercase, digits → `#`, punctuation
  dropped).

The continuation's rows are appended, `pages` grows, `continued_pages` is recorded
and the merged bbox is the union. The caption of the first part is kept.

## Merged cells: what is and is not recovered

| situation | native | geometric |
|---|---|---|
| horizontal rule spanning 2 columns | cell box known → the value occupies one wide cell in the grid, the second column stays empty | value lands in the first column only; the second column is empty |
| vertical rule absent between two groups of columns | the finder merges them if it sees no rule | treated as one wide column |
| multi-row header (`Sample` spanning 2 rows) | repeated in `header_rows` | the upper row's cells are empty |
| `±` uncertainty, `*` significance marks | preserved verbatim | preserved verbatim |

The honest statement is: **structure is reconstructed, not guaranteed**. The
`quality` object next to every table gives `fill_ratio`, `numeric_ratio`,
`empty_cells` and `ragged_rows`; `qa_report.json → checks[table_quality]` warns when
`fill_ratio < 0.55` or more than 40% of rows are ragged. If a table you must quote
carries such a warning, quote the specific cells you used and say the table was
reconstructed from positions.

## Outputs per table

```
parsed/tables/T01.md     header + caption + locator + Markdown body
parsed/tables/T01.html   <table> with <thead>, caption, data-page, rowspan/colspan
parsed/tables/T01.csv    bare grid, comma separated
parsed/tables/T01.json   id, pages, bbox, rows, cols, header_rows, caption, grid,
                         source, quality  (bbox = provenance for every cell)
parsed/tables/index.md   all tables inline, for a quick read
```

## Using a table in an answer

```bash
python3 scripts/answer.py query --out /app/output --q "BLEU 27.3 WMT 2014" --kind table --text
```

Cite as `[p8 T03]` (the table id is in `evidence/index.json` like any paragraph), and
in the quote field put the exact cell text, e.g. `"36.6"`. The verifier searches the
table's caption + Markdown rendering, so a cell value that really is in the table
will verify; a value you computed or remembered will not.
