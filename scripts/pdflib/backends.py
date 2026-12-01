"""Backend abstraction over the PDF readers that may exist on the target image.

Order of preference (first one that imports *and* opens the file wins):

1. ``pymupdf``  (a.k.a. ``fitz``) -- char/span level boxes, fonts, drawings,
   embedded images and a built-in table finder. Best fidelity.
2. ``pdfplumber`` -- pdfminer based, good char boxes, weaker on drawings.
3. ``pdftotext -bbox-layout`` (poppler) -- word level boxes in XHTML. This is
   the backend the pinned image is documented to ship, so it must be complete.
4. ``pdftotext -layout`` -- plain text, layout preserved by whitespace only.

Every page object returned here has the same shape whatever the backend is, so
the layout / structure / table layers never branch on the reader.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from typing import Any

from .util import Log, clean_text, rnd

# --------------------------------------------------------------------------- #
# page / block factories
# --------------------------------------------------------------------------- #


def _span(text: str, bbox, size: float, font: str = "", flags: int = 0,
          origin_y: float | None = None) -> dict:
    t, bad = clean_text(text)
    return {
        "text": t, "bbox": [rnd(v) for v in bbox], "size": round(float(size), 2),
        "font": font, "flags": int(flags), "bad_glyph": bad,
        # baseline in PDF points; used to decide super/sub-script reliably
        "origin_y": round(float(origin_y), 2) if origin_y is not None
        else round(float(bbox[3]), 2),
    }


def _line(bbox, spans: list[dict], direction=(1, 0)) -> dict:
    x0 = min((s["bbox"][0] for s in spans), default=bbox[0])
    y0 = min((s["bbox"][1] for s in spans), default=bbox[1])
    x1 = max((s["bbox"][2] for s in spans), default=bbox[2])
    y1 = max((s["bbox"][3] for s in spans), default=bbox[3])
    return {"bbox": [rnd(x0), rnd(y0), rnd(x1), rnd(y1)], "dir": list(direction),
            "spans": spans}


def new_page(index: int, w: float, h: float, source: str) -> dict:
    return {
        "index": index, "w": round(w, 2), "h": round(h, 2), "rotation": 0,
        "source": source, "blocks": [], "images": [], "drawings": [],
        "char_count": 0, "raw_text": "", "ocr": None, "warnings": [],
    }


def page_bbox(page: dict) -> list[float]:
    return [0.0, 0.0, page["w"], page["h"]]


# --------------------------------------------------------------------------- #
# backend probing
# --------------------------------------------------------------------------- #

def _run(cmd: list[str], timeout: int = 180) -> tuple[int, bytes, bytes]:
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except FileNotFoundError:
        return 127, b"", b"not found"
    except subprocess.TimeoutExpired:
        return 124, b"", b"timeout"
    except Exception as exc:  # pragma: no cover
        return 1, b"", str(exc).encode()


def _have(binary: str) -> bool:
    return shutil.which(binary) is not None


def available_backends() -> dict[str, bool]:
    avail = {}
    for mod in ("pymupdf", "fitz", "pdfplumber"):
        try:
            __import__(mod)
            avail[mod] = True
        except Exception:
            avail[mod] = False
    for binary in ("pdftotext", "pdftoppm", "pdfinfo", "tesseract", "qpdf"):
        avail[binary] = _have(binary)
    try:
        import PIL  # noqa: F401
        avail["pillow"] = True
    except Exception:
        avail["pillow"] = False
    try:
        import numpy  # noqa: F401
        avail["numpy"] = True
    except Exception:
        avail["numpy"] = False
    return avail


# --------------------------------------------------------------------------- #
# PDF-level document wrapper
# --------------------------------------------------------------------------- #

class PdfDoc:
    """Uniform handle on an opened PDF, whichever library is in use."""

    def __init__(self, path: str, log: Log, prefer: str | None = None):
        self.path = path
        self.log = log
        self.backend = ""
        self.n_pages = 0
        self.meta: dict[str, Any] = {}
        self.encrypted = False
        self._pdf = None
        self._tmp: str | None = None
        self._open(prefer)

    # -- opening ---------------------------------------------------------- #
    def _open(self, prefer: str | None) -> None:
        order = [prefer] if prefer else []
        order += ["pymupdf", "fitz", "pdfplumber", "poppler", "text"]
        seen = set()
        errors = []
        for cand in order:
            if not cand or cand in seen:
                continue
            seen.add(cand)
            try:
                if cand in ("pymupdf", "fitz"):
                    if self._open_pymupdf():
                        return
                elif cand == "pdfplumber":
                    if self._open_pdfplumber():
                        return
                elif cand in ("poppler", "text"):
                    if self._open_poppler():
                        return
            except Exception as exc:  # keep trying
                errors.append(f"{cand}: {exc}")
                self.log.warn("backend_open_failed", f"{cand} could not open the file",
                              detail=str(exc)[:300])
        self.backend = "none"
        self.meta["open_errors"] = errors
        raise RuntimeError("no usable PDF backend: " + "; ".join(errors))

    def _open_pymupdf(self) -> bool:
        try:
            import pymupdf as fitz  # PyMuPDF >= 1.24 exposes the modern name
        except Exception:
            try:
                import fitz  # type: ignore
            except Exception:
                return False
        try:
            pdf = fitz.open(self.path)
        except Exception as exc:
            msg = str(exc).lower()
            if "encrypt" in msg or "password" in msg or "cannot open" in msg:
                self.encrypted = "password" in msg or "encrypt" in msg
            return False
        if pdf.needs_pass:
            self.encrypted = True
            self._pdf = pdf
            self.backend = "pymupdf"
            self._read_meta_pymupdf(pdf)
            self.log.error("encrypted_pdf", "PDF is password protected; no text layer is readable")
            return True
        self._pdf = pdf
        self.backend = "pymupdf"
        self._read_meta_pymupdf(pdf)
        return True

    def _read_meta_pymupdf(self, pdf) -> None:
        self.n_pages = pdf.page_count
        try:
            m = pdf.metadata or {}
        except Exception:
            m = {}
        self.meta.update({
            "title": (m.get("title") or "").strip(),
            "author": (m.get("author") or "").strip(),
            "subject": (m.get("subject") or "").strip(),
            "producer": (m.get("producer") or "").strip(),
            "creator": (m.get("creator") or "").strip(),
            "creation_date": (m.get("creationDate") or "").strip(),
        })
        self.meta["producer_raw"] = self.meta.get("producer", "")
        try:
            fonts = set()
            for pno in range(min(self.n_pages, 12)):
                for f in pdf.get_page_fonts(pno):
                    if len(f) > 3 and f[3]:
                        fonts.add(f[3])
            self.meta["fonts"] = sorted(fonts)[:40]
        except Exception:
            self.meta["fonts"] = []

    def _open_pdfplumber(self) -> bool:
        try:
            import pdfplumber
        except Exception:
            return False
        try:
            pdf = pdfplumber.open(self.path)
        except Exception:
            return False
        self._pdf = pdf
        self.backend = "pdfplumber"
        self.n_pages = len(pdf.pages)
        m = getattr(pdf, "metadata", {}) or {}
        for k in ("Title", "Author", "Subject", "Producer", "Creator", "CreationDate"):
            self.meta[k.lower()] = str(m.get(k) or "").strip()
        return True

    def _open_poppler(self) -> bool:
        if not _have("pdftotext"):
            return False
        rc, out, err = _run(["pdftotext", "-bbox-layout", self.path, "-"])
        if rc != 0:
            rc2, out2, _ = _run(["pdftotext", "-layout", self.path, "-"])
            if rc2 != 0:
                low = (err or b"").decode("utf-8", "replace").lower()
                if "password" in low or "encrypt" in low:
                    self.encrypted = True
                    self.log.error("encrypted_pdf",
                                   "pdftotext refused the file (encrypted or password protected)")
                    return True
                return False
            self.backend = "text"
            self._raw_text_mode = out2.decode("utf-8", "replace")
            self._layout_src = None
            n = self._raw_text_mode.count("\f")
            self.n_pages = n if self._raw_text_mode.endswith("\f") else n + 1
            self.meta["note"] = "pdftotext -layout only; no word boxes available"
            if _have("pdfinfo"):
                _, info, _ = _run(["pdfinfo", self.path])
                for line in info.decode("utf-8", "replace").splitlines():
                    if ":" in line:
                        k, v = line.split(":", 1)
                        self.meta.setdefault(k.strip().lower(), v.strip())
            return True
        self.backend = "poppler"
        self._layout_src = out
        self._raw_text_mode = None
        try:
            root = ET.fromstring(out)
            pages = [e for e in root.iter() if e.tag.endswith("page")]
            self.n_pages = len(pages)
        except Exception:
            self.n_pages = max(1, out.count(b"<page"))
        if _have("pdfinfo"):
            _, info, _ = _run(["pdfinfo", self.path])
            for line in info.decode("utf-8", "replace").splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    self.meta.setdefault(k.strip().lower(), v.strip())
        enc = str(self.meta.get("encrypted", "")).lower()
        if enc.startswith("yes"):
            self.encrypted = True
            self.log.warn("encrypted_pdf", "pdfinfo reports the file as encrypted")
        return True

    # -- per page --------------------------------------------------------- #
    def page(self, index0: int) -> dict:
        if self.backend == "pymupdf":
            return self._page_pymupdf(index0)
        if self.backend == "pdfplumber":
            return self._page_pdfplumber(index0)
        if self.backend == "poppler":
            return self._page_poppler(index0)
        return self._page_text(index0)

    def close(self) -> None:
        try:
            if self._pdf is not None and hasattr(self._pdf, "close"):
                self._pdf.close()
        except Exception:
            pass

    # -- readers ---------------------------------------------------------- #
    def _page_pymupdf(self, index0: int) -> dict:
        pg = self._pdf[index0]
        r = pg.rect
        page = new_page(index0 + 1, r.width, r.height, "pymupdf")
        page["rotation"] = int(getattr(pg, "rotation", 0) or 0)
        try:
            d = pg.get_text("dict", sort=False)
        except Exception:
            d = {"blocks": []}
        for b in d.get("blocks", []):
            if b.get("type", 0) == 1:
                page["images"].append({
                    "bbox": [rnd(v) for v in b.get("bbox", [0, 0, 0, 0])],
                    "width": b.get("width"), "height": b.get("height"),
                    "ext": b.get("ext", ""),
                })
                continue
            lines = []
            for ln in b.get("lines", []):
                spans = []
                for sp in ln.get("spans", []):
                    txt = sp.get("text", "")
                    if not txt.strip():
                        continue
                    org = sp.get("origin")
                    oy = float(org[1]) if org is not None else None
                    spans.append(_span(txt, sp.get("bbox", (0, 0, 0, 0)),
                                       sp.get("size", 10.0), sp.get("font", ""),
                                       sp.get("flags", 0), oy))
                if spans:
                    lines.append(_line(ln.get("bbox", b.get("bbox", (0, 0, 0, 0))),
                                       spans, ln.get("dir", (1, 0))))
            if lines:
                blk = _line(b.get("bbox", (0, 0, 0, 0)), [s for l in lines for s in l["spans"]])
                blk["lines"] = lines
                blk["type"] = "text"
                page["blocks"].append(blk)
        try:
            for info in pg.get_image_info(xrefs=True):
                bb = info.get("bbox")
                if bb:
                    page["images"].append({"bbox": [rnd(v) for v in bb],
                                           "width": info.get("width"),
                                           "height": info.get("height"),
                                           "xref": info.get("xref")})
        except Exception:
            pass
        page["drawings"] = self._drawings_pymupdf(pg)
        page["char_count"] = sum(len(s["text"]) for b in page["blocks"]
                                 for l in b.get("lines", []) for s in l["spans"])
        page["raw_text"] = plain_text(page)
        return page

    def _drawings_pymupdf(self, pg) -> list[dict]:
        segs: list[dict] = []
        try:
            for dr in pg.get_drawings():
                for item in dr.get("items", []):
                    op = item[0]
                    if op == "l" and len(item) == 3:
                        p1, p2 = item[1], item[2]
                        segs.append({"x0": float(p1.x), "y0": float(p1.y),
                                     "x1": float(p2.x), "y1": float(p2.y),
                                     "w": float(dr.get("width") or 0.0)})
                    elif op == "re" and len(item) == 2:
                        rr = item[1]
                        segs.append({"x0": float(rr.x0), "y0": float(rr.y0),
                                     "x1": float(rr.x1), "y1": float(rr.y1),
                                     "w": float(dr.get("width") or 0.0), "rect": True})
        except Exception:
            pass
        return segs

    def _page_pdfplumber(self, index0: int) -> dict:
        pg = self._pdf.pages[index0]
        page = new_page(index0 + 1, float(pg.width), float(pg.height), "pdfplumber")
        chars = pg.chars or []
        if chars:
            # group chars into lines by rounded baseline, then into blocks by gap
            lines_map: dict[tuple, list[dict]] = {}
            for ch in chars:
                top = float(ch.get("top", 0.0))
                key = (round(top, 1))
                lines_map.setdefault(key, []).append(ch)
            for key in sorted(lines_map):
                chs = sorted(lines_map[key], key=lambda c: float(c.get("x0", 0.0)))
                spans = []
                buf, bxc0, bxc1 = "", None, None
                size = max((float(c.get("size", 10.0)) for c in chs), default=10.0)
                for c in chs:
                    x0, x1 = float(c.get("x0", 0.0)), float(c.get("x1", 0.0))
                    if bxc0 is None:
                        bxc0, bxc1 = x0, x1
                    if x0 - bxc1 > max(1.6, size * 0.42):
                        spans.append(_span(buf, [bxc0, chs[0].get("top", 0),
                                                 bxc1, chs[0].get("bottom", 0)],
                                           size, chs[0].get("fontname", "")))
                        buf, bxc0 = "", x0
                    buf += c.get("text", "")
                    bxc1 = x1
                if buf.strip():
                    spans.append(_span(buf, [bxc0, chs[-1].get("top", 0),
                                             bxc1, chs[-1].get("bottom", 0)],
                                       size, chs[0].get("fontname", "")))
                if spans:
                    ln = _line([0, 0, 0, 0], spans)
                    page["blocks"].append({"lines": [ln], "bbox": ln["bbox"], "type": "text"})
        for im in (pg.images or []):
            page["images"].append({"bbox": [rnd(float(im.get("x0", 0))), rnd(float(im.get("top", 0))),
                                            rnd(float(im.get("x1", 0))), rnd(float(im.get("bottom", 0)))],
                                   "width": im.get("width"), "height": im.get("height")})
        try:
            for ln in (pg.lines or []):
                page["drawings"].append({"x0": float(ln.get("x0", 0)), "y0": float(ln.get("top", 0)),
                                         "x1": float(ln.get("x1", 0)), "y1": float(ln.get("bottom", 0)),
                                         "w": float(ln.get("linewidth") or 0)})
            for rc in (pg.rects or []):
                page["drawings"].append({"x0": float(rc.get("x0", 0)), "y0": float(rc.get("top", 0)),
                                         "x1": float(rc.get("x1", 0)), "y1": float(rc.get("bottom", 0)),
                                         "w": float(rc.get("linewidth") or 0), "rect": True})
        except Exception:
            pass
        page["char_count"] = len(chars)
        page["raw_text"] = plain_text(page)
        return page

    def _page_poppler(self, index0: int) -> dict:
        pages = []
        try:
            root = ET.fromstring(self._layout_src or b"")
            pages = [e for e in root.iter() if e.tag.endswith("page")]
        except Exception:
            pages = []
        if index0 >= len(pages):
            return new_page(index0 + 1, 612, 792, "poppler-empty")
        el = pages[index0]
        w = float(el.attrib.get("width", 612))
        h = float(el.attrib.get("height", 792))
        page = new_page(index0 + 1, w, h, "poppler")
        blocks = [e for e in el.iter() if e.tag.endswith("block")]
        if not blocks:
            blocks = [el]
        for blk in blocks:
            lines = []
            for ln in blk:
                if not ln.tag.endswith("line"):
                    continue
                words = []
                for wd in ln:
                    if not wd.tag.endswith("word"):
                        continue
                    try:
                        x0 = float(wd.attrib["xMin"]); x1 = float(wd.attrib["xMax"])
                        y0 = float(wd.attrib["yMin"]); y1 = float(wd.attrib["yMax"])
                    except Exception:
                        continue
                    words.append((x0, y0, x1, y1, "".join(wd.itertext())))
                if not words:
                    continue
                # collapse words into spans, breaking on wide gaps
                base_h = max((w[3] - w[1] for w in words), default=10.0)
                size = base_h
                spans, buf, bx0, by0, bx1, by1 = [], "", None, None, None, None
                for x0, y0, x1, y1, txt in words:
                    if bx0 is None:
                        bx0, by0, bx1, by1 = x0, y0, x1, y1
                    elif x0 - bx1 > max(2.0, size * 0.5):
                        spans.append(_span(buf, [bx0, by0, bx1, by1], size))
                        buf, bx0, by0, bx1, by1 = "", x0, y0, x1, y1
                    buf = (buf + " " + txt) if buf else txt
                    bx1, by1 = max(bx1, x1), max(by1, y1)
                if buf.strip():
                    spans.append(_span(buf, [bx0, by0, bx1, by1], size))
                if spans:
                    lines.append(_line([0, 0, 0, 0], spans))
            if lines:
                bb = _line([0, 0, 0, 0], [s for l in lines for s in l["spans"]])
                page["blocks"].append({"lines": lines, "bbox": bb["bbox"], "type": "text"})
        # images are not reported by pdftotext; record an honest gap
        page["char_count"] = sum(len(s["text"]) for b in page["blocks"]
                                 for l in b.get("lines", []) for s in l["spans"])
        page["raw_text"] = plain_text(page)
        page["warnings"].append("images_not_available_for_backend=poppler")
        return page

    def _page_text(self, index0: int) -> dict:
        chunks = (self._raw_text_mode or "").split("\f")
        txt = chunks[index0] if index0 < len(chunks) else ""
        page = new_page(index0 + 1, 612, 792, "text")
        for i, raw in enumerate(txt.splitlines()):
            if not raw.strip():
                continue
            page["blocks"].append({
                "type": "text", "bbox": [0.0, float(i * 12), float(len(raw) * 6), float(i * 12 + 12)],
                "lines": [{"bbox": [0.0, float(i * 12), float(len(raw) * 6), float(i * 12 + 12)],
                           "dir": [1, 0],
                           "spans": [_span(raw, [0, i * 12, len(raw) * 6, i * 12 + 12], 10.0)]}],
            })
        page["char_count"] = len(txt)
        page["raw_text"] = txt
        page["warnings"].append("no_word_boxes_layout_is_approximate")
        return page


# --------------------------------------------------------------------------- #
# helpers used by several backends
# --------------------------------------------------------------------------- #

def plain_text(page: dict) -> str:
    out = []
    for b in page.get("blocks", []):
        for l in b.get("lines", []):
            out.append("".join(s["text"] for s in l["spans"]))
    return "\n".join(out)


def render_page_png(path: str, index0: int, out_dir: str, dpi: int = 220) -> str | None:
    """Render one page to PNG. Tries PyMuPDF, then poppler's pdftoppm."""
    os.makedirs(out_dir, exist_ok=True)
    target = os.path.join(out_dir, f"page-{index0 + 1:04d}.png")
    if os.path.exists(target):
        return target
    try:
        import pymupdf as fitz
    except Exception:
        try:
            import fitz  # type: ignore
        except Exception:
            fitz = None
    if fitz is not None:
        try:
            doc = fitz.open(path)
            pg = doc[index0]
            pix = pg.get_pixmap(dpi=dpi)
            pix.save(target)
            doc.close()
            return target
        except Exception:
            pass
    if _have("pdftoppm"):
        rc, _, _ = _run(["pdftoppm", "-f", str(index0 + 1), "-l", str(index0 + 1),
                         "-r", str(dpi), "-png", "-singlefile", path, target[:-4]])
        if rc == 0 and os.path.exists(target):
            return target
    return None


def pdfinfo(path: str) -> dict:
    if not _have("pdfinfo"):
        return {}
    rc, out, _ = _run(["pdfinfo", path])
    if rc != 0:
        return {}
    info = {}
    for line in out.decode("utf-8", "replace").splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            info[k.strip().lower()] = v.strip()
    return info


def try_decrypt(path: str, log: Log) -> str | None:
    """Best-effort ``qpdf --decrypt`` for owner-password-only files."""
    if not _have("qpdf"):
        return None
    fd, out = tempfile.mkstemp(suffix=".pdf")
    os.close(fd)
    try:
        rc, _, err = _run(["qpdf", "--decrypt", path, out])
        if rc == 0 and os.path.getsize(out) > 1024:
            log.info("decrypted", "qpdf --decrypt produced a readable copy")
            return out
        log.warn("decrypt_failed", "qpdf could not decrypt the file",
                 detail=err.decode("utf-8", "replace")[:200])
    except Exception:
        pass
    try:
        os.unlink(out)
    except Exception:
        pass
    return None
