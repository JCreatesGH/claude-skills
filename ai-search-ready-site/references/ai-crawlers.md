# Search and AI crawlers

`scripts/ai_crawlers.json` is the single list both scripts use: `build_seo.mjs` writes a robots.txt
group for every token, and `crawl_audit.py` evaluates your robots.txt for each one and (unless
`--no-ua-matrix`) fetches the start page with its user agent. Checked against operator docs in
December 2026. Tokens and user agents change, so re-check the docs before relying on the list, and
edit the JSON rather than the scripts.

## Purposes

| Purpose | What blocking it does |
|---|---|
| search | Removes you from that search engine. Almost never what you want. |
| answer | Keeps you out of that AI product's search index and its cited answers. |
| user | Fetches a page because a person asked the assistant to. Operators say these may not follow robots.txt, because a human started the request. |
| training | Opts your pages out of model training. A policy choice; it does not affect search ranking. |
| training-control | A robots.txt token no crawler sends. It controls training or grounding use of pages the normal crawler already fetched. |

## The list

| Token | Operator | Purpose | Notes |
|---|---|---|---|
| Googlebot | Google | search | Renders JavaScript eventually, but not on the first pass and not always. |
| Google-Extended | Google | training-control | Does not affect Google Search inclusion or ranking. |
| Bingbot | Microsoft | search | Bing's index also feeds Copilot answers. |
| Applebot | Apple | search | Siri and Spotlight suggestions. |
| Applebot-Extended | Apple | training-control | Same idea as Google-Extended. |
| DuckDuckBot | DuckDuckGo | search | |
| OAI-SearchBot | OpenAI | answer | ChatGPT search results and citations. |
| ChatGPT-User | OpenAI | user | Visits when a user asks ChatGPT to open a page. |
| GPTBot | OpenAI | training | |
| Claude-SearchBot | Anthropic | answer | Live UA string in the JSON is approximate; robots.txt matching uses the token. |
| Claude-User | Anthropic | user | Same caveat. |
| Claude-Agent | Anthropic | user | A real browser hosted by Anthropic that a Claude agent drives for a user. The UA in the JSON is Anthropic's documented example; match the token and check the published IP list. Anthropic's article does not say it reads robots.txt, so block it at the CDN if you need to. |
| ClaudeBot | Anthropic | training | |
| PerplexityBot | Perplexity | answer | |
| Perplexity-User | Perplexity | user | Perplexity says it generally ignores robots.txt for user requests. |
| DuckAssistBot | DuckDuckGo | answer | |
| Amazonbot | Amazon | training | Amazon describes it as improving its products, which can include training. |
| CCBot | Common Crawl | training | Open dataset many models are trained on. |
| Meta-ExternalAgent | Meta | training | |
| Bytespider | ByteDance | training | Widely reported to ignore robots.txt; block at the CDN if it matters to you. |

Operator docs (all returned 200 when checked):

- Google: https://developers.google.com/search/docs/crawling-indexing/googlebot and
  https://developers.google.com/crawling/docs/crawlers-fetchers/google-common-crawlers (Google-Extended)
- Bing: https://www.bing.com/webmasters/help/which-crawlers-does-bing-use-8c184ec0
- Apple: https://support.apple.com/en-us/119829
- OpenAI: https://platform.openai.com/docs/bots
- Anthropic: https://support.claude.com/en/articles/8896518-does-anthropic-crawl-data-from-the-web-and-how-can-site-owners-block-the-crawler
  (ClaudeBot, Claude-User, Claude-SearchBot) and
  https://support.claude.com/en/articles/18234133-how-do-anthropic-hosted-browsers-identify-themselves-when-they-browse-the-web-on-a-user-s-behalf
  (Claude-Agent)
- Perplexity: https://docs.perplexity.ai/guides/bots
- DuckDuckGo: https://duckduckgo.com/duckduckgo-help-pages/results/duckduckbot
- Amazon: https://developer.amazon.com/amazonbot
- Common Crawl: https://commoncrawl.org/ccbot
- Meta: https://developers.facebook.com/docs/sharing/webmasters/web-crawlers

## Choosing a policy

The generator's default (`"aiTraining": "allow"`) welcomes every crawler, which is what most people
who want to be found and cited choose. To opt out of training but stay in search and AI answers:

```json
"robots": { "aiTraining": "block", "disallow": ["/drafts/"] }
```

That puts GPTBot, ClaudeBot, CCBot, Amazonbot, Meta-ExternalAgent, Bytespider, Google-Extended and
Applebot-Extended in a `Disallow: /` group and keeps search, answer and user agents allowed.
Fine-tune with `"block": ["SomeBot"]` and `"allow": ["CCBot"]`.

Separate from robots.txt, there is an IETF draft (the aipref working group) for declaring AI usage
preferences such as "no training". Some operators, Anthropic among them, say they honor it. The
syntax is not final; check the current draft before adding it. Google's common-crawlers page says
Google intends to support a shared training-preference group, `User-agent: __usage_ai-training`, in
early 2027; it is not in the generator yet, so add it by hand once it is live if you opt out.

## Things robots.txt cannot do

- It is advisory. Crawlers that ignore it are blocked only at the server or CDN.
- Blocking an answer crawler does not remove pages already in someone's index.
- `user` agents may fetch regardless, because a person asked for the page.
- A CDN "block AI bots" toggle may also block answer and user agents you wanted. The audit's live
  matrix (`BOT_UA_BLOCKED`) is how you notice; confirm with logs, since a spoofed UA from your
  machine is not the real crawler and IP-verified bot rules treat them differently.

## How the audit evaluates robots.txt

RFC 9309, not file order:

1. A crawler uses only the group(s) whose `User-agent` equals its token (case-insensitive). Several
   groups naming the same token merge. The `*` group applies only when no group names the token.
2. Within the chosen rules, the longest matching path wins; on a tie, `Allow` wins.
3. `*` matches any run of characters and a trailing `$` anchors the end.
4. `/robots.txt` itself is always allowed.
5. Redirects on robots.txt (and on sitemaps) are followed up to 5 hops; a longer chain counts as no
   robots.txt, which is what Google does.
6. The status code decides what an absent file means. 4xx other than 429: there is no robots.txt
   and everything is allowed (`ROBOTS_MISSING`). 5xx, 429 or a network failure: everything is
   disallowed while it lasts (RFC 9309 section 2.3.1.4; Google stops crawling unless it has a cached
   copy), reported as `ROBOTS_UNREACHABLE` with every crawler "blocked (robots.txt unreachable)".

Python's `urllib.robotparser` takes the first matching line in file order and matches user agents
by substring, so it disagrees with real crawlers on overlapping rules. The tests include a case
where it says "blocked" and RFC 9309 says "allowed".
