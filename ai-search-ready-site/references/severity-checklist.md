# Severity checklist

Every code `crawl_audit.py` can report, what it measures and the fix. Severities mean:

- **critical**: the page is effectively invisible or truncated for search and AI crawlers. Fix first.
- **high**: the site is crawlable but loses identity, links or structured data that answer engines rely on.
- **medium**: wasted crawl budget, mixed signals, or slow pages. Fix in the same pass if cheap.
- **low**: hygiene. Batch these.
- **info**: a choice you made (for example opting out of AI training). No action needed if intended.

All measurements are on the raw HTML with no JavaScript executed, which is what most AI crawlers
(GPTBot, ClaudeBot, PerplexityBot and friends) and Googlebot's first pass see.

## Critical

| Code | Measured | Fix |
|---|---|---|
| `JS_ONLY_CONTENT` | Fewer than `--min-words` (default 50) words of visible text, plus at least one signal: an empty mount (`#root`, `#app`, `#__next`, `#__nuxt`, `#svelte`, `#main-app`), "requires JavaScript" text, a single-file bundle template, or a page that is mostly script | Render real HTML at build time (SSG), or inject a static prerender block into the mount: `build_seo.mjs` writes it, `inject_seo.py --prerender` places it. The app replaces it on mount. |
| `HEAD_CLOSED_EARLY` | The HTML parser ended `<head>` before important tags (title, description, canonical, robots, og:*, twitter:*), because a body-only element or text appeared first (often a `<div>` inside `<noscript>` in `<head>`) | Keep only meta, link, title, style, script, base and noscript in `<head>`; a head `<noscript>` may hold only link/meta/style. `inject_seo.py --fix-head-noscript` moves the rest into `<body>`. |
| `HEAD_ONLY_IN_TEMPLATE` | Single-file bundle: the description, canonical or lang exist only inside the JSON template, not the outer shell a crawler parses | Put the head block in both layers: `inject_seo.py --bundler`. |
| `HTML_WEIGHT` (over 2 MB or 15 MB) | Uncompressed HTML size. Googlebot for Search reads the first 2 MB of an HTML file; Google's crawlers in general stop at 15 MB. Both limits apply to uncompressed bytes | Move inline images to files, load libraries as cached files, precompile JSX. Aim well under 200 KB. |
| `NOINDEX` | The start page carries `noindex` in a robots meta tag or `X-Robots-Tag` | Remove it, unless the site really should not be found. |
| `ROBOTS_BLOCKS_SEARCH` | robots.txt (RFC 9309 rules) blocks Googlebot or Bingbot from the start URL | Remove the matching Disallow. |
| `ROBOTS_UNREACHABLE` | robots.txt answers 5xx or 429, or the fetch fails (DNS, timeout, reset), after following up to 5 redirects. RFC 9309 section 2.3.1.4 and Google treat this as "disallow everything"; Google stops crawling unless it has a cached copy. The matrix shows every crawler as "blocked (robots.txt unreachable)" | Make `/robots.txt` answer 200, or 404 if you have none. Check the host, CDN or WAF rules and rate limits on that path. |

## High

| Code | Measured | Fix |
|---|---|---|
| `HEAD_TAGS_IN_BODY` | Important head tags found after `<body>` started | Move them into `<head>`. |
| `NOINDEX_IN_SITEMAP` | A sitemap URL is noindex | Drop it from the sitemap or remove the noindex. |
| `CONTROL_FILE_IS_HTML` | robots.txt, sitemap.xml or llms.txt answers 200 with an HTML page (an SPA catch-all rewrite) | Publish the real file, or exclude these paths from the rewrite. |
| `SITEMAP_MISSING` | No sitemap at robots.txt `Sitemap:` lines or `/sitemap.xml` | Generate one (`build_seo.mjs`), reference it from robots.txt, submit it to Search Console and Bing Webmaster Tools. |
| `NO_JSONLD_HOME` | The start page has no `application/ld+json` | Add a JSON-LD `@graph` (WebSite, Person or Organization, ProfilePage, ItemList). |
| `JSONLD_INVALID` | A JSON-LD block does not parse | Generate it with a serializer and escape `<` as `\u003c`; never hand-concatenate. |
| `NO_IDENTITY_SCHEMA` | No Person or Organization node anywhere | One node with a stable `@id`, `alternateName`, `sameAs`; reference it from everything else. |
| `ENTITY_MISSING_HOME` | `--entity` name never appears in the start page's visible no-JS text (title and JSON-LD counts are shown as evidence) | Put one plain identity sentence in static HTML. |
| `CANONICAL_BROKEN` | A canonical points at a 4xx/5xx or unreachable URL | Point it at the exact URL that answers 200. |
| `BROKEN_INTERNAL_LINKS` | An internal `<a href>` target answers 4xx/5xx | Fix the link, or add a 301 for URLs printed elsewhere. |
| `BOT_UA_BLOCKED` | The start URL answers 401/403/429/503 or a challenge page to a crawler user agent but 200 to a browser | Check CDN/WAF bot settings. Confirm in server logs first: a spoofed UA is not the real crawler. |
| `LOCAL_PAGE_MISSING` | `--expect-local DIR`: a page in your publish folder does not answer 200 in production (sync duplicates are reported under `SYNC_DUPLICATES` instead) | Usually a hard-coded deploy copy list that missed a new folder. Copy the whole publish folder instead. |

## Medium

| Code | Measured | Fix |
|---|---|---|
| `HTML_WEIGHT` (over 1 MB) | Uncompressed HTML over 1 MB | As above. |
| `INLINE_IMAGES` | More than `--max-inline-kb` (default 100) of `data:image` bytes on a page | Save images as files; run `check_images.py` in the build to stop regressions. |
| `HEAD_INVALID_ELEMENT` (with stray text) | `<head>` ended early and text spilled into the body, but nothing important was lost | Same fix as `HEAD_CLOSED_EARLY`. Low severity when no text spilled. |
| `ROBOTS_MISSING` | robots.txt answers 4xx (other than 429), or redirects more than 5 times (counted as missing, as Google does) | Publish one with a `Sitemap:` line. |
| `SITEMAP_BAD_URLS` | Sitemap URLs that redirect, fail, or sit on another host | List only canonical URLs that answer 200 directly. |
| `SITEMAP_NOT_CANONICAL` | A sitemap URL whose page declares a different canonical (for example `/support.html` listed, `/support` canonical) | List the canonical URL itself. |
| `ORPHAN_WITHOUT_JS` | A sitemap page that no crawlable `<a href>` reaches (redirects followed, canonicals counted) | Link it from the prerender block, a footer or a blog index. |
| `IDENTITY_SCHEMA_THIN` | Every Person/Organization node lacks `sameAs` (or lacks `alternateName` when you pass more than one `--entity`) | Add profile URLs and the other names people use for you. |
| `ENTITY_SPARSE` | Most pages never name the `--entity` | Add a byline or footer with the name. |
| `CANONICAL_MISSING` (start page) | No canonical on the start page | Add one. Low severity on other pages. |
| `CANONICAL_REDIRECTS` | A canonical points at a URL that redirects (often a missing trailing slash) | Use the exact final URL. |
| `CANONICAL_MULTIPLE` | More than one `rel=canonical` on a page | Keep one (`inject_seo.py` dedupes against its block). |
| `DUPLICATE_URLS` | Same body at several 200 URLs without a shared canonical (SPA routes, `/index.html`) | One canonical for all copies; 301 the rest where possible. |
| `TITLE_MISSING` | No `<title>` | Write one per page. |
| `VIEWPORT_MISSING` | No viewport meta | Add it; Google indexes the mobile rendering. |
| `FETCH_ERRORS` | Timeouts, TLS or connection errors during the crawl | Check hosting; rerun with `--timeout`. |
| `SOFT_404` | A random unknown path answers 200 | Serve a real 404 status. |
| `HTTP_NOT_REDIRECTED` | `http://` does not 301 to `https://` | Turn on forced HTTPS at the host. |
| `HOST_DUPLICATE` | Both `www` and the apex answer 200 | 301 one to the other with the path intact. |
| `AI_SEARCH_BLOCKED` | robots.txt blocks a search or answer crawler (OAI-SearchBot, Claude-SearchBot, PerplexityBot, ...) | Allow them if you want to be cited. Separate from training opt-outs. |
| `BOT_UA_DIFFERENT` | A crawler UA gets a very different word count than a browser | Serve everyone the same HTML. |
| `SYNC_DUPLICATES` | `name 2.html`-style copies from a sync tool in the publish folder: a space and one digit at the end of the name or before the extension, the same pattern the documented cleanup deletes (`report 2024.html` is not one). Duplicate pages are fetched too; "live in production" means the stale copy shipped | Delete them and add `* 2.*` patterns to `.gitignore` and the deploy step. |

## Low

| Code | Measured | Fix |
|---|---|---|
| `THIN_PAGE` | Under `--min-words` words, no JS signals | Fine for legal pages; otherwise add copy. |
| `SITEMAP_NO_LASTMOD` | No `<lastmod>` in the sitemap | Use git or file dates (`build_seo.mjs`). |
| `NOT_IN_SITEMAP` | A crawled, self-canonical, indexable page missing from the sitemap | Add it or noindex it. |
| `LLMS_MISSING` / `LLMS_FORMAT` | No llms.txt, or one without `# H1` and a `>` summary | Optional; see `llms-txt.md`. |
| `CANONICAL_MISSING` (other pages), `CANONICAL_RELATIVE` | Missing or relative canonicals | Absolute https canonical on every indexable page. |
| `TITLE_LENGTH`, `DESCRIPTION_MISSING`, `H1_MISSING`, `H1_MULTIPLE`, `LANG_MISSING`, `OG_MISSING`, `META_REFRESH` | Page basics | See the fix line in the report. |
| `LINKS_TO_REDIRECTS` | Internal links that 301 (usually `/page` vs `/page/`) | Link the final URL. |
| `DEFAULT_404_PAGE` | The host's stock 404 page | Ship a 404.html that links home. |

## Info

| Code | Measured |
|---|---|
| `AI_TRAINING_BLOCKED` | robots.txt opts out of training crawlers (GPTBot, ClaudeBot, Google-Extended, ...). Does not affect search. |
| `START_REDIRECTS` | The start URL redirects (http to https, apex to www); the audit followed up to 5 hops and audited the final URL. If the chain does not end in a 200, the run stops with exit 2 and names the URL to audit instead. |

## Reading the report

- `audit.md` lists findings most severe first, then the control files, probes, the AI crawler
  matrix, the entity table and every page with its no-JS word count.
- `audit.json` has the same data for diffs: rerun with `--baseline old/audit.json` after a fix
  to get resolved and new findings plus per-page word-count changes.
- `--fail-on high` makes the script exit 1 for CI. Exit 2 means the run itself failed (start URL
  unreachable or redirecting to an error, bad `--baseline` or `--expect-local`), never a finding.
