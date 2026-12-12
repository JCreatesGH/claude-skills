import { EXAMPLE_PRICES } from '../src/example-prices.ts';
import { SpendGuard, type GuardLimits, type SpendGuardOptions } from '../src/guard.ts';
import { MemoryLedger, type Ledger } from '../src/ledger.ts';
import type { ProviderClient, ProviderMessage } from '../src/provider.ts';
import { SqliteLedger } from '../src/sqlite-ledger.ts';

export const LEDGER_KINDS = ['memory', 'sqlite'] as const;
export type LedgerKind = (typeof LEDGER_KINDS)[number];

export function makeLedger(kind: LedgerKind): Ledger {
  return kind === 'memory' ? new MemoryLedger() : new SqliteLedger(':memory:');
}

/** Example limits: $10 hard, $8 stop, $6 emergency, $4 soft. */
export const LIMITS: GuardLimits = { hardMicro: 10_000_000, stopMicro: 8_000_000, emergencyMicro: 6_000_000, softMicro: 4_000_000 };

export class FakeClock {
  ms: number;
  constructor(iso = '2026-03-10T12:00:00.000Z') {
    this.ms = Date.parse(iso);
  }
  now = (): Date => new Date(this.ms);
  set(iso: string): void {
    this.ms = Date.parse(iso);
  }
  advance(ms: number): void {
    this.ms += ms;
  }
}

export function makeGuard(kind: LedgerKind, extra: Partial<SpendGuardOptions> = {}): { guard: SpendGuard; clock: FakeClock; ledger: Ledger } {
  const clock = new FakeClock();
  const ledger = extra.ledger ?? makeLedger(kind);
  let n = 0;
  const guard = new SpendGuard({
    ledger,
    prices: EXAMPLE_PRICES,
    limits: LIMITS,
    now: clock.now,
    newId: () => `id-${String(++n).padStart(5, '0')}`,
    ...extra,
  });
  return { guard, clock, ledger };
}

/** Opus 5.5 at $4/$20: 1000 counted input (1150 padded) + 500 max output = 14_600 micro-USD. */
export const SMALL = { model: 'claude-opus-5-5', inputTokens: 1000, maxOutputTokens: 500 };

export function message(overrides: Partial<ProviderMessage> = {}): ProviderMessage {
  return {
    id: 'msg_test',
    model: 'claude-opus-5-5',
    stop_reason: 'end_turn',
    content: [{ type: 'text', text: 'hello' }],
    usage: { input_tokens: 900, output_tokens: 100 },
    _request_id: 'req_test',
    ...overrides,
  };
}

/** An error shaped like @anthropic-ai/sdk's APIError, without importing the SDK. */
export function sdkError(status: number | undefined, type: string | null, extra: { code?: string; headers?: Record<string, string>; name?: string } = {}): Error {
  const err = new Error(`${status ?? ''} ${type ?? ''}`.trim()) as Error & Record<string, unknown>;
  err.name = extra.name ?? (status === undefined ? 'APIError' : 'APIError');
  if (status !== undefined) err.status = status;
  err.headers = extra.headers ?? {};
  err.error = { type: 'error', error: { type, message: 'x', ...(extra.code ? { details: { error_code: extra.code } } : {}) } };
  return err;
}

export interface ScriptedClient extends ProviderClient {
  sent: unknown[];
  counted: unknown[];
}

/** A client that returns (or throws) whatever the test hands it, in order. */
export function scriptedClient(steps: Array<ProviderMessage | Error | (() => Promise<ProviderMessage>)>, inputTokens = 1000): ScriptedClient {
  const queue = steps.slice();
  const sent: unknown[] = [];
  const counted: unknown[] = [];
  return {
    sent,
    counted,
    async countTokens(body) {
      counted.push(body);
      return inputTokens;
    },
    async createMessage(body) {
      sent.push(body);
      const step = queue.shift();
      if (step === undefined) throw new Error('scripted client ran out of steps');
      if (typeof step === 'function') return step();
      if (step instanceof Error) throw step;
      return step;
    },
  };
}

export const BODY = {
  model: 'claude-opus-5-5',
  max_tokens: 500,
  messages: [{ role: 'user', content: 'Say hello.' }],
};
