#!/usr/bin/env python3
"""Resolve every cited source against public databases and run the mechanical checks.

  check_citations.py WORK/citations.json --out WORK [--no-search] [--refresh]

For every source (reference entry, citation-field item, or bare identifier in the text):
  1. Resolve it. PMID -> PubMed. DOI -> Crossref, else doi.org + DataCite. DOI/PMCID -> Europe PMC (PMID,
     open-access status). NCT -> ClinicalTrials.gov. No identifier -> Crossref bibliographic search, then a
     Europe PMC title search, accepting a hit only when title AND author or year agree.
  2. Compare what the document typed (first author, year, title, journal, DOI vs PMID) with the record.
  3. Collect retraction, expression-of-concern, correction and update notices from PubMed (CommentsCorrections and
     publication types), Crossref (updated-by, which carries Retraction Watch data) and the record title.
Writes WORK/sources.json (sources, records, abstracts, checks, citing uses), WORK/mechanical_report.md and
appends every lookup to WORK/search_log.jsonl.

Exit codes: 0 no errors; 1 at least one source has status "error"; 2 the run is incomplete because a database lookup
failed (host down, rate-limited after all retries, or an unreadable answer). On 2 the reports are still written, the
affected sources carry a "lookup" warning, and rerunning later is enough: answers that did arrive are cached.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import scholarly as sc  # noqa: E402
from cite_format import ama  # noqa: E402
import xml.etree.ElementTree as ET  # noqa: E402

LOOKUP_ERRORS = (sc.FetchError, ValueError, ET.ParseError)  # ValueError covers a non-JSON 200 answer

ID_TYPES = ("pmid", "doi", "pmcid", "nct")
SEVERITY = {"retraction": "fail", "partial_retraction": "fail", "withdrawal": "fail", "expression_of_concern": "warn",
            "correction": "warn", "update": "warn", "is_notice": "warn", "republished": "info"}
NOTICE_TEXT = {"retraction": "RETRACTED", "partial_retraction": "PARTLY RETRACTED", "withdrawal": "WITHDRAWN",
               "expression_of_concern": "Expression of concern", "correction": "Correction/erratum",
               "update": "Updated version exists", "is_notice": "Cited item is itself a notice", "republished": "Republished"}


# ------------------------------------------------------------------------------------------ build sources


def build_sources(cit):
    sources, id_map, entry_src = {}, {}, {}

    def new(variant):
        sid = "S%04d" % (len(sources) + 1)
        sources[sid] = {"sid": sid, "variants": [variant], "ids": dict(variant["parsed"]["ids"]), "uses": []}
        return sid

    by_idset = {}
    for e in cit["entries"]:
        ids = e["parsed"]["ids"]
        # Merge before resolving only when the typed identifiers are exactly the same. An entry with a PMID that
        # matches another entry but a different (or extra) DOI stays separate, so a wrong identifier in one entry
        # cannot pollute a correct one; merge_resolved() joins them later if they turn out to be the same record.
        idset = tuple(sorted(ids.items()))
        sid = by_idset.get(idset) if idset else None
        if sid is None:
            sid = new(e)
            if idset:
                by_idset[idset] = sid
        else:
            sources[sid]["variants"].append(e)
        for t, v in ids.items():
            id_map.setdefault((t, v), sid)
        entry_src[e["entry_id"]] = sid
    for u in cit["uses"]:
        for t in u["targets"]:
            sid = None
            if "entry" in t:
                sid = entry_src.get(t["entry"])
            else:
                typ = next((k for k in ID_TYPES if k in t), None)
                if typ:
                    sid = id_map.get((typ, t[typ]))
                    if sid is None:
                        empty = {"first_author": "", "year": "", "year_suffix": "", "title": "", "journal": "", "ids": {typ: t[typ]},
                                 "urls": [], "kind": "identifier", "style": "inline"}
                        sid = new({"entry_id": None, "doc": u["doc"], "label": u["marker"], "label_inferred": False,
                                   "source": "inline_identifier", "text": u["marker"], "parsed": empty})
                        id_map[(typ, t[typ])] = sid
            if sid:
                use = {k: u.get(k) for k in ("use_id", "doc", "location", "style", "marker", "context", "clause", "paragraph", "in_table")}
                if use not in sources[sid]["uses"]:
                    sources[sid]["uses"].append(use)
    return sources


# ------------------------------------------------------------------------------------------ search for id-less entries


def _epmc_as_record(r):
    au = (r.get("authorString") or "").split(",")[0].strip()
    fam = au.rsplit(" ", 1)[0] if " " in au else au
    y = str(r.get("pubYear") or "")
    return {"title": r.get("title", ""), "authors": [{"family": fam}] if fam else [], "years": [y] if y else [],
            "doi": sc.normalize_doi(r.get("doi", "")), "pmid": r.get("pmid", ""), "journal": r.get("journalTitle", "")}


def score(parsed, text, rec):
    t = parsed.get("title") or ""
    ts = sc.title_similarity(t, rec.get("title", "")) if len(t.split()) >= 3 else sc.title_contained(rec.get("title", ""), text)
    y = parsed.get("year") or ""
    years = [x for x in rec.get("years", []) if x]
    y_ok = bool(y) and y in years
    y_near = bool(y) and any(x.isdigit() and abs(int(x) - int(y)) == 1 for x in years)
    a = sc.surname_match(parsed.get("first_author", ""), rec["authors"][0]["family"]) if rec.get("authors") else None
    return ts, y_ok, y_near, a


def accepted(ts, y_ok, y_near, a):
    return (ts >= 0.9 and (y_ok or y_near or a is True)) or (ts >= 0.8 and y_ok and a is True)


def search_entry(v):
    """Find an id-less reference by its text. Returns (ids, note, best_candidate, error); error is a message when a
    search could not be completed, so a miss is not mistaken for proof that the reference does not exist."""
    p, text = v["parsed"], v["text"]
    best, error = None, None
    try:
        cands = sc.crossref_search(text[:300], rows=5, tag="resolve")
    except LOOKUP_ERRORS as e:
        cands, error = [], "Crossref search failed: %s" % e
    for rec in cands:
        s = score(p, text, rec)
        if best is None or s[0] > best[0][0]:
            best = (s, "crossref", rec)
        if accepted(*s):
            return {"doi": rec["doi"]}, "matched by Crossref search (title similarity %.2f)" % s[0], best, None
    title = p.get("title") or ""
    if len(title.split()) >= 4:
        q = 'TITLE:"%s"' % title.replace('"', " ")[:250]
        try:
            _, res = sc.epmc_search(q, page_size=5, tag="resolve")
        except LOOKUP_ERRORS as e:
            res = []
            error = (error + "; " if error else "") + "Europe PMC search failed: %s" % e
        for r in res:
            rec = _epmc_as_record(r)
            s = score(p, text, rec)
            if best is None or s[0] > best[0][0]:
                best = (s, "europepmc", rec)
            if accepted(*s):
                ids = {k: rec[k] for k in ("pmid", "doi") if rec.get(k)}
                return ids, "matched by Europe PMC title search (title similarity %.2f)" % s[0], best, None
    return {}, "no matching record in Crossref or Europe PMC", best, error


# ------------------------------------------------------------------------------------------ resolve


def resolve(sources, do_search=True, refresh=False):
    """Look every source up. Returns {failure key: message} for lookups that could not be completed; a failed lookup
    never becomes a "not found" (which would read as a fabricated reference)."""
    use_cache = not refresh
    found_note, failed = {}, {}
    for s in sources.values():
        v = s["variants"][0]
        if not s["ids"] and do_search:  # web sources too: a made-up journal article often carries a plausible URL
            ids, note, best, err = search_entry(v)
            found_note[s["sid"]] = (note, best)
            s["found_ids"] = ids
            if err and not ids:
                failed["search:" + s["sid"]] = err
        else:
            s["found_ids"] = {}
    dois, pmcids = set(), set()
    for s in sources.values():
        ids = dict(s["ids"], **s["found_ids"])
        if ids.get("doi"):
            dois.add(ids["doi"])
        if ids.get("pmcid"):
            pmcids.add(ids["pmcid"])
    epmc = {}
    if dois or pmcids:
        try:
            epmc = sc.epmc_lookup(sorted(dois), sorted(pmcids), tag="resolve")
        except LOOKUP_ERRORS as e:
            failed["Europe PMC"] = str(e)
    pmids = set()
    for s in sources.values():
        ids = dict(s["ids"], **s["found_ids"])
        if ids.get("pmid"):
            pmids.add(ids["pmid"])
        for key in (ids.get("doi"), ids.get("pmcid")):
            if key and epmc.get(key, {}).get("pmid"):
                pmids.add(epmc[key]["pmid"])
    pubmed = {}
    plist = sorted(pmids)
    for i in range(0, len(plist), 100):  # one failed batch costs at most 100 PMIDs, not the run
        chunk = plist[i:i + 100]
        try:
            pubmed.update(sc.pubmed_fetch(chunk, use_cache=use_cache))
        except LOOKUP_ERRORS as e:
            for p in chunk:
                failed["PMID " + p] = "PubMed: %s" % e
    if pmids:
        sc.log_query("pubmed-fetch", " ".join(plist), len(pubmed), len(pubmed), "resolve")
    all_dois = set(dois) | {r["doi"] for r in pubmed.values() if r.get("doi")}
    crossref, datacite, registered = {}, {}, {}
    for d in sorted(all_dois):
        try:
            rec = sc.crossref_work(d, use_cache=use_cache)
        except LOOKUP_ERRORS as e:
            failed["DOI " + d] = "Crossref: %s" % e
            continue
        sc.log_query("crossref-work", d, 1 if rec else 0, 1 if rec else 0, "resolve")
        if rec:
            crossref[d] = rec
        elif d in dois:  # only chase typed/found DOIs, not ones PubMed supplied
            registered[d] = sc.doi_registered(d)
            sc.log_query("doi.org-handle", d, 1 if registered[d] else 0, 1 if registered[d] else 0, "resolve")
            if registered[d]:
                dc = sc.datacite_work(d)
                sc.log_query("datacite", d, 1 if dc else 0, 1 if dc else 0, "resolve")
                if dc:
                    datacite[d] = dc
    trials = {}
    for s in sources.values():
        n = s["ids"].get("nct")
        if n and n not in trials:
            try:
                trials[n] = sc.ctgov_study(n, use_cache=use_cache)
            except LOOKUP_ERRORS as e:
                trials[n] = None
                failed[n] = "ClinicalTrials.gov: %s" % e
                continue
            sc.log_query("clinicaltrials.gov-record", n, 1 if trials[n] else 0, 1 if trials[n] else 0, "resolve")
    for s in sources.values():
        attach(s, epmc, pubmed, crossref, datacite, registered, trials, found_note.get(s["sid"]), failed)
    return failed


def source_failures(s, epmc, pubmed, failed):
    """The failed lookups that matter for source s, as [(what, message)]."""
    if not failed:
        return []
    ids = dict(s["ids"], **s.get("found_ids", {}))
    keys = []
    if ids.get("pmid"):
        keys.append("PMID " + ids["pmid"])
    for k in (ids.get("doi"), ids.get("pmcid")):
        em = epmc.get(k or "")
        if em and em.get("pmid"):
            keys.append("PMID " + em["pmid"])
    if ids.get("doi") or ids.get("pmcid"):
        keys.append("Europe PMC")
    if ids.get("doi"):
        keys.append("DOI " + ids["doi"])
    rd = (pubmed.get(ids.get("pmid", "")) or {}).get("doi")
    if rd:
        keys.append("DOI " + rd)
    if ids.get("nct"):
        keys.append(ids["nct"])
    keys.append("search:" + s["sid"])
    out = []
    for k in dict.fromkeys(keys):
        if k in failed:
            out.append(("the reference search" if k.startswith("search:") else k, failed[k]))
    return out


def attach(s, epmc, pubmed, crossref, datacite, registered, trials, found, failed=None):
    typed, found_ids = s["ids"], s["found_ids"]
    ids = dict(typed, **found_ids)
    checks = []
    failures = source_failures(s, epmc, pubmed, failed or {})
    for what, err in failures:
        checks.append(("lookup", "warn", "could not check %s: %s. Rerun check_citations.py later" % (what, err)))
    unreachable = {w for w, _ in failures}
    em = epmc.get(ids.get("doi", "")) or epmc.get(ids.get("pmcid", "")) or {}
    pm_rec = pubmed.get(ids.get("pmid", "")) if ids.get("pmid") else None
    epmc_pmid = em.get("pmid", "")
    if pm_rec is None and epmc_pmid:
        pm_rec = pubmed.get(epmc_pmid)
    # Prefer the PubMed record's own DOI: if the typed DOI points elsewhere, ids_agree fails below, and notices are
    # collected for both works so a retraction is not missed whichever identifier is the wrong one.
    doi = (pm_rec or {}).get("doi") or ids.get("doi", "")
    cr_rec = crossref.get(doi) if doi else None
    if cr_rec is None and ids.get("doi"):
        cr_rec = crossref.get(ids["doi"])
    cr_other = crossref.get(ids["doi"]) if ids.get("doi") and ids["doi"] != doi else None
    dc_rec = datacite.get(doi) if doi else (datacite.get(ids["doi"]) if ids.get("doi") else None)
    if dc_rec is None and ids.get("doi"):
        dc_rec = datacite.get(ids["doi"])
    ct_rec = trials.get(typed.get("nct", "")) if typed.get("nct") else None

    # existence of each typed identifier (a failed lookup is reported above, never as "not found")
    if typed.get("pmid") and not (pubmed.get(typed["pmid"]) is None and "PMID " + typed["pmid"] in unreachable):
        checks.append(("resolves", "pass" if pubmed.get(typed["pmid"]) else "fail",
                       "PMID %s %s" % (typed["pmid"], "found in PubMed" if pubmed.get(typed["pmid"]) else "NOT FOUND in PubMed")))
    if typed.get("doi"):
        d = typed["doi"]
        if crossref.get(d) or datacite.get(d):
            checks.append(("resolves", "pass", "DOI %s found in %s" % (d, "Crossref" if crossref.get(d) else "DataCite")))
        elif "DOI " + d in unreachable:
            pass
        elif registered.get(d):
            checks.append(("resolves", "warn", "DOI %s is registered at doi.org but has no Crossref/DataCite metadata; open https://doi.org/%s" % (d, d)))
        elif registered.get(d) is None and d in registered:
            checks.append(("resolves", "warn", "DOI %s could not be checked (doi.org lookup failed)" % d))
        else:
            checks.append(("resolves", "fail", "DOI %s does NOT exist (not in Crossref; doi.org does not know it)" % d))
    if typed.get("pmcid") and not (not epmc.get(typed["pmcid"]) and "Europe PMC" in unreachable):
        ok = bool(epmc.get(typed["pmcid"]))
        checks.append(("resolves", "pass" if ok else "fail", "%s %s" % (typed["pmcid"], "found in Europe PMC" if ok else "NOT FOUND in Europe PMC")))
    if typed.get("nct") and not (not ct_rec and typed["nct"] in unreachable):
        checks.append(("resolves", "pass" if ct_rec else "fail", "%s %s" % (typed["nct"], "found in ClinicalTrials.gov" if ct_rec else "NOT FOUND in ClinicalTrials.gov")))
    kind = s["variants"][0]["parsed"]["kind"]
    if not typed:
        note, best = found or (None, None)
        closest = ""
        if best:
            (ts, y_ok, y_near, a), db, rec = best
            closest = "; closest %s candidate: %s (%s, title similarity %.2f)" % (db, rec.get("title", "")[:120], ", ".join(rec.get("years", [])), ts)
        if found_ids:
            checks.append(("found_by_search", "pass", note + ": " + ", ".join("%s %s" % kv for kv in found_ids.items())))
        elif found is None and kind == "web":
            checks.append(("found_by_search", "info", "web source without DOI/PMID (not searched: --no-search): open the URL and confirm it says what is cited"))
        elif found is None:
            checks.append(("found_by_search", "warn", "not searched (--no-search): no identifier to check; add a DOI/PMID or rerun without --no-search"))
        elif "the reference search" in unreachable:
            pass  # reported as a lookup warning; a failed search is not evidence of fabrication
        elif kind == "web":
            checks.append(("found_by_search", "warn", "not found in Crossref or Europe PMC%s; open the URL and confirm it exists and says what is cited" % closest))
        else:
            sev = "warn" if kind in ("book", "preprint") else "fail"
            msg = note + closest
            if sev == "fail":
                msg += ". Possible fabricated or badly garbled reference"
            else:
                msg += ". Books, reports and preprints are often missing from these indexes; check by hand"
            checks.append(("found_by_search", sev, msg))

    # identifier agreement
    if typed.get("pmid") and typed.get("doi") and pubmed.get(typed["pmid"]):
        rd = pubmed[typed["pmid"]].get("doi", "")
        if rd and rd != typed["doi"]:
            checks.append(("ids_agree", "fail", "typed DOI %s but PMID %s has DOI %s: they point to different records" % (typed["doi"], typed["pmid"], rd)))
        elif not rd:
            checks.append(("ids_agree", "info", "PMID %s has no DOI in PubMed; DOI checked in Crossref instead" % typed["pmid"]))
        else:
            checks.append(("ids_agree", "pass", "DOI and PMID point to the same record"))
    record = pm_rec or cr_rec or dc_rec or ct_rec
    s["record"] = slim(record, em) if record else None
    if record and cr_rec and record is not cr_rec:
        s["record"]["crossref_title"] = cr_rec.get("title", "")

    # metadata comparisons, per typed variant
    if record:
        rec_years = sorted(set(record.get("years", [])) | set((cr_rec or {}).get("years", [])))
        titles = [record.get("title", "")] + ([cr_rec["title"]] if cr_rec else []) + ([ct_rec.get("brief_title", "")] if ct_rec else [])
        journals = [record.get("journal", ""), record.get("journal_full", ""), record.get("journal_iso", "")] + (
            [cr_rec.get("journal_full", ""), cr_rec.get("journal_iso", "")] if cr_rec else [])
        authors = record.get("authors") or (cr_rec or {}).get("authors") or []
        for v in s["variants"]:
            p = v["parsed"]
            where = "%s ref %s" % (v["doc"], v["label"]) if v.get("entry_id") else "%s %s" % (v["doc"], v["label"])
            if p.get("first_author") and authors and record.get("source_db") != "clinicaltrials.gov":
                first = authors[0]["family"]
                if sc.surname_match(p["first_author"], first):
                    checks.append(("first_author", "pass", "%s: first author %s" % (where, first)))
                elif any(sc.surname_match(p["first_author"], a["family"]) for a in authors[1:4]):
                    checks.append(("first_author", "warn", "%s: typed first author '%s' is not first in the record (record: %s)" % (where, p["first_author"], first)))
                else:
                    checks.append(("first_author", "fail", "%s: typed first author '%s' but record's first author is %s" % (where, p["first_author"], first)))
            if p.get("year") and rec_years:
                if p["year"] in rec_years:
                    checks.append(("year", "pass", "%s: year %s" % (where, p["year"])))
                elif any(y.isdigit() and abs(int(y) - int(p["year"])) == 1 for y in rec_years):
                    checks.append(("year", "warn", "%s: typed year %s, record has %s (online-first vs issue year?)" % (where, p["year"], "/".join(rec_years))))
                else:
                    checks.append(("year", "fail", "%s: typed year %s, record has %s" % (where, p["year"], "/".join(rec_years))))
            if p.get("title") and len(p["title"].split()) >= 3:
                ts = max(sc.title_similarity(p["title"], t) for t in titles if t) if any(titles) else 0.0
                res = "pass" if ts >= 0.9 else "warn" if ts >= 0.75 else "fail"
                checks.append(("title", res, "%s: title similarity %.2f%s" % (where, ts, "" if res == "pass" else " (record: %s)" % record.get("title", "")[:160])))
            if p.get("journal") and record.get("source_db") in ("pubmed", "crossref"):
                jm = sc.journal_match(p["journal"], *[j for j in journals if j])
                if jm is False:
                    checks.append(("journal", "warn", "%s: typed journal '%s', record has '%s'" % (where, p["journal"], record.get("journal_full") or record.get("journal"))))
                elif jm:
                    checks.append(("journal", "pass", "%s: journal matches" % where))
        docs = {}
        for v in s["variants"]:
            if v.get("entry_id") and v["source"] == "reference_list":
                docs.setdefault(v["doc"], []).append(v["label"])
        for d, labs in docs.items():
            if len(labs) > 1:
                checks.append(("duplicate", "warn", "%s lists this work more than once: entries %s" % (d, ", ".join(labs))))

    # notices: PubMed and Crossref often report the same notice; merge them by the notice's DOI
    notices = merge_notices([(pm_rec or {}).get("notices", []), (cr_rec or {}).get("notices", []),
                             (cr_other or {}).get("notices", [])])
    if em and "retracted publication" in sc.epmc_pubtypes(em) and not any(n["kind"] == "retraction" for n in notices):
        notices.append({"kind": "retraction", "label": "Europe PMC publication type: Retracted Publication", "via": "europepmc", "ref": "", "id": ""})
    for n in notices:
        checks.append(("notice", SEVERITY.get(n["kind"], "warn"), "%s: %s%s [%s]" % (
            NOTICE_TEXT.get(n["kind"], n["kind"]), n.get("ref") or n.get("label", ""),
            "" if not n.get("ref") or n.get("label", "").startswith(("RetractionIn", "ErratumIn", "ExpressionOfConcernIn", "UpdateIn")) else " (%s)" % n.get("label", ""),
            n["via"])))
    s["notices"] = notices

    # context useful for claim checks
    if record:
        typ = (cr_rec or dc_rec or {}).get("type", "")
        if typ == "posted-content" or (dc_rec and (dc_rec.get("type") or "").lower() == "preprint") or kind == "preprint":
            pub = (cr_rec or {}).get("preprint_of") or []
            checks.append(("preprint", "warn" if pub else "info", "preprint" + ("; a published version exists: %s" % ", ".join(pub) if pub else "; check whether a peer-reviewed version exists")))
        if ct_rec and ct_rec.get("overall_status") in ("WITHDRAWN", "TERMINATED", "SUSPENDED"):
            checks.append(("trial_status", "info", "registry status %s" % ct_rec["overall_status"]))
        if not (record.get("abstract") or "").strip():
            checks.append(("abstract", "info", "no abstract in the record; claim checks need the full text"))
        if s["record"].get("open_access_pmcid"):
            checks.append(("full_text", "info", "open-access full text: litsearch.py fulltext %s" % s["record"]["open_access_pmcid"]))
    s["checks"] = [{"check": c, "result": r, "detail": d} for c, r, d in checks]
    results = {c["result"] for c in s["checks"]}
    if "fail" in results:
        s["status"] = "error"
    elif "warn" in results:
        s["status"] = "warn"
    elif not record and kind == "web" and not failures:
        s["status"] = "unchecked"
    elif not record:
        s["status"] = "unchecked" if not s["checks"] else "warn"
    else:
        s["status"] = "ok"
    s["key"] = source_key(s)


RANK = {"retraction": 0, "partial_retraction": 1, "withdrawal": 1, "expression_of_concern": 2, "correction": 3, "update": 4,
        "is_notice": 5, "republished": 6}


def merge_notices(lists):
    merged = []
    for lst in lists:
        for n in lst:
            n = dict(n)
            n["doi"] = sc.normalize_doi(n.get("ref") or "") or sc.normalize_doi(n.get("id") or "")
            twin = next((m for m in merged if n["doi"] and m.get("doi") == n["doi"]), None)
            if twin is None and not n["doi"]:
                twin = next((m for m in merged if not m.get("doi") and m["kind"] == n["kind"] and m.get("label") == n.get("label")
                             and m.get("ref") == n.get("ref")), None)
            if twin is None:
                merged.append(n)
                continue
            if n["via"] not in twin["via"]:
                twin["via"] += ", " + n["via"]
            if RANK.get(n["kind"], 9) < RANK.get(twin["kind"], 9):
                twin["kind"] = n["kind"]
            if len(n.get("ref", "")) > len(twin.get("ref", "")):
                twin["ref"] = n["ref"]
    return merged


def merge_resolved(sources):
    """Sources that resolved to the same record (e.g. typed with a DOI in one document and found by search in another)
    become one source, unless either has a failing metadata check: a reference typed wrong must be fixed, not folded in."""
    by_key = {}
    for sid in list(sources):
        s = sources[sid]
        if s["key"].startswith("ref:") or any(c["result"] == "fail" and c["check"] != "notice" for c in s["checks"]):
            continue  # a notice is a property of the work, so retracted sources still merge; typing errors do not
        keep = by_key.get(s["key"])
        if keep is None:
            by_key[s["key"]] = s
            continue
        keep["variants"] += s["variants"]
        for u in s["uses"]:
            if u not in keep["uses"]:
                keep["uses"].append(u)
        for c in s["checks"]:
            if c not in keep["checks"]:
                keep["checks"].append(c)
        keep.setdefault("merged_from", []).append(sid)
        docs = {}
        for v in keep["variants"]:
            if v.get("entry_id") and v["source"] == "reference_list":
                docs.setdefault(v["doc"], []).append(v["label"])
        for d, labs in docs.items():
            if len(labs) > 1:
                keep["checks"] = [c for c in keep["checks"] if not (c["check"] == "duplicate" and c["detail"].startswith(d + " "))]
                keep["checks"].append({"check": "duplicate", "result": "warn",
                                       "detail": "%s lists this work more than once: entries %s" % (d, ", ".join(labs))})
        res = {c["result"] for c in keep["checks"]}
        keep["status"] = "error" if "fail" in res else "warn" if "warn" in res else keep["status"]
        del sources[sid]
    return sources


def slim(rec, em):
    keep = ("source_db", "pmid", "doi", "pmcid", "nct", "title", "journal", "journal_full", "year", "volume", "issue",
            "pages", "pubtypes", "abstract", "url", "type", "overall_status", "has_results")
    out = {k: rec.get(k) for k in keep if rec.get(k) not in (None, "", [])}
    out["authors"] = ["%s %s" % (a.get("family", ""), a.get("initials", "")) if not a.get("collective") else a.get("family", "")
                      for a in (rec.get("authors") or [])[:12]]
    out["n_authors"] = len(rec.get("authors") or [])
    if rec.get("source_db") in ("pubmed", "crossref"):
        try:
            out["formatted_ama"] = ama(rec)
        except Exception:  # noqa: BLE001
            pass
    pmcid = rec.get("pmcid") or (em or {}).get("pmcid", "")
    if pmcid:
        out["pmcid"] = pmcid
        if (em or {}).get("isOpenAccess") == "Y" or (em or {}).get("inEPMC") == "Y":
            out["open_access_pmcid"] = pmcid
    return out


def source_key(s):
    r = s.get("record") or {}
    for t in ("pmid", "doi", "nct"):
        v = r.get(t) or s["ids"].get(t) or s.get("found_ids", {}).get(t)
        if v:
            return "%s:%s" % (t, v)
    v = s["variants"][0]
    return "ref:%s:%s" % (v["doc"], v["label"])


# ------------------------------------------------------------------------------------------ report


def short_label(s):
    """'Smith 2020 (doc ref 3)', from what the document typed (so a mismatched entry is named as the author knows it),
    falling back to the record."""
    v = s["variants"][0]
    r = s.get("record") or {}
    first = v["parsed"].get("first_author") or (r.get("authors") or [""])[0]
    who = re.sub(r"\s+[A-Z]{1,4}$", "", first)
    yr = v["parsed"].get("year") or r.get("year") or ""
    where = "; ".join("%s ref %s" % (x["doc"], x["label"]) if x.get("entry_id") else "%s inline %s" % (x["doc"], x["label"]) for x in s["variants"])
    return "%s %s (%s)" % (who, yr, where)


def write_report(path, sources, problems, meta, failed=None):
    order = {"error": 0, "warn": 1, "unchecked": 2, "ok": 3}
    srcs = sorted(sources.values(), key=lambda s: (order.get(s["status"], 9), s["sid"]))
    counts = {k: sum(1 for s in srcs if s["status"] == k) for k in ("error", "warn", "unchecked", "ok")}
    retracted = [s for s in srcs if any(n["kind"] in ("retraction", "partial_retraction", "withdrawal") for n in s.get("notices", []))]
    L = ["# Mechanical citation check", "",
         "Generated %s by check_citations.py %s from %s (%d document(s)). These checks are mechanical: they say whether each "
         "reference exists, matches what was typed, and carries a notice. They do not say whether the source supports the "
         "sentence that cites it; that is the claim check." % (meta["generated"], sc.VERSION, meta["input"], meta["documents"]), "",
         "| Status | Sources |", "| --- | --- |"]
    for k, label in (("error", "Error (fix before submission)"), ("warn", "Warning (check by hand)"), ("unchecked", "Not checkable here (web/grey literature)"), ("ok", "OK")):
        L.append("| %s | %d |" % (label, counts[k]))
    L += ["", "Citing uses: %d across %d sources. Retracted or withdrawn sources: %d." % (sum(len(s["uses"]) for s in srcs), len(srcs), len(retracted)), ""]
    if failed:
        L += ["**Incomplete run:** %d database lookup(s) failed, so some sources could not be checked (see the `lookup` "
              "warnings). Rerun check_citations.py later; answers that did arrive are cached." % len(failed), ""]
    if problems:
        L += ["## Citation linkage problems (from extraction)", ""]
        for p in sorted(problems, key=lambda p: {"error": 0, "warn": 1, "info": 2}.get(p["severity"], 3)):
            L.append("- **%s** %s: %s" % (p["severity"].upper(), p["doc"], p["message"]))
        L.append("")
    for status, title in (("error", "Errors"), ("warn", "Warnings"), ("unchecked", "Not checkable here")):
        group = [s for s in srcs if s["status"] == status]
        if not group:
            continue
        L += ["## %s" % title, ""]
        for s in group:
            r = s.get("record") or {}
            L.append("### %s %s" % (s["sid"], short_label(s)))
            L.append("")
            L.append("- Typed: %s" % s["variants"][0]["text"][:300].replace("|", "/"))
            if r:
                ids = ", ".join("%s %s" % (k.upper(), r[k]) for k in ("pmid", "doi", "pmcid", "nct") if r.get(k))
                L.append("- Record (%s): %s. %s. %s %s. %s" % (r.get("source_db"), ", ".join(r.get("authors", [])[:3]) + (" et al" if r.get("n_authors", 0) > 3 else ""),
                                                             r.get("title", "")[:200].rstrip("."), r.get("journal", ""), r.get("year", ""), ids))
            for c in s["checks"]:
                if c["result"] in ("fail", "warn") or (status == "unchecked" and c["result"] == "info"):
                    L.append("- %s %s: %s" % (c["result"].upper(), c["check"], c["detail"]))
            L.append("- Cited %d time(s)%s" % (len(s["uses"]), (": " + "; ".join("%s %s" % (u["doc"], u["location"]) for u in s["uses"][:4])) if s["uses"] else ""))
            L.append("")
    ok = [s for s in srcs if s["status"] == "ok"]
    if ok:
        L += ["## OK", "", "| Source | Record | Uses |", "| --- | --- | --- |"]
        for s in ok:
            r = s.get("record") or {}
            L.append("| %s %s | %s | %d |" % (s["sid"], short_label(s).replace("|", "/"), s["key"], len(s["uses"])))
        L.append("")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")
    return counts


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("citations", help="citations.json from extract_citations.py")
    ap.add_argument("--out", required=True, help="work directory for sources.json, mechanical_report.md, search_log.jsonl")
    ap.add_argument("--no-search", action="store_true", help="do not search for references that have no DOI/PMID/NCT")
    ap.add_argument("--refresh", action="store_true", help="ignore cached responses (retraction status can change)")
    a = ap.parse_args(argv)
    with open(a.citations, encoding="utf-8") as fh:
        cit = json.load(fh)
    os.makedirs(a.out, exist_ok=True)
    sc.settings["log_path"] = os.path.join(a.out, "search_log.jsonl")
    if a.refresh:
        sc.settings["cache_read"] = False
    sources = build_sources(cit)
    failed = resolve(sources, do_search=not a.no_search, refresh=a.refresh)
    sources = merge_resolved(sources)
    meta = {"generated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "input": os.path.basename(a.citations),
            "documents": len(cit.get("documents", [])), "tool_version": sc.VERSION, "mailto_set": bool(sc.MAILTO),
            "failed_lookups": failed}
    out = {"meta": meta, "problems": cit.get("problems", []), "sources": list(sources.values())}
    with open(os.path.join(a.out, "sources.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1, ensure_ascii=False)
    counts = write_report(os.path.join(a.out, "mechanical_report.md"), sources, cit.get("problems", []), meta, failed)
    print("%d sources: %d error, %d warn, %d unchecked, %d ok; %d citing uses -> %s" % (
        len(sources), counts["error"], counts["warn"], counts["unchecked"], counts["ok"],
        sum(len(s["uses"]) for s in sources.values()), os.path.join(a.out, "mechanical_report.md")))
    if failed:
        print("INCOMPLETE: %d lookup(s) failed (%s); rerun later. Exit 2." % (len(failed), "; ".join(sorted(failed)[:5])), file=sys.stderr)
        return 2
    return 1 if counts["error"] else 0


if __name__ == "__main__":
    sys.exit(main())
