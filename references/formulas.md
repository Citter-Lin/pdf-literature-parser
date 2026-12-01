# Formulas, super/subscripts and special symbols

## What "faithful" means here

The task is structural fidelity, not mathematical understanding. The parser must
make sure that

- `d_model` does not become `dmodel` or `d model`,
- `x^2` does not become `x2`,
- `α`, `β`, `∑`, `∫`, `≈`, `≤`, `∂`, `∇`, `−` (U+2212) survive as themselves,
- `(12)` stays attached to formula 12,
- nothing is silently "repaired".

## Super/subscript decision

Span size alone is not enough — a paper may typeset a subscript at 0.9 em, or a
bold heading at 0.8 em. The parser therefore uses **baselines**:

```
base_size = max(span sizes in the line)
base_y    = baseline (span origin y) of a span whose size == base_size
offset    = span_baseline - base_y
kind      = "base" if span_size >= 0.93 * base_size
            "sup"  if offset <= -0.06 * base_size
            "sub"  if offset >= +0.06 * base_size
            "base" otherwise
```

`span origin` comes from MuPDF's `origin` field. Backends that do not report it
(poppler, OCR) fall back to the span's bottom edge, which is a slightly worse but
still monotone proxy.

Adjacent spans of the same kind are **merged before marking**, because MuPDF splits
one subscript such as `pos,2i` into several spans; marking each one separately gives
`_{pos,}_{2i}` instead of `_{pos,2i}`. Merge condition: same kind and
`x0 - previous.x1 < 0.7 × base_size`.

Output syntax is the usual plain-text maths convention:

| source | output |
|---|---|
| `d` + subscript `model` | `d_{model}` |
| `10` + superscript `−9` | `10^{−9}` |
| `PE` + sub `(pos,2i)` + `= sin(pos/10000` + sup `2i/d` | `PE_{(pos,2i)} = sin(pos/10000^{2i/d})` |

**Flattening caveat:** a nested offset (`10000^{2i/d_model}`) is flattened to
`10000^{2i/dmodel}` — the inner subscript marker is dropped because the group is
already inside a superscript group. This is documented in `limits` in `result.json`.

## Display formulas

A line is marked as display maths when, inside its column:

- it ends with a formula number — `(12)`, `(3.4)`, `(7a)` — and carries at least one
  maths character and at most 8 words, **or**
- it is centred within 13% of the column width, is at most 110 characters, is
  narrower than 94% of the column, carries at least 2 maths characters plus one of
  `= ≈ ∝ ≃ ≅ → ⇒`, and has at most 9 words.

The width and length guards exist because prose that mentions `p = 0.05` in the
middle of a justified paragraph is centred-looking under some layouts. A false
formula in the list is worse than a missed one, since it steals a paragraph.

Equation numbers are typed as a separate run at the column's right edge, so they
arrive as their own paragraph. `attach_equation_numbers` merges a paragraph whose
entire text is `(n)` into the nearest maths paragraph on the same page within
`max(16pt, 1.6 × font size)` vertically, and marks the number paragraph consumed so
it does not appear as a stray line in the body.

## Greek and special characters

- Preserved as Unicode. `α β γ δ ε θ λ μ π σ τ φ ψ ω Δ Θ Λ Σ Φ Ψ Ω` are never mapped
  to their ASCII names.
- U+2212 MINUS is preserved (not turned into `-`), because in `10^{−9}` the
  difference is visible in the exponent.
- True ligatures are expanded (`ﬁ ﬂ ﬀ ﬃ ﬄ` → `fi fl ff ffi ffl`); the source PDF
  encodes them as single glyphs and a text search would otherwise miss them.
- U+00AD SOFT HYPHEN, U+200B ZERO WIDTH SPACE, U+FEFF BOM, U+200E/200F direction
  marks are removed (they are invisible and break matching).
- Non-breaking spaces (U+00A0, U+2007, U+202F, U+2009) become normal spaces.
- **Private-use glyphs** (`U+E000–U+F8FF`, planes 15/16) are replaced by `U+FFFD`
  and the block is flagged `bad_glyph: true`. This is the honest behaviour: an
  unmapped CID tells you the font's encoding is broken and the character cannot be
  recovered from the text layer. `qa_report.json → checks[glyph_fidelity]` counts
  them and lists the paragraph ids. Never "fix" such a character by guessing.

## When a formula is unreadable

Multi-line derivation blocks, matrices and cases are extracted as consecutive
paragraphs, one per visual line, each with `^{}`/`_{}` markers. They are not
re-assembled into a single expression. If you need the whole derivation, quote each
line with its own locator; do not claim a reconstruction you did not do.
