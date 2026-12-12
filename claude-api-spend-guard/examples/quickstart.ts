/**
 * Runnable demo with a fake provider (no API key, no network, no cost):
 *
 *   node --disable-warning=ExperimentalWarning examples/quickstart.ts
 *
 * It walks through a normal call, a billed refusal, a 429 cool-down, a timeout that stays
 * uncertain, and the cap refusing work once the month is nearly spent.
 */
import { EXAMPLE_PRICES, MemoryLedger, SpendGateway, SpendGuard, auditLedger, microToUsd, type ProviderClient, type ProviderMessage } from '../src/index.ts';

const reply = (usage: ProviderMessage['usage'], stop_reason = 'end_turn'): ProviderMessage => ({
  model: 'claude-opus-5-5',
  stop_reason,
  content: stop_reason === 'refusal' ? [] : [{ type: 'text', text: 'Hello from the fake provider.' }],
  usage,
  _request_id: 'req_demo',
});

// Scripted outcomes, one per createMessage call. In a real app this is templates/anthropic-provider.ts.
const script: Array<() => Promise<ProviderMessage>> = [
  async () => reply({ input_tokens: 1200, output_tokens: 300 }),
  async () => reply({ input_tokens: 1200, output_tokens: 12 }, 'refusal'),
  async () => {
    throw Object.assign(new Error('rate limited'), { status: 429, headers: { 'retry-after': '20' }, error: { type: 'error', error: { type: 'rate_limit_error' } } });
  },
  async () => {
    throw Object.assign(new Error('Request timed out.'), { name: 'APIConnectionTimeoutError' });
  },
];
const fakeClient: ProviderClient = {
  countTokens: async () => 1200,
  createMessage: async () => (script.shift() ?? (async () => reply({ input_tokens: 1200, output_tokens: 300 })))(),
};

let fakeNow = Date.parse('2026-03-10T12:00:00Z');
const ledger = new MemoryLedger();
const guard = new SpendGuard({
  ledger,
  prices: EXAMPLE_PRICES, // example prices: verify them before real use
  // Example limits: $1.00 hard, $0.90 stop, $0.70 emergency, $0.50 soft.
  limits: { hardMicro: 1_000_000, stopMicro: 900_000, emergencyMicro: 700_000, softMicro: 500_000 },
  now: () => new Date(fakeNow),
});
const gateway = new SpendGateway({ guard, client: fakeClient, onAlert: (m) => console.log(`  ALERT: ${m}`) });

const body = { model: 'claude-opus-5-5', max_tokens: 1000, messages: [{ role: 'user', content: 'Say hello.' }] };
let n = 0;
async function call(label: string, priority = 0, maxTokens = 1000) {
  const r = await gateway.call({ jobId: `demo-${++n}`, priority, body: { ...body, max_tokens: maxTokens } });
  const money = r.ok ? `charged $${microToUsd(r.microUsd)}` : r.microUsd ? `charged $${microToUsd(r.microUsd)}` : 'nothing charged yet';
  console.log(`${label.padEnd(34)} -> ${r.ok ? 'ok' : r.reason} (${money})${r.ok ? '' : `: ${r.detail.slice(0, 140)}`}`);
}

await call('1. normal call');
await call('2. model refuses (still billed)');
await call('3. provider says 429');
await call('4. retry right away');
fakeNow += 21_000;
await call('5. hung call, timed out');
const s1 = await guard.summary();
console.log(`   committed $${microToUsd(s1.committedMicro)}, held $${microToUsd(s1.reservedMicro)} (the uncertain call keeps its hold)`);
await call('6. big low-priority call', 0, 40_000); // $0.80 worst case > $0.50 soft line
await call('7. same size, top priority', 3, 40_000); // fits under the $0.90 stop line
await call('8. bigger than what is left', 3, 44_000); // $0.88 worst case + what is spent and held > $0.90

const s = await guard.summary();
console.log(`\nmonth ${s.monthKey}: mode ${s.mode}, committed $${microToUsd(s.committedMicro)}, held $${microToUsd(s.reservedMicro)}, left $${microToUsd(s.remainingMicro)}`);
console.log(`ledger audit: ${(await auditLedger(ledger)).length === 0 ? 'clean' : 'PROBLEMS'}`);
