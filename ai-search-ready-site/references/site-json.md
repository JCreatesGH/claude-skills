# site.json

The one data file `build_seo.mjs` reads. Start from `templates/site.example.json`. Every visible
claim the crawler layer makes (names, works, links, dates) comes from here, so the JSON-LD, sitemap,
robots.txt, llms.txt and prerender block cannot drift apart. If your app already keeps its content
in a data file, generate site.json from it in the build rather than copying by hand.

Search the file for `REPLACE_WITH_` before shipping; the generator warns while any remain.

## site

| Field | Required | Notes |
|---|---|---|
| `url` | yes | Origin with https and no trailing slash: `https://example.com`. A non-https URL is allowed (for local tests) with a warning. |
| `name` | | Site or brand name. Defaults to `owner.name`. |
| `alternateName` | | Other names for the site, e.g. the bare domain. |
| `title` | | Homepage `<title>` and og:title. Warned above 65 characters. |
| `description` | | Meta description. Defaults to `owner.identity`. Warned above 170 characters. |
| `headline`, `tagline`, `intro` | | Prerender h1, masthead line, and intro paragraphs (string or array). |
| `language` | | Default `en`. |
| `ogImage` | | `"/og-image.png"` or `{ url, width, height, alt }`; 1200x630 is the safe size. |
| `homeFiles` | | Files (relative to `--root`) whose change dates set the homepage lastmod. Default `["index.html"]`. List the data file the homepage is built from too, e.g. `data/site-data.json`. |
| `profilePage` | | Emit a ProfilePage node. Default true for a Person, false for an Organization. |
| `workListName` | | Name of the ItemList. Default "Work by <owner.name>". |

## owner

| Field | Required | Notes |
|---|---|---|
| `type` | | `Person` (default) or `Organization`. |
| `name` | yes | The name you want answers to use. |
| `alternateName` | | Every other spelling, handle or brand people search for you by. |
| `identity` | strongly recommended | One plain sentence: who, what, where. Reused verbatim as the llms.txt summary and in the prerender. Warned when empty. |
| `image` | | Photo (Person) or logo (Organization). |
| `knowsAbout` | | Topics, as plain strings. |
| `sameAs` | | Profile URLs, as strings or `{ "label", "url" }`. Use profiles that link back to your site. Also emitted as `<link rel="me">`. |
| `email`, `publishEmailInSchema` | | Email stays out of JSON-LD unless `publishEmailInSchema` is true, and out of llms.txt unless `llms.includeEmail` is true. |
| `schema` | | Extra JSON-LD properties merged into the node as-is. |

## groups and works

`groups` are the sections of the homepage (`{ "id", "name", "intro" }`). Each work names its group;
an unknown group id is created with a title-cased name.

| Field | Notes |
|---|---|
| `name` | Required. |
| `type` | schema.org type: `MobileApplication`, `WebApplication`, `SoftwareApplication`, `VideoGame`, `Book`, `CreativeWork` (default) ... |
| `status` | `live` (default), `upcoming`, or any word. Only live work goes in the ItemList and gets a link. |
| `url` | Where to get or open it. Warned if missing on live work. |
| `cta` | Link text for `url`, e.g. "get it on the App Store". |
| `description`, `image`, `imageAlt`, `imageWidth`, `imageHeight` | Shown in the prerender; `image` is also a sitemap image. |
| `page`, `file` | The work's own page on your site and the file behind it (for lastmod). A folder page gets its trailing slash added. A work with a `page` also gets a head fragment, `pages/<slug>.head.html`. |
| `pageTitle`, `pageDescription` | og:title and description for that page's head fragment. Default `name` and `description`. |
| `links` | Extra `{ "href", "label" }` links shown after the main one. |
| `operatingSystem`, `applicationCategory`, `version`, `screenshots`, `price`, `priceCurrency` | Software types only. `price` creates an `Offer`. A non-live work with `offers` is warned about. |
| `datePublished`, `sameAs`, `schema` | Passed into the JSON-LD node. |

## posts and blog

| Field | Notes |
|---|---|
| `posts[].title`, `posts[].url` | Required. URL is the canonical path; trailing slash added for folder pages. |
| `posts[].file` | Source file, for lastmod and, in a git repo, the first-commit date when `datePublished` is missing. |
| `posts[].description`, `datePublished`, `dateModified`, `image` | Used in BlogPosting JSON-LD, og tags and the byline. Dates are ISO 8601: `2026-03-02` or a full date-time such as `2026-03-02T09:30:00-05:00` (the byline shows the day as written). Anything else is warned about. |
| `blog.index`, `blog.file`, `blog.title`, `blog.description` | When set and posts exist, a static blog index page is written to `<out>/<blog.file>`. Without `blog.file`, `/blog/` writes `blog/index.html`, `/blog` becomes `/blog/` (warned) and `/writing.html` writes `writing.html`. Its lastmod is the newest post's. |

Per post the generator writes `posts/<slug>.head.html` (canonical, og, BlogPosting JSON-LD) and
`posts/<slug>.byline.html` (visible "By <name> · <date>"). Inject them with
`inject_seo.py post.html --head ... --after-h1 ...`.

## pages

`{ "path", "file", "title", "description", "image", "slug", "nav", "footer", "noindex", "llms", "priority" }`.
`nav: true` puts the page in the prerender nav; pages are in the footer unless `footer: false`;
`noindex: true` keeps a page out of the sitemap and llms.txt; `llms: false` keeps it out of llms.txt
only.

Each page gets `pages/<slug>.head.html` (slug from the path: `/about/` is `about`, `/legal/terms.html`
is `legal-terms`; override with `slug`): description, canonical, author and Open Graph tags between
the same `seo:begin`/`seo:end` markers. A `noindex` page gets `robots noindex, follow` and no
canonical. Inject it with `inject_seo.py public/about/index.html --head seo/pages/about.head.html --in-place`.

## robots

| Field | Notes |
|---|---|
| `aiTraining` | `allow` (default) or `block`. `block` refuses training crawlers and control tokens, keeps search, answer and user agents. |
| `disallow` | Paths for every crawler. Repeated inside every named group. |
| `block`, `allow` | Extra tokens to refuse, or training tokens to keep allowing. Tokens in `block` that are not in `scripts/ai_crawlers.json` are added to the refused group. |

## llms

`{ "includeEmail": false, "sections": [{ "title", "body" }] }`. See `llms-txt.md`.

## Command line

```bash
node "$SKILL/scripts/build_seo.mjs" --data site.json --root public --out public --fragments seo
```

| Flag | Default | Notes |
|---|---|---|
| `--data` | | Path to site.json. |
| `--root` | `.` | The folder the `file` and `homeFiles` paths are relative to, and where git is asked for dates. Point the paths at the files you edit: for a hand-written static site that is the publish folder; for a built site it is the project root (paths like `src/pages/about.md`), because files in a gitignored build folder only have the build time as their date. A listed file that is neither in git nor under `--root` is warned about, and a URL with no dated file gets no `<lastmod>`. |
| `--out` | `.` | Where robots.txt, sitemap.xml, llms.txt and the blog index go (your publish folder). |
| `--fragments` | `seo` | Where head.html, prerender.html, meta.json, posts/ and pages/ go. |
| `--today` | today | Fix the date for reproducible output (also honours `SOURCE_DATE_EPOCH`). |
| `--no-git` | | Use file modification times only. |
| `--dry-run` | | Print what would be written. |

Exit code 2 on missing required fields or bad arguments. Warnings go to stderr and do not fail the
build. The script runs the same when reached through a symlink (a skill folder linked into
`~/.claude/skills`).
