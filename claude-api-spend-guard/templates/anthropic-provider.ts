/**
 * TEMPLATE: the ONE file in your app that imports the Anthropic SDK. Copy it into your project
 * (for example src/provider/anthropic.ts), fix the import paths, and point the import-guard test at it.
 *
 *   npm install @anthropic-ai/sdk
 *
 * The SDK is not installed here. test/anthropic-template.test.ts runs this file against a stub with
 * the same surface; it does not prove the real SDK behaves the same. What the code relies on was
 * read on 2026-12-12 in the TypeScript SDK docs (platform.claude.com/docs/en/api/sdks/typescript)
 * and in the SDK source on GitHub (main branch, src/client.ts and src/lib/*MessageStream.ts):
 * - retries default to 2 and cover timeouts, connection errors, 408, 409, 429 and 5xx; `maxRetries`
 *   and `timeout` work per client and per request; `signal` aborts with APIUserAbortError.
 * - the constructor does not throw when no credential is set. It resolves ANTHROPIC_API_KEY,
 *   ANTHROPIC_AUTH_TOKEN, an `ant auth login` profile or Workload Identity Federation, and reports a
 *   missing credential on the first request.
 * - `stream.finalMessage()` returns the message without `_request_id`; the stream's `request_id`
 *   getter has it (from the request-id header).
 * Re-check all three against the SDK version you install.
 */
import Anthropic from '@anthropic-ai/sdk';
import type { ProviderClient, ProviderMessage } from '../src/provider.ts';

/** The beta that `fallbacks` needs. Both the array form and "default" accept this version. */
const FALLBACK_BETA = 'server-side-fallback-2026-07-01';

export interface AnthropicProviderOptions {
  /** Leave unset to let the SDK resolve credentials itself (env vars, `ant auth login`, WIF). */
  apiKey?: string;
}

export function createAnthropicProvider(options: AnthropicProviderOptions = {}): ProviderClient | null {
  let anthropic: Anthropic;
  try {
    // maxRetries: 0 is the important line. The SDK retries 2 times by default, timeouts included,
    // and a retried timeout can bill twice against one reservation. The gateway decides about retries.
    anthropic = new Anthropic({ ...(options.apiKey ? { apiKey: options.apiKey } : {}), maxRetries: 0 });
  } catch {
    // The constructor throws only for a broken setup (two credentials at once, a browser without
    // dangerouslyAllowBrowser). The gateway answers 'offline' instead of crashing at startup.
    // No credential at all does NOT land here: count_tokens fails on the first call, and the
    // gateway returns 'count_failed' with nothing reserved.
    return null;
  }

  return {
    async createMessage(body, { timeoutMs, signal }) {
      // Streaming keeps bytes flowing on long outputs (some networks drop a silent non-streaming
      // connection, which would turn a billed call into an 'uncertain' one). The gateway still gets
      // one final message. The SDK also fails a stream after 5 idle minutes (streamIdleTimeout).
      const opts = { timeout: timeoutMs, maxRetries: 0, signal };
      // `fallbacks` exists only on the beta endpoint. The gateway prices every fallback model and
      // charges each usage.iterations entry.
      const stream =
        body.fallbacks !== undefined
          ? anthropic.beta.messages.stream({ ...body, betas: [FALLBACK_BETA] } as never, opts)
          : anthropic.messages.stream(body as never, opts);
      const message = (await stream.finalMessage()) as unknown as ProviderMessage;
      if (typeof message._request_id !== 'string') message._request_id = stream.request_id ?? null;
      return message;
    },
    async countTokens(body, { timeoutMs, signal }) {
      const result = await anthropic.messages.countTokens(body as never, { timeout: timeoutMs, maxRetries: 0, signal });
      return result.input_tokens;
    },
  };
}

/*
 * Wiring (in your app's composition root):
 *
 *   import { SpendGuard, SpendGateway } from '<path>/src/index.ts';
 *   import { SqliteLedger } from '<path>/src/sqlite-ledger.ts';
 *   import { createAnthropicProvider } from './provider/anthropic.ts';
 *   import { PRICES } from './prices.ts'; // your own verified registry
 *
 *   const guard = new SpendGuard({
 *     ledger: new SqliteLedger('./data/spend.db'),
 *     prices: PRICES,
 *     limits: { hardMicro: 50_000_000, stopMicro: 45_000_000, emergencyMicro: 40_000_000, softMicro: 30_000_000 },
 *   });
 *   export const claude = new SpendGateway({ guard, client: createAnthropicProvider(), timeoutMs: 120_000 });
 *
 *   const result = await claude.call({ jobId: `summary:${doc.id}:v1`, priority: 1, body: {
 *     model: 'claude-opus-5-5', max_tokens: 2000, messages: [{ role: 'user', content: text }],
 *   } });
 *   if (!result.ok) { ...show a fallback, log result.reason... }
 *
 * Refusal fallbacks (beta): with `fallbacks: "default"` the server picks the fallback model, so give
 * the gateway `defaultFallbackModels` or it refuses the request.
 */
