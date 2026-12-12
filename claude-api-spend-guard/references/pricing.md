# Pricing: what the registry knows, and what it refuses

All figures below were checked on **2026-12-12** against https://platform.claude.com/docs/en/about-claude/pricing (Claude API, first party, global routing). They are examples. Prices change: open the page, compare, and update `verifiedAt` before you rely on any entry.

## Bundled example entries (`src/example-prices.ts`)

| Model id | Input $/MTok | Output $/MTok | Cache hit | 5m write | 1h write | Notes |
|---|---|---|---|---|---|---|
| `claude-opus-5-5` | 4 | 20 | 0.05x ($0.20) | 1.25x | 2x | fast mode 2x ($8 / $40); US-only 1.1x |
| `claude-sonnet-5-5` | 2 | 10 | 0.05x ($0.10) | 1.25x | 2x | US-only 1.1x |
| `claude-haiku-5-5` | 0.10 | 0.50 | 0.1x | 1.25x | 2x | above 100K prompt tokens: $0.50 / $2.50; US-only 1.1x |
| `claude-opus-4-8` | 5 | 25 | 0.1x | 1.25x | 2x | included as a fallback target |
| `claude-sonnet-5` | 2 | 10 | 0.1x | 1.25x | 2x | |

The Batch API is 50% off every token category. Model ids have no date suffix.

## How each price rule is applied

| Rule | Worst case (reserve) | Actual (commit) |
|---|---|---|
| Base rates | padded input x input rate + `max_tokens` x output rate | input, output tokens from `usage` |
| Prompt cache | any `cache_control` in the request: all input at the write rate (5m 1.25x; 1h or unknown 2x) | `cache_read_input_tokens` x read multiplier; writes by `cache_creation.ephemeral_5m/1h_input_tokens`; writes with no split priced at 1h |
| Long context (Haiku 5.5) | padded input > threshold | input + cache read + cache write > threshold |
| Batch | `batch: true` on the reservation | same |
| US-only inference (`inference_geo`) | x the model's `usOnlyInference` (1.1 for 4.6+ models) when the request sets `inference_geo` to anything but `global`, or leaves it out and the gateway has `workspaceDefaultInferenceGeo: 'us'` | same, and also when the response's `usage.inference_geo` (or that `usage.iterations` entry's own `inference_geo`) is `us` |
| Fast mode (`speed: "fast"`) | x the model's `fastMode` | same |
| Refusal fallbacks | sum of the worst cases for the requested model and every fallback model | one charge per `usage.iterations` entry, each at its own model's price |

An option the model has no price for (fast mode on Sonnet, for example) throws `PricingUnknownError`, and the gateway refuses the call.

## What the gateway refuses, and why

- **Server tools and unknown tool types** (any tool whose `type` is set and is not `custom`, except the client tools below: web search, web fetch, code execution, tool search, the advisor, computer use, and any type the gateway does not recognize). A request with server tools can call the model more than once, so `usage.output_tokens` can exceed `max_tokens`, and some tools add per-use fees (web search is $10 per 1,000 searches). `count_tokens` also rejects most server tools. To allow them, extend the estimator with a per-request cap on tool iterations and fees first.
  Allowed: Anthropic-defined client tools that run in your process (`bash_*`, `text_editor_*`, `memory_*`). Each turn is one normal call, and `count_tokens` counts their definitions.
- **`mcp_servers`**: the same problem.
- **`thread`** (message threads, beta): a continue request sends only the new messages, and `count_tokens` does not support threads, so the count sees a few tokens while the server bills the whole stored conversation. Send the full conversation without `thread`.
- **Server-side compaction** (`context_management.edits` with a `compact_*` type, or the `compaction` parameter): the summarization call is billed as its own `usage.iterations` entry over the full history, and `max_tokens` does not bound it. Compact in your own code instead (summarize, then start the next request from the summary). Context editing that only clears content (`clear_tool_uses_*`, `clear_thinking_*`) is allowed.
- **`fallbacks: "default"`** without `defaultFallbackModels`: the server picks the fallback model, so the hold cannot be priced.
- **`stream: true`**: the gateway needs one final message to settle. Stream inside your adapter instead (the template does).

## Things that make the ledger disagree with the bill

- **Priority Tier.** Per the cost API docs, requests served under a Priority Tier commitment show zero token cost in the cost report, because the commitment pays for them. The guard prices them at standard rates, so the provider figure comes in below the ledger's lower bound. Keep Priority Tier traffic out of the guarded workspace, or expect reconcile discrepancies.
- **Unbilled refusals.** These are charged by default. See `outcome-settlement.md`.
- **count_tokens is an estimate.** The docs say the real count can differ by a small amount, and that system-added tokens are counted but not billed. The 1.15 padding covers the first; the second makes the estimate high, which is safe.
- **Other spend in the same workspace.** Playground use, another app, or a teammate's script all land in the provider figure. Give the guarded app its own workspace and key.

## Updating the registry

1. Open the pricing page and the model's migration notes.
2. For each model you call, copy input, output, cache-hit multiplier, long-context rates and any modifiers.
3. Set `verifiedAt` to today and `source` to the page you read.
4. Delete models you do not call. An unknown model is refused, which is the safe failure.
5. Run `node --test test/money-and-prices.test.ts`.
