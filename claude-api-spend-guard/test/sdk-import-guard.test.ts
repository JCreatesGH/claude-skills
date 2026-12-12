/**
 * Only one module may import the Anthropic SDK. Copy this test into your app and point ROOT and
 * ALLOWED at your source tree and your adapter file.
 */
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { SDK_IMPORT, checkSdkImports } from '../scripts/check-sdk-imports.ts';

const ROOT = fileURLToPath(new URL('..', import.meta.url));
const ALLOWED = 'templates/anthropic-provider.ts';
const SCRIPT = fileURLToPath(new URL('../scripts/check-sdk-imports.ts', import.meta.url));
// Built by concatenation so this file does not itself match the pattern it tests.
const PKG = '@anthropic-ai' + '/sdk';

test('in this skill, only the adapter template imports the SDK', () => {
  const result = checkSdkImports(ROOT, [ALLOWED]);
  assert.deepEqual(result.offenders, []);
  assert.deepEqual(result.allowedWithoutImport, [], 'the allowed adapter must really import the SDK');
  assert.ok(result.scanned >= 10);
});

test('every import form is caught', () => {
  const forms = [
    `import Anthropic from '${PKG}';`,
    `import { APIError } from "${PKG}/error";`,
    `import type { Message } from '${PKG}/resources';`,
    `export * from '${PKG}';`,
    `import '${PKG}/shims/node';`,
    `const m = await import('${PKG}');`,
    `const A = require("${PKG}");`,
    `import AnthropicBedrock from '@anthropic-ai/bedrock-` + `sdk';`,
    `import { query } from '@anthropic-ai/claude-agent-` + `sdk';`,
  ];
  for (const f of forms) assert.ok(SDK_IMPORT.test(f), f);
  for (const ok of [`import x from 'anthropic-ish';`, `const s = 'the ${PKG.slice(1)} docs';`, `import t from '@anthropic-ai/tokenizer';`]) {
    assert.ok(!SDK_IMPORT.test(ok), ok);
  }
});

test('the CLI fails on a second importer and on a wrong allow path', () => {
  const dir = mkdtempSync(join(tmpdir(), 'sdk-guard-'));
  try {
    mkdirSync(join(dir, 'src', 'provider'), { recursive: true });
    mkdirSync(join(dir, 'node_modules', 'x'), { recursive: true });
    writeFileSync(join(dir, 'src', 'provider', 'anthropic.ts'), `import Anthropic from '${PKG}';\n`);
    writeFileSync(join(dir, 'src', 'feature.ts'), `export const ok = 1;\n`);
    writeFileSync(join(dir, 'node_modules', 'x', 'index.js'), `require('${PKG}');\n`);
    const run = (...args: string[]) => spawnSync(process.execPath, [SCRIPT, '--root', dir, ...args], { encoding: 'utf8' });

    let r = run('--allow', 'src/provider/anthropic.ts');
    assert.equal(r.status, 0, r.stderr + r.stdout);

    writeFileSync(join(dir, 'src', 'feature.ts'), `const A = (await import('${PKG}')).default;\n`);
    r = run('--allow', 'src/provider/anthropic.ts');
    assert.equal(r.status, 1);
    assert.match(r.stderr, /src\/feature\.ts/);

    r = run('--allow', 'src/provider/typo.ts');
    assert.equal(r.status, 1);
    assert.match(r.stderr, /does not import the SDK/);

    r = run();
    assert.equal(r.status, 2);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
