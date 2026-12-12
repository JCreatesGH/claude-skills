/**
 * Recompute every month's totals from the reservation and charge rows and compare them with the
 * stored month rows. An empty list means the ledger is internally consistent. Run it in tests after
 * every operation, and in production from a cron or an operator route.
 */
import type { Ledger, LedgerTx } from './ledger.ts';
import { isCount } from './money.ts';

export async function auditTx(tx: LedgerTx): Promise<string[]> {
  const problems: string[] = [];
  const months = await tx.listMonths();
  const reservations = await tx.listReservations();
  const charges = await tx.listCharges();
  const jobs = new Set<string>();
  const chargedById = new Map<string, number>();
  for (const c of charges) {
    if (!isCount(c.micro)) problems.push(`charge ${c.id} has a bad amount ${String(c.micro)}`);
    chargedById.set(c.reservationId, (chargedById.get(c.reservationId) ?? 0) + c.micro);
  }
  for (const r of reservations) {
    if (jobs.has(r.jobId)) problems.push(`job ${r.jobId} has more than one reservation`);
    jobs.add(r.jobId);
    if (!isCount(r.maxMicro)) problems.push(`reservation ${r.id} has a bad hold`);
    const charged = chargedById.get(r.id) ?? 0;
    if (r.status === 'committed' && charged !== (r.chargedMicro ?? -1)) {
      problems.push(`reservation ${r.id} says it was charged ${String(r.chargedMicro)} but its charges sum to ${charged}`);
    }
    if (r.status !== 'committed' && charged !== 0) problems.push(`reservation ${r.id} is ${r.status} but has charges`);
    if (!months.some((m) => m.monthKey === r.monthKey)) problems.push(`reservation ${r.id} points at missing month ${r.monthKey}`);
  }
  for (const m of months) {
    if (!isCount(m.committedMicro) || !isCount(m.reservedMicro)) problems.push(`month ${m.monthKey} has a negative or non-integer total`);
    const reserved = reservations
      .filter((r) => (r.status === 'reserved' || r.status === 'uncertain') && r.monthKey <= m.monthKey)
      .reduce((s, r) => s + r.maxMicro, 0);
    const committed = charges
      .filter((c) => c.monthKey === m.monthKey || (c.straddle && c.monthKey < m.monthKey && c.carriedThrough >= m.monthKey))
      .reduce((s, c) => s + c.micro, 0);
    if (reserved !== m.reservedMicro) problems.push(`month ${m.monthKey}: reserved is ${m.reservedMicro}, rows say ${reserved}`);
    if (committed !== m.committedMicro) problems.push(`month ${m.monthKey}: committed is ${m.committedMicro}, rows say ${committed}`);
  }
  return problems;
}

export function auditLedger(ledger: Ledger): Promise<string[]> {
  return ledger.transaction((tx) => auditTx(tx));
}
