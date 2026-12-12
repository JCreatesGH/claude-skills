# Outcome settlement

Every call ends in exactly one of these rows. The rule behind the table: release a hold only when the API definitely did not bill. When in doubt, keep it.

| Outcome | How it is recognized | Ledger action | Gateway result |
|---|---|---|---|
| Success | A message with `stop_reason` other than `refusal` | `commit` the usage (each `usage.iterations` entry when present, at 1.1x when the response reports `inference_geo: "us"`) | `ok: true`, `microUsd` |
| Refusal | `stop_reason: "refusal"` | `commit` the usage. Refusals can be billed. Optional: `billedRefusalCategories` releases empty refusals in unbilled categories | `refusal`, `microUsd` |
| Failed before dispatch | Adapter threw `ProviderPreDispatchError`, or a connect error code (`ENOTFOUND`, `EAI_AGAIN`, `ECONNREFUSED`, `EHOSTUNREACH`, `ENETUNREACH`, `ERR_INVALID_URL`, TLS certificate errors) | `release` | `provider_pre_dispatch` |
| Refused by the API | HTTP 400, 401, 403, 404, 413, 529. A spend limit you set yourself (organization or workspace) is a 400 `invalid_request_error` with no `error_code` and lands here too | `release`; after 5 in a row, `onAlert` and `onRejectedStreak` | `provider_rejected` |
| Rate limited | HTTP 429 with no `error_code`, `ramp_limit_exceeded`, or a code not listed here | `release` + cool-down (`retry-after`, default 60 s, clamped to 1 s..1 h, only extended) | `rate_limited`, `retryAfterMs` |
| Spend cap | HTTP 429 with `enforced_spend_limit_reached` or `contract_spend_limit_reached` | `release` + block until next UTC month or `clearProviderSpendLimit(note)` | `provider_spend_limit` |
| Billing | HTTP 402 `billing_error` (an empty prepaid balance, a failed payment) | `release` + the same block | `provider_billing` |
| Unknown | Timeout (`APIConnectionTimeoutError`, 408, 504, `timeout_error`), user abort, 499, 500, 502, 503, connection reset after sending, a stream error (no status), anything unrecognized | `markUncertain`: the hold stays | `uncertain` |
| Gateway deadline | No answer by `timeoutMs + graceMs` | `markUncertain`; if the call resolves later, its usage is committed | `uncertain` |

## Why these choices

- **429s are released.** A rate-limited or spend-capped request is not billed. Unknown 429 codes fall back to the error type, as the error docs advise: a wrong guess there costs availability, not money.
- **Your own spend limit is not blocked on.** It answers 400 with no `error_code`, and the only thing that tells it apart from a malformed request is the message text, which the error docs advise against matching. So it is released like any 400, and a run of them raises the streak alert. Pause the app yourself (`guard.setPaused(true, note)`).
- **402 blocks until someone acts.** Every call would fail the same way, so the gateway stops sending. After fixing billing, `guard.clearProviderSpendLimit('what changed')` lifts it; a new UTC month lifts it too, and if billing is still broken the next call blocks again.
- **500 keeps the hold.** The error docs do not say whether a 500 is billed. The hold stays until a late result arrives, an operator runs `finalizeUncertain(id, 'released_by_provider')` after checking, or the sweep charges it in full after 24 hours.
- **529 is released.** It means the API was overloaded and did not take the request.
- **A stream error is uncertain.** It arrives after a 200, so tokens may already have been produced and billed.
- **Refusals are charged by default.** Per the refusal docs (read 2026-12-12): a refusal before any output is billed only in the categories `bio`, `frontier_llm` and `reasoning_extraction`, and a refusal after output started is billed. With a fallback, the declined attempt is billed under the same rules, in addition to the fallback request. Charging every refusal over-counts, which is the safe direction. If refusals are frequent enough to push the reconcile lower bound over the provider's figure, set `billedRefusalCategories` to the documented list. The docs say that list may change, so re-check it.

## Retries

- **Turn SDK retries off.** `new Anthropic({ maxRetries: 0 })`, and also pass `maxRetries: 0` on each request. Per the TypeScript SDK docs, the SDK retries up to twice by default, and that includes connection errors, timeouts, 408, 409, 429 and 5xx. A retried timeout is a second billed call that the reservation never priced.
- **Retry only with a new `jobId`, and only after a released outcome** (`provider_pre_dispatch`, `provider_rejected`, `rate_limited` after the cool-down). A new id means a new reservation. Never retry an `uncertain` call automatically: the first attempt may still be running and billing.

## Late results and ledger outages

- When the gateway deadline passes, the call is marked uncertain and the client is aborted. If the client still resolves, the gateway commits the real usage.
- If a ledger write fails while settling, the settlement is queued in memory. Every new call is refused with `ledger_error` until the queue is written. A process restart loses the queue, but the hold is still in the ledger as `reserved`, so `sweepStale` turns it into `uncertain` and later into a full charge. Money is never freed by accident.

## Classifying SDK errors without the SDK

`classifyAnthropicError(err)` duck-types the TypeScript SDK's errors:

- `err.status`, `err.headers` (a `Headers` object or a plain record)
- `err.error.error.type` and `err.error.error.details.error_code`; SDK 1.5.0+ also exposes `err.errorCode`
- `err.name`, for `APIConnectionError`, `APIConnectionTimeoutError` and `APIUserAbortError`
- `err.cause.code`, the Node network error code

Pass your own `classifyError` to the gateway if you use another client. Your adapter can also throw `ProviderPreDispatchError`, `ProviderRejectedError`, `ProviderLimitError` or `ProviderTimeoutError` directly.
