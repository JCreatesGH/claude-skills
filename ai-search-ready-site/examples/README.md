# Examples

Everything here is produced by the scripts from fictional data (Example Person, Example Studio,
example.com). Regenerate it any time; the outputs are deterministic for a fixed `--today`.

## generated/

`build_seo.mjs` run on `templates/site.example.json`, with `--root` pointing at a tree of stand-in
source files whose modification dates play the part of "last edited" (so each sitemap URL gets its
own `<lastmod>`). From the skill folder:

```bash
python3 tests/make_fixture.py --sample-tree /tmp/sample-site
node scripts/build_seo.mjs --data templates/site.example.json --root /tmp/sample-site \
  --out examples/generated/public --fragments examples/generated/seo --today 2026-06-01 --no-git
```

`tests/test_docs.py` reruns this and fails if the shipped files differ.

- `public/robots.txt`, `public/sitemap.xml`, `public/llms.txt`, `public/blog/index.html`: files that
  go in your publish folder as they are.
- `seo/head.html`: the head block (description, canonical, Open Graph, `rel=me`, JSON-LD `@graph`).
- `seo/prerender.html`: static markup for inside the app mount.
- `seo/meta.json`: title and description for `inject_seo.py --meta`.
- `seo/posts/*.head.html`, `seo/posts/*.byline.html`: per-post head block and visible byline.
- `seo/pages/*.head.html`: head blocks for the other pages (about, privacy, each work's page); the
  `noindex` drafts page gets `robots noindex` and no canonical.

The `REPLACE_WITH_` URLs are deliberate: the generator warns until you replace them.

## fixture-audit-before.md / fixture-audit-after.md

`crawl_audit.py` on the broken fixture site from `tests/make_fixture.py` (a JavaScript-only homepage
with a `<div>` in a head `<noscript>`, 150 KB of inline base64, a stale sitemap, a canonical that
301s, a case-mismatched image), then on the same homepage after the generate and inject steps,
compared with `--baseline`. Both were served by `python3 -m http.server 8765 --bind 127.0.0.1`.

Before: 2 critical, 4 high, 5 medium, 8 low; 7 words without JavaScript.
After: no findings; 210 words on the homepage. The homepage, both posts and the four other pages
had their generated head blocks injected.

To reproduce:

```bash
python3 tests/make_fixture.py /tmp/fixture http://127.0.0.1:8765
python3 -m http.server 8765 --bind 127.0.0.1 --directory /tmp/fixture &
python3 scripts/crawl_audit.py http://127.0.0.1:8765/ --entity "Example Person" --entity "Example Studio" \
  --delay 0 --out /tmp/audit-before
python3 scripts/check_images.py /tmp/fixture
kill %1      # stop the server
```

The "after" site is built the same way `tests/test_pipeline.py` builds it, then audited with
`--baseline /tmp/audit-before/audit.json`.

## injected-index.html

The fixture's JavaScript-only homepage after `inject_seo.py` with `--head`, `--prerender`, `--meta`,
`--lang en`, `--fix-head-noscript` and `--ensure-viewport`. Compare it with `INDEX_HTML` in
`tests/make_fixture.py`: the old description, canonical and og:title were removed as duplicates of
the block, the `<div>` moved out of the head `<noscript>`, and the `#root` mount now holds the
prerender block. Its URLs point at `http://127.0.0.1:8765` because it was generated with that
`site.url`.
