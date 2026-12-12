import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  ProviderLimitError,
  ProviderPreDispatchError,
  ProviderRejectedError,
  ProviderTimeoutError,
  chargesFromMessage,
  classifyAnthropicError,
  countTokensBody,
  detectCacheTtl,
  parseRetryAfter,
  requestsCompaction,
  responseRanUsOnly,
  serverToolTypes,
} from '../src/provider.ts';
import { BODY, message, sdkError } from './helpers.ts';

const kind = (err: unknown) => classifyAnthropicError(err, Date.parse('2026-03-10T12:00:00Z')).kind;

test('429: spend-cap codes stop the month, everything else is a rate limit', () => {
  assert.equal(kind(sdkError(429, 'rate_limit_error', { code: 'enforced_spend_limit_reached' })), 'spend_limit');
  assert.equal(kind(sdkError(429, 'rate_limit_error', { code: 'contract_spend_limit_reached' })), 'spend_limit');
  assert.equal(kind(sdkError(429, 'rate_limit_error', { code: 'ramp_limit_exceeded' })), 'rate_limit');
  assert.equal(kind(sdkError(429, 'rate_limit_error')), 'rate_limit');
  assert.equal(kind(sdkError(429, 'rate_limit_error', { code: 'some_future_code' })), 'rate_limit');
  // Newer SDKs also expose err.errorCode directly.
  const direct = Object.assign(sdkError(429, 'rate_limit_error'), { errorCode: 'enforced_spend_limit_reached' });
  assert.equal(kind(direct), 'spend_limit');
});

test('402 billing_error is its own outcome, not the monthly cap', () => {
  assert.equal(kind(sdkError(402, 'billing_error')), 'billing');
  assert.equal(kind(sdkError(undefined, 'billing_error')), 'billing');
});

test('your own organization or workspace spend limit (400, no error_code) is a plain rejection', () => {
  // Per the rate-limits docs: HTTP 400 invalid_request_error, message "You have reached your
  // specified workspace API usage limits...", no error_code. Nothing is billed, so it is released.
  assert.equal(kind(sdkError(400, 'invalid_request_error')), 'rejected');
});

test('rejections the API documents as refused release; ambiguous statuses keep the hold', () => {
  for (const s of [400, 401, 403, 404, 413, 529]) assert.equal(kind(sdkError(s, 'x')), 'rejected', String(s));
  for (const s of [408, 499, 500, 502, 503, 504]) assert.equal(kind(sdkError(s, 'x')), 'uncertain', String(s));
  // A stream error arrives after a 200: no status, typed body. It may have billed.
  assert.equal(kind(sdkError(undefined, 'overloaded_error')), 'uncertain');
  assert.equal(kind(sdkError(undefined, 'timeout_error')), 'uncertain');
});

test('connection failures: before the request left vs after', () => {
  const conn = (code: string) => Object.assign(new Error('Connection error.'), { name: 'APIConnectionError', cause: Object.assign(new Error('x'), { code }) });
  assert.equal(kind(conn('ENOTFOUND')), 'pre_dispatch');
  assert.equal(kind(conn('ECONNREFUSED')), 'pre_dispatch');
  assert.equal(kind(conn('CERT_HAS_EXPIRED')), 'pre_dispatch');
  assert.equal(kind(conn('ECONNRESET')), 'uncertain');
  assert.equal(kind(Object.assign(new Error('Request timed out.'), { name: 'APIConnectionTimeoutError' })), 'uncertain');
  assert.equal(kind(Object.assign(new Error('Request was aborted.'), { name: 'APIUserAbortError' })), 'uncertain');
  assert.equal(kind(new Error('something odd')), 'uncertain');
  assert.equal(kind('a string'), 'uncertain');
  assert.equal(kind(null), 'uncertain');
});

test('adapter-thrown errors map directly', () => {
  assert.equal(kind(new ProviderPreDispatchError('bad body')), 'pre_dispatch');
  assert.equal(kind(new ProviderRejectedError(400, 'no')), 'rejected');
  assert.equal(kind(new ProviderLimitError('spend_limit', 'cap')), 'spend_limit');
  assert.equal(kind(new ProviderLimitError('rate_limit', 'slow', 1000)), 'rate_limit');
  assert.equal(kind(new ProviderTimeoutError('late')), 'uncertain');
});

test('retry-after: seconds, milliseconds, HTTP date, Headers objects', () => {
  const now = Date.parse('2026-03-10T12:00:00Z');
  assert.equal(parseRetryAfter({ 'retry-after': '3' }, now), 3000);
  assert.equal(parseRetryAfter({ 'retry-after-ms': '1500' }, now), 1500);
  assert.equal(parseRetryAfter({ 'retry-after': 'Tue, 10 Mar 2026 12:00:30 GMT' }, now), 30_000);
  assert.equal(parseRetryAfter(new Headers({ 'retry-after': '2' }), now), 2000);
  assert.equal(parseRetryAfter({ 'retry-after': 'soon' }, now), null);
  assert.equal(parseRetryAfter(undefined, now), null);
});

test('tool types: client tools pass, server tools, computer use and unknown types are listed', () => {
  assert.deepEqual(serverToolTypes({ ...BODY, tools: [{ name: 'a' }, { type: 'custom' }, { type: 'web_fetch_20260318' }] }), ['web_fetch_20260318']);
  const client = [
    { type: 'bash_20250124', name: 'bash' },
    { type: 'text_editor_20250728', name: 'str_replace_based_edit_tool' },
    { type: 'memory_20250818', name: 'memory' },
  ];
  assert.deepEqual(serverToolTypes({ ...BODY, tools: client }), []);
  const refused = ['web_search_20260318', 'code_execution_20260521', 'tool_search_tool_regex_20251119', 'advisor_20260301', 'computer_toolset_20260801', 'something_new_20270101'];
  assert.deepEqual(serverToolTypes({ ...BODY, tools: refused.map((type) => ({ type, name: type })) }), refused);
});

test('compaction requests are detected in both shapes', () => {
  assert.equal(requestsCompaction(BODY), false);
  assert.equal(requestsCompaction({ ...BODY, context_management: { edits: [{ type: 'clear_tool_uses_20250919' }] } }), false);
  assert.equal(requestsCompaction({ ...BODY, context_management: { edits: [{ type: 'compact_20260112' }] } }), true);
  assert.equal(requestsCompaction({ ...BODY, compaction: { type: 'auto' } }), true);
});

test('charges take US-only pricing from the response, per iteration when it says so', () => {
  const us = message({ usage: { input_tokens: 900, output_tokens: 100, inference_geo: 'us' } });
  assert.deepEqual(chargesFromMessage(us).map((c) => c.price.usOnlyInference), [true]);
  assert.equal(responseRanUsOnly(us), true);
  const mixed = message({
    usage: {
      input_tokens: 1,
      output_tokens: 1,
      inference_geo: 'us',
      iterations: [
        { type: 'message', model: 'claude-opus-5-5', input_tokens: 1, output_tokens: 0, inference_geo: 'global' },
        { type: 'fallback_message', model: 'claude-opus-4-8', input_tokens: 1, output_tokens: 1 },
      ],
    },
  });
  assert.deepEqual(chargesFromMessage(mixed).map((c) => c.price.usOnlyInference), [false, true], 'own geo first, then the top-level one');
  // The request's own multipliers are never dropped by what the response says.
  const global = message({ usage: { input_tokens: 1, output_tokens: 1, inference_geo: 'global' } });
  assert.deepEqual(chargesFromMessage(global, { usOnlyInference: true, fastMode: true })[0]!.price, { usOnlyInference: true, fastMode: true });
  assert.equal(responseRanUsOnly(message()), false);
});

test('request inspection helpers', () => {
  assert.equal(detectCacheTtl(BODY), null);
  assert.equal(detectCacheTtl({ ...BODY, cache_control: { type: 'ephemeral' } }), '5m');
  assert.equal(detectCacheTtl({ ...BODY, messages: [{ role: 'user', content: [{ type: 'text', text: 'x', cache_control: { type: 'ephemeral', ttl: '1h' } }] }] }), '1h');
  assert.equal(detectCacheTtl({ ...BODY, tools: [{ name: 't', cache_control: { type: 'ephemeral', ttl: '2h' } }] }), 'unknown');
  const counted = countTokensBody({ ...BODY, metadata: { user_id: 'u' }, stop_sequences: ['x'], system: 's' });
  assert.deepEqual(Object.keys(counted).sort(), ['messages', 'model', 'system']);
  assert.deepEqual(chargesFromMessage(message()), [{ model: 'claude-opus-5-5', usage: { input_tokens: 900, output_tokens: 100 }, price: { usOnlyInference: false } }]);
});
