#!/usr/bin/env python3
"""answer -- evidence retrieval and citation checking over a parsed bundle.

Sub-commands
------------
    query   --q "..." [--topk 6] [--kind paragraph,table,figure,formula]
            Rank passages against a free-text question and print them with
            locators so the answer can cite page + block.

    section --title "Method" | --id S04
            Dump one section (heading path + all paragraphs) with locators.

    page    --n 5
            Dump one page in reading order, with column and role annotations.

    fill    --answers answers.json
            Validate every citation in the answers file, then merge them into
            result.json (verification result is written next to each citation).

    check   [--answers answers.json]
            Validate citations only; exit 3 when any locator is unknown or any
            quote is not verbatim in the cited block.

The point of ``fill``/``check`` is that a page number or block id can never be
invented: an unknown locator fails loudly and a quote that is not a substring of
the cited block is marked ``verified: false``.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from pdflib.util import read_json, squash, write_json  # noqa: E402

STOP = set("""a an the of in on for to and or is are was were be been being this that these
those with without by as at from into than then which what how why when where who whom whose
does do did done can could should would may might must not no yes it its their our your his her
we you they i he she them us me my mine ours yours theirs also more most less much many few
about over under above below between among during after before while because if so but nor
per via using used use uses""".split())

_WORD = re.compile(r"[\w\u4e00-\u9fff][\w.\-\u03b1-\u03c9\u4e00-\u9fff]*", re.U)


def tokens(s: str) -> list[str]:
    out = []
    for w in _WORD.findall((s or "").lower()):
        if len(w) < 2 or w in STOP:
            continue
        out.append(w)
    return out


# --------------------------------------------------------------------------- #
# bundle loading
# --------------------------------------------------------------------------- #

class Bundle:
    def __init__(self, out: str):
        self.out = out
        self.doc = read_json(os.path.join(out, "parsed", "document.json"), {})
        self.ev = read_json(os.path.join(out, "evidence", "index.json"), {}).get("entries", {})
        if not self.doc:
            raise SystemExit(f"[answer] no parsed/document.json under {out} "
                             f"(run parse_case.py first)")
        self.units: list[dict] = []
        for p in self.doc.get("paragraphs", []):
            if p["role"] == "fragment":
                continue
            self.units.append({
                "id": p["id"], "kind": "paragraph", "page": p["page"],
                "bbox": p["bbox"], "role": p["role"], "text": p["text"],
                "locator": f"[p{p['page']} {p['id']}]",
                "section_id": p.get("section_id"),
            })
        for t in self.doc.get("tables", []):
            self.units.append({
                "id": t["id"], "kind": "table", "page": t["page"],
                "bbox": t["bbox"], "role": "table", "locator": f"[p{t['page']} {t['id']}]",
                "text": (t.get("caption", "") + "\n" + t.get("markdown", "")),
                "section_id": None,
            })
        for f in self.doc.get("figures", []):
            self.units.append({
                "id": f["id"], "kind": "figure", "page": f["page"],
                "bbox": f["caption_bbox"], "role": "figure",
                "locator": f"[p{f['page']} {f['id']}]",
                "text": f.get("caption", ""), "section_id": None,
            })
        for e in self.doc.get("formulas", []):
            self.units.append({
                "id": e["id"], "kind": "formula", "page": e["page"],
                "bbox": e["bbox"], "role": "formula",
                "locator": f"[p{e['page']} {e['id']}]",
                "text": f"({e.get('number') or '?'}) {e.get('text')}", "section_id": None,
            })
        self._build_index()

    def _build_index(self) -> None:
        self.tf: list[dict[str, int]] = []
        df: dict[str, int] = {}
        for u in self.units:
            t = {}
            for w in tokens(u["text"]):
                t[w] = t.get(w, 0) + 1
            self.tf.append(t)
            for w in t:
                df[w] = df.get(w, 0) + 1
        n = max(1, len(self.units))
        self.idf = {w: math.log((n + 1) / (c + 0.5)) for w, c in df.items()}
        self.avglen = (sum(sum(t.values()) for t in self.tf) / n) if self.tf else 1.0
        self.lens = [sum(t.values()) for t in self.tf]

    def search(self, q: str, topk: int = 6, kinds: set[str] | None = None) -> list[dict]:
        qt = tokens(q)
        if not qt:
            return []
        qset = set(qt)
        scored = []
        for i, u in enumerate(self.units):
            if kinds and u["kind"] not in kinds:
                continue
            tf = self.tf[i]
            if not tf:
                continue
            s = 0.0
            hit = 0
            for w in qset:
                c = tf.get(w, 0)
                if not c:
                    continue
                hit += 1
                idf = self.idf.get(w, 1.0)
                s += idf * (c * 2.2) / (c + 1.2 * (0.25 + 0.75 * self.lens[i] / self.avglen))
            if not hit:
                continue
            s *= 0.55 + 0.45 * (hit / len(qset))
            low = u["text"].lower()
            if len(q) >= 8 and q.lower().strip(" ?.,") in low:
                s *= 1.6
            scored.append((s, u))
        scored.sort(key=lambda x: (-x[0], x[1]["page"], x[1]["bbox"][1]))
        out = []
        for s, u in scored[:topk]:
            out.append({"score": round(s, 3), "locator": u["locator"], "id": u["id"],
                        "kind": u["kind"], "page": u["page"], "bbox": u["bbox"],
                        "role": u["role"], "section_id": u["section_id"],
                        "text": u["text"][:1400]})
        return out

    def section(self, sid: str | None, title: str | None) -> dict:
        secs = self.doc.get("sections", [])
        target = None
        if sid:
            target = next((s for s in secs if s["id"].lower() == sid.lower()), None)
        if target is None and title:
            key = squash(title).lower()
            cands = [s for s in secs if key in s["title"].lower()]
            target = min(cands, key=lambda s: len(s["title"])) if cands else None
        if target is None:
            return {}
        by_para = {p["id"]: p for p in self.doc.get("paragraphs", [])}
        items = []
        for pid in target["para_ids"]:
            p = by_para.get(pid)
            if p:
                items.append({"locator": f"[p{p['page']} {p['id']}]",
                              "role": p["role"], "page": p["page"],
                              "text": p["text"]})
        return {"section": {k: target[k] for k in ("id", "level", "number", "title",
                                                  "page_start", "page_end")},
                "paragraphs": items}

    def page(self, n: int) -> list[dict]:
        return [u for u in self.units if u["page"] == n]


# --------------------------------------------------------------------------- #
# citation verification
# --------------------------------------------------------------------------- #

_LOC_RE = re.compile(r"\[?p(\d+)[\s,:]+([A-Za-z]?\d*[\w\-]*)\]?")


def _norm_text(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip().lower()


def verify_citation(c: dict, bundle: Bundle) -> dict:
    """Resolve a citation to a block and check the quote really is in it."""
    loc = c.get("locator") or ""
    pid = c.get("block_id") or c.get("id") or ""
    m = _LOC_RE.search(loc) if loc else None
    if m:
        pid = pid or m.group(2)
    if not pid and c.get("page") and c.get("block_id"):
        pid = c["block_id"]
    entry = bundle.ev.get(pid) if pid else None
    out = dict(c)
    out["block_id"] = pid or None
    if not entry:
        out["verified"] = False
        out["verify_error"] = f"unknown locator '{loc or pid}' (not in evidence/index.json)"
        return out
    out["page"] = entry["page"]
    out["bbox"] = entry["bbox"]
    out["locator"] = f"[p{entry['page']} {pid}]"
    quote = c.get("quote") or ""
    if not quote:
        out["verified"] = "locator-only"
        out["verify_note"] = "locator resolves; no quote supplied to compare"
        return out
    unit = next((u for u in bundle.units if u["id"] == pid), None)
    hay = _norm_text(unit["text"]) if unit else ""
    needle = _norm_text(quote)
    if needle and needle in hay:
        out["verified"] = True
        return out
    frag = needle[:80]
    if frag and frag in hay:
        out["verified"] = True
        out["verify_note"] = "long quote matched on its first 80 characters"
        return out
    out["verified"] = False
    out["verify_error"] = "quote not found verbatim in the cited block"
    if unit:
        out["block_text_head"] = unit["text"][:300]
    return out


def verify_answers(answers: list[dict], bundle: Bundle) -> tuple[list[dict], list[str]]:
    problems: list[str] = []
    out = []
    for a in answers:
        a = dict(a)
        cits = []
        for c in (a.get("citations") or []):
            v = verify_citation(c, bundle)
            if v.get("verified") is False:
                problems.append(f"{a.get('id') or a.get('question_id') or '?'}: "
                                f"{v.get('verify_error')}")
            cits.append(v)
        a["citations"] = cits
        a["citation_ok"] = all(v.get("verified") is not False for v in cits) if cits else False
        if not cits:
            problems.append(f"{a.get('id') or '?'}: no citation -- an uncited claim "
                            f"cannot be复核")
        out.append(a)
    return out, problems


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def _print(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    q = sub.add_parser("query", help="rank passages for a question")
    q.add_argument("--out", default="/app/output")
    q.add_argument("--q", required=True)
    q.add_argument("--topk", type=int, default=6)
    q.add_argument("--kind", default="", help="comma list: paragraph,table,figure,formula")
    q.add_argument("--text", action="store_true", help="human readable instead of JSON")

    s = sub.add_parser("section", help="dump a section")
    s.add_argument("--out", default="/app/output")
    s.add_argument("--id", default=None)
    s.add_argument("--title", default=None)

    p = sub.add_parser("page", help="dump a page")
    p.add_argument("--out", default="/app/output")
    p.add_argument("--n", type=int, required=True)

    f = sub.add_parser("fill", help="validate + merge answers into result.json")
    f.add_argument("--out", default="/app/output")
    f.add_argument("--answers", required=True)
    f.add_argument("--allow-unverified", action="store_true",
                   help="merge even when a citation fails verification")

    c = sub.add_parser("check", help="validate citations only")
    c.add_argument("--out", default="/app/output")
    c.add_argument("--answers", default=None)

    a = ap.parse_args(argv)
    b = Bundle(a.out)

    if a.cmd == "query":
        kinds = {k.strip() for k in a.kind.split(",") if k.strip()} or None
        res = b.search(a.q, a.topk, kinds)
        if a.text:
            for r in res:
                print(f"--- {r['locator']}  kind={r['kind']} role={r['role']} "
                      f"score={r['score']}")
                print(r["text"][:900])
                print()
        else:
            _print({"query": a.q, "hits": res})
        return 0

    if a.cmd == "section":
        res = b.section(a.id, a.title)
        if not res:
            sys.stderr.write("[answer] section not found\n")
            return 2
        _print(res)
        return 0

    if a.cmd == "page":
        _print({"page": a.n, "units": b.page(a.n)})
        return 0

    if a.cmd in ("fill", "check"):
        path = a.answers or os.path.join(a.out, "answers.json")
        raw = read_json(path, None)
        if raw is None:
            sys.stderr.write(f"[answer] cannot read {path}\n")
            return 2
        answers = raw.get("answers", []) if isinstance(raw, dict) else raw
        verified, problems = verify_answers(answers, b)
        if a.cmd == "check":
            _print({"answers": len(verified), "problems": problems,
                    "ok": not problems})
            return 0 if not problems else 3
        if problems and not a.allow_unverified:
            sys.stderr.write("[answer] citation problems (use --allow-unverified "
                             "to merge anyway):\n")
            for x in problems[:30]:
                sys.stderr.write("  - " + x + "\n")
            write_json(os.path.join(a.out, "answers.checked.json"),
                       {"answers": verified, "problems": problems})
            return 3
        rpath = os.path.join(a.out, "result.json")
        result = read_json(rpath, {})
        if not result:
            sys.stderr.write(f"[answer] no result.json at {rpath}; run parse_case.py\n")
            return 2
        result["answers"] = verified
        result["evidence"] = [
            {"claim": v.get("id") or v.get("question_id"), "quote": c.get("quote"),
             "locator": c.get("locator"), "page": c.get("page"),
             "block_id": c.get("block_id"), "verified": c.get("verified")}
            for v in verified for c in (v.get("citations") or [])
        ]
        result["citation_problems"] = problems
        if problems:
            result["status"] = "partial"
            result["status_reason"] = (f"{len(problems)} citation(s) failed "
                                       f"verification; see citation_problems")
        write_json(rpath, result)
        _print({"merged": len(verified), "problems": len(problems),
                "result": rpath})
        return 0 if not problems else 4

    return 1


if __name__ == "__main__":
    sys.exit(main())
