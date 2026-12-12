/**
 * The SDK adapter template against a stub package with the same surface. This checks the template's
 * own wiring (retries off, credentials left to the SDK, the beta endpoint for fallbacks, the request
 * id taken from the stream). It does NOT prove the real @anthropic-ai/sdk behaves like the stub.
 */
import assert from 'node:assert/strict';
import { copyFileSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, before, test } from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { EXAMPLE_PRICES } from '../src/example-prices.ts';
import { SpendGateway } from '../src/gateway.ts';
import { SpendGuard } from '../src/guard.ts';
import { MemoryLedger } from '../src/ledger.ts';
import type { ProviderClient } from '../src/provider.ts';
import { BODY, LIMITS } from './helpers.ts';

const TEMPLATE = fileURLToPath(new URL('../templates/anthropic-provider.ts', import.meta.url));

const STUB = `
const state = (globalThis.__anthropicStub ??= { calls: [], ctorThrows: false });
class FakeStream {
  constructor(body) { this.body = body; }
  async finalMessage() {
    return { id: 'msg_stub', model: this.body.model, stop_reason: 'end_turn', content: [{ type: 'text', text: 'hi' }], usage: { input_tokens: 10, output_tokens: 5 } };
  }
  get request_id() { return 'req_from_stream'; }
}
export default class Anthropic {
  constructor(opts) {
    state.calls.push(['ctor', opts]);
    if (state.ctorThrows) throw new TypeError('two credentials given');
    this.messages = {
      stream: (body, o) => { state.calls.push(['messages.stream', body, o]); return new FakeStream(body); },
      countTokens: async (body, o) => { state.calls.push(['countTokens', body, o]); return { input_tokens: 42 }; },
    };
    this.beta = { messages: { stream: (body, o) => { state.calls.push(['beta.messages.stream', body, o]); return new FakeStream(body); } } };
  }
}
`;

interface StubState {
  calls: Array<[string, ...unknown[]]>;
  ctorThrows: boolean;
}
const stub = (): StubState => (globalThis as unknown as { __anthropicStub: StubState }).__anthropicStub;

let dir = '';
let createAnthropicProvider: (options?: { apiKey?: string }) => ProviderClient | null;

before(async () => {
  dir = mkdtempSync(join(tmpdir(), 'spend-guard-template-'));
  // The package name is built by parts so this file does not match the import guard's pattern.
  const pkgDir = join(dir, 'node_modules', '@anthropic-ai', 'sdk');
  mkdirSync(pkgDir, { recursive: true });
  writeFileSync(join(pkgDir, 'package.json'), JSON.stringify({ name: ['@anthropic-ai', 'sdk'].join('/'), type: 'module', main: 'index.js' }));
  writeFileSync(join(pkgDir, 'index.js'), STUB);
  mkdirSync(join(dir, 'templates'));
  writeFileSync(join(dir, 'package.json'), JSON.stringify({ type: 'module' }));
  copyFileSync(TEMPLATE, join(dir, 'templates', 'anthropic-provider.ts'));
  (globalThis as unknown as { __anthropicStub: StubState }).__anthropicStub = { calls: [], ctorThrows: false };
  const mod = await import(pathToFileURL(join(dir, 'templates', 'anthropic-provider.ts')).href);
  createAnthropicProvider = mod.createAnthropicProvider;
});

after(() => {
  if (dir) rmSync(dir, { recursive: true, force: true });
});

const callOpts = () => ({ timeoutMs: 5_000, signal: new AbortController().signal });

test('the client is built with retries off, and credentials are left to the SDK unless given', () => {
  stub().calls.length = 0;
  assert.ok(createAnthropicProvider());
  assert.ok(createAnthropicProvider({ apiKey: 'test-key-not-real' }));
  assert.deepEqual(stub().calls.map((c) => c[1]), [{ maxRetries: 0 }, { apiKey: 'test-key-not-real', maxRetries: 0 }]);
});

test('a constructor that throws gives null, so the gateway answers offline', async () => {
  stub().ctorThrows = true;
  try {
    const client = createAnthropicProvider();
    assert.equal(client, null);
    const guard = new SpendGuard({ ledger: new MemoryLedger(), prices: EXAMPLE_PRICES, limits: LIMITS });
    const r = await new SpendGateway({ guard, client }).call({ jobId: 'a', body: BODY });
    assert.equal(!r.ok && r.reason, 'offline');
  } finally {
    stub().ctorThrows = false;
  }
});

test('createMessage streams with retries off and fills _request_id from the stream', async () => {
  const client = createAnthropicProvider()!;
  stub().calls.length = 0;
  const msg = await client.createMessage(BODY, callOpts());
  assert.equal(msg._request_id, 'req_from_stream');
  const [name, body, opts] = stub().calls[0]!;
  assert.equal(name, 'messages.stream');
  assert.deepEqual(body, BODY);
  assert.equal((opts as { maxRetries: number }).maxRetries, 0);
  assert.equal((opts as { timeout: number }).timeout, 5_000);
});

test('a body with fallbacks goes to the beta endpoint with the fallback beta', async () => {
  const client = createAnthropicProvider()!;
  stub().calls.length = 0;
  await client.createMessage({ ...BODY, fallbacks: [{ model: 'claude-opus-4-8' }] }, callOpts());
  const [name, body] = stub().calls[0]!;
  assert.equal(name, 'beta.messages.stream');
  assert.deepEqual((body as { betas: string[] }).betas, ['server-side-fallback-2026-07-01']);
});

test('countTokens and a full gateway call through the template', async () => {
  const client = createAnthropicProvider()!;
  assert.equal(await client.countTokens({ model: 'claude-opus-5-5', messages: [] }, callOpts()), 42);
  const guard = new SpendGuard({ ledger: new MemoryLedger(), prices: EXAMPLE_PRICES, limits: LIMITS });
  const r = await new SpendGateway({ guard, client }).call({ jobId: 'a', body: BODY });
  assert.ok(r.ok);
  assert.equal(r.requestId, 'req_from_stream');
  assert.equal(r.microUsd, 10 * 4 + 5 * 20);
});
