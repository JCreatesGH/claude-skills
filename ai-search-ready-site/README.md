# ai-search-ready-site

> See your site the way search and AI crawlers do (no JavaScript), then generate the structured data, prerendered HTML, sitemap, robots.txt and llms.txt that let them find you and tell you apart from everyone else with your name.

This is an [Agent Skill](https://docs.claude.com/en/docs/agents-and-tools/agent-skills). Claude loads it when you ask why your site does not show up in ChatGPT, Perplexity or Google, want a portfolio or app-marketing site audited, or are about to launch one. Full instructions are in [`SKILL.md`](SKILL.md).

## What it gives you

- **A no-JavaScript audit** of every page: words a crawler actually gets, whether `<head>` survives parsing, JSON-LD, canonicals that redirect, sitemap and robots.txt problems, HTML weight against Google's 2 MB Search limit, orphan pages, soft 404s, and whether your name appears in crawlable text. Severity ranked, Markdown and JSON, with before/after diffs.
- **An AI crawler matrix**: robots.txt evaluated per RFC 9309 for 20 search, answer, user and training crawlers, plus a live fetch with each user agent to catch CDN blocks.
- **A generator** that turns one `site.json` into a JSON-LD `@graph` (WebSite, Person or Organization with `alternateName` and `sameAs`, ProfilePage, ItemList of your work), a prerender block for JavaScript-only pages, `sitemap.xml` with lastmod from git or file dates (left out, with a warning, when a source file cannot be found), a `robots.txt` with named AI crawler groups, `llms.txt`, per-post BlogPosting blocks, head blocks for your other pages and a static blog index.
- **An idempotent injector** that places those blocks between marker comments, removes the duplicates they replace, fixes `<noscript>` in `<head>`, and handles single-file bundles that keep the real page in a JSON template.
- **An image guard** for the build: inline base64, case-mismatched paths, empty files, and GPS location in JPEG, PNG (including compressed text chunks), WebP and TIFF.

## Quick start

Run these from your site's project root. `public` stands for the folder you publish.

```bash
SKILL=/path/to/ai-search-ready-site

# 1. What do crawlers see today?
python3 "$SKILL/scripts/crawl_audit.py" https://example.com/ --entity "Example Person" --out audit-before

# 2. Anything risky in the images?
python3 "$SKILL/scripts/check_images.py" ./public --site-url https://example.com

# 3. Describe the site once, then generate the crawler layer.
#    --root is the folder the "file" paths in site.json are relative to.
cp "$SKILL/templates/site.example.json" site.json        # edit it
node "$SKILL/scripts/build_seo.mjs" --data site.json --root public --out public --fragments seo

# 4. Put the blocks into the homepage (run with --check first; re-running changes nothing).
#    Posts and other pages get their own blocks: see step 5 of SKILL.md.
python3 "$SKILL/scripts/inject_seo.py" public/index.html --head seo/head.html --prerender seo/prerender.html \
  --meta seo/meta.json --lang en --fix-head-noscript --in-place

# 5. Deploy, then compare.
python3 "$SKILL/scripts/crawl_audit.py" https://example.com/ --entity "Example Person" --out audit-after \
  --baseline audit-before/audit.json --fail-on high
```

Audit only sites you run or have permission to test: the crawler uses a browser user agent, replays
crawler user agents for the matrix, and fetches robots.txt-disallowed paths on purpose so it can
report on them.

Try it without a site: `python3 "$SKILL/tests/make_fixture.py" /tmp/fixture`, serve it with
`python3 -m http.server 8765 --bind 127.0.0.1 --directory /tmp/fixture`, and audit
`http://127.0.0.1:8765/`. [`examples/`](examples/) has the before and after reports.

## What's inside

| Path | Purpose |
|---|---|
| `SKILL.md` | The workflow Claude follows. |
| `scripts/crawl_audit.py` | No-JS crawl and audit; `audit.md` + `audit.json`. |
| `scripts/check_images.py` | Image guard for a publish folder. |
| `scripts/build_seo.mjs` | Generator: site.json to JSON-LD, prerender, sitemap, robots.txt, llms.txt, page and post head blocks. |
| `scripts/inject_seo.py` | Idempotent marker-comment injector, page or single-file bundle. |
| `scripts/ai_crawlers.json` | The crawler list both scripts share. Edit this, not the code. |
| `templates/site.example.json` | Fictional starting data with `REPLACE_WITH_` placeholders. |
| `references/severity-checklist.md` | Every finding code, how it is measured, the fix. |
| `references/gotchas.md` | 22 failures from real sites and what prevents each. |
| `references/ai-crawlers.md` | Tokens, purposes, policy choices, RFC 9309 rules. |
| `references/netlify-patterns.md` | Redirects, headers, SPA rewrites, deploy cleanup; Cloudflare Pages notes. |
| `references/llms-txt.md` | What llms.txt is, honestly, and what the generator writes. |
| `references/site-json.md` | Field reference for site.json and the generator's flags. |
| `examples/` | Generated output for the sample data and fixture audits before and after. |
| `tests/` | Fixture builder, Python unittest suites (including checks on these docs), Node tests. |

## Requirements

- Python 3.9 or newer, standard library only.
- Node 18 or newer for the generator, built-in modules only.
- Optional: `git` in the site repo for accurate sitemap lastmod (falls back to file times; a listed
  file that cannot be found gets no lastmod and a warning).

## Tests

```bash
cd "$SKILL"
python3 -m unittest discover -s tests -v     # 65 tests; serves fixtures on 127.0.0.1
node --test tests/*.test.mjs                 # 18 tests
```

The suites build a deliberately broken fictional site byte by byte (including GPS-tagged JPEG, PNG
and WebP files, so the repo ships no binaries), serve it locally, and check every finding. Served
tests also cover a robots.txt that answers 503, redirected robots.txt and sitemaps, and a start URL
that redirects to another host. An end-to-end test generates, injects and re-audits until no
critical or high finding remains.

Not covered: the git branch of lastmod (tested with a fake git runner), the Netlify and Cloudflare
configuration examples, and rendering with JavaScript. See the last section of `SKILL.md`.

## License

MIT, same as the rest of this repository.
