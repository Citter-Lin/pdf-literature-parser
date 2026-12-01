"""OCR fallback for PDFs whose pages carry no usable text layer.

The evaluation image is documented to ship an OCR tool, but *how* it ships
(``tesseract`` binary, ``pytesseract`` binding, ``paddleocr``, ...) is not fixed,
so this module probes several engines and normalises all of them to the same
word-box structure that the poppler backend produces.  After that point the
layout, reading-order and table code cannot tell OCR output from native text --
which is the point: a scanned paper gets columns and tables too.

Preprocessing (grayscale -> upscale -> Otsu binarise -> deskew) runs only when
Pillow is importable, and every step is optional.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from typing import Any

from .util import Log, squash

# --------------------------------------------------------------------------- #
# engine probing
# --------------------------------------------------------------------------- #

def tesseract_langs() -> list[str]:
    if not shutil.which("tesseract"):
        return []
    try:
        p = subprocess.run(["tesseract", "--list-langs"], capture_output=True, timeout=30)
        raw = (p.stdout or b"") + (p.stderr or b"")
        langs = [ln.strip() for ln in raw.decode("utf-8", "replace").splitlines()
                 if ln.strip() and len(ln.strip()) <= 12 and " " not in ln.strip()]
        return [l for l in langs if l != "List" and not l.startswith("available")]
    except Exception:
        return []


def probe(log: Log) -> dict[str, Any]:
    info = {"tesseract": bool(shutil.which("tesseract")),
            "pytesseract": False, "easyocr": False, "paddleocr": False,
            "pil": False, "numpy": False, "langs": []}
    for mod, key in (("pytesseract", "pytesseract"), ("easyocr", "easyocr"),
                     ("paddleocr", "paddleocr"), ("PIL", "pil"), ("numpy", "numpy")):
        try:
            __import__(mod)
            info[key] = True
        except Exception:
            pass
    if info["tesseract"]:
        info["langs"] = tesseract_langs()
    engines = []
    if info["tesseract"]:
        engines.append("tesseract-cli")
    if info["pytesseract"] and info["tesseract"]:
        engines.append("pytesseract")
    if info["easyocr"]:
        engines.append("easyocr")
    if info["paddleocr"]:
        engines.append("paddleocr")
    info["engines"] = engines
    log.info("ocr_probe", "ocr engines available: " + (", ".join(engines) or "none"),
             langs=info["langs"])
    return info


def pick_langs(available: list[str], want_cjk: bool) -> str:
    """Choose a tesseract language string from what the image actually has."""
    if not available:
        return "eng"
    have = set(available)
    if want_cjk:
        for combo in (("chi_sim", "eng"), ("chi_tra", "eng"), ("chi_sim",),
                      ("jpn", "eng"), ("eng",)):
            if all(c in have for c in combo):
                return "+".join(combo)
    return "eng" if "eng" in have else available[0]


# --------------------------------------------------------------------------- #
# image preparation
# --------------------------------------------------------------------------- #

def prepare(png_path: str, want_binary: bool = True) -> str:
    """Grayscale / upscale / autocontrast / Otsu binarise. Returns a path."""
    try:
        from PIL import Image, ImageOps
    except Exception:
        return png_path
    try:
        im = Image.open(png_path)
        im = im.convert("L")
        w, h = im.size
        if min(w, h) < 900:                      # low-resolution scan -> upscale
            scale = min(3.0, 1100.0 / max(1, min(w, h)))
            im = im.resize((int(w * scale), int(h * scale)), Image.LANCZOS)
        im = ImageOps.autocontrast(im, cutoff=1)
        if want_binary:
            im = _otsu(im)
        out = png_path.rsplit(".", 1)[0] + "-prep.png"
        im.save(out)
        return out
    except Exception:
        return png_path


def _otsu(im):
    try:
        import numpy as np
        from PIL import Image
        a = np.asarray(im, dtype=np.uint8)
        hist, _ = np.histogram(a, bins=256, range=(0, 256))
        total = a.size
        sum_all = float((np.arange(256) * hist).sum())
        sum_b = 0.0
        w_b = 0
        best, thr = -1.0, 128
        for t in range(256):
            w_b += int(hist[t])
            if w_b == 0:
                continue
            w_f = total - w_b
            if w_f == 0:
                break
            sum_b += t * hist[t]
            m_b = sum_b / w_b
            m_f = (sum_all - sum_b) / w_f
            var = w_b * w_f * (m_b - m_f) ** 2
            if var > best:
                best, thr = var, t
        b = (a > thr) * 255
        return Image.fromarray(b.astype("uint8"))
    except Exception:
        return im


def deskew_angle(png_path: str) -> float:
    """Estimate skew from the variance of horizontal ink projection."""
    try:
        import numpy as np
        from PIL import Image
    except Exception:
        return 0.0
    try:
        im = Image.open(png_path).convert("L")
        im.thumbnail((900, 1200))
        a = np.asarray(im, dtype=np.float32)
        ink = (a < 128).astype(np.float32)
        best_angle, best_score = 0.0, -1.0
        for ang in [x * 0.5 for x in range(-6, 7)]:
            if ang == 0.0:
                rot = ink
            else:
                rot = _rotate(ink, ang)
            prof = rot.sum(axis=1)
            score = float(np.var(prof))
            if score > best_score:
                best_score, best_angle = score, ang
        return best_angle
    except Exception:
        return 0.0


def _rotate(arr, deg):
    import numpy as np
    from PIL import Image
    im = Image.fromarray((arr * 255).astype("uint8"))
    im = im.rotate(deg, resample=Image.BILINEAR, expand=False, fillcolor=0)
    return (np.asarray(im, dtype=np.float32) > 100).astype(np.float32)


# --------------------------------------------------------------------------- #
# OCR execution
# --------------------------------------------------------------------------- #

def run_ocr(png_path: str, langs: str, log: Log, psm: int = 3,
            engine_info: dict | None = None) -> list[dict]:
    """Return word boxes: [{"text","bbox","conf"}] in *image pixel* space."""
    info = engine_info or probe(log)
    words = _tesseract_cli(png_path, langs, psm, log)
    if not words and "easyocr" in info.get("engines", []):
        words = _easyocr(png_path, langs, log)
    if not words and "paddleocr" in info.get("engines", []):
        words = _paddleocr(png_path, log)
    return words


def _tesseract_cli(png: str, langs: str, psm: int, log: Log) -> list[dict]:
    if not shutil.which("tesseract"):
        return []
    base = png.rsplit(".", 1)[0]
    attempts = [(psm, langs), (1, langs), (6, langs), (3, "eng")]
    for p, lg in attempts:
        try:
            cmd = ["tesseract", png, base + f"-ocr{p}", "-l", lg,
                   "--psm", str(p), "tsv"]
            r = subprocess.run(cmd, capture_output=True, timeout=300)
            if r.returncode != 0:
                continue
            tsv = (r.stdout or b"").decode("utf-8", "replace")
            if not tsv.strip():
                cand = base + f"-ocr{p}.tsv"
                if os.path.exists(cand):
                    with open(cand, "r", encoding="utf-8", errors="replace") as fh:
                        tsv = fh.read()
            words = _parse_tsv(tsv)
            if words:
                log.info("ocr_engine", f"tesseract psm={p} lang={lg}",
                         words=len(words))
                return words
        except Exception as exc:
            log.warn("ocr_engine_failed", f"tesseract psm={p}: {exc}")
    return []


def _parse_tsv(tsv: str) -> list[dict]:
    out = []
    lines = tsv.splitlines()
    if not lines:
        return out
    header = lines[0].split("\t")
    idx = {name: i for i, name in enumerate(header)}
    need = {"left", "top", "width", "height", "text"}
    if not need.issubset(idx):
        return out
    for ln in lines[1:]:
        parts = ln.split("\t")
        if len(parts) <= idx["text"]:
            continue
        txt = parts[idx["text"]].strip()
        if not txt:
            continue
        try:
            conf = float(parts[idx.get("conf", -1)]) if idx.get("conf") is not None else 100.0
        except Exception:
            conf = 100.0
        if conf < 0:
            conf = 0.0
        try:
            x = float(parts[idx["left"]]); y = float(parts[idx["top"]])
            w = float(parts[idx["width"]]); h = float(parts[idx["height"]])
        except Exception:
            continue
        if w <= 0 or h <= 0:
            continue
        out.append({"text": txt, "bbox": [x, y, x + w, y + h], "conf": conf})
    return out


def _easyocr(png: str, langs: str, log: Log) -> list[dict]:
    try:
        import easyocr
    except Exception:
        return []
    try:
        codes = {"chi_sim": "ch_sim", "chi_tra": "ch_tra", "eng": "en"}
        lg = [codes.get(p, "en") for p in langs.split("+")]
        reader = easyocr.Reader(lg, gpu=False, verbose=False)
        res = reader.readtext(png, detail=1, paragraph=False)
        out = []
        for box, txt, conf in res:
            xs = [p[0] for p in box]; ys = [p[1] for p in box]
            out.append({"text": txt, "bbox": [min(xs), min(ys), max(xs), max(ys)],
                        "conf": float(conf) * 100.0})
        log.info("ocr_engine", "easyocr", words=len(out))
        return out
    except Exception as exc:
        log.warn("ocr_engine_failed", f"easyocr: {exc}")
        return []


def _paddleocr(png: str, log: Log) -> list[dict]:
    try:
        from paddleocr import PaddleOCR
    except Exception:
        return []
    try:
        ocr = PaddleOCR(use_angle_cls=True, lang="ch", show_log=False)
        res = ocr.ocr(png, cls=True)
        out = []
        for page in (res or []):
            for box, (txt, conf) in (page or []):
                xs = [p[0] for p in box]; ys = [p[1] for p in box]
                out.append({"text": txt, "bbox": [min(xs), min(ys), max(xs), max(ys)],
                            "conf": float(conf) * 100.0})
        log.info("ocr_engine", "paddleocr", words=len(out))
        return out
    except Exception as exc:
        log.warn("ocr_engine_failed", f"paddleocr: {exc}")
        return []


# --------------------------------------------------------------------------- #
# post-processing
# --------------------------------------------------------------------------- #

_CONFUSION = [
    (re.compile(r"^[|lI1]$"), ""),
    (re.compile(r"^[\u00b7\u2022\u2023\u25aa]+$"), ""),
    (re.compile(r"^[~\-_=]+$"), ""),
]

MATH_FIX = [
    (re.compile(r"(?<=\d)[Oo](?=\d)"), "0"),
    (re.compile(r"(?<=[a-z])[|](?=[a-z])"), "l"),
    (re.compile(r"rn(?=[a-z])"), "m"),
    (re.compile(r"\u2018(?=\w)"), "'"),
    (re.compile(r"(?<=\w)\u2019(?=\w)"), "'"),
]


def postprocess(words: list[dict], log: Log) -> list[dict]:
    out = []
    dropped = 0
    for w in words:
        t = w["text"]
        if any(p.match(t) for p, _ in _CONFUSION) and w.get("conf", 100) < 70:
            dropped += 1
            continue
        out.append(w)
    if dropped:
        log.info("ocr_cleanup", f"dropped {dropped} noise tokens")
    return out


def words_to_lines(words: list[dict], scale: float = 1.0, offset: tuple[float, float] = (0, 0)
                   ) -> list[dict]:
    """Cluster OCR words into lines (and then into blocks) in PDF point space."""
    if not words:
        return []
    ox, oy = float(offset[0]), float(offset[1])
    items = []
    for w in words:
        b = [w["bbox"][0] * scale + ox, w["bbox"][1] * scale + oy,
             w["bbox"][2] * scale + ox, w["bbox"][3] * scale + oy]
        items.append({"text": w["text"], "bbox": b, "conf": w.get("conf", 100.0),
                      "h": max(1.0, b[3] - b[1])})
    items.sort(key=lambda w: (w["bbox"][1], w["bbox"][0]))
    heights = sorted(w["h"] for w in items)
    med_h = heights[len(heights) // 2] if heights else 10.0
    lines: list[list[dict]] = []
    for w in items:
        placed = False
        for grp in reversed(lines[-3:]):
            ref = grp[0]
            if abs((w["bbox"][1] + w["bbox"][3]) / 2 - (ref["bbox"][1] + ref["bbox"][3]) / 2) < med_h * 0.55:
                grp.append(w)
                placed = True
                break
        if not placed:
            lines.append([w])
    out = []
    for grp in lines:
        grp.sort(key=lambda w: w["bbox"][0])
        text = ""
        prev_end = None
        for w in grp:
            if prev_end is not None and w["bbox"][0] - prev_end > med_h * 0.22:
                text += " "
            text += w["text"]
            prev_end = w["bbox"][2]
        bb = [min(w["bbox"][0] for w in grp), min(w["bbox"][1] for w in grp),
              max(w["bbox"][2] for w in grp), max(w["bbox"][3] for w in grp)]
        conf = sum(w["conf"] for w in grp) / len(grp)
        size = max(6.0, (bb[3] - bb[1]) * 0.72)
        out.append({"text": squash(text), "bbox": bb, "size": round(size, 2),
                    "conf": round(conf, 1), "words": grp,
                    "n_chars": len(squash(text))})
    return out
