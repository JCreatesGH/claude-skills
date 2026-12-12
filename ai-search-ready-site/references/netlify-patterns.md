# Netlify redirect and header patterns

Patterns that fixed real audit findings on a static personal site hosted on Netlify, with the
Cloudflare Pages (`_redirects` / `_headers`) equivalent where it differs. Replace `example.com` and
paths with yours.

Precedence differs between the two hosts, and it decides whether a rule does anything:

- **Netlify** applies the first matching rule, but a real file at the path wins over the rule
  ("shadowing") unless the rule has `force = true`.
- **Cloudflare Pages** follows redirects "regardless of whether or not an asset matches" (its docs),
  so a redirect rule beats a real file. It also redirects `/page.html` to `/page` and
  `/dir/index.html` to `/dir/` on its own, so canonicals there must be the extensionless form.
- **Cloudflare Pages SPA fallback:** with no top-level `404.html`, any path that matches no file is
  answered with the root `index.html` and status 200. That makes every unknown URL a soft 404 and,
  if robots.txt or sitemap.xml is missing, serves your app shell in its place. Ship a `404.html`.

These snippets are configuration examples. The cleanup `find` command was run locally; the TOML and
`_redirects` blocks were not deployed as part of this skill's tests.

## One host only (HOST_DUPLICATE)

Alias domains and `www` should 301 to the primary host with the path intact.

```toml
[[redirects]]
  from = "https://www.example.com/*"
  to = "https://example.com/:splat"
  status = 301
  force = true

[[redirects]]
  from = "https://example-alias.net/*"
  to = "https://example.com/:splat"
  status = 301
  force = true
```

`force = true` matters: without it, a request for `https://www.example.com/index.html` is served
from the file and never redirected. Netlify's own `*.netlify.app` address can be redirected the same
way. HTTP to HTTPS is a Netlify setting (on by default once a certificate exists), not a rule.

Cloudflare Pages `_redirects` matches paths only, not hosts; do host redirects with a Cloudflare
Redirect Rule (or Bulk Redirect) on the zone instead.

## Moved pages and URLs printed elsewhere (BROKEN_INTERNAL_LINKS, printed URLs)

Store listings, PDFs and QR codes keep old URLs forever. Map them with placeholders:

```toml
# old pattern /privacy/<app> -> new pattern /<app>/privacy/
[[redirects]]
  from = "/privacy/:app"
  to = "/:app/privacy/"
  status = 301

# a retired app's policy page -> the shared policy
[[redirects]]
  from = "/retired-app/privacy/*"
  to = "/privacy/"
  status = 301
  force = true
```

`_redirects` equivalent (Netlify and Cloudflare Pages):

```
/privacy/:app            /:app/privacy/   301
/retired-app/privacy/*   /privacy/        301
```

Do not redirect a printed URL to the homepage. A reader who scanned a "privacy policy" QR code
should land on a privacy policy.

## A single-page app under a subpath (SOFT_404, CONTROL_FILE_IS_HTML)

Scope the catch-all to the app's prefix, with status 200 (a rewrite, not a redirect):

```toml
[[redirects]]
  from = "/planner/*"
  to = "/planner/index.html"
  status = 200
```

Leave `force` off so the app's real assets (`/planner/assets/app.js`) are served as files. On
Cloudflare Pages rules are applied even when a file exists, so read its Proxying section before
putting a 200 rule over a folder with real assets. Never use
`from = "/*"` with a 200 on a site that also has static pages: every unknown URL becomes a 200 copy
of the app (soft 404), and if robots.txt, sitemap.xml or llms.txt is missing it gets the app shell
too. Give the SPA a canonical per route or `noindex` on routes that are views of the same data, or
the audit reports `DUPLICATE_URLS`.

## Cache headers

```toml
[[headers]]
  for = "/*"
  [headers.values]
    X-Content-Type-Options = "nosniff"
    Referrer-Policy = "strict-origin-when-cross-origin"

# images: a day fresh, a week stale-while-revalidate (file names are not hashed)
[[headers]]
  for = "/img/*"
  [headers.values]
    Cache-Control = "public, max-age=86400, stale-while-revalidate=604800"

# hashed build assets never change
[[headers]]
  for = "/planner/assets/*"
  [headers.values]
    Cache-Control = "public, max-age=31536000, immutable"
```

`_headers` equivalent:

```
/*
  X-Content-Type-Options: nosniff
  Referrer-Policy: strict-origin-when-cross-origin

/img/*
  Cache-Control: public, max-age=86400, stale-while-revalidate=604800

/planner/assets/*
  Cache-Control: public, max-age=31536000, immutable
```

Do not mark un-hashed files `immutable`. A changed `og-image.png` would stay stale in browsers and
link-preview caches for a year.

If you send `X-Robots-Tag` from headers, check it is not `noindex` on HTML paths. The audit reads
the header as well as the meta tag.

## Deploy the whole publish folder (LOCAL_PAGE_MISSING, SYNC_DUPLICATES)

A hard-coded copy list goes stale the day you add a folder:

```toml
# fragile: a new /notes/ folder never deploys
[build]
  command = "mkdir -p .deploy && cp -r index.html blog img apps .deploy/"
  publish = ".deploy"
```

Keep a publish folder that holds only what ships, and publish it directly. The build command only
removes file-sync conflict copies (`index 2.html`, `img 2/`):

```toml
[build]
  publish = "public"
  command = '''find public \( -name "* [0-9]" -o -name "* [0-9].*" \) -prune -exec rm -rf {} +'''
```

The pattern matches a space and a single digit at the end of the name or before the extension, so
`report 2024.html` survives, but a real page named `chapter 2.html` would not: use hyphens in names
you publish. Then verify after every deploy:

```bash
python3 "$SKILL/scripts/crawl_audit.py" https://example.com/ --expect-local ./public --no-ua-matrix --fail-on high
```

`--expect-local` maps every `.html` under the folder to its URL and reports any that do not answer
200 in production, plus any sync duplicates still in the folder (using the same one-digit pattern as
the cleanup above). Duplicate pages are fetched too and marked "live in production" when the stale
copy shipped; one the cleanup removed is expected to 404 and is not reported as a missing page.

## Control files

robots.txt, sitemap.xml and llms.txt are plain files at the publish root. Netlify serves `.txt` as
`text/plain` and `.xml` as `application/xml` with no configuration. If you generate them in the
build command, run the generator before the copy step so they land in `.deploy`.
