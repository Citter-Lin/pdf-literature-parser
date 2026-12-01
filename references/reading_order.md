# Reading order: how the parser decides what comes next

## Why geometry, not reader blocks

Every available PDF reader hands back a different block segmentation:

| reader | what a "block" is | consequence |
|---|---|---|
| MuPDF (`pymupdf`) | a paragraph-ish cluster, sometimes a whole column | order depends on the writer's object graph |
| pdfminer (`pdfplumber`) | an LTTextGroup produced by heuristics | different heuristics, different groups |
| poppler (`pdftotext -bbox-layout`) | poppler's own flow/block/line analysis | a third segmentation |

None of them matches paragraph boundaries in a research paper, and none of them is
right about two-column order in every case. So the parser throws the block
structure away and keeps only **text lines**: a string, a box, and typographic
attributes. Blocks are then rebuilt from line geometry. That is why
`parsed/document.md` and `parsed/blocks.jsonl` have the same shape whichever
backend produced the text, and why a backend swap does not change the reading order.

## Step 1 — furniture

For each page, two bands are considered: the top `7.5%` and bottom `7.5%` of the
**page box** (not of the text extent — using the text extent makes a page whose text
stops early mark half its body as footer, which is a real failure mode the parser
was fixed for).

A line in a band becomes furniture when:

- it is a bare page number (`12`, `iv`, `Page 3 of 12`, `3/12`), or
- its digit-normalised form (`\d+ → #`, punctuation removed) repeats in the same
  band on `max(3, 35% of pages)` pages (or on `max(2, pages)` pages for short
  documents) and the line is at most 120 characters, or
- its direction vector is genuinely rotated: `|dy| > 0.2` or `dx < 0.7`.

Furniture is **not deleted**: it is written to `parsed/furniture.json` with page,
role, text and bbox. A reviewer can therefore check that a running head was
excluded rather than lost.

### Rotated pages

Some PDFs place a landscape appendix page without setting `/Rotate`. MuPDF then
reports `dir ≈ (0, ±1)` for every line on that page. Dropping them as "sidebars"
deletes whole appendix pages, so when a majority (>50%) of a page's lines are
rotated the page is **transposed back to upright**:

```
(x, y)  ->  (y, W - x)          with page box (W, H) -> (H, W)
```

A genuine marginal stamp is a minority on its page and stays furniture.

## Step 2 — gutter detection

Union coverage of all line boxes is the obvious way to find gutters and it fails
immediately: one full-width title or figure banner paints the gutter solid and the
page looks single-column. The parser therefore:

1. keeps only **narrow** lines (`width < 0.75 × content_width`, at least 8 chars);
2. paints their x-coverage at 1 pt resolution;
3. takes each interior zero-run wider than `max(6pt, 1.4% of page width)` as a
   gutter candidate, requiring at least 3 narrow lines on each side;
4. merges adjacent candidates and keeps at most 3;
5. **scores the split** — the fraction of all lines that either sit inside one band
   (±4 pt) or cross every gutter. Gutters are dropped one at a time from the right
   while the score stays below 0.62, and the whole split is refused (single column)
   below 0.55.

Step 5 is the guard against the opposite failure: a page of centred headings and
short lines produces spurious empty columns. A page only becomes multi-column when
the split actually explains the lines.

## Step 3 — bands

Full-width lines (`col == "span"`) are sorted by `y0` and merged into horizontal
**bands** when they touch (`next.y0 <= band.y1 + 1.5`). Bands plus the flow regions
between them give an ordered list of segments:

```
[flow 0]  →  [band 0]  →  [flow 1]  →  [band 1]  →  [flow last]
```

Each line is assigned to the segment containing its vertical **centre**. Within a
flow segment lines are ordered by `(column, y0, x0)`; a band is ordered by
`(y0, x0)`. The final sort key is

```
(segment_index, column_rank, round(y0, 1), x0)
```

with `column_rank = -1` for spanning lines.

This is the rule that makes a two-column paper read `left 1…n, right 1…n` per band
instead of `left1, right1, left2, right2…`, while still reading the Abstract (a
band) before both columns and the full-width figure caption in place.

## Step 4 — paragraphs

Lines are merged into paragraphs unless one of these holds:

| condition | why |
|---|---|
| page, column or segment changes | a new flow starts |
| either line is a display-maths line | equations are never joined to prose |
| `y0` goes **up** by more than 1 pt | out-of-order line |
| vertical gap > `0.62 × font size` | paragraph break |
| font size changes by > 0.9 pt | heading/caption boundary |
| the new line is bold and the old one is not | heading boundary |
| previous line ends with `. ! ? : ;` **and** the new line is indented by > 1.1 em | new paragraph |
| the new line starts with a bullet/number marker | list item |
| previous line is short (< 60% of the paragraph's typical width) and the gap > 0.35 em | last line of a paragraph |

Joining removes end-of-line hyphenation (`dehyphenate`), except for genuine
compounds (`well-`, `self-`, `non-`, …) and for all-caps runs where the hyphen is a
real break inside a word (`LAN-` + `GUAGE` → `LANGUAGE`).

Cross-page continuation is recorded, not merged: when the next page starts in the
same column, the previous paragraph does not end with terminal punctuation and the
new paragraph starts lowercase, the new paragraph gets
`continues_from: {page, bbox}`.

## Verifying the order yourself

```bash
python3 scripts/answer.py page --out /app/output --n 5
```

prints the units of page 5 in the order the parser settled on, with column and role.
Compare against the rendered page if a block looks wrong:

```bash
python3 -c "import pymupdf; pymupdf.open('paper.pdf')[4].get_pixmap(dpi=110).save('/tmp/p5.png')"
```

`qa_report.json → checks[column_integrity]` counts single-column paragraphs that
straddle a gutter; anything above zero means the column split for that page is
suspect and the affected quotes should be verified by eye.
