"""Small shared helpers: geometry, text hygiene, unicode fidelity, logging."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import unicodedata
from typing import Any, Iterable, Sequence

VERSION = "1.3.0"
SCHEMA = "pdfharness/1.3"

# --------------------------------------------------------------------------- #
# geometry
# --------------------------------------------------------------------------- #
BBox = Sequence[float]  # (x0, y0, x1, y1) in PDF points, origin top-left


def bbox_union(a: BBox, b: BBox) -> tuple[float, float, float, float]:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def bbox_area(b: BBox) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def bbox_inter(a: BBox, b: BBox) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return w * h if w > 0 and h > 0 else 0.0


def bbox_iou(a: BBox, b: BBox) -> float:
    inter = bbox_inter(a, b)
    if inter <= 0:
        return 0.0
    return inter / max(1e-9, bbox_area(a) + bbox_area(b) - inter)


def cx(b: BBox) -> float:
    return (b[0] + b[2]) / 2.0


def cy(b: BBox) -> float:
    return (b[1] + b[3]) / 2.0


def rnd(v: float) -> float:
    return round(float(v), 2)


def bbox_out(b: BBox) -> list[float]:
    return [rnd(b[0]), rnd(b[1]), rnd(b[2]), rnd(b[3])]


def overlap_1d(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


# --------------------------------------------------------------------------- #
# text hygiene
# --------------------------------------------------------------------------- #
_LIGATURES = {
    "\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi",
    "\ufb04": "ffl", "\ufb05": "st", "\ufb06": "st",
    "\u00a0": " ", "\u2007": " ", "\u202f": " ", "\u2009": " ",
    "\u200b": "", "\ufeff": "", "\u00ad": "", "\u200e": "", "\u200f": "",
    "\u2010": "-", "\u2011": "-", "\u2212": "\u2212",  # keep true minus
    "\u02d7": "\u2212", "\u2013": "\u2013", "\u2014": "\u2014",
    "\u02dd": '"', "\u2033": '"', "\u2032": "'",
    "\ufb8a": "\u2192",
}

# Characters that survive extraction but belong to the private-use area or to
# the "unknown glyph" ranges of common font encodings. They are replaced by the
# replacement char and flagged, never guessed.
_BAD_GLYPH_RANGES = (
    (0xE000, 0xF8FF),    # private use
    (0xF0000, 0xFFFFD),  # private use plane 15
    (0x100000, 0x10FFFD),
)

_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")


def clean_text(s: str) -> tuple[str, bool]:
    """Normalise a raw span string. Returns (text, had_bad_glyph)."""
    if not s:
        return "", False
    out = []
    bad = False
    for ch in s:
        o = ord(ch)
        if any(lo <= o <= hi for lo, hi in _BAD_GLYPH_RANGES):
            out.append("\ufffd")
            bad = True
            continue
        if ch in _LIGATURES:
            out.append(_LIGATURES[ch])
            continue
        if ch == "\u00df":
            out.append(ch)
            continue
        out.append(ch)
    t = "".join(out)
    # collapse runs of spaces but keep intentional wide gaps produced upstream
    t = re.sub(r"[ \t]{3,}", "  ", t)
    t = t.replace("\r", "")
    if "\ufffd" in t:
        bad = True
    return t, bad


def is_cjk(s: str) -> bool:
    return bool(_CJK_RE.search(s or ""))


def squash(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip()


def norm_key(s: str) -> str:
    """Aggressive normalisation used only for duplicate / furniture matching."""
    t = squash(s).lower()
    t = re.sub(r"\d+", "#", t)
    t = re.sub(r"[^a-z#\u4e00-\u9fff ]+", "", t)
    return re.sub(r"\s+", " ", t).strip()


def dehyphenate(prev: str, nxt: str) -> str:
    """Join two lines, removing a trailing hyphen only when it is a real break."""
    a = prev.rstrip()
    b = nxt.lstrip()
    if not a:
        return b
    if not b:
        return a
    if a.endswith("-") or a.endswith("\u2010"):
        stem = a[:-1]
        tail = stem.rsplit(" ", 1)[-1]
        # ALL-CAPS headings (RUNNING TITLE, "LAN-") are hyphenated mid-word
        if tail.isupper() and len(tail) >= 2 or b[:1].isupper() and a.rsplit(" ", 1)[-1].isupper():
            return stem.replace("\u2010", "-") + b
        # "well-known" is (mostly) an adjective pair -> keep the hyphen
        if re.search(r"\b(well|self|high|low|long|short|state|real|end|non|multi|"
                     r"two|three|one|zero|large|small|open|pre|post|co|re)$",
                     tail, re.I):
            return a + b
        if b[:1].islower():
            return stem.replace("\u2010", "-") + b
        return a + b
    if a.endswith("\u2013") and b[:1].islower():
        return a[:-1] + b
    return a + " " + b


_HYPHEN_END = re.compile(r"[-\u2010]\s*$")


def needs_space(prev_char: str, next_char: str) -> bool:
    if not prev_char or not next_char:
        return False
    if prev_char.isspace() or next_char.isspace():
        return False
    if is_cjk(prev_char) or is_cjk(next_char):
        return False
    if next_char in ",.;:!?)]}%'\u2019\u201d":
        return False
    if prev_char in "([{\u201c\u2018/":
        return False
    return True


# --------------------------------------------------------------------------- #
# misc
# --------------------------------------------------------------------------- #
def sha256_file(path: str, limit: int | None = None) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
            if limit:
                limit -= len(chunk)
                if limit <= 0:
                    break
    return h.hexdigest()


def write_json(path: str, obj: Any) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def read_json(path: str, default: Any = None) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def write_text(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text if text.endswith("\n") else text + "\n")


def median(vals: Iterable[float], default: float = 0.0) -> float:
    v = sorted(float(x) for x in vals)
    if not v:
        return default
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2.0


def percentile(vals: Iterable[float], q: float, default: float = 0.0) -> float:
    v = sorted(float(x) for x in vals)
    if not v:
        return default
    i = min(len(v) - 1, max(0, int(math.floor(q * (len(v) - 1)))))
    return v[i]


def mode_of(vals: Iterable[float], tol: float = 0.6) -> float:
    """Densest value within ``tol`` (used for body font size / column pitch)."""
    v = sorted(float(x) for x in vals)
    if not v:
        return 0.0
    best, best_n = v[0], 0
    j = 0
    for i in range(len(v)):
        while j < len(v) and v[j] - v[i] <= tol:
            j += 1
        if j - i > best_n:
            best_n, best = j - i, v[i]
    return best


class Log:
    """Collects warnings so that every run can explain itself afterwards."""

    def __init__(self) -> None:
        self.entries: list[dict[str, Any]] = []
        self.t0 = None

    def warn(self, code: str, msg: str, **extra: Any) -> None:
        self.entries.append({"level": "warn", "code": code, "msg": msg, **extra})

    def info(self, code: str, msg: str, **extra: Any) -> None:
        self.entries.append({"level": "info", "code": code, "msg": msg, **extra})

    def error(self, code: str, msg: str, **extra: Any) -> None:
        self.entries.append({"level": "error", "code": code, "msg": msg, **extra})

    def has_errors(self) -> bool:
        return any(e["level"] == "error" for e in self.entries)
