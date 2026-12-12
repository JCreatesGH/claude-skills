---
name: ai-search-ready-site
description: >-
  Audits a personal or indie website the way search and AI crawlers see it (raw HTML, no
  JavaScript), then generates the missing crawler layer from one data file: a JSON-LD identity
  graph, prerendered HTML for JavaScript-only pages, sitemap.xml with real lastmod dates, robots.txt
  that names the AI crawlers, and llms.txt. Use when someone asks "why doesn't my site show up in
  ChatGPT, Perplexity or Google", "is my site ready for AI search", "audit my portfolio site's SEO",
  "my React or single-page site is invisible to crawlers", "add JSON-LD for my name", "people
  confuse me with someone else in AI answers", "generate robots.txt for AI bots", "write an
  llms.txt", "check my photos for GPS before publishing", or before launching or redesigning a
  personal, portfolio, app-marketing or small studio site. Stdlib Python 3.9+ and zero-dependency
  Node 18+.
---

# AI-search-ready site (audit, then generate the crawler layer)

## What it does and why

Most personal sites are built for browsers. Crawlers, and especially AI crawlers (GPTBot,
ClaudeBot, PerplexityBot, OAI-SearchBot), mostly do not run JavaScript. A React homepage can show
them ten words; a `<div>` in the wrong place can hide your canonical; inline images can push the
HTML past the 2 MB Google reads for Search. Then answer engines fill the gap with someone who shares
your name.

This skill:

1. **Measures** what a no-JavaScript crawler gets from every page (`crawl_audit.py`): words, head
   parsing, JSON-LD, canonicals, control files, weight, identity signals, and an RFC 9309 robots.txt
   matrix for 20 search and AI crawlers. Findings are severity ranked, as Markdown and JSON.
2. **Generates** the crawler layer from one `site.json` (`build_seo.mjs`), so it cannot drift from
   the visible site.
3. **Injects** it idempotently between marker comments (`inject_seo.py`), including into
   single-file bundles that keep the real page inside a JSON template.
4. **Guards** the build (`check_images.py`): inline base64 images, case-mismatched paths, empty
   files, GPS in photos.

## Inputs and prerequisites

- The site's URL, or a local copy you can serve. Audit only sites you run or have permission to
  test: the crawler uses a browser user agent, replays crawler user agents for the matrix, and
  fetches robots.txt-disallowed paths on purpose so it can report on them.
- The names people use for the owner (for `--entity`) and their real profile URLs. Ask; never guess
  identity facts.
- `python3` (3.9+) and, for generation, `node` (18+). No packages to install.

Run from the site's project root. SKILL is this skill's folder: `SKILL=/path/to/ai-search-ready-site`.
The examples assume the site publishes the folder `public/`; use the real folder name.

## Workflow

### 1. Baseline audit (read-only)

```bash
python3 "$SKILL/scripts/crawl_audit.py" https://example.com/ --entity "Example Person" \
  --entity "Example Studio" --out audit-before
```

Read `audit-before/audit.md` top down. Fix criticals first. Useful flags: `--max-pages 300`,
`--delay 0.25` (default), `--no-ua-matrix` (skip live fetches with crawler user agents),
`--expect-local ./public` (every local page must answer 200 in production), `--fail-on high` (CI).
A start URL that redirects (http to https, apex to www) is followed and the final URL is audited.
Exit 1 is only ever `--fail-on`; exit 2 means the run failed (unreachable start URL, bad arguments).
Every code is explained in [`references/severity-checklist.md`](references/severity-checklist.md).

### 2. Check the images in the publish folder

```bash
python3 "$SKILL/scripts/check_images.py" ./public --site-url https://example.com
```

Exit 1 on errors: inline `data:` images over 2 KB, a path whose case differs from the file on disk,
missing or empty files, any photo with location data. Strip GPS before publishing
(`exiftool -gps:all= -xmp:all= photo.jpg`). Add this to the build so it stays fixed.

### 3. Write site.json

```bash
cp "$SKILL/templates/site.example.json" site.json
```

Fill it from the owner's own words and the site's existing data file if it has one (generate
site.json in the build rather than copying by hand). Write one plain identity sentence (who, what,
where) in `owner.identity`; it is reused verbatim. Give pages a `description`. Field reference:
[`references/site-json.md`](references/site-json.md).

### 4. Generate

```bash
node "$SKILL/scripts/build_seo.mjs" --data site.json --root public --out public --fragments seo
```

`--root` is the folder the `file` and `homeFiles` paths in site.json are relative to. For a
hand-written static site that is the publish folder, as here. For a built site, use the project
root and point `file` at the sources: files in a gitignored build folder only carry the build time.

Writes `public/robots.txt`, `public/sitemap.xml`, `public/llms.txt`, a static blog index, and the
fragments `seo/head.html`, `seo/prerender.html`, `seo/meta.json`, `seo/posts/*` and `seo/pages/*`.
Read the warnings: files not found under `--root` (those URLs get no `<lastmod>` rather than a fake
one), non-https URL, titles over 65 characters, folder pages missing their trailing slash (fixed for
you), dates that are not ISO 8601, `REPLACE_WITH_` placeholders, non-live work with offers. Sample
output: [`examples/generated/`](examples/generated/).

### 5. Inject (preview first)

```bash
# homepage: preview (exit 1 = would change, 2 = error), then write
python3 "$SKILL/scripts/inject_seo.py" public/index.html --head seo/head.html \
  --prerender seo/prerender.html --meta seo/meta.json --lang en --fix-head-noscript \
  --ensure-viewport --check
python3 "$SKILL/scripts/inject_seo.py" public/index.html --head seo/head.html \
  --prerender seo/prerender.html --meta seo/meta.json --lang en --fix-head-noscript \
  --ensure-viewport --in-place
# each post, and each page with a fragment in seo/pages/
python3 "$SKILL/scripts/inject_seo.py" public/blog/my-post/index.html \
  --head seo/posts/my-post.head.html --after-h1 seo/posts/my-post.byline.html --in-place
python3 "$SKILL/scripts/inject_seo.py" public/about/index.html --head seo/pages/about.head.html --in-place
```

The prerender goes inside the empty mount (`--mount root`); the app replaces it on mount. Head tags
that the block also sets (description, canonical, og:*) are removed from outside the block. A second
run is a no-op. For single-file bundles add `--bundler --after '<div id="__bundler_loading">'`: both
the outer shell and the inner template get the blocks. A mount that already has content (a spinner,
say) is refused unless `--force-mount`, which replaces everything up to the mount's own closing tag.

### 6. Deploy

Publish the whole folder (not a hard-coded copy list), with real files for robots.txt,
sitemap.xml and llms.txt. Host patterns (one host, 301s for moved and printed URLs, SPA rewrites
scoped to a prefix, cache headers, sync-duplicate cleanup):
[`references/netlify-patterns.md`](references/netlify-patterns.md).

### 7. Re-audit against the baseline

```bash
python3 "$SKILL/scripts/crawl_audit.py" https://example.com/ --entity "Example Person" --out audit-after \
  --baseline audit-before/audit.json --expect-local ./public --fail-on high
```

The report opens with resolved and new findings and per-page word changes. Submit the sitemap in
Google Search Console and Bing Webmaster Tools; Bing's index also feeds Copilot.

## Gotchas (the expensive ones)

All 22, with symptoms and fixes: [`references/gotchas.md`](references/gotchas.md).

- **JavaScript-only pages show about ten words.** Measure words per page; prerender or SSG.
- **`<noscript><div>` in `<head>` ends the head** and Google ignores the metadata after it. Keep
  only style in a head noscript (`--fix-head-noscript`).
- **Google reads 2 MB of HTML for Search** (15 MB for its crawlers in general), uncompressed.
  Inline base64 images are the usual cause; one homepage was 12.7 MB, 83% images.
- **Canonical, sitemap and links must use the exact URL that answers 200.** `/about` vs `/about/` is
  a redirect, not a signal.
- **Hosts are case-sensitive; macOS and Windows are not.** `Photo.jpg` vs `photo.jpg` 404s only in
  production.
- **Photos carry GPS**, sometimes in compressed PNG text chunks a naive scan misses.
- **A named robots.txt group ignores `*`.** Repeat site-wide Disallow lines in every named group
  (the generator does). `urllib.robotparser` gets overlapping rules wrong; the audit implements RFC 9309.
- **Shared names need disambiguation**: one identity sentence everywhere, `alternateName`, `sameAs`
  to profiles that link back.
- **Hard-coded deploy copy lists miss new folders.** `--expect-local` catches it.
- **Escape JSON-LD**: `<` as `\u003c`, or a description containing `</script>` breaks the page.
- **Single-file bundles**: escape `</` as `<\/` when re-encoding the template, and use different
  marker names outside it.
- **A spoofed user agent is not the crawler.** Confirm CDN blocks in logs before changing policy.

## Operating principles

- Measure before changing anything, keep `audit.json`, and re-measure with `--baseline`.
- `site.json` is the source of truth. Never hand-edit generated blocks; regenerate.
- Use only facts the owner gave you. Nothing that cannot be downloaded may look downloadable.
- Preview writes with `--check` or `--out` before `--in-place`.
- Keep email out of JSON-LD and llms.txt unless the owner asks (`publishEmailInSchema`,
  `llms.includeEmail`).
- Choose the AI training policy with the owner (`robots.aiTraining`); it is separate from search and
  answer visibility. See [`references/ai-crawlers.md`](references/ai-crawlers.md).
- llms.txt is optional and unproven for ranking; see [`references/llms-txt.md`](references/llms-txt.md).

## Tested, and not tested

Tested (run from this skill's folder): 65 Python unit and integration tests
(`python3 -m unittest discover -s tests`) and 18 Node tests (`node --test tests/*.test.mjs`),
including an end-to-end run: generate, inject, serve with `http.server`, audit, expect no critical
or high findings. Served tests also cover a robots.txt answering 503, robots.txt and sitemap
redirects, and a start URL that redirects to another host. Also run read-only against a live
personal site with a single-file bundle homepage and an SPA subpath, which found two false
positives that were fixed (orphans reached through redirects, image paths in Markdown notes).

Not tested here: the git branch of lastmod (tests inject a fake git runner), Netlify and Cloudflare
configs (examples only), a JavaScript-rendered comparison (the audit is no-JS by design), Windows.
The Claude-SearchBot and Claude-User user-agent strings in `scripts/ai_crawlers.json` are
approximate, and Claude-Agent's is Anthropic's documented example; robots.txt matching uses the
token, which is exact.
