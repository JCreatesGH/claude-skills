#!/usr/bin/env python3
"""Compile mechanical checks and agent verdicts into the final verification report.

  compile_report.py WORK [--title "My manuscript"] [--list-supported]
  compile_report.py WORK --status        which batches still need a verify or challenge pass

Reads WORK/sources.json, WORK/claims.json and every WORK/verdicts/{verify,challenge}_batch_NN.json. Each agent writes
its own verdict file, so a partial or interrupted run still compiles: missing claims show as not_checked.
The final verdict for a claim is the challenger's where there is one, otherwise the verifier's; claims skipped as
unchanged since a previous round keep their carried verdict. Malformed verdict files (not JSON, not an object with a
results list, results that are not objects, unknown claim ids, bad verdict values, missing or over-long evidence)
are listed as warnings at the end of the report instead of stopping the compile.
Every claim that cites a retracted or withdrawn source is an open item, whatever its verdict: the sentence may match
the paper, but the paper should not be cited as evidence.
Writes WORK/final_results.json (one row per claim), WORK/open_items.json, WORK/summary.json and
WORK/verification_report.md. Exit code 1 if anything is still open (mechanical errors, claims that are not
supported or were not checked, claims citing retracted sources); cannot_verify alone does not fail the run, it goes
on the retrieval list.

--status compares each verdict file with its batch file: a batch is done only when every claim in the batch has a
verify result and every doubtful claim has a challenge result. Exit 1 while anything is pending.
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import sys
from collections import Counter

VERDICTS = ("supported", "partially_supported", "not_supported", "contradicted", "cannot_verify")
BASES = ("abstract", "full_text", "registry", "record_metadata")
LABEL = {"supported": "Supported", "partially_supported": "Partly supported", "not_supported": "Not supported",
         "contradicted": "Contradicted", "cannot_verify": "Cannot verify without full text", "not_checked": "Not checked",
         "skipped": "Skipped"}
PROBLEM_ORDER = {"contradicted": 0, "not_supported": 1, "partially_supported": 2}
RETRACTED_KINDS = ("retraction", "partial_retraction", "withdrawal")


def load(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def read_verdicts(work, known):
    """{pass: {claim_id: result}}, plus a list of validation warnings."""
    out, warnings = {"verify": {}, "challenge": {}}, []
    for path in sorted(glob.glob(os.path.join(work, "verdicts", "*.json"))):
        name = os.path.basename(path)
        try:
            data = load(path)
        except ValueError as e:
            warnings.append("%s is not valid JSON (%s); ignored" % (name, e))
            continue
        if not isinstance(data, dict) or not isinstance(data.get("results", []), list):
            warnings.append("%s: expected an object with a results list; ignored" % name)
            continue
        p = data.get("pass") or ("challenge" if name.startswith("challenge") else "verify")
        if p not in out:
            warnings.append("%s: unknown pass %r; ignored" % (name, p))
            continue
        for r in data.get("results", []):
            if not isinstance(r, dict):
                warnings.append("%s: non-object result ignored" % name)
                continue
            cid = r.get("claim_id")
            if cid not in known:
                warnings.append("%s: unknown claim_id %r; ignored" % (name, cid))
                continue
            if r.get("verdict") not in VERDICTS:
                warnings.append("%s: %s has invalid verdict %r; ignored" % (name, cid, r.get("verdict")))
                continue
            ev = (r.get("evidence") or "").strip()
            if r["verdict"] in ("supported", "partially_supported", "contradicted") and not ev:
                warnings.append("%s: %s is %s but quotes no evidence" % (name, cid, r["verdict"]))
            if len(ev.split()) > 50:
                warnings.append("%s: %s evidence is %d words (limit 50); check it is a quotation, not a summary" % (name, cid, len(ev.split())))
            if r.get("basis") and r["basis"] not in BASES:
                warnings.append("%s: %s has unknown basis %r" % (name, cid, r["basis"]))
            out[p][cid] = r
    return out, warnings


def _results(path):
    """(results list or None, problem text). None with a problem when the file is missing or malformed."""
    try:
        data = load(path)
    except ValueError:
        return None, "malformed (not valid JSON)"
    if data is None:
        return None, "missing"
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        return None, "malformed (expected an object with a results list)"
    return [r for r in data["results"] if isinstance(r, dict)], ""


def status(work):
    manifest = load(os.path.join(work, "batches", "manifest.json"), [])
    pending = []
    for m in manifest:
        b = m["batch"]
        try:
            batch = load(os.path.join(work, "batches", b + ".json"), {}) or {}
        except ValueError:
            batch = {}
        ids = {c["claim_id"] for src in batch.get("sources", []) for c in src.get("claims", []) if "claim_id" in c}
        v, vprob = _results(os.path.join(work, "verdicts", "verify_%s.json" % b))
        c, cprob = _results(os.path.join(work, "verdicts", "challenge_%s.json" % b))
        if v is None:
            state = "needs verify" if vprob == "missing" else "verify file %s: rerun verify" % vprob
        else:
            got = {r.get("claim_id") for r in v}
            missing = ids - got
            doubtful = {r.get("claim_id") for r in v if r.get("claim_id") in ids and r.get("verdict") != "supported"}
            if missing:
                state = "verify incomplete (%d of %d claims have no result%s)" % (
                    len(missing), len(ids), "; %d results are for claims not in this batch" % len(got - ids) if got - ids else "")
            elif doubtful and c is None:
                state = "needs challenge (%d doubtful)" % len(doubtful) if cprob == "missing" else "challenge file %s: rerun challenge" % cprob
            elif doubtful - {r.get("claim_id") for r in (c or [])}:
                state = "challenge incomplete (%d of %d doubtful claims not re-checked)" % (
                    len(doubtful - {r.get("claim_id") for r in c}), len(doubtful))
            else:
                state = "done"
        if state != "done":
            pending.append(b)
        print("%s  %-3d claims  %s" % (b, m["claims"], state))
    print("pending: %s" % (", ".join(pending) if pending else "none"))
    return 1 if pending else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("work")
    ap.add_argument("--title", default="", help="title for the report heading")
    ap.add_argument("--status", action="store_true", help="list batches that still need a verify or challenge pass")
    ap.add_argument("--list-supported", action="store_true", help="also list every supported claim in the report")
    a = ap.parse_args(argv)
    if a.status:
        return status(a.work)

    data = load(os.path.join(a.work, "sources.json"))
    if data is None:
        sys.exit("no sources.json in %s: run check_citations.py first" % a.work)
    claims = load(os.path.join(a.work, "claims.json"))
    if claims is None:
        sys.exit("no claims.json in %s: run make_batches.py first" % a.work)
    sources = {s["sid"]: s for s in data["sources"]}
    known = {c["claim_id"] for c in claims}
    v, warnings = read_verdicts(a.work, known)

    retracted_sids = {sid for sid, x in sources.items() if any(n.get("kind") in RETRACTED_KINDS for n in x.get("notices", []))}
    rows = []
    for c in claims:
        f1, f2 = v["verify"].get(c["claim_id"]), v["challenge"].get(c["claim_id"])
        row = dict(c)
        row.pop("carried", None)
        row["source_retracted"] = c["sid"] in retracted_sids
        row["verify_verdict"] = (f1 or {}).get("verdict", "")
        row["challenge_verdict"] = (f2 or {}).get("verdict", "")
        fin = f2 or f1
        if fin:
            row.update(final=fin["verdict"], decided_by="challenge" if f2 else "verify",
                       **{k: fin.get(k, "") for k in ("evidence", "evidence_location", "basis", "problem", "suggested_fix")})
        elif c.get("carried"):
            row.update({k: c["carried"].get(k, "") for k in ("evidence", "evidence_location", "basis", "problem", "suggested_fix")})
            row.update(final=c["carried"].get("final", "not_checked"), decided_by="carried from previous round")
        elif not c["verify"]:
            row.update(final="skipped", decided_by="", evidence="", evidence_location="", basis="", problem="", suggested_fix="")
        else:
            row.update(final="not_checked", decided_by="", evidence="", evidence_location="", basis="", problem="", suggested_fix="")
        rows.append(row)

    first_counts = Counter(r["verify_verdict"] for r in rows if r["verify_verdict"])
    final_counts = Counter(r["final"] for r in rows)
    mech = Counter(s["status"] for s in sources.values())
    challenged = [r for r in rows if r["challenge_verdict"]]
    flips = Counter("%s -> %s" % (r["verify_verdict"], r["challenge_verdict"]) for r in challenged if r["verify_verdict"] != r["challenge_verdict"])
    open_claims = [r for r in rows if r["final"] in ("contradicted", "not_supported", "partially_supported", "not_checked")
                   or r["source_retracted"]]
    retrieval = [r for r in rows if r["final"] == "cannot_verify"]
    mech_errors = [s for s in sources.values() if s["status"] == "error"]
    summary = {
        "generated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sources": len(sources), "mechanical": dict(mech), "retracted_sources": len(retracted_sids),
        "citing_uses": len(rows), "eligible_for_claim_check": sum(1 for r in rows if r["verify"]),
        "skipped": dict(Counter(r["skip_reason"] for r in rows if not r["verify"] and r["skip_reason"])),
        "first_pass": dict(first_counts), "challenged": len(challenged), "challenge_changed": dict(flips),
        "final": dict(final_counts), "open_claims": len(open_claims),
        "claims_citing_retracted": sum(1 for r in rows if r["source_retracted"]), "cannot_verify": len(retrieval),
        "verdict_file_warnings": len(warnings),
    }
    with open(os.path.join(a.work, "final_results.json"), "w", encoding="utf-8") as fh:
        json.dump(rows, fh, indent=1, ensure_ascii=False)
    with open(os.path.join(a.work, "open_items.json"), "w", encoding="utf-8") as fh:
        json.dump({"mechanical_errors": [{"sid": s["sid"], "key": s["key"], "typed": s["variants"][0]["text"],
                                          "failures": [c["detail"] for c in s["checks"] if c["result"] == "fail"],
                                          "cited_at": ["%s %s" % (u["doc"], u["location"]) for u in s["uses"]]} for s in mech_errors],
                   "claims": open_claims, "retrieval_list": retrieval}, fh, indent=1, ensure_ascii=False)
    with open(os.path.join(a.work, "summary.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=1)
    write_md(os.path.join(a.work, "verification_report.md"), a, data, sources, rows, summary, open_claims, retrieval, mech_errors, warnings)
    print(json.dumps({k: summary[k] for k in ("sources", "mechanical", "citing_uses", "first_pass", "challenged", "final", "open_claims", "cannot_verify")}))
    if warnings:
        print("%d verdict-file warnings (listed in the report)" % len(warnings))
    return 1 if (open_claims or mech_errors) else 0


def cell(s, n=300):
    return (s or "").replace("|", "/").replace("\n", " ")[:n]


def write_md(path, a, data, sources, rows, summary, open_claims, retrieval, mech_errors, warnings):
    L = ["# Citation verification report%s" % (": " + a.title if a.title else ""), "",
         "Generated %s. Mechanical checks by check_citations.py; claim checks by independent AI reviewer agents following "
         "references/evidence-rules.md, with a second independent reviewer for every claim the first did not find fully "
         "supported. Treat the verdicts as a reviewer's findings to act on, not as a guarantee." % summary["generated"], "",
         "## Summary", ""]
    m = summary["mechanical"]
    L.append("- Sources: %d (mechanical errors %d, warnings %d, not checkable here %d, OK %d). Retracted or withdrawn: %d." % (
        summary["sources"], m.get("error", 0), m.get("warn", 0), m.get("unchecked", 0), m.get("ok", 0), summary["retracted_sources"]))
    L.append("- Citing uses: %d; eligible for a claim check: %d." % (summary["citing_uses"], summary["eligible_for_claim_check"]))
    for reason, n in summary["skipped"].items():
        L.append("  - Skipped %d: %s" % (n, reason))
    if summary["claims_citing_retracted"]:
        L.append("- Citing uses of a retracted or withdrawn source: %d (listed first under Claims that need changes)."
                 % summary["claims_citing_retracted"])
    L.append("- Second review: %d claims re-checked; verdict changed for %d%s." % (
        summary["challenged"], sum(summary["challenge_changed"].values()),
        (" (" + "; ".join("%s: %d" % kv for kv in summary["challenge_changed"].items()) + ")") if summary["challenge_changed"] else ""))
    L += ["", "| Verdict | First pass | Final |", "| --- | --- | --- |"]
    for k in VERDICTS + ("not_checked", "skipped"):
        fp, fi = summary["first_pass"].get(k, 0), summary["final"].get(k, 0)
        if fp or fi:
            L.append("| %s | %s | %d |" % (LABEL[k], fp if k in VERDICTS else "", fi))
    L.append("")
    if mech_errors:
        L += ["## Fix first: references that fail mechanical checks", "",
              "Claims citing a reference that does not resolve, or whose typed details contradict its identifier, were not "
              "claim-checked: correct the reference first. Claims citing a retracted source were checked, but the source still "
              "has to be replaced.", ""]
        for s in mech_errors:
            L.append("- **%s** %s" % (s["sid"], cell(s["variants"][0]["text"], 220)))
            for c in s["checks"]:
                if c["result"] == "fail":
                    L.append("  - %s: %s" % (c["check"], cell(c["detail"], 300)))
            for u in s["uses"]:
                L.append("  - cited at %s %s: %s" % (u["doc"], u["location"], cell(u.get("clause") or u.get("context"), 160)))
        L.append("")
    warn_src = [x for x in sources.values() if x["status"] == "warn"]
    if warn_src:
        L += ["## Mechanical warnings to review", ""]
        for x in warn_src:
            L.append("- **%s** %s" % (x["sid"], cell((x.get("record") or {}).get("formatted_ama") or x["variants"][0]["text"], 200)))
            for c in x["checks"]:
                if c["result"] == "warn":
                    L.append("  - %s: %s" % (c["check"], cell(c["detail"], 260)))
        L.append("")
    if open_claims:
        L += ["## Claims that need changes", "",
              "Claims citing a retracted or withdrawn source come first, whatever their verdict: the source has to be replaced.", "",
              "| Where | Claim (clause) | Source | Verdict | Problem | Evidence | Suggested fix | Decided by |",
              "| --- | --- | --- | --- | --- | --- | --- | --- |"]
        for r in sorted(open_claims, key=lambda r: (-1 if r["source_retracted"] else PROBLEM_ORDER.get(r["final"], 5), r["doc"], r["use_id"])):
            verdict = LABEL.get(r["final"], r["final"]) + ("; source RETRACTED" if r["source_retracted"] else "")
            problem = r["problem"] or ""
            if r["source_retracted"] and "retract" not in problem.lower():
                problem = ("Source is retracted: replace it. " + problem).strip()
            L.append("| %s %s | %s | %s | %s | %s | %s | %s | %s |" % (
                cell(r["doc"], 60), cell(r["location"], 60), cell(r["clause"], 300), cell(r["source_key"], 60), verdict,
                cell(problem, 300), cell(r["evidence"], 300) + (" (%s)" % cell(r["evidence_location"], 60) if r["evidence"] else ""),
                cell(r["suggested_fix"], 300), r["decided_by"]))
        L.append("")
    if retrieval:
        L += ["## Retrieval list: claims that need the full text", ""]
        by_src = {}
        for r in retrieval:
            by_src.setdefault(r["sid"], []).append(r)
        for sid, rs in by_src.items():
            rec = sources[sid].get("record") or {}
            link = rec.get("url") or ""
            L.append("- **%s** %s %s %s" % (sid, cell(rec.get("formatted_ama") or rec.get("title", ""), 260), link, "(no open-access copy found)" if not rec.get("open_access_pmcid") else ""))
            for r in rs:
                L.append("  - %s %s: %s. Needs: %s" % (r["doc"], r["location"], cell(r["clause"], 200), cell(r["problem"] or r["suggested_fix"], 200)))
        L.append("")
    if a.list_supported:
        sup = [r for r in rows if r["final"] == "supported"]
        if sup:
            L += ["## Supported claims", "", "| Where | Claim | Source | Evidence |", "| --- | --- | --- | --- |"]
            for r in sup:
                L.append("| %s %s | %s | %s | %s |" % (cell(r["doc"], 60), cell(r["location"], 60), cell(r["clause"], 200), cell(r["source_key"], 60), cell(r["evidence"], 200)))
            L.append("")
    L += ["## How this was checked", "",
          "1. Every citation and the sentence citing it was extracted from the documents (extract_citations.py).",
          "2. Each source was resolved against PubMed, Crossref, Europe PMC, DataCite or ClinicalTrials.gov. The typed first author, year, "
          "title and journal were compared with the record, DOI and PMID were checked against each other, and retraction, expression-of-concern "
          "and correction notices were collected from PubMed and Crossref (including Retraction Watch data) (check_citations.py).",
          "3. An AI reviewer read each source's record and, where needed and openly available, its full text, and judged whether it supports "
          "each citing clause, quoting the evidence. A second, independent reviewer re-checked every claim not judged fully supported; its "
          "verdict is final.",
          "4. 'Cannot verify' means the abstract does not settle the claim and no open-access full text was available. These are listed for retrieval.",
          ""]
    if warnings:
        L += ["## Verdict-file warnings", ""] + ["- %s" % w for w in warnings] + [""]
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")


if __name__ == "__main__":
    sys.exit(main())
