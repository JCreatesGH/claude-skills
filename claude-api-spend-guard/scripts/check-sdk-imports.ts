#!/usr/bin/env node
/**
 * Fails when any source file other than the allowed adapter imports an Anthropic SDK package.
 * If a second file can construct a client, it can call the API without going through the guard.
 *
 *   node scripts/check-sdk-imports.ts --root . --allow src/provider/anthropic.ts
 *   node scripts/check-sdk-imports.ts --root . --allow a.ts --allow b.ts --dir src --dir apps
 *
 * Exit codes: 0 clean, 1 offenders found (or an allowed file does not import the SDK), 2 bad usage.
 * The match is textual and deliberately broad: a commented-out import counts too.
 */
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

const SCOPE = '@anthropic-ai';
/** Any @anthropic-ai package whose name ends in "sdk" (sdk, bedrock-sdk, vertex-sdk, claude-agent-sdk...). */
const PKG = `${SCOPE}\\/[\\w.-]*sdk(?:\\/[^'"\`]*)?`;
export const SDK_IMPORT = new RegExp(
  [
    `\\bfrom\\s*['"]${PKG}['"]`,
    `\\bimport\\s*['"]${PKG}['"]`,
    `\\bimport\\s*\\(\\s*['"\`]${PKG}['"\`]`,
    `\\brequire\\s*\\(\\s*['"\`]${PKG}['"\`]`,
  ].join('|'),
);
const SOURCE = /\.(?:c|m)?(?:t|j)sx?$/;
const SKIP_DIRS = new Set(['node_modules', 'dist', 'build', 'coverage']);

export interface CheckResult {
  offenders: string[];
  allowedWithoutImport: string[];
  scanned: number;
}

function walk(dir: string, out: string[]): void {
  for (const name of readdirSync(dir)) {
    if (name.startsWith('.') || SKIP_DIRS.has(name)) continue;
    const full = join(dir, name);
    const st = statSync(full);
    if (st.isDirectory()) walk(full, out);
    else if (st.isFile() && SOURCE.test(name)) out.push(full);
  }
}

const toPosix = (p: string) => p.split(sep).join('/');

export function checkSdkImports(root: string, allow: string[], dirs: string[] = ['.']): CheckResult {
  const base = resolve(root);
  const allowed = new Set(allow.map((a) => toPosix(relative(base, resolve(base, a)))));
  const files: string[] = [];
  for (const d of dirs) {
    const full = resolve(base, d);
    try {
      if (statSync(full).isDirectory()) walk(full, files);
    } catch {
      // A listed directory that does not exist has nothing to scan.
    }
  }
  const offenders: string[] = [];
  const importing = new Set<string>();
  for (const file of [...new Set(files)].sort()) {
    const rel = toPosix(relative(base, file));
    if (SDK_IMPORT.test(readFileSync(file, 'utf8'))) {
      importing.add(rel);
      if (!allowed.has(rel)) offenders.push(rel);
    }
  }
  const allowedWithoutImport = [...allowed].filter((a) => !importing.has(a));
  return { offenders, allowedWithoutImport, scanned: files.length };
}

function main(argv: string[]): number {
  let root = '.';
  const allow: string[] = [];
  const dirs: string[] = [];
  let requireAllowed = true;
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    const next = () => {
      const v = argv[++i];
      if (v === undefined) throw new Error(`${a} needs a value`);
      return v;
    };
    if (a === '--root') root = next();
    else if (a === '--allow') allow.push(next());
    else if (a === '--dir') dirs.push(next());
    else if (a === '--no-require-allowed') requireAllowed = false;
    else if (a === '--help' || a === '-h') {
      console.log('usage: check-sdk-imports.ts --root <dir> --allow <file> [--allow <file>...] [--dir <dir>...] [--no-require-allowed]');
      return 0;
    } else throw new Error(`unknown argument ${a}`);
  }
  if (allow.length === 0) throw new Error('pass --allow <file> for the one adapter that may import the SDK');
  const result = checkSdkImports(root, allow, dirs.length ? dirs : ['.']);
  for (const o of result.offenders) console.error(`not allowed to import the Anthropic SDK: ${o}`);
  if (requireAllowed) for (const a of result.allowedWithoutImport) console.error(`allowed adapter does not import the SDK (wrong path?): ${a}`);
  const failed = result.offenders.length > 0 || (requireAllowed && result.allowedWithoutImport.length > 0);
  console.log(`${failed ? 'FAIL' : 'OK'}: scanned ${result.scanned} file(s), ${result.offenders.length} offender(s)`);
  return failed ? 1 : 0;
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    process.exitCode = main(process.argv.slice(2));
  } catch (err) {
    console.error(err instanceof Error ? err.message : String(err));
    process.exitCode = 2;
  }
}
