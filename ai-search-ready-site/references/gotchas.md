# Gotchas

Each of these broke a real personal site (learned shipping a portfolio site for a set of indie
apps, a web app and a book). Each entry says what goes wrong, how to spot it, and what prevents it.

## Rendering

**1. A JavaScript-only page shows crawlers about ten words.**
A single-file React bundle (or any client-rendered SPA) ships an empty `<div id="root">` plus
a `<noscript>` notice. Fetch it without JavaScript and the whole page is "This page requires
JavaScript to display". Most AI crawlers do not run JavaScript, and Google renders later and not
always. Spot it: `crawl_audit.py` word count per page, `JS_ONLY_CONTENT`. Prevent it: render at build
time, or inject a prerender block into the mount (`build_seo.mjs` + `inject_seo.py`). The app
replaces the block on mount, so visitors never see it twice.

**2. A `<div>` inside `<noscript>` in `<head>` ends the head early.**
With scripting off (how crawlers parse), a head `<noscript>` may contain only `link`, `meta` and
`style`. A `<div>` there closes `<noscript>` and `<head>` and starts `<body>`. Every tag after it
(description, canonical, og:*) is now in the body, and Google ignores head metadata after the first
invalid element. Spot it: `HEAD_CLOSED_EARLY` names the element and line. Prevent it: keep only
style in a head noscript and put the message in a body noscript (`inject_seo.py --fix-head-noscript`
does the move). Also put the SEO block early in `<head>`, before anything a tool might inject.

**3. Single-file bundles have two documents.**
Bundlers that emit one HTML file often store the real page as a JSON string in
`<script type="__bundler/template">` and unpack it at runtime. A crawler sees only the outer shell.
Head tags and prerendered text must go in both layers (`inject_seo.py --bundler`). When you write
the inner document back, every `</` must become `<\/` or the first `</script>` in it ends the outer
tag. Use different marker names for the outer blocks (`seo-outer`, `prerender-outer`), otherwise a
marker search over the outer file also matches the copy inside the template.

**4. Do not hide the prerender block with CSS.**
Text present in HTML but hidden with `display:none` looks like cloaking and helps no one. Let the
app replace the mount's content when it starts. Also watch for site CSS that overrides the `hidden`
attribute (`[hidden]` loses to an author `display:flex` rule): test hidden elements in a browser.

**5. Content fetched from an API at render time is not content.**
A "my GitHub repos" section filled by a client-side call to the GitHub API is invisible to
crawlers and rate-limited for visitors (60 requests an hour unauthenticated). Fetch at build time
and write the result into the data file the generator reads.

## Weight

**6. Inline base64 images make the HTML enormous.**
One homepage measured 12.7 MB of HTML, 83% of it `data:image` strings. Base64 adds a third to every
image, nothing is cached between pages, and crawlers truncate. Spot it: `INLINE_IMAGES`,
`HTML_WEIGHT`, `check_images.py` (fails on any inline image over 2 KB). Prevent it: images live in
`/img/` as files and pages reference them by URL.

**7. Google's limit is 2 MB of HTML for Search, not 15 MB.**
Google's crawler docs say Googlebot reads the first 2 MB of a supported file when crawling for
Google Search (PDFs: 64 MB), and Google's crawlers in general stop at 15 MB. Both counts are
uncompressed, so gzip on the wire does not help. A 2.3 MB page that "only" transfers 1.6 MB is over.
The audit reports both limits.

## URLs and canonicals

**8. The canonical must be the exact URL that answers 200.**
On most static hosts `/about` 301s to `/about/`. A canonical, sitemap entry or internal link that
points at `/about` sends a redirect where a signal should be. Spot it: `CANONICAL_REDIRECTS`,
`SITEMAP_BAD_URLS`, `LINKS_TO_REDIRECTS`. Prevent it: `build_seo.mjs` adds the trailing slash for any
page served from `folder/index.html` and warns when it does.

**9. A sitemap entry and a canonical that disagree.**
Listing `/support.html` while the page says its canonical is `/support` gives engines two answers.
Spot it: `SITEMAP_NOT_CANONICAL`. Prevent it: generate the sitemap from the same data as the
canonicals.

**10. Hosts are case-sensitive; your laptop is not.**
`<img src="/img/Photo.jpg">` works on macOS and Windows when the file is `photo.jpg` and 404s on
Netlify, Cloudflare Pages, GitHub Pages and any Linux server. Spot it: `check_images.py` compares
every path component with the real directory listing. Prevent it: lowercase file names, run the check
in the build.

**11. URLs printed elsewhere must keep working.**
Privacy policy URLs in store listings, links in PDFs and QR codes cannot be edited later. When a
page moves, add a 301 from the old path (see `netlify-patterns.md`). Spot it: `BROKEN_INTERNAL_LINKS`
covers your own links; for printed URLs, keep a list and run them through the audit's start URL or a
quick `curl -I`.

## Control files

**12. A named robots.txt group ignores the `*` group.**
Under RFC 9309 a crawler obeys only the group(s) that name it. If `User-agent: *` disallows
`/drafts/` and a `User-agent: GPTBot` group says `Allow: /`, GPTBot may crawl `/drafts/`. Prevent it:
repeat the site-wide rules in every named group (`build_seo.mjs` does). Python's
`urllib.robotparser` uses file order instead of longest match, so it gives wrong answers for
Allow/Disallow overlaps: the audit has its own RFC 9309 evaluator.

**13. An SPA catch-all serves HTML for robots.txt.**
A rewrite of `/*` to `/index.html` with status 200 answers `/robots.txt`, `/sitemap.xml` and
`/llms.txt` with your app shell, and every unknown URL with a 200 (soft 404). Spot it:
`CONTROL_FILE_IS_HTML`, `SOFT_404`. Prevent it: publish the real files (on Netlify a real file wins
over a non-forced rewrite) and scope the rewrite to the app's own prefix. Cloudflare Pages does this
fallback by itself when the site has no top-level `404.html`, so ship one.

**14. lastmod that lies is worse than none.**
Stamping every URL with the build date teaches engines to ignore your lastmod. Use the last commit
date of the files behind each page. Three catches: a file with uncommitted edits would get the
previous commit's date, so treat dirty files as changed today; a blog index changes when its
newest post does, not on every build; and a source path that does not resolve (usually the wrong
`--root`) must not quietly fall back to the build date. `build_seo.mjs` handles all three: it warns
about paths it cannot find, leaves those URLs without `<lastmod>`, and never runs git outside a repo.
Files in a gitignored build folder only have the build time, so point `file` at the sources.

## Identity

**15. Shared names need disambiguation.**
If your name, studio name or app name is shared with someone or something better known, AI answers
merge you or pick the other one. Prevent it: one plain identity sentence ("Example Studio is the
workshop of Example Person (E. Person) at example.com: ...") used word for word in the homepage
text, llms.txt, profile bios and store listings; JSON-LD `alternateName` for every spelling;
`sameAs` to profiles that link back; the domain in the same line. Spot it: pass each name with
`--entity` and read the entity table.

**16. Status must be honest.**
An "upcoming" app with an App Store button or an `Offer` in JSON-LD tells crawlers it can be
downloaded. `build_seo.mjs` lists only `status: "live"` work in the ItemList, labels the rest
"(coming soon)" with no link, and warns when a non-live item has offers.

## Build and deploy

**17. Hard-coded deploy copy lists miss new folders.**
A build command such as `cp -r index.html blog img apps .deploy/` silently drops a folder added
later, and the new page 404s in production while working locally. Spot it: `crawl_audit.py
--expect-local ./public` checks every local `.html` answers 200. Prevent it: copy the whole publish
folder and exclude what should not ship.

**18. File-sync duplicates ship.**
iCloud Drive and Dropbox create `index 2.html` and `logo 2.png` on conflicts. They deploy, get
crawled and show up as duplicates. Spot it: `SYNC_DUPLICATES`. Prevent it: ignore `* 2.*` and
`* 2` in `.gitignore` and delete them in the deploy step (see `netlify-patterns.md`).

**19. Escape everything that goes inside JSON-LD.**
A description containing `</script>` or `<!--` ends or confuses the script tag. `JSON.stringify`
alone does not escape `<`. Escape `<`, `>` and `&` as `\u003c`, `\u003e`, `\u0026` (still valid JSON)
plus U+2028/U+2029. `build_seo.mjs` does this; the tests feed it a hostile string.

**20. ProfilePage wants a full date-time.**
Google's ProfilePage docs ask for `dateModified` as an ISO 8601 date-time. A bare date or a build
timestamp that changes every run are both wrong; the generator uses the homepage's lastmod at
`T00:00:00Z`, which is real and stable between builds, and leaves `dateModified` out when the
homepage has no known date.

## Privacy

**21. Photos carry GPS.**
Phone photos store coordinates in Exif; screenshots and exports can carry XMP location in PNG
`iTXt` (sometimes zlib-compressed, which a naive byte search misses) or a hex "Raw profile type exif"
in `zTXt`. Publishing them publishes where you live. Spot it: `check_images.py` parses JPEG APP1,
PNG eXIf/iTXt/zTXt/tEXt, WebP, TIFF, and byte-scans HEIC/AVIF. Prevent it: strip metadata on export
(`exiftool -gps:all= -xmp:all= file` or your editor's "remove location" option) and keep the check in
the build. Inline `data:` images are checked too.

## Testing your own site

**22. A spoofed user agent is not the crawler.**
The live matrix fetches your start URL with each crawler's user agent. CDNs that verify bots by IP
range or reverse DNS may treat the real crawler differently (better or worse). Use the matrix to
find obvious blocks, then confirm with server or CDN logs before changing policy.
