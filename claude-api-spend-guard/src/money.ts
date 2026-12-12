/**
 * Money helpers. Every amount in this module is an integer number of micro-USD
 * (1 USD = 1_000_000 micro-USD). Decimal strings are parsed digit by digit and every
 * multiplication happens in BigInt, so no binary float ever touches an amount.
 */

export const MICRO_PER_USD = 1_000_000;
/** Parts per million: the fixed-point scale used for multipliers (1.25 -> 1_250_000n). */
export const PPM = 1_000_000n;

const MAX_SAFE = BigInt(Number.MAX_SAFE_INTEGER);
const DECIMAL = /^(\d*)(?:\.(\d*))?(?:[eE]([+-]?\d{1,3}))?$/;

export type Rounding = 'up' | 'down' | 'nearest';

/** ceil(numerator / divisor) for non-negative BigInts. */
export function ceilDiv(numerator: bigint, divisor: bigint): bigint {
  if (numerator < 0n || divisor <= 0n) throw new RangeError('ceilDiv expects a non-negative numerator and a positive divisor');
  return (numerator + divisor - 1n) / divisor;
}

/** A BigInt that must fit in a JS number exactly. */
export function toSafeNumber(value: bigint, what = 'amount'): number {
  if (value < 0n || value > MAX_SAFE) throw new RangeError(`${what} is out of range: ${value}`);
  return Number(value);
}

/**
 * Parse a non-negative decimal ("12.5", "0.000001", "1e-3", "41280.000000") into an integer
 * scaled by 10^scale, rounding the digits beyond the scale as asked.
 */
export function decimalToScaled(text: string, scale: number, rounding: Rounding): bigint {
  const trimmed = String(text).trim();
  const m = DECIMAL.exec(trimmed);
  if (!m || (m[1] === '' && (m[2] === undefined || m[2] === ''))) {
    throw new TypeError(`Not a non-negative decimal amount: "${trimmed.slice(0, 40)}"`);
  }
  const intDigits = m[1] ?? '';
  const fracDigits = m[2] ?? '';
  const exponent = m[3] ? Number(m[3]) : 0;
  const digits = BigInt(`${intDigits}${fracDigits}` || '0');
  const shift = scale + exponent - fracDigits.length;
  if (digits === 0n) return 0n;
  if (shift >= 0) {
    if (shift > 40) throw new RangeError(`Amount out of range: "${trimmed}"`);
    return digits * 10n ** BigInt(shift);
  }
  if (-shift > 400) return rounding === 'up' ? 1n : 0n;
  const divisor = 10n ** BigInt(-shift);
  const quotient = digits / divisor;
  const remainder = digits % divisor;
  if (remainder === 0n) return quotient;
  if (rounding === 'up') return quotient + 1n;
  if (rounding === 'nearest' && remainder * 2n >= divisor) return quotient + 1n;
  return quotient;
}

/**
 * Decimal USD to integer micro-USD. Strings are exact; numbers go through their shortest
 * round-trip decimal form. Use 'down' for limits (a limit is never rounded up) and 'up'
 * for charges. Negative amounts are refused.
 */
export function usdToMicro(value: string | number, rounding: Rounding = 'down'): number {
  if (typeof value === 'number' && !Number.isFinite(value)) throw new TypeError(`Not a finite amount: ${value}`);
  if (typeof value !== 'number' && typeof value !== 'string') throw new TypeError('Expected a decimal string or a number');
  const text = String(value).trim();
  if (text.startsWith('-')) throw new RangeError(`Amounts cannot be negative: ${text}`);
  return toSafeNumber(decimalToScaled(text.replace(/^\+/, ''), 6, rounding), 'USD amount');
}

/** Integer micro-USD to a decimal USD string with 2 to 6 decimals ("12.50", "0.000001"). */
export function microToUsd(micro: number): string {
  if (!Number.isSafeInteger(micro)) throw new RangeError(`Not an integer micro-USD amount: ${micro}`);
  const negative = micro < 0;
  const abs = BigInt(Math.abs(micro));
  const whole = abs / 1_000_000n;
  let frac = (abs % 1_000_000n).toString().padStart(6, '0');
  while (frac.length > 2 && frac.endsWith('0')) frac = frac.slice(0, -1);
  return `${negative ? '-' : ''}${whole}.${frac}`;
}

/**
 * The Admin API reports cost as a decimal string in cents ("41280.000000" is $412.80).
 * One cent is 10_000 micro-USD. Rounded up: a provider figure is never shaved.
 */
export function centsToMicro(cents: string): number {
  return toSafeNumber(decimalToScaled(cents, 4, 'up'), 'cost in cents');
}

/** A multiplier (1.25, 0.05, 1.15) as parts per million, rounded UP so a price never shrinks. */
export function ratioPpmCeil(value: number, what: string, max = 1000): bigint {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0 || value > max) {
    throw new RangeError(`${what} must be a finite ratio between 0 and ${max}, got ${value}`);
  }
  // The 1e-6 guard absorbs binary float noise (1.15 * 1e6 = 1150000.0000000002) without ever
  // rounding a genuine excess down.
  return BigInt(Math.ceil(value * 1_000_000 - 1e-6));
}

/** A discount (0.5 = half off) as ppm, rounded DOWN so a discount never grows. */
export function ratioPpmFloor(value: number, what: string): bigint {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0 || value > 1) {
    throw new RangeError(`${what} must be a finite ratio between 0 and 1, got ${value}`);
  }
  return BigInt(Math.floor(value * 1_000_000 + 1e-6));
}

/** True for a non-negative safe integer: the only shape an amount or a token count may have. */
export function isCount(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
}

/** spent + reserved + extra <= line, computed exactly; anything malformed does not fit. */
export function fits(spent: number, reserved: number, extra: number, line: number): boolean {
  for (const v of [spent, reserved, extra, line]) if (!isCount(v)) return false;
  return BigInt(spent) + BigInt(reserved) + BigInt(extra) <= BigInt(line);
}
