# Scanned PDFs and the OCR fallback

## When OCR runs

A page goes to OCR when its text layer yields fewer than `--ocr-threshold`
characters (default 60) **and** the extraction is not merely a figure-only page.
The decision is per page, so a partially scanned paper (born-digital body, scanned
appendix) is handled correctly.

Trigger conditions in `pipeline._needs_ocr`:

```
char_count < threshold
and not (char_count >= 40 and char_count / (page_w * page_h) > 4e-4)
```

## The chain

```
render (pymupdf.get_pixmap | pdftoppm -r DPI)
  → prepare (grayscale → upscale if min side < 900px → autocontrast → Otsu binarise)
  → run_ocr (tesseract CLI ↔ pytesseract ↔ easyocr ↔ paddleocr)
  → postprocess (drop isolated noise tokens with conf < 70)
  → words_to_lines (cluster words into lines in PDF points)
  → installed as the page's text layer
```

From that point the page is indistinguishable from a text page: columns, reading
order, headings and tables all run on it.

## Engine probing

| engine | availability test | notes |
|---|---|---|
| `tesseract` CLI | `shutil.which("tesseract")` | preferred: `--psm 3` then `1`, `6`, then `eng`; reads `tsv` output for word boxes + confidence |
| `pytesseract` | import | used through the same CLI |
| `easyocr` | import | GPU disabled, `paragraph=False` |
| `paddleocr` | import | `use_angle_cls=True`, lang `ch` |

`tesseract --list-langs` chooses the language string: `chi_sim+eng` when both exist
and `--cjk` was passed, else `chi_tra+eng`, `jpn+eng`, `eng`.

## Image preprocessing details

- **Grayscale** first: colour scans add noise to the threshold.
- **Upscale** to ≥900 px on the short side (max 3×) — tesseract's LSTM is trained
  around 300 DPI; 150 DPI faxes systematically drop `,` and `.`.
- **autocontrast(cutoff=1)** removes the grey cast of photocopied pages.
- **Otsu binarisation** computed on the actual histogram (numpy), not a fixed 128;
  scans of yellowed paper otherwise lose the whole left margin.
- **Deskew** exists (`deskew_angle`, ±3° in 0.5° steps by maximising the variance of
  the horizontal ink projection) but is not in the default path: the extra passes
  cost more than they gain on the pages this skill usually meets. Call it from
  `ocr.deskew_angle(png)` if a page is visibly skewed.

## Confidence handling

Each OCR page records `ocr: {engine, words, langs, mean_conf, dpi, image}` on the
page object, and `qa_report.json` reports the mean confidence:

| mean confidence | meaning | what to do |
|---|---|---|
| ≥ 80 | clean scan | treat like a text layer |
| 70–80 | usable | spot-check numbers |
| 55–70 | degraded | verify every quoted number against the page image |
| < 55 | poor | quote qualitatively; mark numeric answers uncertain |

The check `ocr_quality` turns to `warn` below 70 and is tagged `severity: high`
below 55. That warning is copied into `result.json.uncertainty` by `parse_case.py`.

## What OCR does not do

- It does not repair words using a dictionary. A wrong word is left wrong and is
  visible as such; a silently "corrected" word is worse because it cannot be
  detected afterwards.
- It does not reflow a skewed or warped page beyond the binarisation above.
- It does not read figures, charts or chemical structures.
- It does not correct column order beyond the normal layout pipeline — if OCR reads
  a two-column scan column-interleaved, the gutter detection usually still recovers
  the columns from word boxes, but verify with `answer.py page --n N`.

## Manual recovery recipe

When OCR is poor on a page that matters:

```bash
# 1. render big
python3 - <<'PY'
import pymupdf
d = pymupdf.open("/input/paper.pdf")
d[6].get_pixmap(dpi=400).save("/app/output/work/p7-hi.png")
PY
# 2. crop the region you need with any image tool, then read the crop yourself
```

Reading a high-resolution crop and quoting `[p7 p7b014]` is legitimate — the locator
is still the parser's, and the quote is yours. Reading a low-confidence OCR string
and asserting it as fact is not.
