// Tests for scripts/build_seo.mjs. Run: node --test tests/
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, mkdtempSync, writeFileSync, mkdirSync, rmSync, readdirSync, symlinkSync, existsSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { execFileSync } from 'node:child_process';
import {
  buildAll, buildRobots, normalizeData, makeLastmod, canonicalPath, jsonLdText, loadCrawlers, escHtml, fmtDate,
} from '../scripts/build_seo.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const SCRIPT = join(HERE, '..', 'scripts', 'build_seo.mjs');
const SAMPLE = JSON.parse(readFileSync(join(HERE, '..', 'templates', 'site.example.json'), 'utf8'));
const fixed = { today: '2026-06-01', useGit: false, root: '/nonexistent' };
// a stand-in for git/file dates: every file was last changed on 2026-05-20
const dated = { ...fixed, lastmod: Object.assign(() => '2026-05-20', { missing: new Set() }) };
const clone = (o) => JSON.parse(JSON.stringify(o));

const ldFrom = (html) => {
  const m = html.match(/<script type="application\/ld\+json">(.*?)<\/script>/s);
  assert.ok(m, 'JSON-LD script present');
  return JSON.parse(m[1]);
};

test('JSON-LD graph: types, shared @ids, full datetime on ProfilePage', () => {
  const { fragments } = buildAll(SAMPLE, dated);
  const ld = ldFrom(fragments['head.html']);
  const types = ld['@graph'].map((n) => n['@type']);
  assert.deepEqual(types, ['WebSite', 'Person', 'ProfilePage', 'ItemList']);
  const person = ld['@graph'][1];
  assert.equal(person['@id'], 'https://example.com/#person');
  assert.deepEqual(person.alternateName, ['E. Person', 'Example Studio']);
  assert.equal(person.sameAs.length, 3);
  assert.equal(person.email, undefined, 'email stays out of JSON-LD unless asked for');
  const profile = ld['@graph'][2];
  assert.equal(profile.dateModified, '2026-05-20T00:00:00Z');
  assert.equal(profile.mainEntity['@id'], person['@id']);
  const list = ld['@graph'][3];
  assert.equal(list.numberOfItems, 3, 'only live works are listed');
  assert.ok(list.itemListElement.every((li) => li.item.author['@id'] === person['@id']));
  const book = list.itemListElement.find((li) => li.item['@type'] === 'Book').item;
  assert.equal(book.offers, undefined);
});

test('escaping: a hostile string cannot close the script tag and still round-trips', () => {
  const data = clone(SAMPLE);
  data.owner.identity = 'Tom & Jerry </script><script>alert(1)</script> <!-- x -->';
  data.works[0].description = '"quoted" <b>bold</b>';
  const { fragments, files } = buildAll(data, fixed);
  const head = fragments['head.html'];
  const scriptBody = head.match(/<script type="application\/ld\+json">(.*?)<\/script>/s)[1];
  assert.ok(!scriptBody.includes('<'), 'no raw < inside JSON-LD');
  assert.equal(JSON.parse(scriptBody)['@graph'][1].description, data.owner.identity);
  assert.ok(fragments['prerender.html'].includes('Tom &amp; Jerry &lt;/script&gt;'));
  assert.ok(fragments['prerender.html'].includes('&quot;quoted&quot; &lt;b&gt;'));
  assert.ok(files['llms.txt'].includes('> Tom & Jerry </script>'), 'llms.txt is plain text: no HTML escaping');
  data.works[0].description = 'line one\n\n## not a heading';
  assert.ok(buildAll(data, fixed).files['llms.txt'].includes(': line one ## not a heading'), 'line breaks folded');
  assert.equal(jsonLdText({ a: '\u2028' }), '{"a":"\\u2028"}');
  assert.equal(escHtml(`<a href="x">'`), '&lt;a href=&quot;x&quot;&gt;&#39;');
});

test('robots.txt: named groups repeat site-wide rules', () => {
  const { files } = buildAll(SAMPLE, fixed);
  const r = files['robots.txt'];
  const groups = r.split(/\n\n+/);
  const named = groups.find((g) => g.includes('User-agent: GPTBot'));
  assert.ok(named.includes('Disallow: /drafts/'), 'GPTBot group carries the drafts rule');
  assert.ok(r.trim().endsWith('Sitemap: https://example.com/sitemap.xml'));
  for (const c of loadCrawlers()) assert.ok(r.includes(`User-agent: ${c.token}\n`), c.token);
});

test('robots.txt: aiTraining block, explicit block and allow lists', () => {
  const d = normalizeData({ ...clone(SAMPLE), robots: { aiTraining: 'block', disallow: [], block: ['SomeScraper'], allow: ['CCBot'] } });
  const r = buildRobots(d, loadCrawlers());
  const [, , welcome, refused] = r.split(/\n\n+/);
  for (const t of ['GPTBot', 'ClaudeBot', 'Google-Extended', 'Applebot-Extended', 'SomeScraper']) assert.ok(refused.includes(`User-agent: ${t}\n`), t);
  for (const t of ['OAI-SearchBot', 'Claude-SearchBot', 'PerplexityBot', 'Googlebot', 'CCBot']) assert.ok(welcome.includes(`User-agent: ${t}\n`), t);
  assert.ok(refused.includes('Disallow: /'));
});

test('sitemap: canonical trailing slash, lastmod, blog index takes newest post, noindex pages skipped', () => {
  const dates = { 'index.html': '2026-05-01', 'data/site-data.json': '2026-05-20', 'timer/index.html': '2026-02-01',
    'blog/building-the-timer/index.html': '2026-03-02', 'blog/local-first-planner/index.html': '2026-05-18' };
  const lastmod = (files) => (files || []).map((f) => dates[f]).filter(Boolean).sort().pop() || null;
  const { files, warnings } = buildAll(SAMPLE, { ...fixed, lastmod });
  const sm = files['sitemap.xml'];
  assert.ok(sm.includes('<loc>https://example.com/timer/</loc><lastmod>2026-02-01</lastmod>'));
  assert.ok(sm.includes('<loc>https://example.com/</loc><lastmod>2026-05-20</lastmod>'), 'home = newest of its inputs');
  assert.ok(sm.includes('<loc>https://example.com/blog/</loc><lastmod>2026-05-18</lastmod>'));
  assert.ok(sm.includes('<loc>https://example.com/about/</loc></url>'), 'no source file date: no <lastmod>, never the build date');
  assert.ok(!sm.includes('2026-06-01'), 'the build date never appears');
  assert.ok(!sm.includes('/drafts/'));
  assert.ok(sm.includes('<image:loc>https://example.com/img/apps/example-timer.jpg</image:loc>'));
  assert.ok(warnings.some((w) => w.includes('/timer/')));
  assert.equal((sm.match(/<url>/g) || []).length, 8);
});

test('lastmod: dirty files get today, committed files their commit date, no repo falls back to mtime', () => {
  const calls = [];
  const git = (args) => {
    calls.push(args.join(' '));
    const file = args[args.length - 1];
    if (args[0] === 'status') return file === 'dirty.html' ? ' M dirty.html\n' : '';
    if (args[0] === 'log') return file === 'clean.html' ? '2026-04-02\n' : '';
    return null;
  };
  const lm = makeLastmod({ root: '/x', today: '2026-06-01', git });
  assert.equal(lm(['dirty.html']), '2026-06-01');
  assert.equal(lm(['clean.html']), '2026-04-02');
  assert.equal(lm(['clean.html', 'dirty.html']), '2026-06-01');
  assert.equal(lm(['missing.html']), null, 'not in git and not on disk: no date');
  assert.equal(lm([]), null);
  assert.deepEqual([...lm.missing], ['missing.html']);
  assert.ok(calls.includes('log -1 --format=%cs -- clean.html'));

  const dir = mkdtempSync(join(tmpdir(), 'seo-'));
  try {
    writeFileSync(join(dir, 'a.html'), 'x');
    const lm2 = makeLastmod({ root: dir, today: '2000-01-01' });
    assert.match(lm2(['a.html']), /^\d{4}-\d{2}-\d{2}$/);
    assert.notEqual(lm2(['a.html']), '2000-01-01');
    assert.equal(lm2(['a.html', 'gone.html']), lm2(['a.html']), 'a missing file does not hide the others');
    assert.deepEqual([...lm2.missing], ['gone.html']);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test('llms.txt: H1, summary, names line, sections, no email unless asked', () => {
  const data = clone(SAMPLE);
  data.owner.email = 'person@example.com';
  const { files } = buildAll(data, fixed);
  const l = files['llms.txt'];
  assert.match(l, /^# Example Studio \(Example Person\)\n\n> Example Studio is the workshop/);
  assert.ok(l.includes('Names that refer to the same person: Example Person · E. Person · Example Studio · example.com.'));
  assert.ok(l.includes('## Apps') && l.includes('## Books') && l.includes('## Writing') && l.includes('## Profiles'));
  assert.ok(l.includes('- Example Notes (coming soon)'), 'upcoming work has no link');
  assert.ok(!l.includes('person@example.com'));
  assert.ok(!l.includes('Drafts'));
  data.llms = { includeEmail: true };
  assert.ok(buildAll(data, fixed).files['llms.txt'].includes('Contact: person@example.com'));
});

test('prerender: every work and post is a crawlable link, statuses are honest', () => {
  const { fragments } = buildAll(SAMPLE, fixed);
  const p = fragments['prerender.html'];
  assert.match(p, /^<!-- prerender:begin/);
  assert.match(p.trim(), /<!-- prerender:end -->$/);
  for (const w of SAMPLE.works) assert.ok(p.includes(`<strong>${escHtml(w.name)}</strong>`), w.name);
  assert.ok(p.includes('<a href="/blog/building-the-timer/">'));
  assert.ok(p.includes('<a href="/blog/">All writing</a>'));
  assert.ok(!/Example Notes<\/strong>[^<]*<a /.test(p), 'upcoming work is not linked as downloadable');
  assert.equal((p.match(/<h1>/g) || []).length, 1);
});

test('posts: BlogPosting head fragment and byline', () => {
  const { fragments } = buildAll(SAMPLE, fixed);
  const head = fragments['posts/building-the-timer.head.html'];
  const ld = ldFrom(head);
  assert.equal(ld['@type'], 'BlogPosting');
  assert.equal(ld.author['@id'], 'https://example.com/#person');
  assert.equal(ld.datePublished, '2026-03-02');
  assert.ok(head.includes('<link rel="canonical" href="https://example.com/blog/building-the-timer/">'));
  assert.ok(fragments['posts/building-the-timer.byline.html'].includes('<time datetime="2026-03-02">March 2, 2026</time>'));
});

test('organization owner: logo, no ProfilePage by default', () => {
  const data = clone(SAMPLE);
  data.owner.type = 'Organization';
  const ld = ldFrom(buildAll(data, fixed).fragments['head.html']);
  const org = ld['@graph'].find((n) => n['@type'] === 'Organization');
  assert.equal(org['@id'], 'https://example.com/#organization');
  assert.ok(org.logo);
  assert.ok(!ld['@graph'].some((n) => n['@type'] === 'ProfilePage'));
});

test('validation and warnings', () => {
  assert.throws(() => normalizeData({ owner: { name: 'x' } }), /site.url/);
  assert.throws(() => normalizeData({ site: { url: 'https://example.com' } }), /owner.name/);
  const warns = [];
  normalizeData({ site: { url: 'http://localhost:8000/', title: 'x'.repeat(80) }, owner: { name: 'A' },
    works: [{ name: 'W', status: 'upcoming', offers: {} }] }, (w) => warns.push(w));
  assert.ok(warns.some((w) => w.includes('not https')));
  assert.ok(warns.some((w) => w.includes('80 characters')));
  assert.ok(warns.some((w) => w.includes('owner.identity')));
  assert.ok(warns.some((w) => w.includes('not live but has offers')));
  assert.equal(canonicalPath('/a', 'a/index.html'), '/a/');
  assert.equal(canonicalPath('/a.html', 'a.html'), '/a.html');
  assert.equal(canonicalPath('https://x.example/a', 'a/index.html'), 'https://x.example/a');
});

test('deterministic: same input, same bytes', () => {
  const a = buildAll(SAMPLE, fixed);
  const b = buildAll(SAMPLE, fixed);
  assert.deepEqual(a.files, b.files);
  assert.deepEqual(a.fragments, b.fragments);
});

test('CLI writes every file and is valid XML (checked with python3 if present)', () => {
  const dir = mkdtempSync(join(tmpdir(), 'seo-cli-'));
  try {
    const dataPath = join(dir, 'site.json');
    writeFileSync(dataPath, JSON.stringify(SAMPLE));
    const out = execFileSync('node', [SCRIPT, '--data', dataPath, '--root', dir, '--out', join(dir, 'public'),
      '--fragments', join(dir, 'seo'), '--today', '2026-06-01', '--no-git'], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] });
    assert.match(out, /8 sitemap URLs, 3 live works in JSON-LD, 2 posts/);
    assert.deepEqual(readdirSync(join(dir, 'public')).sort(), ['blog', 'llms.txt', 'robots.txt', 'sitemap.xml']);
    assert.deepEqual(readdirSync(join(dir, 'seo')).sort(), ['head.html', 'meta.json', 'pages', 'posts', 'prerender.html']);
    try {
      execFileSync('python3', ['-c', 'import sys,xml.etree.ElementTree as E; E.parse(sys.argv[1])', join(dir, 'public', 'sitemap.xml')]);
    } catch (e) {
      if (e.code !== 'ENOENT') throw e;
    }
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test('missing source files: warned once, URLs get no <lastmod>, ProfilePage has no dateModified', () => {
  const { files, fragments, warnings } = buildAll(SAMPLE, fixed);
  assert.ok(!files['sitemap.xml'].includes('<lastmod>'), 'no file found anywhere: no dates at all');
  const w = warnings.find((x) => x.includes('not found under --root /nonexistent'));
  assert.ok(w, warnings.join(' | '));
  assert.match(w, /^\d+ file\(s\) listed in site\.json/);
  assert.ok(w.includes('index.html'));
  assert.ok(warnings.some((x) => x.includes('get no <lastmod>')));
  const profile = ldFrom(fragments['head.html'])['@graph'].find((n) => n['@type'] === 'ProfilePage');
  assert.equal(profile.dateModified, undefined);
});

test('dates: full ISO date-times render as the written day, bad dates warn instead of printing Invalid Date', () => {
  assert.equal(fmtDate('2026-03-02'), 'March 2, 2026');
  assert.equal(fmtDate('2026-03-02T23:30:00-05:00'), 'March 2, 2026');
  assert.equal(fmtDate('not a date'), 'not a date');
  const data = clone(SAMPLE);
  data.posts[0].datePublished = '2026-03-02T09:30:00-05:00';
  data.posts[1].datePublished = '18 May';
  const { files, fragments, warnings } = buildAll(data, fixed);
  const byline = fragments['posts/building-the-timer.byline.html'];
  assert.ok(byline.includes('<time datetime="2026-03-02T09:30:00-05:00">March 2, 2026</time>'), byline);
  assert.ok(!files['blog/index.html'].includes('Invalid Date'));
  assert.ok(files['blog/index.html'].includes('March 2, 2026'));
  assert.ok(files['llms.txt'].includes('(2026-03-02)'));
  assert.ok(warnings.some((w) => w.includes('"18 May" is not an ISO 8601 date')), warnings.join(' | '));
});

test('blog.index without a slash or file: written as <index>/index.html, sitemap uses the slash form', () => {
  const data = clone(SAMPLE);
  data.blog = { index: '/blog' };
  const { files, warnings } = buildAll(data, fixed);
  assert.ok(files['blog/index.html'], Object.keys(files).join(', '));
  assert.ok(!Object.keys(files).some((f) => f.includes('blogindex')));
  assert.ok(files['sitemap.xml'].includes('<loc>https://example.com/blog/</loc>'));
  assert.ok(!files['sitemap.xml'].includes('<loc>https://example.com/blog</loc>'));
  assert.ok(warnings.some((w) => w.includes('/blog has no trailing slash')));
  data.blog = { index: '/writing.html' };
  assert.ok(buildAll(data, fixed).files['writing.html']);
  data.blog = { index: '/' };
  const home = buildAll(data, fixed);
  assert.ok(!home.files['index.html'], 'never overwrites the homepage');
  assert.ok(home.warnings.some((w) => w.includes('blog.index is the homepage')));
});

test('page head fragments: pages[] and work pages get canonical, description and og tags', () => {
  const data = clone(SAMPLE);
  data.pages[0].description = 'Who runs Example Studio.';
  const { fragments } = buildAll(data, fixed);
  const names = Object.keys(fragments).filter((k) => k.startsWith('pages/')).sort();
  assert.deepEqual(names, ['pages/about.head.html', 'pages/drafts.head.html', 'pages/planner.head.html',
    'pages/privacy.head.html', 'pages/timer.head.html']);
  const about = fragments['pages/about.head.html'];
  assert.match(about, /^<!-- seo:begin/);
  assert.match(about.trim(), /<!-- seo:end -->$/);
  assert.ok(about.includes('<link rel="canonical" href="https://example.com/about/">'));
  assert.ok(about.includes('<meta name="description" content="Who runs Example Studio.">'));
  assert.ok(about.includes('<meta property="og:url" content="https://example.com/about/">'));
  const timer = fragments['pages/timer.head.html'];
  assert.ok(timer.includes('<link rel="canonical" href="https://example.com/timer/">'), 'work page with trailing slash fixed');
  assert.ok(timer.includes('content="A kitchen timer'));
  const drafts = fragments['pages/drafts.head.html'];
  assert.ok(drafts.includes('<meta name="robots" content="noindex, follow">'));
  assert.ok(!drafts.includes('rel="canonical"'), 'noindex page: no canonical');
});

test('CLI runs when reached through a symlink (skills are often installed as symlinks)', () => {
  const dir = mkdtempSync(join(tmpdir(), 'seo-link-'));
  try {
    symlinkSync(join(HERE, '..', 'scripts'), join(dir, 'scripts'));
    const linked = join(dir, 'scripts', 'build_seo.mjs');
    const help = execFileSync('node', [linked, '--help'], { encoding: 'utf8' });
    assert.match(help, /^usage: node build_seo\.mjs/);
    const dataPath = join(dir, 'site.json');
    writeFileSync(dataPath, JSON.stringify(SAMPLE));
    const out = execFileSync('node', [linked, '--data', dataPath, '--root', dir, '--out', join(dir, 'public'),
      '--fragments', join(dir, 'seo'), '--today', '2026-06-01', '--no-git'], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] });
    assert.match(out, /8 sitemap URLs/);
    assert.ok(existsSync(join(dir, 'public', 'sitemap.xml')));
    assert.ok(existsSync(join(dir, 'seo', 'pages', 'about.head.html')));
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
