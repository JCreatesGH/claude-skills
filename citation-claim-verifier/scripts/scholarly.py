"""Shared plumbing for the citation-claim-verifier scripts (Python 3.9+, standard library only).

- HTTP GET with a per-host request spacing shared across processes (flock on a lock file), exponential
  backoff on 429/5xx and network errors, and an on-disk response cache with a time-to-live.
- A JSONL search log (UTC time, database, exact query, hit count, returned, tag) for PRISMA-S style reporting.
- Clients and parsers for PubMed E-utilities, Crossref, Europe PMC, ClinicalTrials.gov v2, doi.org and DataCite.
- Text helpers used by the mechanical checks (title similarity, surname and journal matching, DOI normalization).

Environment (all optional):
  CITECHECK_MAILTO      contact email for Crossref's polite pool and NCBI's email parameter. Unset by default:
                        nothing identifying is sent unless you set it.
  NCBI_API_KEY          NCBI key; raises the E-utilities allowance from about 3 to 10 requests per second.
  CITECHECK_HOME        cache and lock directory (default ~/.cache/citation-claim-verifier).
  CITECHECK_CACHE_DAYS  cache lifetime in days (default 7). Retraction status changes, so keep it short.
  CITECHECK_NO_CACHE    set to 1 to ignore cached responses (fresh responses are still written).
  CITECHECK_LOG         search log path (default ./search_log.jsonl).
"""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from difflib import SequenceMatcher

try:  # POSIX only. On Windows the throttle falls back to spacing within one process.
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

VERSION = "1.0.0"
UA = "citation-claim-verifier/%s (python-urllib; reference checking)" % VERSION


def _env(name, default=""):
    return (os.environ.get(name) or default).strip()


HOME = _env("CITECHECK_HOME") or os.path.join(os.path.expanduser("~"), ".cache", "citation-claim-verifier")
MAILTO = _env("CITECHECK_MAILTO")
NCBI_API_KEY = _env("NCBI_API_KEY")
try:
    CACHE_SECONDS = float(_env("CITECHECK_CACHE_DAYS", "7")) * 86400
except ValueError:
    CACHE_SECONDS = 7 * 86400

# Minimum spacing in seconds between requests to each host, shared by every process on the machine.
SPACING = {
    "ncbi": 0.11 if NCBI_API_KEY else 0.40,  # NCBI allows about 3 req/s without a key, 10 with one
    "crossref": 0.30,  # single-DOI lookups: public pool sends x-rate-limit-limit 5 per 1s
    "crossref_search": 1.10,  # /works?query...: public pool sends x-rate-limit-limit 1 per 1s
    "epmc": 0.15,
    "ctgov": 1.30,  # conservative; the service throttles bursts
    "doiorg": 0.25,
    "datacite": 0.25,
}
# Hosts that allow only one request in flight at a time (Crossref sends x-concurrency-limit: 1). Requests in the same
# group hold a shared lock for the whole request, across processes, not only while waiting for their slot.
CONCURRENCY_GROUP = {"crossref": "crossref", "crossref_search": "crossref"}

settings = {
    "cache_read": _env("CITECHECK_NO_CACHE").lower() not in ("1", "true", "yes"),
    "cache_write": True,
    "log_path": _env("CITECHECK_LOG") or "search_log.jsonl",
}

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
CROSSREF = "https://api.crossref.org/works"
EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest/"
CTGOV = "https://clinicaltrials.gov/api/v2/studies"
SECRET_PARAMS = ("api_key", "email", "mailto")


class FetchError(RuntimeError):
    """A request failed after all retries, or returned an unexpected HTTP status."""


# --------------------------------------------------------------------------------------------- HTTP


def _redact(url):
    parts = urllib.parse.urlsplit(url)
    q = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True) if k not in SECRET_PARAMS]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(q)))


def _cache_path(url):
    h = hashlib.sha256(_redact(url).encode("utf-8")).hexdigest()
    return os.path.join(HOME, "http", h[:2], h + ".json")


def cache_read(url):
    if not settings["cache_read"]:
        return None
    p = _cache_path(url)
    try:
        with open(p, encoding="utf-8") as fh:
            rec = json.load(fh)
    except (OSError, ValueError):
        return None
    if time.time() - rec.get("fetched", 0) > CACHE_SECONDS:
        return None
    return rec


def cache_write(url, status, body):
    if not settings["cache_write"]:
        return
    p = _cache_path(url)
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".%d.tmp" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"url": _redact(url), "fetched": time.time(), "status": status, "body": body}, fh)
        os.replace(tmp, p)
    except OSError:
        pass  # a cache failure must never break a check


_local_last = {}
_local_lock = threading.Lock()


def _space(host):
    """Wait until SPACING[host] seconds have passed since the last request to host by ANY process, then record now."""
    spacing = SPACING.get(host, 0.3)
    if fcntl is None:
        with _local_lock:
            wait = spacing - (time.time() - _local_last.get(host, 0.0))
            if wait > 0:
                time.sleep(wait)
            _local_last[host] = time.time()
        return
    lockdir = os.path.join(HOME, "ratelimit")
    os.makedirs(lockdir, exist_ok=True)
    with open(os.path.join(lockdir, host + ".lock"), "a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            fh.seek(0)
            raw = fh.read().strip()
            try:
                last = float(raw) if raw else 0.0
            except ValueError:
                last = 0.0
            wait = spacing - (time.time() - last)
            if wait > 0:
                time.sleep(wait)
            fh.seek(0)
            fh.truncate()
            fh.write(repr(time.time()))
            fh.flush()
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


@contextlib.contextmanager
def host_slot(host):
    """Context for one request to host: spacing is shared by every process, and for hosts in CONCURRENCY_GROUP the
    group lock is held until the request finishes, so parallel agents keep at most one request in flight there."""
    group = CONCURRENCY_GROUP.get(host)
    if group is None or fcntl is None:
        _space(host)
        yield
        return
    lockdir = os.path.join(HOME, "ratelimit")
    os.makedirs(lockdir, exist_ok=True)
    with open(os.path.join(lockdir, group + ".inflight.lock"), "a+") as gh:
        fcntl.flock(gh, fcntl.LOCK_EX)
        try:
            _space(host)
            yield
        finally:
            fcntl.flock(gh, fcntl.LOCK_UN)


def throttle(host):
    """Wait for host's spacing slot without making a request (kept for callers and tests)."""
    with host_slot(host):
        pass


def _fetch(url, headers, timeout):
    """One raw request. Returns (status, body_bytes, headers). Tests replace this function."""
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        try:
            body = e.read()
        except Exception:  # noqa: BLE001
            body = b""
        return e.code, body, dict(e.headers or {})


def get(url, host, accept=None, use_cache=True, tries=6, timeout=45):
    """GET url politely. Returns the body as text, or None for 404/410. Raises FetchError otherwise."""
    if use_cache:
        hit = cache_read(url)
        if hit is not None:
            return hit.get("body")
    headers = {"User-Agent": UA}
    if accept:
        headers["Accept"] = accept
    delay, last_err = 1.0, None
    for attempt in range(tries):
        try:
            with host_slot(host):
                status, body, hdrs = _fetch(url, headers, timeout)
        except (urllib.error.URLError, OSError) as e:  # timeouts and connection resets are OSErrors
            last_err = e
            if attempt < tries - 1:
                time.sleep(delay)
                delay = min(delay * 2, 60)
            continue
        if status == 200:
            text = body.decode("utf-8", errors="replace")
            cache_write(url, 200, text)  # also on a refresh, so the next cached read is the fresh answer
            return text
        if status in (404, 410):
            cache_write(url, status, None)
            return None
        if status in (429, 500, 502, 503, 504):
            last_err = FetchError("HTTP %d from %s" % (status, host))
            retry_after = 0.0
            try:
                retry_after = float((hdrs or {}).get("Retry-After") or 0)
            except ValueError:
                pass
            if attempt < tries - 1:
                time.sleep(min(max(delay, retry_after), 60))
                delay = min(delay * 2, 60)
            continue
        snippet = body[:200].decode("utf-8", errors="replace") if body else ""
        raise FetchError("HTTP %d for %s: %s" % (status, _redact(url), snippet))
    raise FetchError("giving up on %s after %d tries: %s" % (_redact(url), tries, last_err))


def get_json(url, host, use_cache=True):
    text = get(url, host, accept="application/json", use_cache=use_cache)
    return json.loads(text) if text else None


def log_query(db, query, count, returned, tag=""):
    """Append one line to the search log. Every database query goes here so the search can be reported."""
    rec = {"ts_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "db": db, "query": query,
           "count": count, "returned": returned, "tag": tag}
    path = settings["log_path"]
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        if fcntl is not None:
            fcntl.flock(fh, fcntl.LOCK_EX)
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        if fcntl is not None:
            fcntl.flock(fh, fcntl.LOCK_UN)


# --------------------------------------------------------------------------------------------- text helpers


def strip_accents(s):
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c))


def norm(s):
    """Lowercase, accent-free, punctuation-free, single-spaced."""
    s = strip_accents(s).lower()
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"[^\w\s]|_", " ", s)
    return re.sub(r"\s+", " ", s).strip()


NOTICE_PREFIX = re.compile(r"^\s*(retracted( article)?|retraction|withdrawn|removed|expression of concern)\s*[:\-–\u2014]\s*", re.I)


def strip_notice_prefix(title):
    """Crossref prefixes retracted titles with 'RETRACTED:'. Strip it before comparing titles."""
    return NOTICE_PREFIX.sub("", title or "")


def title_similarity(a, b):
    """0..1. Tolerates case, accents, punctuation, a 'RETRACTED:' prefix and a dropped subtitle."""
    a, b = norm(strip_notice_prefix(a)), norm(strip_notice_prefix(b))
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    ratio = SequenceMatcher(None, a, b).ratio()
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    if len(short.split()) >= 4 and long_.startswith(short):
        ratio = max(ratio, 0.95)  # subtitle omitted
    return round(ratio, 3)


def title_contained(title, text):
    """Share of the title's words found in text, for references whose title could not be parsed."""
    tw = norm(strip_notice_prefix(title)).split()
    if not tw:
        return 0.0
    words = set(norm(text).split())
    return round(sum(1 for w in tw if w in words) / len(tw), 3)


def surname_key(s):
    return norm(s).replace(" ", "")


def surname_match(typed, recorded):
    """True/False, or None when either side is empty. Handles accents, hyphens and particles (van der Berg)."""
    a, b = surname_key(typed), surname_key(recorded)
    if not a or not b:
        return None
    if a == b:
        return True
    if min(len(a), len(b)) >= 3 and (a.endswith(b) or b.endswith(a)):
        return True
    if max(len(a), len(b)) > 12:  # collective authors: "WHO Working Group" vs "World Health Organization ..."
        return a in b or b in a
    return False


_JSTOP = {"the", "of", "and", "for", "in", "on", "a", "an", "de", "la", "le", "der", "und"}


def _jtokens(s):
    s = re.sub(r"\([^)]*\)", " ", s or "")
    return [w for w in norm(s.replace("&", " and ")).split() if w not in _JSTOP]


def journal_match(typed, *candidates):
    """Abbreviation-aware: 'N Engl J Med' matches 'The New England journal of medicine'."""
    t = _jtokens(typed)
    if not t:
        return None
    seen = False
    for c in candidates:
        cn = _jtokens(c)
        if not cn:
            continue
        seen = True
        if t == cn:
            return True
        if len(t) == len(cn) and (all(y.startswith(x) for x, y in zip(t, cn)) or all(x.startswith(y) for x, y in zip(t, cn))):
            return True
        if "".join(t) == "".join(cn):
            return True
    return False if seen else None


DOI_CORE = re.compile(r"10\.\d{4,9}/\S+")


def normalize_doi(s):
    """'https://doi.org/10.1000/ABC.' -> '10.1000/abc'. DOIs are case-insensitive; trailing punctuation is not part of them."""
    if not s:
        return ""
    s = urllib.parse.unquote(s.strip())
    s = re.sub(r"^(?:https?://)?(?:dx\.)?doi\.org/", "", s, flags=re.I)
    s = re.sub(r"^doi:\s*", "", s, flags=re.I)
    m = DOI_CORE.search(s)
    if not m:
        return ""
    d = m.group(0)
    while d and d[-1] in ".,;:'\"]}>":
        d = d[:-1]
    while d.endswith(")") and d.count(")") > d.count("("):
        d = d[:-1]
    return d.lower()


def _int(s):
    try:
        return int(s)
    except (TypeError, ValueError):
        return None


def initials_of(given):
    parts = [p for p in re.split(r"[\s.\-]+", given or "") if p]
    out = ""
    for p in parts:
        if p.isupper() and len(p) <= 3:  # already initials ("AJ")
            out += p
        else:
            out += p[0].upper()
    return out


# --------------------------------------------------------------------------------------------- PubMed


def _eu_params(params):
    params = dict(params)
    params.setdefault("tool", "citation-claim-verifier")
    if MAILTO:
        params.setdefault("email", MAILTO)
    if NCBI_API_KEY:
        params.setdefault("api_key", NCBI_API_KEY)
    return params


def eutils(endpoint, use_cache=True, **params):
    return get(EUTILS + endpoint + "?" + urllib.parse.urlencode(_eu_params(params)), "ncbi", use_cache=use_cache)


def _t(el):
    return re.sub(r"\s+", " ", "".join(el.itertext())).strip() if el is not None else ""


def expand_pages(pg):
    """'1234-9' -> '1234-1239'; leaves e-locators and full ranges unchanged."""
    m = re.fullmatch(r"([A-Za-z]*)(\d+)-([A-Za-z]*)(\d+)", pg or "")
    if not m:
        return pg or ""
    p1, a, p2, b = m.groups()
    if len(b) < len(a):
        b = a[: len(a) - len(b)] + b
    return "%s%s-%s%s" % (p1, a, p2 or p1, b) if p1 else "%s-%s" % (a, b)


# CommentsCorrections RefType values from the PubMed DTD (pubmed_250101.dtd) that change how a work can be cited.
# PubMed has no partial-retraction RefType; Crossref's partial_retraction update type is handled in CROSSREF_NOTICE.
PUBMED_NOTICE = {
    "RetractionIn": "retraction", "RetractedandRepublishedIn": "retraction", "ErratumIn": "correction",
    "CorrectedandRepublishedIn": "correction", "ExpressionOfConcernIn": "expression_of_concern", "UpdateIn": "update",
    "RepublishedIn": "republished", "RetractedandRepublishedFrom": "republished", "CorrectedandRepublishedFrom": "republished",
    "RetractionOf": "is_notice", "ErratumFor": "is_notice", "ExpressionOfConcernFor": "is_notice",
}
PUBTYPE_NOTICE = {
    "retracted publication": "retraction", "retraction of publication": "is_notice",
    "published erratum": "is_notice", "expression of concern": "is_notice",
}


def _pubmed_authors(parent):
    out = []
    for au in parent.findall("AuthorList/Author"):
        if au.find("CollectiveName") is not None:
            out.append({"family": _t(au.find("CollectiveName")), "given": "", "initials": "", "collective": True})
        else:
            out.append({"family": _t(au.find("LastName")), "given": _t(au.find("ForeName")),
                        "initials": _t(au.find("Initials")), "suffix": _t(au.find("Suffix")), "collective": False})
    return out


def parse_pubmed_xml(xml_text):
    """efetch XML -> {pmid: record}. Handles journal articles and NCBI Bookshelf records."""
    out = {}
    if not xml_text:
        return out
    root = ET.fromstring(xml_text)
    for art in root.findall(".//PubmedArticle"):
        mc = art.find("MedlineCitation")
        pmid = _t(mc.find("PMID"))
        a = mc.find("Article")
        j = a.find("Journal")
        ji = j.find("JournalIssue")
        pd = ji.find("PubDate") if ji is not None else None
        year = _t(pd.find("Year")) if pd is not None else ""
        if not year and pd is not None:
            m = re.search(r"\d{4}", _t(pd.find("MedlineDate")))
            year = m.group(0) if m else ""
        ids = {e.get("IdType"): _t(e) for e in art.findall("PubmedData/ArticleIdList/ArticleId")}
        doi = next((_t(e) for e in a.findall("ELocationID") if e.get("EIdType") == "doi"), "") or ids.get("doi", "")
        pages_raw = _t(a.find("Pagination/MedlinePgn"))
        pages = expand_pages(pages_raw)
        if not pages:
            pages = next((_t(e) for e in a.findall("ELocationID") if e.get("EIdType") == "pii" and re.fullmatch(r"e\d+", _t(e))), "")
        epub, epub_source = None, ""
        # The electronic publication date is the article's ArticleDate DateType="Electronic". PubMed's "pubmed"
        # history date is only the date the record was created and can be days later, so it is a labelled fallback.
        for ad in a.findall("ArticleDate"):
            if ad.get("DateType") == "Electronic":
                y, m_, d = _int(_t(ad.find("Year"))), _int(_t(ad.find("Month"))), _int(_t(ad.find("Day")))
                if y and m_ and d:
                    epub, epub_source = [y, m_, d], "electronic"
        if epub is None:
            for h in art.findall("PubmedData/History/PubMedPubDate"):
                if h.get("PubStatus") == "pubmed":
                    y, m_, d = _int(_t(h.find("Year"))), _int(_t(h.find("Month"))), _int(_t(h.find("Day")))
                    if y and m_ and d:
                        epub, epub_source = [y, m_, d], "pubmed-record-date"
        pubtypes = [_t(p) for p in a.findall("PublicationTypeList/PublicationType")]
        notices = []
        for c in mc.findall("CommentsCorrectionsList/CommentsCorrections"):
            kind = PUBMED_NOTICE.get(c.get("RefType", ""))
            if kind:
                notices.append({"kind": kind, "label": c.get("RefType"), "via": "pubmed", "ref": _t(c.find("RefSource")),
                                "id": "PMID " + _t(c.find("PMID")) if c.find("PMID") is not None else ""})
        for pt in pubtypes:
            kind = PUBTYPE_NOTICE.get(pt.lower())
            if kind and not any(n["kind"] == kind for n in notices):
                notices.append({"kind": kind, "label": "Publication type: " + pt, "via": "pubmed", "ref": "", "id": ""})
        abstract = []
        for t in a.findall("Abstract/AbstractText"):
            lab = t.get("Label")
            abstract.append((lab + ": " if lab else "") + _t(t))
        years = sorted({y for y in (year, str(epub[0]) if epub_source == "electronic" else "") if y})
        out[pmid] = {
            "source_db": "pubmed", "pmid": pmid, "doi": normalize_doi(doi), "doi_display": doi.strip(), "pmcid": ids.get("pmc", ""),
            "title": _t(a.find("ArticleTitle")) or _t(a.find("VernacularTitle")), "authors": _pubmed_authors(a),
            "journal": _t(mc.find("MedlineJournalInfo/MedlineTA")) or _t(j.find("ISOAbbreviation")),
            "journal_full": _t(j.find("Title")), "journal_iso": _t(j.find("ISOAbbreviation")),
            "year": year, "years": years, "volume": _t(ji.find("Volume")) if ji is not None else "",
            "issue": _t(ji.find("Issue")) if ji is not None else "", "pages": pages, "pages_raw": pages_raw or pages,
            "epub": epub, "epub_source": epub_source,
            "pubtypes": pubtypes, "notices": notices, "abstract": "\n".join(abstract),
            "mesh": [_t(m.find("DescriptorName")) for m in mc.findall("MeshHeadingList/MeshHeading")],
            "status": _t(art.find("PubmedData/PublicationStatus")),
            "url": "https://pubmed.ncbi.nlm.nih.gov/%s/" % pmid,
        }
    for book in root.findall(".//PubmedBookArticle"):
        bd = book.find("BookDocument")
        pmid = _t(bd.find("PMID"))
        b = bd.find("Book")
        year = _t(b.find("PubDate/Year")) if b is not None else ""
        ids = {e.get("IdType"): _t(e) for e in bd.findall("ArticleIdList/ArticleId")}
        authors = _pubmed_authors(bd) or (_pubmed_authors(b) if b is not None else [])
        abstract = " ".join(_t(t) for t in bd.findall("Abstract/AbstractText"))
        out[pmid] = {
            "source_db": "pubmed", "pmid": pmid, "doi": normalize_doi(ids.get("doi", "")), "pmcid": "",
            "title": _t(bd.find("ArticleTitle")) or (_t(b.find("BookTitle")) if b is not None else ""),
            "authors": authors, "journal": _t(b.find("BookTitle")) if b is not None else "", "journal_full": "",
            "journal_iso": "", "year": year, "years": [year] if year else [], "volume": "", "issue": "", "pages": "",
            "epub": None, "pubtypes": ["Book"], "notices": [], "abstract": abstract, "mesh": [], "status": "",
            "url": "https://pubmed.ncbi.nlm.nih.gov/%s/" % pmid,
        }
    return out


def pubmed_fetch(pmids, use_cache=True):
    """{pmid: record} for the PMIDs that exist. Missing PMIDs are simply absent."""
    out = {}
    pmids = [p for p in dict.fromkeys(str(x).strip() for x in pmids) if p.isdigit()]
    for i in range(0, len(pmids), 100):
        chunk = pmids[i:i + 100]
        xml = eutils("efetch.fcgi", use_cache=use_cache, db="pubmed", id=",".join(chunk), retmode="xml")
        out.update(parse_pubmed_xml(xml))
    return out


def pubmed_search(term, retmax=20, sort="relevance", tag="", log=True):
    js = json.loads(eutils("esearch.fcgi", use_cache=False, db="pubmed", term=term, retmode="json", retmax=retmax, sort=sort))
    er = js.get("esearchresult", {})
    ids = er.get("idlist", [])
    count = int(er.get("count", 0) or 0)
    if log:
        log_query("pubmed", term, count, len(ids), tag)
    return count, ids, er.get("querytranslation", "")


def pubmed_summaries(ids):
    """Compact esummary lines for search output."""
    out = []
    for i in range(0, len(ids), 150):
        chunk = ids[i:i + 150]
        js = json.loads(eutils("esummary.fcgi", db="pubmed", id=",".join(chunk), retmode="json"))
        res = js.get("result", {})
        for pmid in chunk:
            r = res.get(pmid)
            if not r:
                continue
            authors = r.get("authors") or []
            doi = next((x["value"] for x in r.get("articleids", []) if x.get("idtype") == "doi"), "")
            out.append("PMID %s | %s | %s | %s | %s | %s | doi:%s" % (
                pmid, (r.get("pubdate") or "")[:4], authors[0]["name"] if authors else "", (r.get("title") or "").strip(),
                r.get("source", ""), ";".join(r.get("pubtype") or []), doi))
    return out


def pubmed_links(pmid, linkname):
    js = json.loads(eutils("elink.fcgi", use_cache=False, dbfrom="pubmed", db="pubmed", id=pmid, linkname=linkname, retmode="json"))
    for ls in js.get("linksets", []):
        for ldb in ls.get("linksetdbs", []):
            if ldb.get("linkname") == linkname:
                return [str(x) for x in ldb.get("links", [])]
    return []


# --------------------------------------------------------------------------------------------- Crossref


def _crossref_params(params):
    params = dict(params)
    if MAILTO:
        params.setdefault("mailto", MAILTO)
    return params


CROSSREF_NOTICE = {
    "retraction": "retraction", "partial_retraction": "partial_retraction", "withdrawal": "withdrawal",
    "removal": "withdrawal", "correction": "correction", "erratum": "correction", "corrigendum": "correction",
    "expression_of_concern": "expression_of_concern", "addendum": "correction", "clarification": "correction",
    "new_version": "update", "new_edition": "update",
}


def _date_year(obj):
    try:
        return str(obj["date-parts"][0][0])
    except (KeyError, IndexError, TypeError):
        return ""


def jats_strip(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or "")).strip()


def parse_crossref_work(m):
    title = (m.get("title") or [""])[0]
    sub = (m.get("subtitle") or [""])
    authors = []
    for a in m.get("author") or []:
        if a.get("family"):
            authors.append({"family": a.get("family", ""), "given": a.get("given", ""),
                            "initials": initials_of(a.get("given", "")), "collective": False})
        elif a.get("name"):
            authors.append({"family": a["name"], "given": "", "initials": "", "collective": True})
    years = []
    for k in ("issued", "published-print", "published-online", "published"):
        y = _date_year(m.get(k) or {})
        if y and y not in years:
            years.append(y)
    notices = []
    for u in m.get("updated-by") or []:
        kind = CROSSREF_NOTICE.get((u.get("type") or "").lower(), "update")
        notices.append({"kind": kind, "label": u.get("label") or u.get("type", ""), "via": "crossref:" + (u.get("source") or "publisher"),
                        "ref": "doi:" + (u.get("DOI") or ""), "id": u.get("DOI", ""), "date": _date_year(u.get("updated") or {})})
    if NOTICE_PREFIX.match(title or "") and not any(n["kind"] in ("retraction", "partial_retraction", "withdrawal") for n in notices):
        notices.append({"kind": "retraction", "label": "Title marked: " + title.split(":")[0], "via": "crossref:title", "ref": "", "id": ""})
    for u in m.get("update-to") or []:
        notices.append({"kind": "is_notice", "label": "This item is a %s notice for doi:%s" % (u.get("type", "update"), u.get("DOI", "")),
                        "via": "crossref:" + (u.get("source") or "publisher"), "ref": "doi:" + (u.get("DOI") or ""), "id": u.get("DOI", "")})
    rel = m.get("relation") or {}
    return {
        "source_db": "crossref", "doi": normalize_doi(m.get("DOI", "")), "doi_display": m.get("DOI", ""), "pmid": "", "pmcid": "",
        "title": strip_notice_prefix(title) + ((": " + sub[0]) if sub and sub[0] and sub[0] not in title else ""),
        "raw_title": title, "authors": authors, "journal": (m.get("short-container-title") or [""])[0] or (m.get("container-title") or [""])[0],
        "journal_full": (m.get("container-title") or [""])[0], "journal_iso": (m.get("short-container-title") or [""])[0],
        "year": years[0] if years else "", "years": years, "volume": m.get("volume", ""), "issue": m.get("issue", ""),
        "pages": m.get("page", ""), "epub": None, "type": m.get("type", ""), "pubtypes": [m.get("type", "")],
        "notices": notices, "abstract": jats_strip(m.get("abstract", "")), "publisher": m.get("publisher", ""),
        "preprint_of": [r.get("id") for r in rel.get("is-preprint-of", [])],
        "has_preprint": [r.get("id") for r in rel.get("has-preprint", [])],
        "url": "https://doi.org/" + normalize_doi(m.get("DOI", "")),
    }


def crossref_work(doi, use_cache=True):
    doi = normalize_doi(doi)
    if not doi:
        return None
    url = CROSSREF + "/" + urllib.parse.quote(doi, safe="/():;") + "?" + urllib.parse.urlencode(_crossref_params({}))
    js = get_json(url.rstrip("?"), "crossref", use_cache=use_cache)
    return parse_crossref_work(js["message"]) if js and js.get("message") else None


def crossref_search(bibliographic, rows=5, tag="", log=True, use_cache=True):
    params = _crossref_params({"query.bibliographic": bibliographic[:400], "rows": rows,
                               "select": "DOI,title,subtitle,author,issued,published-print,published-online,container-title,short-container-title,type,score"})
    js = get_json(CROSSREF + "?" + urllib.parse.urlencode(params), "crossref_search", use_cache=use_cache)
    msg = (js or {}).get("message", {})
    items = msg.get("items", [])
    if log:
        log_query("crossref", bibliographic[:400], msg.get("total-results", 0), len(items), tag)
    out = []
    for it in items:
        rec = parse_crossref_work(it)
        rec["crossref_score"] = it.get("score")
        out.append(rec)
    return out


def doi_registered(doi):
    """True if doi.org knows the DOI (any registration agency), False if not, None on error."""
    doi = normalize_doi(doi)
    try:
        js = get_json("https://doi.org/api/handles/" + urllib.parse.quote(doi, safe="/():;"), "doiorg")
    except (FetchError, ValueError):
        return None
    if js is None:
        return False
    return js.get("responseCode") == 1


def datacite_work(doi):
    doi = normalize_doi(doi)
    try:
        js = get_json("https://api.datacite.org/dois/" + urllib.parse.quote(doi, safe="/():;"), "datacite")
    except (FetchError, ValueError):
        return None
    if not js or "data" not in js:
        return None
    at = js["data"].get("attributes", {})
    authors = []
    for c in at.get("creators") or []:
        if c.get("familyName"):
            authors.append({"family": c["familyName"], "given": c.get("givenName", ""), "initials": initials_of(c.get("givenName", "")), "collective": False})
        elif c.get("name"):
            authors.append({"family": c["name"].split(",")[0], "given": "", "initials": "", "collective": c.get("nameType") == "Organizational"})
    year = str(at.get("publicationYear") or "")
    rtype = (at.get("types") or {}).get("resourceTypeGeneral", "")
    return {
        "source_db": "datacite", "doi": doi, "pmid": "", "pmcid": "", "title": ((at.get("titles") or [{}])[0]).get("title", ""),
        "authors": authors, "journal": at.get("publisher") if isinstance(at.get("publisher"), str) else (at.get("publisher") or {}).get("name", ""),
        "journal_full": "", "journal_iso": "", "year": year, "years": [year] if year else [], "volume": "", "issue": "", "pages": "",
        "epub": None, "type": rtype, "pubtypes": [rtype], "notices": [], "abstract": " ".join(d.get("description", "") for d in at.get("descriptions") or [] if d.get("descriptionType") == "Abstract"),
        "url": "https://doi.org/" + doi,
    }


# --------------------------------------------------------------------------------------------- Europe PMC


def epmc_search(query, page_size=25, result_type="lite", tag="", log=True, use_cache=True):
    url = EPMC + "search?" + urllib.parse.urlencode({"query": query, "format": "json", "pageSize": page_size, "resultType": result_type})
    js = get_json(url, "epmc", use_cache=use_cache) or {}
    res = js.get("resultList", {}).get("result", [])
    if log:
        log_query("europepmc", query, js.get("hitCount", 0), len(res), tag)
    return js.get("hitCount", 0), res


def epmc_pubtypes(r):
    if isinstance(r.get("pubTypeList"), dict):
        return [p.lower() for p in r["pubTypeList"].get("pubType", [])]
    return [p.strip().lower() for p in (r.get("pubType") or "").split(";") if p.strip()]


def epmc_lookup(dois=(), pmcids=(), tag="resolve"):
    """Map DOIs and PMCIDs to Europe PMC records (pmid, pmcid, open-access flag) in OR-batches of 10."""
    out = {}
    terms = [("DOI", normalize_doi(d)) for d in dois if normalize_doi(d)] + [("PMCID", p.upper()) for p in pmcids if p]
    for i in range(0, len(terms), 10):
        chunk = terms[i:i + 10]
        q = " OR ".join('%s:"%s"' % (f, v) for f, v in chunk)
        _, res = epmc_search(q, page_size=100, result_type="lite", tag=tag)
        for r in res:
            d = normalize_doi(r.get("doi", ""))
            for f, v in chunk:
                if (f == "DOI" and d == v) or (f == "PMCID" and (r.get("pmcid") or "").upper() == v):
                    prev = out.get(v)
                    if prev is None or (r.get("source") == "MED" and prev.get("source") != "MED"):
                        out[v] = r
    return out


def epmc_fulltext_xml(pmcid):
    pmcid = pmcid.upper() if pmcid.upper().startswith("PMC") else "PMC" + pmcid
    return get(EPMC + pmcid + "/fullTextXML", "epmc", accept="application/xml")


def jats_to_text(xml_text):
    """JATS article XML (Europe PMC or PMC) -> readable text with section titles, tables, figure captions, references."""
    root = ET.fromstring(xml_text)
    if root.tag != "article" and root.find(".//article") is not None:
        root = root.find(".//article")
    lines = []

    def walk(el):
        tag = el.tag
        if tag == "table-wrap":
            lines.append("\n[TABLE] %s %s" % (_t(el.find("label")), _t(el.find("caption"))))
            for tr in el.iter("tr"):
                lines.append(" | ".join(_t(c) for c in tr if c.tag in ("td", "th")))
            for fn in el.iter("table-wrap-foot"):
                lines.append("[TABLE NOTE] " + _t(fn))
            return
        if tag == "fig":
            lines.append("\n[FIGURE] %s %s" % (_t(el.find("label")), _t(el.find("caption"))))
            return
        if tag == "title":
            lines.append("\n## " + _t(el))
            return
        if tag == "p":
            lines.append(_t(el))
            return
        if tag == "ref-list":
            refs = el.findall(".//ref")
            lines.append("\n## References (count=%d)" % len(refs))
            for ref in refs:
                lines.append("- " + _t(ref)[:400])
            return
        for ch in el:
            walk(ch)

    front = root.find("front")
    if front is not None:
        lines.append("# " + _t(front.find(".//article-title")))
        ab = front.find(".//abstract")
        if ab is not None:
            lines.append("## Abstract\n" + _t(ab))
    for part in ("body", "back"):
        el = root.find(part)
        if el is not None:
            walk(el)
    return "\n".join(lines)


# --------------------------------------------------------------------------------------------- ClinicalTrials.gov

CTGOV_FIELDS = "IdentificationModule,StatusModule,SponsorCollaboratorsModule,DesignModule,DescriptionModule,OutcomesModule,ConditionsModule,HasResults"


def parse_ctgov_study(js):
    ps = js.get("protocolSection", {})
    idm, st = ps.get("identificationModule", {}), ps.get("statusModule", {})
    des, desc = ps.get("designModule", {}), ps.get("descriptionModule", {})
    outc = ps.get("outcomesModule", {})
    start = (st.get("startDateStruct") or {}).get("date", "")
    sponsor = ((ps.get("sponsorCollaboratorsModule") or {}).get("leadSponsor") or {}).get("name", "")
    enroll = des.get("enrollmentInfo") or {}
    summary = "\n".join(x for x in [
        "Brief summary: " + desc.get("briefSummary", "") if desc.get("briefSummary") else "",
        "Status: %s; start %s; completion %s; results posted: %s" % (st.get("overallStatus", ""), start,
                                                                     (st.get("completionDateStruct") or {}).get("date", ""), js.get("hasResults")),
        "Design: %s %s; enrollment %s (%s)" % (des.get("studyType", ""), ",".join(des.get("phases") or []), enroll.get("count", ""), enroll.get("type", "")),
        "Conditions: " + "; ".join((ps.get("conditionsModule") or {}).get("conditions", [])),
        "Primary outcomes: " + " | ".join("%s (%s)" % (o.get("measure", ""), o.get("timeFrame", "")) for o in outc.get("primaryOutcomes", [])),
        "Secondary outcomes: " + " | ".join(o.get("measure", "") for o in outc.get("secondaryOutcomes", [])[:15]),
    ] if x)
    return {
        "source_db": "clinicaltrials.gov", "nct": idm.get("nctId", ""), "doi": "", "pmid": "", "pmcid": "",
        "title": idm.get("officialTitle") or idm.get("briefTitle", ""), "brief_title": idm.get("briefTitle", ""),
        "authors": [{"family": sponsor, "given": "", "initials": "", "collective": True}] if sponsor else [],
        "journal": "ClinicalTrials.gov", "journal_full": "ClinicalTrials.gov", "journal_iso": "", "year": start[:4],
        "years": [start[:4]] if start else [], "volume": "", "issue": "", "pages": "", "epub": None,
        "type": "trial-registration", "pubtypes": ["Trial registration"], "notices": [], "abstract": summary,
        "overall_status": st.get("overallStatus", ""), "has_results": bool(js.get("hasResults")),
        "url": "https://clinicaltrials.gov/study/" + idm.get("nctId", ""),
    }


def ctgov_study(nct, use_cache=True):
    js = get_json(CTGOV + "/" + nct.upper() + "?" + urllib.parse.urlencode({"fields": CTGOV_FIELDS}), "ctgov", use_cache=use_cache)
    return parse_ctgov_study(js) if js else None


def ctgov_search(term, page_size=20, tag="", log=True):
    fields = "NCTId,BriefTitle,OverallStatus,StartDate,EnrollmentCount,StudyType,LeadSponsorName,PrimaryOutcomeMeasure"
    url = CTGOV + "?" + urllib.parse.urlencode({"query.term": term, "pageSize": page_size, "countTotal": "true", "fields": fields})
    js = get_json(url, "ctgov", use_cache=False) or {}
    studies = js.get("studies", [])
    total = js.get("totalCount", len(studies))
    if log:
        log_query("clinicaltrials.gov", term, total, len(studies), tag)
    return total, studies
