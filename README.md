# claude-skills

A small collection of [Agent Skills](https://docs.claude.com/en/docs/agents-and-tools/agent-skills) I built for Claude (Claude Code / Claude Desktop). Each skill is a self-contained folder with a `SKILL.md` that Claude loads **on demand** when your request matches what the skill does — plus the scripts, templates, and reference docs it needs to actually do the work.

These are real, battle-tested skills extracted from shipping projects. Where a skill needed a secret, a live URL, or anything account-specific, that value has been replaced with a clearly-marked placeholder — so everything here is safe to read, fork, and adapt. **You** supply your own keys/links.

| Skill | What it does | Best for |
| --- | --- | --- |
| [`chrome-store-assets`](chrome-store-assets/) | Generates exact-dimension Chrome Web Store graphics (icon, promo tiles, framed screenshots) on macOS with zero image libraries — pure SVG → PNG via the built-in `sips`. Includes a full Chrome Web Store listing-field cheat sheet. | Shipping a browser extension (or any app) to a store, or making pixel-exact PNGs on a Mac without ImageMagick/node-canvas. |
| [`paid-extension-stripe-licensing`](paid-extension-stripe-licensing/) | Turns a client-side app (extension/desktop/downloadable) into a paid product with a free tier and **offline-verified** signed license keys. The Stripe secret never ships in the client — a tiny Cloudflare Worker fulfills purchases and enforces one-device activation. | Monetizing downloadable software where you can't trust the client and don't want to run a heavy backend. |
| [`servicenow-updateset-qa-atf`](servicenow-updateset-qa-atf/) | Reviews a ServiceNow update set against its Jira story (change manifest, code/ACL review, AC traceability, risk score) and then authors deployable ATF tests as ServiceNow SDK (Fluent) code. | Pre-promotion QA of ServiceNow changes and auto-generating automated tests for them. |
| [`unity-headless-validation`](unity-headless-validation/) | Compile-checks Unity C# in seconds **without launching Unity** (bundled Roslyn), and runs `-batchmode` tests + scene bakes on a lock-free clone **while the editor stays open**. | Fast edit→verify loops and CI gates on a Unity project, especially with the editor already open. |
| [`unity-visual-self-qa`](unity-visual-self-qa/) | Renders every Unity scene and popup to exact-size PNGs headlessly (HUD included), then reviews them by reading + cropping + colour-probing. | Letting an agent (or CI) *see* a Unity game's UI/art without a human screenshotting. |
| [`app-store-review-preflight`](app-store-review-preflight/) | Read-only App Review audit before you submit an iOS app: what's actually stored in App Store Connect (GET-only API), the built binary's usage strings and privacy manifest, OCR of screenshot captions, and listing copy. Ends in a PASS/FAIL table. | Catching 2.1, 2.3.7, 3.1.2 and 4.3(a) rejections before Apple does. |
| [`storekit2-iap-entitlements`](storekit2-iap-entitlements/) | A tested StoreKit 2 purchase layer for SwiftUI with no server: entitlement service, 3.1.2-ready paywall, tip jar, offer codes, `.storekit` file, `SKTestSession` tests and release-gate scripts. | Adding in-app purchases or a subscription to an iOS app and getting it through review. |
| [`citation-claim-verifier`](citation-claim-verifier/) | Resolves every reference against PubMed, Crossref, Europe PMC and ClinicalTrials.gov, flags retractions and mismatches, then has agents grade whether each source actually supports the sentence citing it, with a verbatim quote as evidence. | Checking a manuscript, grant, report or AI-written document for fabricated, retracted or overstated citations. |
| [`claude-api-spend-guard`](claude-api-spend-guard/) | A zero-dependency TypeScript gateway that puts a hard monthly cap on an app's Claude API spend: reserve worst-case cost, settle real usage, fail closed when uncertain, and reconcile with Anthropic's cost report. | Shipping an app that calls the Claude API without a surprise bill. |
| [`ai-search-ready-site`](ai-search-ready-site/) | Audits a site the way search and AI crawlers see it (no JavaScript), then generates JSON-LD, prerendered HTML, sitemap, robots.txt with named AI crawler groups, and `llms.txt` from one data file. | Making a portfolio or indie app site show up correctly in Google, ChatGPT, Perplexity and Claude. |

---

## Installing a skill

A skill is just a folder containing a `SKILL.md`. To use one:

**Claude Code / Claude Desktop (personal skill, available everywhere):**

```bash
# clone, then copy the skill(s) you want into your personal skills directory
git clone https://github.com/JCreatesGH/claude-skills.git
cp -R claude-skills/chrome-store-assets ~/.claude/skills/
```

Restart your Claude client. The skill activates automatically when a request matches its `description` — you don't invoke it manually.

**Project-scoped (only inside one repo):** copy the folder into `<your-project>/.claude/skills/` instead.

**As a `.skill` bundle (for upload-based installs):** grab a prebuilt bundle from the [**Releases**](https://github.com/JCreatesGH/claude-skills/releases) page, or build one yourself (a `.skill` is just a zip with the skill folder at its root):

```bash
zip -r chrome-store-assets.skill chrome-store-assets -x '*.DS_Store'
```

---

## The skills

### 🎨 chrome-store-assets

Generate Chrome Web Store (and general app-store) graphics on macOS **without any image library** — store icon (128×128), small promo tile (440×280), marquee (1400×560), and framed 1280×800 screenshots — by designing in SVG and rasterizing with the built-in `sips` tool. Also ships a reference for the Chrome Web Store listing fields (permission justifications, privacy-practices answers, categories, character limits, and the "Title/Summary are locked to the manifest" gotcha).

**Use it when** you're preparing a Chrome extension (or any app) for store submission, or whenever you need exact-dimension PNGs with text/gradients/embedded images on a Mac and ImageMagick / node-canvas aren't available.

**What's inside**

- `SKILL.md` — the SVG → PNG technique, required asset sizes, and hard-won submission gotchas.
- `scripts/make-promo-tiles.mjs` — writes branded SVGs for the icon / small tile / marquee from a small config block, then rasterizes them. Pure Node + `sips`, no `npm install`.
- `scripts/frame-screenshots.mjs` — turns raw screenshots into store-spec 1280×800 PNGs (branded background, rounded frame + shadow, caption).
- `references/listing-fields.md` — ready-to-paste answers for the developer-dashboard Privacy practices tab and every common permission.

### 💳 paid-extension-stripe-licensing

Monetize a client-side app with a free tier and a paid license using **Stripe for payment** and **offline-verified signed license keys**. The design principle: never ship a payment secret in downloadable code. The Stripe secret lives only in a tiny Cloudflare Worker that fulfills purchases (mints + emails a signed key) and enforces one-device activation; the client bundles only a **public** key and verifies licenses offline with WebCrypto — no network needed to validate, and activation fails *open* so paying customers are never locked out.

**Use it when** you're asked to "make this extension/app paid," add a license/upgrade flow, gate features behind a purchase, or set up Stripe fulfillment for downloadable software.

**What's inside**

- `SKILL.md` — the architecture, build order, key format, and a list of correctness gotchas (each one was a real bug).
- `scripts/license-tools.mjs` — CLI to generate a signing keypair (`keygen`), mint keys (`issue [--master]`), and `verify` a key.
- `templates/worker.js` — the Cloudflare Worker: `/success` post-checkout page, `/webhook` backup fulfillment, `/activate` + `/deactivate` device binding. Holds the Stripe secret.
- `templates/license-client.ts` — the client-side offline verifier + activate/deactivate + free-tier gating.
- `references/deployment-runbook.md` — step-by-step `wrangler` deploy + Stripe wiring.

> ⚠️ **You supply the secrets.** The Stripe secret key, webhook secret, and your signing private key are read from Worker env vars / a gitignored `secrets/` file — none of them are in this repo. The example payment link and activation URL are placeholders; replace them with your own.

### 🛠️ servicenow-updateset-qa-atf

End-to-end ServiceNow update set QA review **and** ATF test generation. Given a Jira story and its ServiceNow update set(s), it produces a pre-promotion review (change manifest, code review, ACL/security pass, completeness/dependency check, acceptance-criteria traceability, risk score with test routing), then authors deployable ATF tests as ServiceNow SDK (Fluent) TypeScript. It complements ATF and Instance Scan; it doesn't replace runtime testing.

**Use it when** someone supplies a ServiceNow update set (XML export) and/or a Jira story key and wants it reviewed, QA'd, risk-assessed, promotion/CAB-checked, or wants ATF/automated tests generated — even if "ATF" or "review" isn't said explicitly.

**What's inside**

- `SKILL.md` — inputs, the two-phase workflow, and operating principles.
- `scripts/parse_updateset.py` — dependency-free parser that builds a change manifest from `sys_update_xml` records, catches the "container-only export" mistake, and flags risk-relevant artifact types.
- `references/analysis-workflow.md` — the full Phase 1 review + Phase 2 ATF instructions, risk rubric, and tunable code-review rule set.
- `references/fluent-atf-api.md` — verified ServiceNow SDK (Fluent) ATF API with examples.
- `references/deploy-and-run.md` — how to deploy the generated ATF via the ServiceNow SDK and run it.
- `examples/` — a worked review + ATF pair showing the expected shape and depth.

### 🎮 unity-headless-validation

Validate Unity C# changes from the command line. Two capabilities that together remove the slow,
single-instance editor from your inner loop: (1) **compile-check in ~10-30s without launching
Unity** by driving the editor's bundled Roslyn (`csc.dll`) against the engine reference assemblies
— it runs even while the editor is open; and (2) **run PlayMode/EditMode tests and editor
automation (`-executeMethod` scene bakes) in `-batchmode` on an APFS copy-on-write clone** with the
lock files stripped, so they work alongside your open editor. Generated scenes/assets keep their
GUIDs, so they drop back into the real project with references intact.

**Use it when** you've edited a Unity project's C# and want to know it compiles or passes without
clicking into the editor — "does this compile", "run the Unity tests headless", "rebake the scene
from the CLI", "set up Unity CI", or any edit→verify loop on a project whose editor is already open.

**What's inside**

- `SKILL.md` — the edit→compile→clone→test→adopt loop and operating principles.
- `scripts/roslyn-compile-check.sh` — compile a project (runtime or editor) via Unity's bundled Roslyn; prints the error count and top error classes. Pure bash, no installs. Handles the two non-obvious reference-set gotchas (netstandard shims required; monolithic `UnityEditor.dll` must be excluded).
- `scripts/clone-unity-project.sh` — APFS copy-on-write (or plain) clone with lock/instance/layout files stripped so batchmode runs alongside the open editor.
- `references/headless-runbook.md` — every flag, the compile-recipe rationale, and the batchmode failure-mode catalog (frame-wait flakes, `WaitForEndOfFrame` no-fires, serialized-value-beats-code-default, sceneLoaded cascade, `[InitializeOnLoad]` hangs).

### 📸 unity-visual-self-qa

Let an agent **see its own Unity game**. A PlayMode test renders every scene — **camera plus the
screen-space HUD**, which a naive `cam.Render()` misses — into an off-screen RenderTexture and writes
one exact-resolution PNG per scene in `-batchmode`. The same public `Capture()` shoots popups/menus
after you open them (by reflection if the test assembly can't reference your UI). Then you actually
review the shots: read them, crop into HUD/text/alignment details with nearest-neighbour zoom, and
measure real region colours so "black void vs dark backdrop" is a measurement, not a guess.

**Use it when** you want to verify how a Unity game *looks* without a human screenshotting —
"screenshot every scene", "does the HUD look right", "visual QA/regression for my Unity game",
"audit the menus", or checking art/layout after a change. Pairs with `unity-headless-validation` to
capture a freshly-baked scene on the clone.

**What's inside**

- `SKILL.md` — the capture + review loop, the two harness tricks (overlay-canvas reparent; wall-clock settle), and operating principles.
- `scripts/VisualAuditCapture.cs` — the PlayMode capture harness; `Capture()` is public/static so popup tests reuse it.
- `scripts/probe_image.py` — Pillow-only screenshot probe: `dims`, `crop` (nearest-neighbour zoom), `color` (mean/min/max RGB of a region).
- `references/review-loop.md` — capture command, popup coverage, the look→crop→measure→fix loop, and gotchas (`-nographics` black frames, capture-order state leaks, editor-only debug-UI contamination).

> Both Unity skills use **only what Unity already ships** (its bundled .NET/Roslyn, `-batchmode`) plus `git`/`bash` and (for the probe) Pillow. No paid APIs, no secrets, nothing account-specific.

### 🍎 app-store-review-preflight

A read-only audit to run before every App Store submission. It checks what is actually uploaded and built, not what your project says, and ends in a PASS/FAIL table. Every check comes from a real rejection or near miss while shipping a portfolio of indie iOS apps: a "Free forever" screenshot caption (2.3.7), a camera usage string the simulator hid (2.1(a)), paywall legal links outside the purchase flow (3.1.2), a Terms of Use link that never reached App Store Connect, a purchase sold in one country only (2.1(b)), and template look-alikes (4.3(a)).

**Use it when** you're about to submit or resubmit an iOS app, ask whether a build is safe to send to App Review, or want a listing, screenshots or review notes audited.

**What's inside**

- `SKILL.md`: the preflight order, the gotchas, and how to read the table.
- `scripts/asc_preflight.py`: stdlib Python, **GET-only** App Store Connect API audit (build, version fields, age rating, review contact, screenshots, custom product pages, price schedule, availability, IAP and subscription state and territory parity, open submissions, listing URLs). Signs the ES256 token with `cryptography` or falls back to `openssl`.
- `scripts/lint_listing.py`: the same copy rules offline (byte-accurate keyword limits, price words, subscription terms, overlap with your other apps).
- `scripts/inspect_app.sh`: inspects a built `.app`, `.xcarchive` or `.ipa` for usage descriptions vs. imported APIs, required-reason API symbols vs. privacy manifests, debug flags left in Release, entitlements and signing.
- `scripts/ocr_price_words.swift`: Apple Vision OCR over screenshots to flag price words and visible prices in captions.
- `references/`: a rejection catalog, usage-key and required-reason map, a claims-audit method, 4.3(a) differentiation guidance (make apps genuinely distinct, never disguise them), and the resubmission flow.

### 💰 storekit2-iap-entitlements

A tested StoreKit 2 purchase layer for SwiftUI iOS apps with no server: non-consumable unlocks, auto-renewable subscriptions, tip-jar consumables and offer codes. One `@MainActor` entitlement service handles verified transactions, a `Transaction.updates` listener started at launch, refunds and revocations, Family Sharing, restore and offline use that never locks out a paying customer.

**Use it when** you're asked to "add in-app purchases", "add a subscription" or "a paywall", "unlock Pro", "add a tip jar", "restore purchases", fix StoreKit tests that hit the real App Store, or get IAPs through App Review (3.1.1, 3.1.2, 2.1(b)).

**What's inside**

- `SKILL.md`: build order, the entitlement rules, and the failures that reached real customers.
- `templates/App/`: `EntitlementService`, `EntitlementCore`, `StoreCatalog`, a 3.1.2-ready `PaywallView`, `TipJarView` and `OfferCodeRedeemButton`.
- `templates/Tests/`: 22 pure entitlement-rule tests (macOS, no simulator) and 18 `SKTestSession` tests that fail if the session is silently connected to the real App Store.
- `templates/Example.storekit` and `xcodegen-snippets.yml`: a local StoreKit configuration and the scheme wiring.
- `scripts/storekit_gate.py`: release gate (catalog vs. `.storekit`, placeholder markers, hard-coded prices, restore path, legal links, debug flags, `get-task-allow` in the exported bundle), plus `.storekit` and store-copy validators and a `storekitd` log diagnoser.
- `references/`: entitlement model, testing matrix, App Store Connect checklist, review guidelines for IAP, and gotchas.

### 📚 citation-claim-verifier

Checks the citations in a manuscript, report, grant, slide text or AI-written document. First, mechanically: every PMID, DOI, PMCID and NCT number is resolved, typed metadata is compared with the record, references with no identifier are searched for strictly (so a made-up reference is reported as not found rather than matched to something close), and retractions, corrections and expressions of concern are collected. Then, agents grade each citing clause (`supported`, `partially_supported`, `not_supported`, `contradicted`, `cannot_verify`) from the source's abstract or open-access full text, with a verbatim quote, and an independent second agent re-checks every claim that wasn't fully supported.

**Use it when** you ask to check references, verify citations, find retracted or fabricated sources, or confirm that a source says what a sentence claims.

**What's inside**

- `SKILL.md`: the two-phase workflow, evidence rules, and when to stop and report "incomplete" instead of "missing".
- `scripts/extract_citations.py`, `check_citations.py`: parse numbered or author-year citations and run the mechanical checks against PubMed, Crossref, Europe PMC, DataCite and ClinicalTrials.gov (rate-limited, polite, stdlib only).
- `scripts/make_batches.py`, `compile_report.py`: build per-batch agent prompts, then merge verdicts into a report with suggested rewording; re-checks only new or reworded sentences.
- `scripts/litsearch.py`, `cite_format.py`: logged literature searches and AMA/Vancouver entries built from the database record.
- `templates/`: verify and challenge prompts, a verdict JSON schema, and a Workflow script for parallel runs.
- `examples/`: a sample manuscript with its mechanical and verification reports.

### 🛡️ claude-api-spend-guard

Puts a hard monthly spending cap in front of an app's Claude API calls. A zero-dependency TypeScript gateway counts tokens, reserves each request's worst-case cost before dispatch, books the real usage after, and refuses work whenever the cost or the outcome is uncertain. Money is integer micro-USD in BigInt math, always rounded up; prices carry a `verifiedAt` date and an unknown model is refused rather than guessed.

**Use it when** you ask to cap or budget your app's Claude API spend, add a kill switch, or reconcile your own ledger with Anthropic's cost report.

**What's inside**

- `SKILL.md`: the reserve-then-settle model, outcome classification, and the operating runbook.
- `src/`: the gateway, guard, price registry, money math, an in-memory ledger and a SQLite ledger (`node:sqlite`, `BEGIN IMMEDIATE`) tested with four threads on one file.
- `templates/`: the Anthropic SDK provider and a Postgres ledger (advisory lock + `SELECT ... FOR UPDATE`).
- `scripts/reconcile-costs.ts`: compares Anthropic's Admin API cost report with the ledger's bounds; `scripts/check-sdk-imports.ts` ensures only one file imports the SDK.
- `references/`: design, outcome settlement, month-end rules, pricing and the runbook.
- 129 Node tests, including seeded random-interleaving property tests. Runs on Node 22.18+ with no `npm install`.

### 🔎 ai-search-ready-site

See your site the way search and AI crawlers do (raw HTML, no JavaScript), then generate the crawler layer that lets them find you and tell you apart from everyone else with your name. Built for personal, portfolio and indie app sites, especially single-page apps that render everything in JavaScript.

**Use it when** you ask why your site doesn't show up in ChatGPT, Perplexity or Google, want a portfolio or app-marketing site audited, or are about to launch one.

**What's inside**

- `SKILL.md`: audit, generate, inject, verify, with before/after diffs.
- `scripts/crawl_audit.py`: no-JS audit of every page (crawlable words, JSON-LD, canonicals, sitemap and robots.txt problems, HTML weight, orphan pages, soft 404s, whether your name appears) plus an AI crawler matrix that evaluates robots.txt per RFC 9309 for 20 crawlers.
- `scripts/build_seo.mjs`: turns one `site.json` into a JSON-LD identity graph, prerendered HTML, `sitemap.xml` with real lastmod dates, `robots.txt` with named AI crawler groups, and `llms.txt`.
- `scripts/inject_seo.py`: idempotent injection between marker comments, including single-file bundles.
- `scripts/check_images.py`: build guard for inline base64, case-mismatched paths, empty files and GPS location in image metadata.
- `references/`: AI crawler list, `llms.txt`, `site.json` schema, Netlify patterns, a severity checklist and gotchas.

---

## A note on safety

These skills generate and run code, talk to paid APIs (Stripe, Anthropic, App Store Connect), and touch external systems (ServiceNow, Chrome Web Store, public scholarly databases). Treat the templates as starting points:

- Replace every `REPLACE_WITH_…` / placeholder value with your own.
- Keep signing keys and API secrets out of version control (each skill says exactly where they belong). App Store Connect `.p8` keys stay in `~/.appstoreconnect/private_keys/`; the Anthropic Admin key is read from an environment variable.
- The ServiceNow skill does **static** analysis and is designed to deploy/run ATF against **non-production** instances only.
- `app-store-review-preflight` only ever sends **GET** requests to App Store Connect; it never changes your listing.
- `claude-api-spend-guard` ships example prices with a `verifiedAt` date. Check them against Anthropic's current pricing before you rely on the cap.
- `citation-claim-verifier` helps a human reviewer; it does not replace reading the source. Its run output can contain unpublished text, so it is gitignored.

## License

[MIT](LICENSE) © Joshua John. Use them, fork them, adapt them. No warranty.
