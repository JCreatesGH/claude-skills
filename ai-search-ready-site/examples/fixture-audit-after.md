# Crawl audit: http://127.0.0.1:8765/

Generated 2026-12-12T18:55:25Z by crawl_audit.py 1.0. 8 URLs fetched (8 HTML pages answering 200, 0 redirects, 0 errors), no JavaScript executed, user agent `Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36`.

Findings: none.

## Changes since baseline (2026-12-12T18:55:24Z)

- Resolved: HEAD_CLOSED_EARLY (<head> ends early on 1 page(s); tags after that point are ignored), JS_ONLY_CONTENT (1 page(s) show crawlers almost nothing without JavaScript), BROKEN_INTERNAL_LINKS (1 internal link target(s) fail), ENTITY_MISSING_HOME ('Example Person' never appears in the start page's crawlable text), NO_IDENTITY_SCHEMA (No Person or Organization in structured data on any page), NO_JSONLD_HOME (The start page has no JSON-LD), CANONICAL_REDIRECTS (1 canonical(s) point at a URL that redirects), INLINE_IMAGES (Inline base64 images bloat 1 page(s)), ROBOTS_MISSING (No robots.txt), SITEMAP_BAD_URLS (Sitemap lists URLs that are not a final 200 on this host), VIEWPORT_MISSING (1 page(s) have no viewport meta), CANONICAL_MISSING (1 page(s) have no canonical), CANONICAL_RELATIVE (2 canonical(s) are relative URLs), H1_MISSING (1 page(s) have no <h1> in raw HTML), LANG_MISSING (1 page(s) lack <html lang>), LLMS_MISSING (No llms.txt), OG_MISSING (The start page lacks og:title or og:image), SITEMAP_NO_LASTMOD (Sitemap has no <lastmod> dates), THIN_PAGE (1 page(s) have under 50 words of text)
- New: none
- Words http://127.0.0.1:8765/: 7 -> 210
- New URLs: 7
- URLs no longer found: 5

## Findings (most severe first)

No findings.

## Control files

| File | Status | Notes |
|---|---|---|
| robots.txt | 200 | groups: 2, sitemaps: 1 |
| http://127.0.0.1:8765/sitemap.xml | 200 | 8 URLs, 8 with lastmod, 2 images |
| llms.txt | 200 | 1718 bytes, H1 True, summary True, 5 sections, 12 links |

Probes: unknown path -> 404; /index.html -> 200 (same body as start).

## AI and search crawler matrix

robots.txt rules evaluated per RFC 9309 against every crawled HTML page; live column is one fetch of the start URL with that crawler's user agent (browser baseline: 200, 210 words). A spoofed user agent is not the real crawler: CDNs that verify by IP may treat the real one differently.

| Token | Operator | Purpose | robots.txt | Named group | Live fetch |
|---|---|---|---|---|---|
| Googlebot | Google | search | allowed | yes | 200, 210 words |
| Google-Extended | Google | training-control | allowed | yes | robots.txt token only |
| Bingbot | Microsoft | search | allowed | yes | 200, 210 words |
| Applebot | Apple | search | allowed | yes | 200, 210 words |
| Applebot-Extended | Apple | training-control | allowed | yes | robots.txt token only |
| DuckDuckBot | DuckDuckGo | search | allowed | yes | 200, 210 words |
| OAI-SearchBot | OpenAI | answer | allowed | yes | 200, 210 words |
| ChatGPT-User | OpenAI | user | allowed | yes | 200, 210 words |
| GPTBot | OpenAI | training | allowed | yes | 200, 210 words |
| Claude-SearchBot | Anthropic | answer | allowed | yes | 200, 210 words |
| Claude-User | Anthropic | user | allowed | yes | 200, 210 words |
| Claude-Agent | Anthropic | user | allowed | yes | 200, 210 words |
| ClaudeBot | Anthropic | training | allowed | yes | 200, 210 words |
| PerplexityBot | Perplexity | answer | allowed | yes | 200, 210 words |
| Perplexity-User | Perplexity | user | allowed | yes | 200, 210 words |
| DuckAssistBot | DuckDuckGo | answer | allowed | yes | 200, 210 words |
| Amazonbot | Amazon | training | allowed | yes | 200, 210 words |
| CCBot | Common Crawl | training | allowed | yes | 200, 210 words |
| Meta-ExternalAgent | Meta | training | allowed | yes | 200, 210 words |
| Bytespider | ByteDance | training | allowed | yes | 200, 210 words |

## Entity signals

Counts per page: visible text without JS / title / JSON-LD / whole HTML source.

| URL | Example Person | Example Studio |
|---|---|---|
| http://127.0.0.1:8765/ | 2 / 1 / 5 / 15 | 3 / 1 / 5 / 16 |
| http://127.0.0.1:8765/timer/ | 1 / 0 / 0 / 2 | 2 / 1 / 0 / 4 |
| http://127.0.0.1:8765/planner/ | 1 / 0 / 0 / 2 | 2 / 1 / 0 / 4 |
| http://127.0.0.1:8765/blog/building-the-timer/ | 3 / 0 / 1 / 5 | 2 / 0 / 0 / 2 |
| http://127.0.0.1:8765/blog/local-first-planner/ | 3 / 0 / 1 / 5 | 2 / 0 / 0 / 2 |
| http://127.0.0.1:8765/blog/ | 4 / 0 / 0 / 7 | 3 / 1 / 1 / 7 |
| http://127.0.0.1:8765/about/ | 1 / 0 / 0 / 2 | 2 / 1 / 0 / 6 |
| http://127.0.0.1:8765/privacy/ | 1 / 0 / 0 / 2 | 2 / 1 / 0 / 4 |
| llms.txt | 3 | 4 |

## Pages

| Status | URL | Title | Words (no JS) | JSON-LD | Canonical | Bytes | Notes |
|---|---|---|---|---|---|---|---|
| 200 | http://127.0.0.1:8765/ | Example Studio: apps and writing by Example Person | 210 | 1 (Book, ItemList, ListItem, MobileApplication) | self | 7,619 | robots: index, follow, max-image-preview:large, max-snippet:-1 |
| 200 | http://127.0.0.1:8765/timer/ | Timer at Example Studio | 55 | 0 | self | 1,285 |  |
| 200 | http://127.0.0.1:8765/planner/ | Planner at Example Studio | 55 | 0 | self | 1,301 |  |
| 200 | http://127.0.0.1:8765/blog/building-the-timer/ | Post building the timer | 110 | 1 (BlogPosting, Person) | self | 2,564 |  |
| 200 | http://127.0.0.1:8765/blog/local-first-planner/ | Post local first planner | 110 | 1 (BlogPosting, Person) | self | 2,328 |  |
| 200 | http://127.0.0.1:8765/blog/ | Writing: Example Studio | 64 | 1 (BlogPosting, CollectionPage) | self | 2,515 |  |
| 200 | http://127.0.0.1:8765/about/ | About at Example Studio | 55 | 0 | self | 1,243 |  |
| 200 | http://127.0.0.1:8765/privacy/ | Privacy at Example Studio | 55 | 0 | self | 1,242 |  |
