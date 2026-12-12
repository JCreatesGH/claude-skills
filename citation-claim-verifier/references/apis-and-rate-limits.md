# APIs, rate limits and quirks

All lookups go through `scripts/scholarly.py`: one place for the User-Agent, throttling, retries, caching and the
search log. Everything here is a public, documented, read-only API that needs no account.

## Endpoints used

| Source | Endpoint | Used for |
| --- | --- | --- |
| PubMed (NCBI E-utilities) | `https://eutils.ncbi.nlm.nih.gov/entrez/eutils/` `esearch`, `efetch` (XML), `esummary`, `elink` | records, abstracts, publication types, CommentsCorrections (retraction, erratum, expression of concern), searches, related and citing articles |
| Crossref | `https://api.crossref.org/works/{doi}` and `/works?query.bibliographic=` | DOI records, `updated-by` / `update-to` notices (publisher and Retraction Watch), bibliographic search for references without identifiers |
| doi.org handle API | `https://doi.org/api/handles/{doi}` | does a DOI exist at all, whatever its registration agency (`responseCode` 1 = yes, 100 = no) |
| DataCite | `https://api.datacite.org/dois/{doi}` | arXiv, Zenodo, figshare, many datasets and preprints |
| Europe PMC | `https://www.ebi.ac.uk/europepmc/webservices/rest/search`, `/{PMCID}/fullTextXML` | DOI or PMCID to PMID, open-access status, title search, open-access full text with tables |
| ClinicalTrials.gov v2 | `https://clinicaltrials.gov/api/v2/studies/{NCT}` and `/studies?query.term=` | registry records: status, design, enrollment, outcomes, whether results are posted |

## Rate limits and how the scripts respect them

| Host key | Minimum spacing | Published guidance |
| --- | --- | --- |
| `ncbi` | 0.40 s (0.11 s with `NCBI_API_KEY`) | about 3 requests/second without a key, 10 with one |
| `crossref` (single DOI) | 0.30 s, one request in flight | public pool: 5 requests/second, concurrency 1 |
| `crossref_search` (`/works?query...`) | 1.10 s, one request in flight | public pool: 1 request/second, concurrency 1 |
| `epmc` | 0.15 s | no hard published limit; keep it modest |
| `ctgov` | 1.30 s | bursts are throttled; slow and steady works |
| `doiorg`, `datacite` | 0.25 s | modest use is fine |

- **The spacing is shared by every process on the machine.** Each request takes an `fcntl.flock` on a per-host lock
  file under `$CITECHECK_HOME/ratelimit/` and records the time it went out. Twenty agents calling `litsearch.py` at once
  therefore queue politely instead of each spacing only its own calls. (On Windows, where `fcntl` does not exist, the
  spacing is per process only; run fewer agents there.)
- **Crossref allows one request in flight.** Its public pool answers with `x-rate-limit-limit`,
  `x-rate-limit-interval` and `x-concurrency-limit` headers; on 2026-12-12 they read 5 per 1s for a single DOI, 1 per
  1s for a search, and concurrency 1 for both. Spacing alone is not enough there: with a slow answer, several agents
  would each start a request on time and still have several in flight, and Crossref answers with 429. So both
  Crossref host keys share a `crossref.inflight.lock` that is held until the response arrives. The polite pool
  (`CITECHECK_MAILTO` set) allows more; the scripts keep the public-pool pace either way. These limits change: check
  the headers (`curl -s -D - -o /dev/null "https://api.crossref.org/works?rows=0"`) if you see 429s.
- **Retries:** HTTP 429 and 5xx and network errors back off exponentially (1, 2, 4, 8 s and so on, capped at 60 s) and
  honour `Retry-After`. After 6 tries the call raises `FetchError`; `litsearch.py` exits with code 3, and
  `check_citations.py` records a `lookup` warning on the affected sources, never a "not found", and exits 2.
- **Cache:** responses are cached on disk under `$CITECHECK_HOME/http/` (default `~/.cache/citation-claim-verifier`)
  for `CITECHECK_CACHE_DAYS` days (default 7), keyed by URL with any contact address or API key removed. A 404 is
  cached too, so a fabricated DOI is not looked up twice. `check_citations.py --refresh` or `CITECHECK_NO_CACHE=1`
  bypasses the cache: do this for a final run, because retraction status changes.

## Identity: what is sent

- User-Agent: `citation-claim-verifier/<version> (python-urllib; reference checking)`. No personal data.
- **No email address is sent unless you set one.** `CITECHECK_MAILTO=you@example.org` adds it as Crossref's
  `mailto` parameter (which moves you to Crossref's faster "polite" pool) and NCBI's `email` parameter. Leave it unset
  in shared or public setups.
- `NCBI_API_KEY` (optional) raises the NCBI limit. Keys and addresses are stripped from cache keys and from the search
  log.

## Where retraction and correction signals come from

| Signal | Where | Notes |
| --- | --- | --- |
| `CommentsCorrections RefType=` `RetractionIn`, `RetractedandRepublishedIn`, `ErratumIn`, `CorrectedandRepublishedIn`, `ExpressionOfConcernIn`, `UpdateIn` | PubMed XML | the cited article is retracted (and possibly republished), corrected, under an expression of concern, or updated; `RefSource` names the notice. These are the RefType values in the current PubMed DTD (`pubmed_250101.dtd`); PubMed has no partial-retraction RefType (Crossref has a `partial_retraction` update type) |
| `PublicationType` "Retracted Publication" | PubMed XML, Europe PMC `pubTypeList` | set even when the notice link is missing |
| `RetractionOf`, `ErratumFor`, `ExpressionOfConcernFor` | PubMed XML | the cited item **is** a notice, not a research article |
| `RepublishedIn`, `RetractedandRepublishedFrom`, `CorrectedandRepublishedFrom` | PubMed XML | republication links, reported as information |
| `updated-by` with `type` retraction, correction, expression_of_concern, withdrawal | Crossref | `source: "retraction-watch"` marks Retraction Watch data (now in Crossref); `source: "publisher"` marks the publisher's own deposit |
| `update-to` | Crossref | the cited DOI is itself a notice |
| Title starting "RETRACTED:" / "WITHDRAWN:" | Crossref and some publishers | Elsevier renames retracted articles; the prefix is stripped before title comparison and reported as a notice |

The same notice often appears in both PubMed and Crossref. `check_citations.py` merges them by the notice's DOI and
shows every place it was found (for example `[pubmed, crossref:retraction-watch]`).

## Quirks that cause false alarms (and what the scripts do)

- **DOI only in `ArticleIdList`.** Many PubMed records carry the DOI in `PubmedData/ArticleIdList`, not in the article
  `ELocationID`. The parser reads both.
- **DOIs are case-insensitive and often typed with junk.** `normalize_doi` lower-cases, strips `https://doi.org/`,
  `doi:`, trailing punctuation and an unbalanced closing parenthesis. The original casing is kept for display.
- **Online-first vs issue year.** A paper published online in December and in an issue in January has two honest
  years. The check passes either year (`ArticleDate DateType="Electronic"`, issue date, Crossref issued and
  published-online) and warns, not fails, when off by one.
- **The PubMed "pubmed" history date is not the publication date.** It is when the record was created. It is used only
  as a labelled fallback and never as an accepted year.
- **Crossref search always returns something.** `query.bibliographic` ranks; it never says "no match". A made-up NEJM
  reference still gets a top hit (with a low score). A hit is accepted only when the title is very similar (0.9 or
  more) and the year or first author agrees, or fairly similar (0.8 or more) and both agree. Otherwise the reference
  is reported as not found, with the closest candidate shown.
- **Subtitles and "The".** Title similarity also accepts a typed title that is the record's title minus its subtitle.
  Journal matching knows NLM abbreviations ("N Engl J Med" matches "The New England journal of medicine") and drops
  "(London, England)"-style qualifiers.
- **Collective authors.** "Open Science Collaboration" or a trial group is treated as one author name.
- **arXiv and Zenodo DOIs are not in Crossref.** They are DataCite DOIs: a Crossref 404 is followed by the doi.org
  handle check and DataCite before anything is called fabricated.
- **ClinicalTrials.gov full records are large.** The script asks only for the modules it needs (`fields=`), about 70 KB
  instead of about 2 MB for a big trial. Unknown NCT numbers return 404.
- **PMC ID converter.** The old NCBI idconv endpoint now redirects; DOI/PMCID to PMID mapping is done through
  Europe PMC instead, in OR-batches of 10.
- **HTML pages.** PubMed, PMC and many publisher pages answer automated fetches with a block page or a challenge.
  Use the APIs above; do not scrape.

## Search log

Every lookup appends a JSON line to `$CITECHECK_LOG` (default `./search_log.jsonl` in the current directory) or, for
`check_citations.py`, to `WORK/search_log.jsonl`. The agent prompts set `CITECHECK_LOG` to `WORK/search_log.jsonl`;
run `export CITECHECK_LOG=WORK/search_log.jsonl` before your own `litsearch.py` calls so everything lands in one log:

```json
{"ts_utc": "2026-01-01T12:00:00Z", "db": "pubmed", "query": "\"example therapy\"[tiab]", "count": 42, "returned": 20, "tag": "background"}
```

`litsearch.py log --format md` (or `--log WORK/search_log.jsonl`) turns it into a table for a methods section or a
PRISMA-S style search appendix (database, date, exact query, hits). Search queries can reveal unpublished work: keep
the log out of public repositories (this skill's `.gitignore` excludes `search_log.jsonl` and `work*/`).
