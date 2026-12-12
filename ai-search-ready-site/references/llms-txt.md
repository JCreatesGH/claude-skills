# llms.txt

## What it is, honestly

llms.txt is a proposal (https://llmstxt.org) for a Markdown file at `/llms.txt` that summarises a
site for language models: an H1 with the name, a `>` blockquote summary, then `##` sections of
links. As of December 2026 no major search or answer engine has said it reads the file for ranking
or citations.

So why write one? It costs nothing once generated, some coding agents and documentation tools fetch
it when a person points them at a site, and writing it forces the one thing that does matter: a single,
plain identity statement you reuse everywhere. Do not expect it to move rankings, and never put
anything in it that is not also on your crawlable pages.

The audit rates a missing llms.txt as **low** for that reason.

## What build_seo.mjs writes

```markdown
# Example Studio (Example Person)

> Example Studio is the workshop of Example Person (E. Person) at example.com: small iOS apps, a web tool for planning, and a book about building things.

Names that refer to the same person: Example Person · E. Person · Example Studio · example.com.

## Apps

- [Example Timer](https://apps.apple.com/app/REPLACE_WITH_APP_ID): A kitchen timer that runs several timers at once and reads them out loud. Also: [about the app](https://example.com/timer/), [read the build log](https://example.com/blog/building-the-timer/).
- [Example Planner](https://example.com/planner/): A free planning board that runs in the browser and keeps everything on your device.
- Example Notes (coming soon): Field notes with photos, sorted by place. In testing.

## Writing

- [Building the timer in a weekend](https://example.com/blog/building-the-timer/) (2026-03-02): ...

## Profiles

- [GitHub](https://github.com/REPLACE_WITH_YOUR_HANDLE)

## Pages

- [About](https://example.com/about/): Who runs Example Studio, what it makes and how to get in touch.
```

The full generated file for the sample data is in `examples/generated/public/llms.txt`.

Rules the generator follows:

- The blockquote is `owner.identity` verbatim. Use the same sentence on the homepage, in profile bios
  and in store listings; consistency is what helps engines tie the names together.
- The "Names that refer to the same ..." line lists every spelling once, plus the domain. This is
  the plain-text version of JSON-LD `alternateName`.
- Upcoming work gets "(coming soon)" and no link. Nothing that cannot be opened or downloaded should
  look like it can.
- Email is left out unless `"llms": { "includeEmail": true }`. Scrapers read this file too.
- Each item is one line: line breaks inside descriptions are folded into spaces so a stray newline
  cannot turn text into a heading.
- Pages with `"noindex": true` or `"llms": false` are left out.
- Extra sections: `"llms": { "sections": [{ "title": "FAQ", "body": "..." }] }`, written as-is.

## Serving it

Plain file at the site root, served as `text/plain` (Netlify and Cloudflare Pages do this for `.txt`).
The audit checks it answers 200, is not your SPA's HTML shell, and starts with an H1 and a summary
line (`LLMS_FORMAT`).
