#!/usr/bin/env python3
"""Rate-limited, logged literature lookups for people and agents (Python 3.9+, standard library only).

Every query is appended to the search log (JSON lines: UTC time, database, exact query, hit count, returned, tag), so
the searches behind a document can be reported PRISMA-S style and any reference can be traced to a logged lookup.

  litsearch.py pubmed   "query" [--max 20] [--sort relevance|pub_date] [--tag LABEL]
  litsearch.py count    "query" [--tag LABEL]                  PubMed hit count only
  litsearch.py fetch    PMID [PMID ...]                        full PubMed record: abstract, types, notices, MeSH
  litsearch.py related  PMID [--max 20]                        PubMed similar articles
  litsearch.py citedby  PMID [--max 20]                        PubMed Central articles citing PMID
  litsearch.py epmc     "query" [--max 20]                     Europe PMC (MEDLINE, PMC, preprints)
  litsearch.py fulltext PMCID [--out FILE]                     open-access full text with tables (Europe PMC)
  litsearch.py crossref "query" [--max 10]                     Crossref bibliographic search
  litsearch.py doi      DOI                                    Crossref (or DataCite) record with update notices
  litsearch.py trial    NCT01234567                            one ClinicalTrials.gov record
  litsearch.py ctgov    "query" [--max 20]                     ClinicalTrials.gov search (API v2)
  litsearch.py log      [--format md|csv] [--log FILE]         export the search log as a table

The log goes to $CITECHECK_LOG, or to ./search_log.jsonl in the current directory when it is unset. During a check,
export CITECHECK_LOG=WORK/search_log.jsonl first so ad-hoc lookups land in the run's log (the prompts written by
make_batches.py already set it for agents). Spacing between requests is shared by all processes on the machine, so
many agents can run this at once without tripping NCBI's or Crossref's limits.

Exit codes: 0 found; 1 not found (or no log to export); 2 bad arguments (for example a DOI that is not a DOI);
3 the lookup failed after retries.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scholarly as sc  # noqa: E402


def show_record(r):
    print("=" * 100)
    ids = "  ".join("%s: %s" % (k.upper(), r[k]) for k in ("pmid", "doi", "pmcid", "nct") if r.get(k))
    print(ids)
    print("Title: %s" % r.get("title", ""))
    au = r.get("authors") or []
    print("Authors (%d): %s" % (len(au), ", ".join(("%s %s" % (a["family"], a.get("initials", ""))).strip() for a in au[:25]) + (" ..." if len(au) > 25 else "")))
    src = r.get("journal_full") or r.get("journal", "")
    if r.get("journal") and r.get("journal") != src:
        src += " (%s)" % r["journal"]
    src += ". %s" % r.get("year", "")
    if r.get("volume"):
        src += ";%s" % r["volume"] + ("(%s)" % r["issue"] if r.get("issue") else "") + (":%s" % r["pages"] if r.get("pages") else "")
    print("Source: %s" % src)
    if r.get("epub"):
        label = "Electronic publication" if r.get("epub_source") == "electronic" else "PubMed record date (no electronic date in the record)"
        print("%s: %04d-%02d-%02d" % ((label,) + tuple(r["epub"])))
    if r.get("pubtypes"):
        print("Types: %s" % "; ".join(t for t in r["pubtypes"] if t))
    for n in r.get("notices", []):
        print("NOTICE %s: %s %s [%s]" % (n["kind"].upper(), n.get("label", ""), n.get("ref", ""), n["via"]))
    if r.get("mesh"):
        print("MeSH: %s" % "; ".join(r["mesh"]))
    print("Abstract: %s" % (r.get("abstract") or "(none in the record)"))


def cmd_pubmed(a):
    count, ids, tr = sc.pubmed_search(a.query, a.max, a.sort, a.tag)
    print("# PubMed count=%d showing=%d query=%s" % (count, len(ids), a.query))
    if tr:
        print("# translation: %s" % tr[:600])
    for line in sc.pubmed_summaries(ids):
        print(line)


def cmd_count(a):
    count, _, _ = sc.pubmed_search(a.query, 0, "relevance", a.tag)
    print(count)


def cmd_fetch(a):
    recs = sc.pubmed_fetch(a.pmids)
    sc.log_query("pubmed-fetch", " ".join(a.pmids), len(recs), len(recs), a.tag)
    for p in a.pmids:
        if p in recs:
            show_record(recs[p])
        else:
            print("=" * 100)
            print("PMID %s: NOT FOUND in PubMed" % p)
    return 0 if len(recs) == len(set(a.pmids)) else 1


def _links(a, linkname, label):
    ids = sc.pubmed_links(a.pmid, linkname)
    sc.log_query("pubmed-" + label, a.pmid, len(ids), min(len(ids), a.max), a.tag)
    print("# %s for PMID %s: %d total, showing %d" % (label, a.pmid, len(ids), min(len(ids), a.max)))
    for line in sc.pubmed_summaries(ids[:a.max]):
        print(line)


def cmd_related(a):
    _links(a, "pubmed_pubmed", "similar")


def cmd_citedby(a):
    _links(a, "pubmed_pubmed_citedin", "citedby")


def cmd_epmc(a):
    hits, res = sc.epmc_search(a.query, a.max, "lite", a.tag, use_cache=False)
    print("# EuropePMC hitCount=%s showing=%d query=%s" % (hits, len(res), a.query))
    for r in res:
        print("%s:%s | PMID %s | %s | %s | %s | %s | %s | %s | OA:%s | doi:%s" % (
            r.get("source"), r.get("id"), r.get("pmid", ""), r.get("pmcid", ""), r.get("pubYear", ""),
            (r.get("authorString") or "")[:60], r.get("title", ""), r.get("journalTitle", ""), r.get("pubType", ""),
            r.get("isOpenAccess", ""), r.get("doi", "")))


def cmd_fulltext(a):
    pmcid = a.pmcid.upper() if a.pmcid.upper().startswith("PMC") else "PMC" + a.pmcid
    xml = sc.epmc_fulltext_xml(pmcid)
    if not xml:
        sc.log_query("europepmc-fulltext", pmcid, 0, 0, a.tag)
        print("# No open-access full text available for %s (it may be in PMC under a licence that blocks reuse)" % pmcid)
        return 1
    text = sc.jats_to_text(xml)
    sc.log_query("europepmc-fulltext", pmcid, 1, 1, a.tag)
    if a.out:
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as fh:
            fh.write(text)
        print("# wrote %d characters to %s" % (len(text), a.out))
    else:
        print(text)
    return 0


def cmd_crossref(a):
    recs = sc.crossref_search(a.query, a.max, a.tag, use_cache=False)
    print("# Crossref showing=%d query=%s" % (len(recs), a.query))
    for r in recs:
        first = r["authors"][0]["family"] if r["authors"] else ""
        print("doi:%s | %s | %s | %s | %s | %s | score %s" % (r["doi"], r["year"], first, r["title"], r["journal_full"], r["type"], r.get("crossref_score")))


def cmd_doi(a):
    if not sc.normalize_doi(a.doi):
        print("# not a DOI: %s (a DOI looks like 10.1234/abc)" % a.doi, file=sys.stderr)
        return 2
    r = sc.crossref_work(a.doi)
    db = "crossref"
    if r is None:
        reg = sc.doi_registered(a.doi)
        r = sc.datacite_work(a.doi) if reg else None
        db = "datacite" if r else db
        if r is None:
            sc.log_query("doi", a.doi, 0, 0, a.tag)
            print("# DOI %s: %s" % (sc.normalize_doi(a.doi), "registered at doi.org but no Crossref/DataCite metadata" if reg else "NOT FOUND (doi.org does not know it)"))
            return 1
    sc.log_query("doi-" + db, a.doi, 1, 1, a.tag)
    show_record(r)
    return 0


def cmd_trial(a):
    r = sc.ctgov_study(a.nct)
    sc.log_query("clinicaltrials.gov-record", a.nct, 1 if r else 0, 1 if r else 0, a.tag)
    if not r:
        print("# %s: NOT FOUND in ClinicalTrials.gov" % a.nct)
        return 1
    print("%s: %s" % (r["nct"], r["title"]))
    print("Lead sponsor: %s" % (r["authors"][0]["family"] if r["authors"] else ""))
    print(r["abstract"])
    return 0


def cmd_ctgov(a):
    total, studies = sc.ctgov_search(a.query, a.max, a.tag)
    print("# ClinicalTrials.gov total=%s showing=%d query=%s" % (total, len(studies), a.query))
    for s in studies:
        ps = s.get("protocolSection", {})
        idm, st, des = ps.get("identificationModule", {}), ps.get("statusModule", {}), ps.get("designModule", {})
        print("%s | %s | start %s | %s | n=%s | %s | sponsor: %s" % (
            idm.get("nctId"), st.get("overallStatus"), (st.get("startDateStruct") or {}).get("date", ""), des.get("studyType", ""),
            (des.get("enrollmentInfo") or {}).get("count", ""), idm.get("briefTitle", ""),
            ((ps.get("sponsorCollaboratorsModule") or {}).get("leadSponsor") or {}).get("name", "")))


def cmd_log(a):
    path = a.log or sc.settings["log_path"]
    if not os.path.exists(path):
        print("# no search log at %s (set CITECHECK_LOG or pass --log)" % os.path.abspath(path), file=sys.stderr)
        return 1
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                rows.append(json.loads(line))
    rows.sort(key=lambda r: r.get("ts_utc", ""))
    cols = ["ts_utc", "db", "query", "count", "returned", "tag"]
    if a.format == "csv":
        w = csv.writer(sys.stdout)
        w.writerow(cols)
        for r in rows:
            w.writerow([r.get(c, "") for c in cols])
        return 0
    print("| Date (UTC) | Database | Query | Hits | Returned | Tag |")
    print("| --- | --- | --- | --- | --- | --- |")
    for r in rows:
        print("| %s | %s | %s | %s | %s | %s |" % tuple(str(r.get(c, "")).replace("|", "/") for c in cols))
    by_db = {}
    for r in rows:
        by_db[r.get("db")] = by_db.get(r.get("db"), 0) + 1
    print("\n%d logged queries: %s" % (len(rows), ", ".join("%s %d" % kv for kv in sorted(by_db.items()))))
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd")

    def add(name, fn, *pos, **opts):
        s = sub.add_parser(name)
        for x in pos:
            if x.endswith("+"):
                s.add_argument(x[:-1], nargs="+")
            else:
                s.add_argument(x)
        for k, v in opts.items():
            s.add_argument("--" + k, **v)
        s.add_argument("--tag", default="")
        s.set_defaults(f=fn)

    add("pubmed", cmd_pubmed, "query", max={"type": int, "default": 20}, sort={"default": "relevance", "choices": ["relevance", "pub_date"]})
    add("count", cmd_count, "query")
    add("fetch", cmd_fetch, "pmids+")
    add("related", cmd_related, "pmid", max={"type": int, "default": 20})
    add("citedby", cmd_citedby, "pmid", max={"type": int, "default": 20})
    add("epmc", cmd_epmc, "query", max={"type": int, "default": 20})
    add("fulltext", cmd_fulltext, "pmcid", out={"default": ""})
    add("crossref", cmd_crossref, "query", max={"type": int, "default": 10})
    add("doi", cmd_doi, "doi")
    add("trial", cmd_trial, "nct")
    add("ctgov", cmd_ctgov, "query", max={"type": int, "default": 20})
    add("log", cmd_log, format={"default": "md", "choices": ["md", "csv"]}, log={"default": ""})
    a = p.parse_args(argv)
    if not getattr(a, "f", None):
        p.print_help()
        return 2
    try:
        return a.f(a) or 0
    except sc.FetchError as e:
        print("# lookup failed: %s" % e, file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
