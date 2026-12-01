#!/usr/bin/env python3
"""qa_check -- re-run the self-checks on an already-parsed bundle.

    python3 scripts/qa_check.py --out /app/output
    python3 scripts/qa_check.py --out /app/output --json

Useful after editing `parsed/document.json` or to compare two runs of the same PDF
(the check list and stats are deterministic for a fixed input and backend).
"""

from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from pdflib import qa as qamod  # noqa: E402
from pdflib.util import Log, read_json, write_json, write_text  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default="/app/output")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--write", action="store_true", help="rewrite qa/qa_report.{json,md}")
    a = ap.parse_args(argv)

    doc = read_json(os.path.join(a.out, "parsed", "document.json"), {})
    if not doc:
        sys.stderr.write(f"[qa_check] no parsed/document.json under {a.out}\n")
        return 2
    log = Log()
    report = qamod.run_checks(doc, doc.get("pages", []), log)
    if a.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(qamod.qa_markdown(report))
    if a.write:
        write_json(os.path.join(a.out, "qa", "qa_report.json"), report)
        write_text(os.path.join(a.out, "qa", "qa_report.md"),
                   qamod.qa_markdown(report))
    return 0 if report["verdict"] == "pass" else 4


if __name__ == "__main__":
    sys.exit(main())
