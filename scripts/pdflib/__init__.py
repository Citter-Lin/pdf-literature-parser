"""pdfharness -- layout-faithful PDF parsing for scientific literature.

Public entry point: :func:`parse_document`.

The package is intentionally dependency-layered so that it keeps working on a
pinned evaluation image that only ships poppler tools (pdftotext / pdftoppm)
plus an OCR engine, while automatically upgrading to PyMuPDF or pdfplumber when
those happen to be installed.
"""

from .pipeline import parse_document  # noqa: F401
from .util import VERSION  # noqa: F401

__all__ = ["parse_document", "VERSION"]
