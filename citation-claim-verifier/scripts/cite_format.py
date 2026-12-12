#!/usr/bin/env python3
"""Build reference-list entries from database records, so no reference is typed by hand.

  cite_format.py [--style ama|vancouver] [--json] ID [ID ...]     IDs: PMIDs, DOIs or PMC IDs

AMA (11th edition) and Vancouver (ICMJE/NLM) layouts, from PubMed records when the work is in PubMed and from
Crossref otherwise. Page ranges are written in full for AMA (1234-9 -> 1234-1239) and shortened for Vancouver
(1204-1222 -> 1204-22, NLM style; ranges with letters such as S12-S19 are left as the record has them). It keeps
collective authors and uses the article's electronic publication date for ahead-of-print items. Check the output
against your journal's instructions: house styles differ in details (italics, issue numbers, author limits).

Exit code 1 if any identifier is not found (with or without --json), else 0.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scholarly  # noqa: E402

MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]
# Words kept capitalized when a Title Case title is converted to sentence case.
PROPER = {"bayesian", "gaussian", "poisson", "cox", "kaplan", "meier", "pearson", "spearman", "wilcoxon", "fisher",
          "bland", "altman", "markov", "monte", "carlo", "european", "american", "african", "asian", "australian",
          "canadian", "chinese", "english", "french", "german", "indian", "italian", "japanese", "spanish",
          "covid-19", "sars-cov-2", "i", "ii", "iii", "iv"}


def sentence_case(title):
    """Convert Title Case to sentence case; leave titles that are already sentence case alone."""
    words = title.split(" ")
    long_words = [w for w in words if len(w) > 3 and w[:1].isalpha()]
    if not long_words or sum(w[0].isupper() for w in long_words) / len(long_words) < 0.6:
        return title
    out = []
    after_colon = False
    for i, w in enumerate(words):
        core = re.sub(r"^[^A-Za-z0-9]+|[^A-Za-z0-9]+$", "", w)
        keep = (i == 0 or after_colon or not core or core.isupper() or any(c.isupper() for c in core[1:])
                or any(c.isdigit() for c in core) or core.lower() in PROPER)
        out.append(w if keep else w.lower())
        after_colon = w.endswith(":")
    return " ".join(out)


def _name(a, with_suffix=True):
    if a.get("collective"):
        return a["family"]
    ini = a.get("initials") or scholarly.initials_of(a.get("given", ""))
    parts = [a.get("family", ""), ini]
    if with_suffix and a.get("suffix"):
        parts.append(a["suffix"])
    return " ".join(p for p in parts if p)


def _authors(authors, limit, keep):
    if not authors:
        return ""
    if len(authors) <= limit:
        return ", ".join(_name(a) for a in authors) + ". "
    return ", ".join(_name(a) for a in authors[:keep]) + ", et al. "


def _title(rec, recase):
    t = scholarly.strip_notice_prefix(rec.get("title") or "").strip()
    if t.startswith("[") and t.endswith("]."):
        t = t[1:-2] + "."  # PubMed brackets translated titles
    if recase:
        t = sentence_case(t)
    if not t.endswith((".", "?", "!")):
        t += "."
    return t


def ama(rec):
    """AMA 11th edition: up to 6 authors, else first 3 + et al; abbreviated journal; doi."""
    names = _authors(rec.get("authors") or [], 6, 3)
    journal = (rec.get("journal_iso") or rec.get("journal") or "").replace(".", "")
    vol, iss, pg = rec.get("volume", ""), rec.get("issue", ""), scholarly.expand_pages(rec.get("pages", ""))
    if vol:
        src = "%s. %s;%s" % (journal, rec.get("year", ""), vol) + ("(%s)" % iss if iss else "") + (":%s" % pg if pg else "") + "."
    elif rec.get("epub") and rec.get("epub_source", "electronic") == "electronic":
        y, m, d = rec["epub"]
        src = "%s. Published online %s %d, %d." % (journal, MONTHS[m - 1], d, y)
    else:
        src = "%s. %s." % (journal, rec.get("year", ""))
    doi = " doi:%s" % (rec.get("doi_display") or rec["doi"]) if rec.get("doi") else ""
    return "%s%s %s%s" % (names, _title(rec, True), src, doi)


def short_pages(pg):
    """NLM page ranges drop the leading digits the end page repeats: '1204-1222' -> '1204-22', '123-129' -> '123-9'.
    Anything other than a plain digit range (e-locators, 'S12-S19') is returned unchanged."""
    m = re.fullmatch(r"\s*(\d+)\s*[-\u2013]\s*(\d+)\s*", pg or "")
    if not m:
        return pg or ""
    a, b = m.groups()
    if a == b:
        return a
    if len(b) != len(a) or int(b) < int(a):
        return "%s-%s" % (a, b)  # already short ('1234-9') or not a plain ascending range
    i = 0
    while i < len(a) - 1 and a[i] == b[i]:
        i += 1
    return "%s-%s" % (a, b[i:])


def vancouver(rec):
    """ICMJE/NLM Vancouver: up to 6 authors, else first 6 + et al; journal abbreviation; PMID-free."""
    names = _authors(rec.get("authors") or [], 6, 6)
    journal = (rec.get("journal") or rec.get("journal_iso") or "").replace(".", "")
    vol, iss, pg = rec.get("volume", ""), rec.get("issue", ""), short_pages(rec.get("pages_raw") or rec.get("pages", ""))
    src = "%s. %s" % (journal, rec.get("year", ""))
    if vol:
        src += ";%s" % vol + ("(%s)" % iss if iss else "") + (":%s" % pg if pg else "")
    src += "."
    doi = " doi:%s" % (rec.get("doi_display") or rec["doi"]) if rec.get("doi") else ""
    return "%s%s %s%s" % (names, _title(rec, False), src, doi)


STYLES = {"ama": ama, "vancouver": vancouver}


def lookup(ids):
    """Resolve PMIDs, DOIs and PMCIDs to records (PubMed first, Crossref as fallback)."""
    out = {}
    pmids = [i for i in ids if i.isdigit()]
    dois = [scholarly.normalize_doi(i) for i in ids if scholarly.normalize_doi(i)]
    pmcids = [i.upper() for i in ids if re.fullmatch(r"(?i)pmc\d+", i)]
    epmc = scholarly.epmc_lookup(dois, pmcids, tag="format") if (dois or pmcids) else {}
    for key, r in epmc.items():
        if r.get("pmid"):
            pmids.append(r["pmid"])
    recs = scholarly.pubmed_fetch(pmids)
    for i in ids:
        d = scholarly.normalize_doi(i)
        if i.isdigit():
            out[i] = recs.get(i)
        elif d:
            pm = (epmc.get(d) or {}).get("pmid")
            out[i] = recs.get(pm) if pm and recs.get(pm) else (scholarly.crossref_work(d) or scholarly.datacite_work(d))
        elif i.upper() in epmc:
            out[i] = recs.get(epmc[i.upper()].get("pmid", ""))
        else:
            out[i] = None
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ids", nargs="+")
    ap.add_argument("--style", choices=sorted(STYLES), default="ama")
    ap.add_argument("--json", action="store_true", help="print records (with notices) plus the formatted entry")
    a = ap.parse_args(argv)
    recs = lookup(a.ids)
    if a.json:
        print(json.dumps({k: (dict(v, formatted=STYLES[a.style](v)) if v else None) for k, v in recs.items()}, indent=1, ensure_ascii=False))
        return 1 if any(v is None for v in recs.values()) else 0
    missing = 0
    for i in a.ids:
        r = recs.get(i)
        if r is None:
            missing += 1
            print("%s\tNOT FOUND" % i)
        else:
            flag = "".join(" [%s: %s]" % (n["kind"].replace("_", " ").upper(), (n.get("ref") or n.get("label", ""))[:90])
                           for n in r.get("notices", []) if n["kind"] in ("retraction", "partial_retraction", "withdrawal", "expression_of_concern"))
            print("%s\t%s%s" % (i, STYLES[a.style](r), flag))
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
