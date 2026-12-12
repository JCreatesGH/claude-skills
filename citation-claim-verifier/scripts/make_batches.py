#!/usr/bin/env python3
"""Decide which citing uses need a claim check, pack them into batches, and write one prompt per batch.

  make_batches.py WORK [--max-uses 30] [--max-sources 12] [--skip-tables] [--skip-docs a.md,b.docx]
                       [--skip-context REGEX] [--previous OLD_WORK/final_results.json] [--include-mismatched]

Reads WORK/sources.json (check_citations.py). Writes:
  WORK/claims.json                     every (citing use, source) pair with verify true/false and the reason
  WORK/batches/batch_NN.json           whole sources with their record, abstract and the uses to check
  WORK/prompts/verify_batch_NN.md      ready-to-run prompt for one verifier agent
  WORK/prompts/challenge_batch_NN.md   ready-to-run prompt for the independent challenger of that batch
  WORK/batches/manifest.json

A use is skipped (verify=false, reason recorded) when its source could not be resolved, when the reference's typed
metadata contradicts its identifier (fix it first; override with --include-mismatched), when it is a table row and
--skip-tables is set (only when the tables were checked another way, for example by dual data extraction), when its
document or context is excluded, or when --previous shows the same source cited by the same words last round (delta
re-check: the old verdict is carried forward). Citation markers are ignored in that comparison, so renumbering the
references ([3] becoming [4] after an insertion) does not force a re-check. Batches hold whole sources, packed
first-fit decreasing by use count.

If WORK/verdicts/ already holds verdict files and the new batches differ from the old ones (other claims in a batch),
the folder is renamed to verdicts.prev/ (verdicts.prev2/ and so on) so stale verdicts cannot be read as current.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from scholarly import norm  # noqa: E402

# Numbered, footnote and citation-field markers. Renumbering after an inserted or removed reference changes these, not
# the claim, so they are removed before clause texts are compared across rounds.
MARKER_RE = re.compile(r"\[\d[\d,;\s\-\u2013\u2014]*\]|\[\^[^\]]+\]|\u27e6csl\d+\u27e7")

RECORD_FIELDS = ("source_db", "title", "authors", "n_authors", "journal", "year", "volume", "issue", "pages", "pmid", "doi",
                 "pmcid", "open_access_pmcid", "nct", "pubtypes", "url", "overall_status", "has_results", "abstract")


def claim_key(text, marker=""):
    """Clause text without its own marker or any numbered marker, normalized, for matching claims across rounds."""
    t = text or ""
    if marker:
        t = t.replace(marker, " ")
    return norm(MARKER_RE.sub(" ", t))


def load_previous(path):
    if not path:
        return {}
    with open(path, encoding="utf-8") as fh:
        rows = json.load(fh)
    prev = {}
    for r in rows:
        if r.get("final") and r["final"] not in ("not_checked", "skipped"):
            prev[(r["source_key"], claim_key(r.get("clause") or r.get("context"), r.get("marker")))] = r
    return prev


def decide(s, u, a, prev, skip_docs, skip_re):
    fails = [c for c in s["checks"] if c["result"] == "fail"]
    if not s.get("record") and any(c["check"] == "lookup" for c in s["checks"]):
        return False, "a database lookup failed: rerun check_citations.py, then make_batches.py", None
    if not s.get("record"):
        return False, "source not resolved: fix the reference first (see mechanical_report.md)", None
    if fails and any(c["check"] != "notice" for c in fails) and not a.include_mismatched:
        return False, "reference metadata does not match its identifier: fix the reference first (see mechanical_report.md)", None
    if u.get("in_table") and a.skip_tables:
        return False, "table row skipped with --skip-tables (state how tables were checked)", None
    if u["doc"] in skip_docs:
        return False, "document excluded with --skip-docs", None
    if skip_re and skip_re.search(u.get("context") or ""):
        return False, "context matched --skip-context", None
    old = prev.get((s["key"], claim_key(u.get("clause") or u.get("context"), u.get("marker"))))
    if old:
        return False, "unchanged since previous round (verdict carried forward)", old
    return True, "", None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("work")
    ap.add_argument("--max-uses", type=int, default=30, help="target verify-uses per batch (default 30)")
    ap.add_argument("--max-sources", type=int, default=12, help="max sources per batch (default 12)")
    ap.add_argument("--skip-tables", action="store_true")
    ap.add_argument("--skip-docs", default="", help="comma-separated document names to leave out")
    ap.add_argument("--skip-context", default="", help="regex; uses whose sentence matches are left out")
    ap.add_argument("--previous", default="", help="final_results.json of an earlier round, for a delta re-check")
    ap.add_argument("--include-mismatched", action="store_true", help="verify uses even when the reference fails metadata checks")
    a = ap.parse_args(argv)

    with open(os.path.join(a.work, "sources.json"), encoding="utf-8") as fh:
        data = json.load(fh)
    prev = load_previous(a.previous)
    skip_docs = {d.strip() for d in a.skip_docs.split(",") if d.strip()}
    skip_re = re.compile(a.skip_context) if a.skip_context else None

    claims, todo = [], []
    for s in data["sources"]:
        mine = []
        for u in s["uses"]:
            verify, reason, carried = decide(s, u, a, prev, skip_docs, skip_re)
            c = {"claim_id": "%s.%s" % (u["use_id"], s["sid"]), "use_id": u["use_id"], "sid": s["sid"], "source_key": s["key"],
                 "doc": u["doc"], "location": u["location"], "marker": u["marker"], "clause": u.get("clause") or u["context"],
                 "context": u["context"], "verify": verify, "skip_reason": reason}
            if carried:
                c["carried"] = {k: carried.get(k, "") for k in ("final", "evidence", "evidence_location", "problem", "suggested_fix", "basis", "decided_by")}
            claims.append(c)
            if verify:
                mine.append((c, u))
        if mine:
            todo.append((s, mine))

    todo.sort(key=lambda x: -len(x[1]))
    batches = []
    for s, mine in todo:  # first-fit decreasing; a source is never split across batches
        n = len(mine)
        for b in batches:
            if b["n"] + n <= a.max_uses and len(b["items"]) < a.max_sources:
                b["items"].append((s, mine))
                b["n"] += n
                break
        else:
            batches.append({"items": [(s, mine)], "n": n})

    bdir, pdir = os.path.join(a.work, "batches"), os.path.join(a.work, "prompts")
    new_layout = {"batch_%02d" % i: sorted(c["claim_id"] for _, mine in b["items"] for c, _ in mine) for i, b in enumerate(batches, 1)}
    moved = set_aside_stale_verdicts(a.work, old_layout(bdir), new_layout)
    for d in (bdir, pdir):
        if os.path.isdir(d):
            shutil.rmtree(d)
        os.makedirs(d)
    os.makedirs(os.path.join(a.work, "verdicts"), exist_ok=True)
    os.makedirs(os.path.join(a.work, "fulltext"), exist_ok=True)
    with open(os.path.join(SKILL, "templates", "verify_prompt.md"), encoding="utf-8") as fh:
        vt = fh.read()
    with open(os.path.join(SKILL, "templates", "challenge_prompt.md"), encoding="utf-8") as fh:
        ct = fh.read()
    work = os.path.abspath(a.work)
    manifest = []
    for i, b in enumerate(batches, 1):
        name = "batch_%02d" % i
        payload = {"batch": name, "claims_to_check": b["n"], "sources": []}
        for s, mine in b["items"]:
            rec = {k: s["record"].get(k) for k in RECORD_FIELDS if s["record"].get(k) not in (None, "", [])}
            payload["sources"].append({
                "sid": s["sid"], "key": s["key"], "mechanical_status": s["status"],
                "notices": ["%s: %s" % (n["kind"], n.get("ref") or n.get("label", "")) for n in s.get("notices", [])],
                "typed_reference": s["variants"][0]["text"][:400], "record": rec,
                "claims": [{"claim_id": c["claim_id"], "doc": c["doc"], "location": c["location"], "marker": c["marker"],
                            "clause": c["clause"], "sentence": c["context"], "paragraph": u.get("paragraph", "")} for c, u in mine]})
        with open(os.path.join(bdir, name + ".json"), "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=1, ensure_ascii=False)
        fill = {"{{BATCH}}": name, "{{BATCH_FILE}}": os.path.join(work, "batches", name + ".json"),
                "{{VERDICT_FILE}}": os.path.join(work, "verdicts", "verify_%s.json" % name),
                "{{CHALLENGE_FILE}}": os.path.join(work, "verdicts", "challenge_%s.json" % name),
                "{{FULLTEXT_DIR}}": os.path.join(work, "fulltext"), "{{N_CLAIMS}}": str(b["n"]),
                # every agent lookup goes to this run's log, not to ./search_log.jsonl in whatever folder the agent is in
                "{{LITSEARCH}}": 'CITECHECK_LOG="%s" python3 "%s"' % (os.path.join(work, "search_log.jsonl"), os.path.join(HERE, "litsearch.py")),
                "{{EVIDENCE_RULES}}": os.path.join(SKILL, "references", "evidence-rules.md")}
        for tmpl, out in ((vt, "verify_%s.md" % name), (ct, "challenge_%s.md" % name)):
            text = tmpl
            for k, v in fill.items():
                text = text.replace(k, v)
            with open(os.path.join(pdir, out), "w", encoding="utf-8") as fh:
                fh.write(text)
        manifest.append({"batch": name, "sources": len(b["items"]), "claims": b["n"]})
    with open(os.path.join(a.work, "claims.json"), "w", encoding="utf-8") as fh:
        json.dump(claims, fh, indent=1, ensure_ascii=False)
    with open(os.path.join(bdir, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=1)
    skipped = {}
    for c in claims:
        if not c["verify"]:
            skipped[c["skip_reason"]] = skipped.get(c["skip_reason"], 0) + 1
    print("%d citing uses: %d to verify in %d batches %s; %d skipped" % (
        len(claims), sum(b["n"] for b in batches), len(batches), [b["n"] for b in batches], sum(skipped.values())))
    for r, n in sorted(skipped.items(), key=lambda x: -x[1]):
        print("  skipped %d: %s" % (n, r))
    if moved:
        print("batches changed: earlier verdict files moved to %s (they no longer match the batches)" % moved)
    return 0


def old_layout(bdir):
    """{batch name: sorted claim ids} from the batch files of an earlier make_batches.py run in this WORK."""
    out = {}
    if not os.path.isdir(bdir):
        return out
    for fn in sorted(os.listdir(bdir)):
        if fn.startswith("batch_") and fn.endswith(".json"):
            try:
                with open(os.path.join(bdir, fn), encoding="utf-8") as fh:
                    data = json.load(fh)
                out[fn[:-5]] = sorted(c["claim_id"] for src in data.get("sources", []) for c in src.get("claims", []))
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                out[fn[:-5]] = None
    return out


def set_aside_stale_verdicts(work, old, new):
    """Rename WORK/verdicts to verdicts.prev[N] when it holds verdict files and the batch layout changed."""
    vdir = os.path.join(work, "verdicts")
    if not os.path.isdir(vdir) or not any(fn.endswith(".json") for fn in os.listdir(vdir)) or old == new:
        return ""
    n, dest = 1, os.path.join(work, "verdicts.prev")
    while os.path.exists(dest):
        n += 1
        dest = os.path.join(work, "verdicts.prev%d" % n)
    os.rename(vdir, dest)
    return dest


if __name__ == "__main__":
    sys.exit(main())
