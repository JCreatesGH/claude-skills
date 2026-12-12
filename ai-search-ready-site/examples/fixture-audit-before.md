# Crawl audit: http://127.0.0.1:8765/

Generated 2026-12-12T18:55:24Z by crawl_audit.py 1.0. 6 URLs fetched (3 HTML pages answering 200, 1 redirects, 2 errors), no JavaScript executed, user agent `Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36`.

Findings: 2 critical, 4 high, 5 medium, 8 low

## Findings (most severe first)

### 1. [critical] <head> ends early on 1 page(s); tags after that point are ignored

Code `HEAD_CLOSED_EARLY`. Evidence: http://127.0.0.1:8765/: head closed by <div> inside <noscript> in <head> at line 6; head tags after it: meta description, link rel=canonical, meta og:title.

URLs: http://127.0.0.1:8765/

Fix: Keep only meta, link, title, style, script, base and noscript in <head>. A <noscript> in <head> may hold only link/meta/style: move any <div> or text into a <noscript> in <body>. inject_seo.py --fix-head-noscript does this.

### 2. [critical] 1 page(s) show crawlers almost nothing without JavaScript

Code `JS_ONLY_CONTENT`. Evidence: http://127.0.0.1:8765/: 7 words without JS (empty #root mount, 'requires JavaScript' text, script-driven page). Text a crawler gets: "This page requires JavaScript to display. Loading"

URLs: http://127.0.0.1:8765/

Fix: Ship real HTML: render the content at build time (SSG/prerender) or inject a static prerender block that the app replaces on mount (build_seo.mjs + inject_seo.py).

### 3. [high] 1 internal link target(s) fail

Code `BROKEN_INTERNAL_LINKS`. Evidence: http://127.0.0.1:8765/missing-page/ (linked from http://127.0.0.1:8765/blog/first-post/) -> 404

URLs: http://127.0.0.1:8765/missing-page/

Fix: Fix the links or add 301s for URLs that were printed elsewhere (store listings, PDFs).

### 4. [high] 'Example Person' never appears in the start page's crawlable text

Code `ENTITY_MISSING_HOME`. Evidence: visible 0, title 0, JSON-LD 0, whole HTML source 1 (present only in scripts or attributes)

URLs: http://127.0.0.1:8765/

Fix: Add one plain identity sentence to static HTML and reuse it word for word in llms.txt, profile bios and store listings.

### 5. [high] No Person or Organization in structured data on any page

Code `NO_IDENTITY_SCHEMA`. 

URLs: http://127.0.0.1:8765/

Fix: Describe who runs the site once, with a stable @id, alternateName and sameAs links to your profiles, and reference that @id from every other node.

### 6. [high] The start page has no JSON-LD

Code `NO_JSONLD_HOME`. 

URLs: http://127.0.0.1:8765/

Fix: Add a JSON-LD @graph: WebSite, Person or Organization (alternateName, sameAs), ProfilePage, ItemList of your work. build_seo.mjs generates it from site.json.

### 7. [medium] 1 canonical(s) point at a URL that redirects

Code `CANONICAL_REDIRECTS`. Evidence: http://127.0.0.1:8765/blog/first-post/ declares http://127.0.0.1:8765/blog/first-post, which answers 301 -> http://127.0.0.1:8765/blog/first-post/

URLs: http://127.0.0.1:8765/blog/first-post/

Fix: A canonical must be the exact URL that answers 200 with no redirect (watch the trailing slash).

### 8. [medium] Inline base64 images bloat 1 page(s)

Code `INLINE_IMAGES`. Evidence: http://127.0.0.1:8765/: 1 data: images, 146,690 bytes

URLs: http://127.0.0.1:8765/

Fix: Save images as files (e.g. /img/...) and reference them by URL; run check_images.py in the build.

### 9. [medium] No robots.txt

Code `ROBOTS_MISSING`. 

URLs: http://127.0.0.1:8765/robots.txt

Fix: Publish robots.txt with a Sitemap: line (build_seo.mjs writes one). Without it every crawler is allowed, but nothing points them at the sitemap.

### 10. [medium] Sitemap lists URLs that are not a final 200 on this host

Code `SITEMAP_BAD_URLS`. Evidence: http://127.0.0.1:8765/blog/first-post -> 301, http://127.0.0.1:8765/old-page/ -> 404

URLs: http://127.0.0.1:8765/blog/first-post, http://127.0.0.1:8765/old-page/

Fix: List only the canonical URL that answers 200 without a redirect.

### 11. [medium] 1 page(s) have no viewport meta

Code `VIEWPORT_MISSING`. 

URLs: http://127.0.0.1:8765/

Fix: Add <meta name="viewport" content="width=device-width, initial-scale=1">; Google indexes the mobile view.

### 12. [low] 1 page(s) have no canonical

Code `CANONICAL_MISSING`. 

URLs: http://127.0.0.1:8765/about.html

Fix: Add <link rel="canonical" href="<exact URL that answers 200>"> in <head>.

### 13. [low] 2 canonical(s) are relative URLs

Code `CANONICAL_RELATIVE`. 

URLs: http://127.0.0.1:8765/, http://127.0.0.1:8765/blog/first-post/

Fix: Use absolute https URLs in canonicals and og:url.

### 14. [low] 1 page(s) have no <h1> in raw HTML

Code `H1_MISSING`. 

URLs: http://127.0.0.1:8765/

Fix: Give every page one visible h1.

### 15. [low] 1 page(s) lack <html lang>

Code `LANG_MISSING`. 

URLs: http://127.0.0.1:8765/

Fix: Add lang="en" (or yours) to <html>.

### 16. [low] No llms.txt

Code `LLMS_MISSING`. 

URLs: http://127.0.0.1:8765/llms.txt

Fix: Optional. llms.txt is a proposal (llmstxt.org) that no major engine has committed to reading, but it is cheap and doubles as your canonical identity statement. build_seo.mjs writes one.

### 17. [low] The start page lacks og:title or og:image

Code `OG_MISSING`. 

URLs: http://127.0.0.1:8765/

Fix: Add Open Graph tags with an absolute 1200x630 image URL so links unfurl.

### 18. [low] Sitemap has no <lastmod> dates

Code `SITEMAP_NO_LASTMOD`. 

URLs: http://127.0.0.1:8765/sitemap.xml

Fix: Add <lastmod> from git or file dates (build_seo.mjs does this).

### 19. [low] 1 page(s) have under 50 words of text

Code `THIN_PAGE`. 

URLs: http://127.0.0.1:8765/about.html

Fix: Fine for legal or utility pages; otherwise add real copy.

## Control files

| File | Status | Notes |
|---|---|---|
| robots.txt | 404 |  |
| http://127.0.0.1:8765/sitemap.xml | 200 | 4 URLs, 0 with lastmod, 0 images |
| llms.txt | 404 |  |

Probes: unknown path -> 404; /index.html -> 200 (same body as start).

## AI and search crawler matrix

robots.txt rules evaluated per RFC 9309 against every crawled HTML page; live column is one fetch of the start URL with that crawler's user agent (browser baseline: 200, 7 words). A spoofed user agent is not the real crawler: CDNs that verify by IP may treat the real one differently.

| Token | Operator | Purpose | robots.txt | Named group | Live fetch |
|---|---|---|---|---|---|
| Googlebot | Google | search | allowed (no robots.txt) | no | 200, 7 words |
| Google-Extended | Google | training-control | allowed (no robots.txt) | no | robots.txt token only |
| Bingbot | Microsoft | search | allowed (no robots.txt) | no | 200, 7 words |
| Applebot | Apple | search | allowed (no robots.txt) | no | 200, 7 words |
| Applebot-Extended | Apple | training-control | allowed (no robots.txt) | no | robots.txt token only |
| DuckDuckBot | DuckDuckGo | search | allowed (no robots.txt) | no | 200, 7 words |
| OAI-SearchBot | OpenAI | answer | allowed (no robots.txt) | no | 200, 7 words |
| ChatGPT-User | OpenAI | user | allowed (no robots.txt) | no | 200, 7 words |
| GPTBot | OpenAI | training | allowed (no robots.txt) | no | 200, 7 words |
| Claude-SearchBot | Anthropic | answer | allowed (no robots.txt) | no | 200, 7 words |
| Claude-User | Anthropic | user | allowed (no robots.txt) | no | 200, 7 words |
| Claude-Agent | Anthropic | user | allowed (no robots.txt) | no | 200, 7 words |
| ClaudeBot | Anthropic | training | allowed (no robots.txt) | no | 200, 7 words |
| PerplexityBot | Perplexity | answer | allowed (no robots.txt) | no | 200, 7 words |
| Perplexity-User | Perplexity | user | allowed (no robots.txt) | no | 200, 7 words |
| DuckAssistBot | DuckDuckGo | answer | allowed (no robots.txt) | no | 200, 7 words |
| Amazonbot | Amazon | training | allowed (no robots.txt) | no | 200, 7 words |
| CCBot | Common Crawl | training | allowed (no robots.txt) | no | 200, 7 words |
| Meta-ExternalAgent | Meta | training | allowed (no robots.txt) | no | 200, 7 words |
| Bytespider | ByteDance | training | allowed (no robots.txt) | no | 200, 7 words |

## Entity signals

Counts per page: visible text without JS / title / JSON-LD / whole HTML source.

| URL | Example Person | Example Studio |
|---|---|---|
| http://127.0.0.1:8765/ | 0 / 0 / 0 / 1 | 0 / 1 / 0 / 2 |
| http://127.0.0.1:8765/about.html | 0 / 0 / 0 / 0 | 1 / 1 / 0 / 3 |
| http://127.0.0.1:8765/blog/first-post/ | 0 / 0 / 0 / 0 | 0 / 0 / 0 / 0 |

## Pages

| Status | URL | Title | Words (no JS) | JSON-LD | Canonical | Bytes | Notes |
|---|---|---|---|---|---|---|---|
| 200 | http://127.0.0.1:8765/ | Example Studio | 7 | 0 | self | 147,236 | head ends at <div> inside <noscript> in <head>; inline images 146,690 B |
| 301 | http://127.0.0.1:8765/blog/first-post |  |  |  |  | 0 | -> http://127.0.0.1:8765/blog/first-post/ |
| 200 | http://127.0.0.1:8765/about.html | About Example Studio | 48 | 0 | none | 684 |  |
| 404 | http://127.0.0.1:8765/old-page/ | Error response | 18 | 0 |  | 469 |  |
| 200 | http://127.0.0.1:8765/blog/first-post/ | Building the timer in a weekend | 125 | 0 | other | 1,214 | canonical http://127.0.0.1:8765/blog/first-post (301) |
| 404 | http://127.0.0.1:8765/missing-page/ | Error response | 18 | 0 |  | 469 |  |
