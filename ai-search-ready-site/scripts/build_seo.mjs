#!/usr/bin/env node
// build_seo.mjs: generate the crawler layer of a small site from one data file,
// so it can never drift from what visitors see.
//
// Reads site.json (see templates/site.example.json and references/site-json.md) and writes:
//
//   <out>/robots.txt          open to search and AI answer engines (training crawlers
//                             optional), every named group repeats the site-wide rules
//   <out>/sitemap.xml         every canonical URL, <lastmod> from git or file dates,
//                             <image:image> entries for the homepage pictures
//   <out>/llms.txt            the site summarised for AI answer engines (llmstxt.org)
//   <out>/<blog.file>         a static blog index, when posts exist and blog.index is set
//   <fragments>/head.html     description, canonical, Open Graph, rel=me, JSON-LD @graph
//   <fragments>/prerender.html  static markup for inside the app mount (React/Vue replace it)
//   <fragments>/meta.json     { title, description } for inject_seo.py --meta
//   <fragments>/posts/<slug>.head.html    BlogPosting JSON-LD + article meta per post
//   <fragments>/posts/<slug>.byline.html  a visible byline to place after the post's <h1>
//   <fragments>/pages/<slug>.head.html    canonical, description, Open Graph for each page in
//                                         pages[] and each work with its own page
//
// Then inject the fragments with inject_seo.py (idempotent, marker comments).
//
// --root is the folder the `file` and `homeFiles` paths in site.json are relative to. A listed
// file that is neither in git nor on disk gives its URL no <lastmod> (never the build date), and
// the generator warns about it.
//
// Usage:
//   node build_seo.mjs --data site.json [--root .] [--out .] [--fragments seo]
//                      [--today 2026-01-31] [--no-git] [--dry-run]
//
// Zero dependencies; Node 18+.

import { readFileSync, writeFileSync, mkdirSync, existsSync, statSync, realpathSync } from 'node:fs';
import { join, dirname, resolve } from 'node:path';
import { execFileSync } from 'node:child_process';
import { fileURLToPath, pathToFileURL } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));

// ---------------------------------------------------------------- escaping

export const escHtml = (s) => String(s == null ? '' : s)
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');

// JSON inside <script type="application/ld+json">: "</script>" or "<!--" in any string
// would end or confuse the tag, so escape < > & as JSON unicode escapes (still valid JSON).
export function jsonLdText(obj) {
  return JSON.stringify(obj)
    .replace(/</g, '\\u003c').replace(/>/g, '\\u003e').replace(/&/g, '\\u0026')
    .replace(/\u2028/g, '\\u2028').replace(/\u2029/g, '\\u2029');
}

// ---------------------------------------------------------------- crawler list

export function loadCrawlers() {
  return JSON.parse(readFileSync(join(HERE, 'ai_crawlers.json'), 'utf8')).crawlers;
}

// ---------------------------------------------------------------- dates

const isoDate = (d) => d.toISOString().slice(0, 10);

export function todayFrom(opts = {}) {
  if (opts.today) return opts.today;
  if (process.env.SOURCE_DATE_EPOCH) return isoDate(new Date(Number(process.env.SOURCE_DATE_EPOCH) * 1000));
  return isoDate(new Date());
}

function hasGitDir(root) {
  let dir = resolve(root);
  for (;;) {
    if (existsSync(join(dir, '.git'))) return true;
    const up = dirname(dir);
    if (up === dir) return false;
    dir = up;
  }
}

export function defaultGitRunner(root) {
  return (args) => {
    try {
      return execFileSync('git', args, { cwd: root, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] });
    } catch {
      return null;
    }
  };
}

// lastmod for a list of files: the newest of them. Per file:
//   uncommitted changes -> today (git log would lag one commit behind this build)
//   committed           -> date of the last commit touching it
//   not in git          -> file mtime
//   not in git and not on disk -> no date, and the path is recorded in lastmod.missing
// A URL with no dated file gets null: no <lastmod> is better than the build date.
// Never runs git outside a repository.
export function makeLastmod({ root = '.', today, git, useGit = true } = {}) {
  const run = useGit && (git || (hasGitDir(root) ? defaultGitRunner(root) : null));
  const cache = new Map();
  const missing = new Set();
  const one = (rel) => {
    if (cache.has(rel)) return cache.get(rel);
    let out = null;
    if (run) {
      const st = run(['status', '--porcelain', '--', rel]);
      if (st !== null) {
        if (st.trim()) out = today;
        else {
          const d = run(['log', '-1', '--format=%cs', '--', rel]);
          if (d && d.trim()) out = d.trim();
        }
      }
    }
    if (!out) {
      const p = join(root, rel);
      if (existsSync(p)) out = isoDate(statSync(p).mtime);
      else missing.add(rel);
    }
    cache.set(rel, out);
    return out;
  };
  const lastmod = (files) => {
    const dates = (files || []).filter(Boolean).map(one).filter(Boolean).sort();
    return dates.length ? dates[dates.length - 1] : null;
  };
  lastmod.missing = missing;
  // date a file first entered git (used when a post has no datePublished)
  lastmod.firstAdded = (rel) => {
    if (!run || !rel) return null;
    const o = run(['log', '--diff-filter=A', '--format=%cs', '--', rel]);
    if (!o || !o.trim()) return null;
    const lines = o.trim().split('\n');
    return lines[lines.length - 1].trim();
  };
  return lastmod;
}

// ---------------------------------------------------------------- data

const PROFILE_LABELS = [
  [/(^|\.)github\.com$/, 'GitHub'], [/(^|\.)gitlab\.com$/, 'GitLab'], [/(^|\.)youtube\.com$/, 'YouTube'],
  [/(^|\.)linkedin\.com$/, 'LinkedIn'], [/(^|\.)(x|twitter)\.com$/, 'X'], [/(^|\.)bsky\.app$/, 'Bluesky'],
  [/(^|\.)instagram\.com$/, 'Instagram'], [/(^|\.)threads\.net$/, 'Threads'], [/(^|\.)mastodon\./, 'Mastodon'],
  [/^apps\.apple\.com$/, 'App Store'], [/^play\.google\.com$/, 'Google Play'], [/(^|\.)makerworld\.com$/, 'MakerWorld'],
  [/(^|\.)chromewebstore\.google\.com$/, 'Chrome Web Store'], [/(^|\.)amazon\.[a-z.]+$/, 'Amazon'],
  [/(^|\.)substack\.com$/, 'Substack'], [/(^|\.)medium\.com$/, 'Medium'], [/(^|\.)dev\.to$/, 'DEV'],
];

function profileLabel(url) {
  try {
    const host = new URL(url).hostname.toLowerCase();
    for (const [rx, label] of PROFILE_LABELS) if (rx.test(host)) return label;
    return host.replace(/^www\./, '');
  } catch {
    return url;
  }
}

const SOFTWARE_TYPES = new Set(['SoftwareApplication', 'MobileApplication', 'WebApplication', 'VideoGame']);

export function normalizeData(raw, warn = () => {}) {
  const d = JSON.parse(JSON.stringify(raw));
  if (!d.site || !d.site.url) throw new Error('site.url is required');
  if (!d.owner || !d.owner.name) throw new Error('owner.name is required');
  const site = d.site;
  site.url = site.url.replace(/\/+$/, '');
  if (!/^https:\/\//.test(site.url)) warn(`site.url is not https (${site.url}); fine for a local test, not for production`);
  site.name = site.name || d.owner.name;
  site.language = site.language || 'en';
  site.title = site.title || `${site.name}: ${d.owner.name}`;
  site.description = site.description || d.owner.identity || '';
  site.homeFiles = site.homeFiles || ['index.html'];
  site.alternateName = site.alternateName || [];
  if (typeof site.ogImage === 'string') site.ogImage = { url: site.ogImage };
  if (site.title.length > 65) warn(`site.title is ${site.title.length} characters; engines usually cut near 60`);
  if (site.description.length > 170) warn(`site.description is ${site.description.length} characters; snippets usually cut near 155`);

  const owner = d.owner;
  owner.type = owner.type === 'Organization' ? 'Organization' : 'Person';
  owner.alternateName = owner.alternateName || [];
  if (!owner.identity) warn('owner.identity is empty: write one plain sentence saying who you are, what you make and where (reused verbatim everywhere)');
  owner.sameAs = (owner.sameAs || []).map((p) => (typeof p === 'string' ? { url: p, label: profileLabel(p) } : { label: profileLabel(p.url), ...p }));

  d.groups = d.groups || [];
  d.works = (d.works || []).map((w, i) => {
    if (!w.name) throw new Error(`works[${i}] has no name`);
    const out = { status: 'live', type: 'CreativeWork', links: [], ...w };
    out.id = out.id || slugify(out.name);
    if (!d.groups.find((g) => g.id === out.group)) {
      const id = out.group || 'work';
      d.groups.push({ id, name: titleCase(id) });
      out.group = id;
    }
    if (out.status === 'live' && !out.url) warn(`works[${i}] (${out.name}) is live but has no url`);
    if (out.status !== 'live' && out.offers) warn(`works[${i}] (${out.name}) is not live but has offers; nothing that cannot be downloaded should look downloadable`);
    if (out.page) out.page = canonicalPath(out.page, out.file, warn);
    return out;
  });
  d.posts = (d.posts || []).map((p, i) => {
    if (!p.title || !p.url) throw new Error(`posts[${i}] needs title and url`);
    for (const k of ['datePublished', 'dateModified']) {
      if (p[k] != null && !isIsoDate(p[k])) warn(`posts[${i}] (${p.title}) ${k} "${p[k]}" is not an ISO 8601 date (YYYY-MM-DD or a full date-time such as 2026-03-02T09:30:00-05:00)`);
    }
    return { ...p, url: canonicalPath(p.url, p.file, warn), slug: p.slug || slugify(p.url.replace(/\/+$/, '').split('/').pop() || `post-${i + 1}`) };
  });
  d.pages = (d.pages || []).map((p) => ({ ...p, path: canonicalPath(p.path, p.file, warn) }));
  d.blog = normalizeBlog(d.blog || {}, warn);
  d.robots = { aiTraining: 'allow', disallow: [], block: [], allow: [], ...(d.robots || {}) };
  d.llms = { includeEmail: false, sections: [], ...(d.llms || {}) };

  const placeholders = new Set();
  JSON.stringify(raw, (k, v) => { if (typeof v === 'string' && v.includes('REPLACE_WITH_')) placeholders.add(v); return v; });
  if (placeholders.size) warn(`${placeholders.size} placeholder value(s) still present, e.g. ${[...placeholders].slice(0, 3).join(', ')}`);
  return d;
}

// schema.org dates are ISO 8601: a date, or a date-time with an optional zone.
const ISO_DATE_RX = /^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})?)?$/;
export const isIsoDate = (s) => ISO_DATE_RX.test(String(s)) && !isNaN(new Date(String(s).length === 10 ? `${s}T12:00:00Z` : s));

// blog.index without blog.file: derive the file the index page is written to, so that the URL
// in the sitemap and the file on disk agree ("/blog" must not become "blogindex.html").
export function normalizeBlog(blog, warn = () => {}) {
  const b = { ...blog };
  if (!b.index) return b;
  if (/^https?:/.test(b.index)) {
    if (!b.file) warn(`blog.index is an absolute URL (${b.index}); set blog.file to have the index page written`);
    return b;
  }
  if (!b.index.startsWith('/')) b.index = '/' + b.index;
  if (!b.file) {
    const last = b.index.split('/').pop();
    if (b.index.endsWith('/')) {
      b.file = b.index.slice(1) + 'index.html';
    } else if (!/\.[a-z0-9]+$/i.test(last)) {
      warn(`blog.index ${b.index} has no trailing slash or extension; using ${b.index}/ and writing ${b.index.slice(1)}/index.html`);
      b.index += '/';
      b.file = b.index.slice(1) + 'index.html';
    } else {
      b.file = b.index.slice(1);
    }
    if (b.file === 'index.html') {
      warn('blog.index is the homepage; set blog.file explicitly if you want a blog index written there');
      delete b.file;
    }
  }
  b.index = canonicalPath(b.index, b.file, warn);
  return b;
}

// A URL for a folder page must end in "/": /about is a 301 to /about/ on most static hosts,
// and a canonical or sitemap entry that redirects is a wasted signal.
export function canonicalPath(path, file, warn = () => {}) {
  if (!path || /^https?:/.test(path)) return path;
  let p = path.startsWith('/') ? path : '/' + path;
  if (file && /(^|\/)index\.html?$/.test(file) && !p.endsWith('/')) {
    warn(`${p} is served from ${file}; using ${p}/ (the form that answers 200 without a redirect)`);
    p += '/';
  }
  return p;
}

function slugify(s) {
  return String(s).toLowerCase().normalize('NFKD').replace(/[\u0300-\u036f]/g, '').replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '') || 'item';
}
const titleCase = (s) => String(s).replace(/[-_]+/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());

// ---------------------------------------------------------------- builders

export function absUrl(site, href) {
  if (!href) return '';
  if (/^[a-z][a-z0-9+.-]*:/i.test(href)) return href;
  return site.url + (href.startsWith('/') ? href : '/' + href);
}

const ownerId = (d) => `${d.site.url}/#${d.owner.type === 'Organization' ? 'organization' : 'person'}`;

function workNode(d, w) {
  const site = d.site;
  const node = { '@type': w.type, '@id': `${site.url}/#work-${w.id}`, name: w.name };
  if (w.url) node.url = absUrl(site, w.url);
  if (w.description) node.description = w.description;
  if (w.image) node.image = absUrl(site, w.image);
  if (w.sameAs) node.sameAs = [].concat(w.sameAs);
  if (SOFTWARE_TYPES.has(w.type)) {
    if (w.operatingSystem) node.operatingSystem = w.operatingSystem;
    if (w.applicationCategory) node.applicationCategory = w.applicationCategory;
    if (w.version) node.softwareVersion = w.version;
    if (w.screenshots) node.screenshot = w.screenshots.map((s) => absUrl(site, s));
    if (w.price != null) node.offers = { '@type': 'Offer', price: String(w.price), priceCurrency: w.priceCurrency || 'USD' };
  }
  node.author = { '@id': ownerId(d) };
  if (w.datePublished) node.datePublished = w.datePublished;
  return { ...node, ...(w.schema || {}) };
}

export function buildJsonLd(d, ctx) {
  const { site, owner } = d;
  const graph = [];
  graph.push({
    '@type': 'WebSite', '@id': `${site.url}/#website`, url: `${site.url}/`, name: site.name,
    ...(site.alternateName.length ? { alternateName: site.alternateName } : {}),
    ...(site.description ? { description: site.description } : {}),
    inLanguage: site.language, publisher: { '@id': ownerId(d) },
  });
  const who = {
    '@type': owner.type, '@id': ownerId(d), name: owner.name,
    ...(owner.alternateName.length ? { alternateName: owner.alternateName } : {}),
    url: `${site.url}/`,
    ...(owner.identity || owner.description ? { description: owner.description || owner.identity } : {}),
    ...(owner.sameAs.length ? { sameAs: owner.sameAs.map((p) => p.url) } : {}),
    ...(owner.knowsAbout && owner.knowsAbout.length ? { knowsAbout: owner.knowsAbout } : {}),
    ...(owner.email && owner.publishEmailInSchema ? { email: 'mailto:' + owner.email } : {}),
  };
  if (owner.image) who[owner.type === 'Organization' ? 'logo' : 'image'] = absUrl(site, owner.image);
  graph.push({ ...who, ...(owner.schema || {}) });
  const profile = site.profilePage != null ? site.profilePage : owner.type === 'Person';
  if (profile) {
    graph.push({
      '@type': 'ProfilePage', '@id': `${site.url}/#profile`, url: `${site.url}/`, name: site.title,
      mainEntity: { '@id': ownerId(d) }, isPartOf: { '@id': `${site.url}/#website` },
      // Google asks for a full date-time here; the homepage's lastmod at midnight UTC is
      // a real change date and keeps the output identical between builds. No known date: omit it.
      ...(ctx.homeLastmod ? { dateModified: `${ctx.homeLastmod}T00:00:00Z` } : {}),
    });
  }
  const live = d.works.filter((w) => w.status === 'live');
  if (live.length) {
    graph.push({
      '@type': 'ItemList', '@id': `${site.url}/#work`, name: d.site.workListName || `Work by ${owner.name}`,
      numberOfItems: live.length,
      itemListElement: live.map((w, i) => ({ '@type': 'ListItem', position: i + 1, item: workNode(d, w) })),
    });
  }
  return { '@context': 'https://schema.org', '@graph': graph };
}

export function buildHead(d, ctx) {
  const { site, owner } = d;
  const og = site.ogImage;
  const L = [];
  L.push('<!-- seo:begin (generated by build_seo.mjs from site.json; edit the data, not this block) -->');
  L.push(`<meta name="description" content="${escHtml(site.description)}">`);
  L.push(`<link rel="canonical" href="${escHtml(site.url)}/">`);
  L.push(`<meta name="author" content="${escHtml(owner.name)}">`);
  L.push('<meta name="robots" content="index, follow, max-image-preview:large, max-snippet:-1">');
  L.push('<meta property="og:type" content="website">');
  L.push(`<meta property="og:site_name" content="${escHtml(site.name)}">`);
  L.push(`<meta property="og:url" content="${escHtml(site.url)}/">`);
  L.push(`<meta property="og:title" content="${escHtml(site.title)}">`);
  L.push(`<meta property="og:description" content="${escHtml(site.description)}">`);
  if (og && og.url) {
    L.push(`<meta property="og:image" content="${escHtml(absUrl(site, og.url))}">`);
    if (og.width) L.push(`<meta property="og:image:width" content="${escHtml(og.width)}">`);
    if (og.height) L.push(`<meta property="og:image:height" content="${escHtml(og.height)}">`);
    if (og.alt) L.push(`<meta property="og:image:alt" content="${escHtml(og.alt)}">`);
  }
  L.push(`<meta name="twitter:card" content="${og && og.url ? 'summary_large_image' : 'summary'}">`);
  L.push(`<meta name="twitter:title" content="${escHtml(site.title)}">`);
  L.push(`<meta name="twitter:description" content="${escHtml(site.description)}">`);
  if (og && og.url) L.push(`<meta name="twitter:image" content="${escHtml(absUrl(site, og.url))}">`);
  for (const p of owner.sameAs) L.push(`<link rel="me" href="${escHtml(p.url)}">`);
  L.push(`<script type="application/ld+json">${jsonLdText(buildJsonLd(d, ctx))}</script>`);
  L.push('<!-- seo:end -->');
  return L.join('\n') + '\n';
}

const statusLabel = (w) => (w.status === 'live' ? '' : w.status === 'upcoming' ? 'coming soon' : w.status);

export function buildPrerender(d) {
  const { site, owner } = d;
  const L = [];
  L.push('<!-- prerender:begin (generated by build_seo.mjs from site.json; the app replaces this when it mounts) -->');
  L.push('<div class="seo-prerender">');
  L.push(`<header class="seo-masthead"><a href="/">${escHtml(site.name)}</a>${site.tagline ? ` <span>${escHtml(site.tagline)}</span>` : ''}</header>`);
  L.push('<main>');
  L.push(`<h1>${escHtml(site.headline || owner.name)}</h1>`);
  for (const para of [].concat(site.intro || [])) L.push(`<p>${escHtml(para)}</p>`);
  if (owner.identity) L.push(`<p class="seo-identity">${escHtml(owner.identity)}</p>`);
  const groups = d.groups.filter((g) => d.works.some((w) => w.group === g.id));
  const navItems = groups.map((g) => `<a href="#${escHtml(g.id)}">${escHtml(g.name)}</a>`);
  if (d.posts.length) navItems.push(`<a href="${escHtml(d.blog.index || '#writing')}">Writing</a>`);
  for (const p of d.pages.filter((p) => p.nav)) navItems.push(`<a href="${escHtml(p.path)}">${escHtml(p.title || p.path)}</a>`);
  if (navItems.length) L.push(`<nav aria-label="Sections">${navItems.join(' ')}</nav>`);
  for (const g of groups) {
    L.push(`<section id="${escHtml(g.id)}">`);
    L.push(`<h2>${escHtml(g.name)}</h2>`);
    if (g.intro) L.push(`<p>${escHtml(g.intro)}</p>`);
    L.push('<ul>');
    for (const w of d.works.filter((x) => x.group === g.id)) {
      const parts = [];
      if (w.image) parts.push(`<img src="${escHtml(w.image)}" alt="${escHtml(w.imageAlt || w.name)}" loading="lazy" decoding="async"${w.imageWidth ? ` width="${escHtml(w.imageWidth)}"` : ''}${w.imageHeight ? ` height="${escHtml(w.imageHeight)}"` : ''}>`);
      parts.push(`<strong>${escHtml(w.name)}</strong>`);
      const st = statusLabel(w);
      if (st) parts.push(`<span class="seo-status">(${escHtml(st)})</span>`);
      if (w.description) parts[parts.length - 1] += `: ${escHtml(w.description)}`;
      const links = [];
      if (w.url && w.status === 'live') links.push(`<a href="${escHtml(w.url)}">${escHtml(w.cta || 'open ' + w.name)}</a>`);
      for (const l of w.links) links.push(`<a href="${escHtml(l.href)}">${escHtml(l.label)}</a>`);
      L.push(`<li>${parts.join(' ')}${links.length ? ' ' + links.join(' · ') : ''}</li>`);
    }
    L.push('</ul>');
    L.push('</section>');
  }
  if (d.posts.length) {
    L.push('<section id="writing">');
    L.push('<h2>Writing</h2>');
    L.push('<ul>');
    for (const p of d.posts) L.push(`<li><a href="${escHtml(p.url)}">${escHtml(p.title)}</a>${p.description ? `: ${escHtml(p.description)}` : ''}</li>`);
    L.push('</ul>');
    if (d.blog.index) L.push(`<p><a href="${escHtml(d.blog.index)}">All writing</a></p>`);
    L.push('</section>');
  }
  if (owner.sameAs.length) {
    L.push('<section id="elsewhere">');
    L.push('<h2>Elsewhere</h2>');
    L.push(`<ul>${owner.sameAs.map((p) => `<li><a rel="me" href="${escHtml(p.url)}">${escHtml(p.label)}</a></li>`).join('')}</ul>`);
    L.push('</section>');
  }
  L.push('</main>');
  const host = site.url.replace(/^https?:\/\//, '');
  const footerLinks = d.pages.filter((p) => p.footer !== false).map((p) => `<a href="${escHtml(p.path)}">${escHtml(p.title || p.path)}</a>`);
  L.push(`<footer class="seo-footer">${escHtml(site.name)}${site.name !== owner.name ? ` by ${escHtml(owner.name)}` : ''} · <a href="/">${escHtml(host)}</a>${footerLinks.length ? ' · ' + footerLinks.join(' · ') : ''}</footer>`);
  L.push('</div>');
  L.push('<!-- prerender:end -->');
  return L.join('\n') + '\n';
}

export function collectPages(d, lastmod) {
  const pages = new Map();
  const add = (path, files, extra = {}) => {
    if (!path || /^https?:/.test(path) || pages.has(path) || extra.noindex) return;
    pages.set(path, { lastmod: lastmod(files), ...extra });
  };
  add('/', d.site.homeFiles, { images: homeImages(d) });
  for (const w of d.works) if (w.page) add(w.page, [w.file], { priority: w.priority });
  for (const p of d.posts) add(p.url, [p.file], { priority: p.priority });
  if (d.blog.index && d.posts.length) {
    // The blog index changes when its newest post does, not on every build. Its own file is
    // written by this script, so its date would only ever be the build date.
    const newest = d.posts.map((p) => pages.get(p.url)?.lastmod).filter(Boolean).sort().pop();
    if (!pages.has(d.blog.index)) pages.set(d.blog.index, { lastmod: newest || null });
  }
  for (const p of d.pages) add(p.path, [p.file], { priority: p.priority, noindex: p.noindex });
  return pages;
}

function homeImages(d) {
  const out = [];
  if (d.owner.image) out.push(d.owner.image);
  for (const w of d.works) {
    if (w.image) out.push(w.image);
    for (const s of w.screenshots || []) out.push(s);
  }
  return [...new Set(out.map((u) => absUrl(d.site, u)))];
}

export function buildSitemap(d, pages) {
  const esc = (s) => escHtml(s);
  const rows = [...pages].map(([path, m]) => {
    const imgs = (m.images || []).map((src) => `\n    <image:image><image:loc>${esc(src)}</image:loc></image:image>`).join('');
    return `  <url><loc>${esc(d.site.url + path)}</loc>${m.lastmod ? `<lastmod>${m.lastmod}</lastmod>` : ''}${m.priority != null ? `<priority>${m.priority}</priority>` : ''}${imgs}${imgs ? '\n  ' : ''}</url>`;
  });
  return '<?xml version="1.0" encoding="UTF-8"?>\n'
    + '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">\n'
    + rows.join('\n') + '\n</urlset>\n';
}

export function buildRobots(d, crawlers) {
  const r = d.robots;
  const lower = (a) => a.map((x) => x.toLowerCase());
  const forceBlock = new Set(lower(r.block));
  const forceAllow = new Set(lower(r.allow));
  const blocked = (c) => forceBlock.has(c.token.toLowerCase())
    || (!forceAllow.has(c.token.toLowerCase()) && r.aiTraining === 'block' && c.purpose.startsWith('training'));
  const welcome = crawlers.filter((c) => !blocked(c));
  const refuse = crawlers.filter(blocked);
  const extraBlock = r.block.filter((t) => !crawlers.some((c) => c.token.toLowerCase() === t.toLowerCase()));
  const rules = ['Allow: /', ...r.disallow.map((p) => `Disallow: ${p}`)];
  const L = [];
  L.push(`# robots.txt for ${d.site.url}, generated by build_seo.mjs from site.json.`);
  L.push('# A crawler obeys only the most specific group that names it and ignores "*",');
  L.push('# so every named group below repeats the site-wide rules.');
  L.push('');
  L.push('User-agent: *');
  L.push(...rules);
  L.push('');
  L.push(welcome.some((c) => c.purpose.startsWith('training'))
    ? '# Search engines, AI answer engines and AI training crawlers: all welcome.'
    : '# Search engines and AI answer engines: welcome to crawl, index and cite.');
  for (const c of welcome) L.push(`User-agent: ${c.token}`);
  L.push(...rules);
  if (refuse.length || extraBlock.length) {
    L.push('');
    L.push(r.aiTraining === 'block' ? '# AI training crawlers and control tokens: opted out. This does not affect search.' : '# Opted out.');
    for (const c of refuse) L.push(`User-agent: ${c.token}`);
    for (const t of extraBlock) L.push(`User-agent: ${t}`);
    L.push('Disallow: /');
  }
  L.push('');
  L.push(`Sitemap: ${d.site.url}/sitemap.xml`);
  return L.join('\n') + '\n';
}

// llms.txt is plain Markdown: one item per line, so fold any line breaks inside a value.
const line = (s) => String(s ?? '').replace(/\s+/g, ' ').trim();

export function buildLlms(d) {
  const { site, owner } = d;
  const L = [];
  L.push(`# ${site.name}${site.name !== owner.name ? ` (${owner.name})` : ''}`);
  L.push('');
  L.push(`> ${line(owner.identity || site.description)}`);
  L.push('');
  const host = site.url.replace(/^https?:\/\//, '');
  const names = [owner.name, ...owner.alternateName, site.name, host, ...site.alternateName];
  L.push(`Names that refer to the same ${owner.type === 'Person' ? 'person' : 'organization'}: ${[...new Set(names)].join(' · ')}.`);
  if (owner.email && d.llms.includeEmail) L.push(`Contact: ${owner.email}`);
  for (const g of d.groups) {
    const items = d.works.filter((w) => w.group === g.id);
    if (!items.length) continue;
    L.push('');
    L.push(`## ${g.name}`);
    L.push('');
    for (const w of items) {
      const st = statusLabel(w);
      const head = w.url && w.status === 'live' ? `[${w.name}](${absUrl(site, w.url)})` : w.name;
      const more = w.links.length ? ` Also: ${w.links.map((l) => `[${l.label}](${absUrl(site, l.href)})`).join(', ')}.` : '';
      L.push(`- ${head}${st ? ` (${st})` : ''}${w.description ? `: ${line(w.description)}` : ''}${more}`);
    }
  }
  if (d.posts.length) {
    L.push('');
    L.push('## Writing');
    L.push('');
    for (const p of d.posts) L.push(`- [${line(p.title)}](${absUrl(site, p.url)})${p.datePublished ? ` (${dateOnly(p.datePublished)})` : ''}${p.description ? `: ${line(p.description)}` : ''}`);
  }
  if (owner.sameAs.length) {
    L.push('');
    L.push('## Profiles');
    L.push('');
    for (const p of owner.sameAs) L.push(`- [${p.label}](${p.url})`);
  }
  for (const s of d.llms.sections) {
    L.push('');
    L.push(`## ${s.title}`);
    L.push('');
    L.push(s.body);
  }
  const listed = d.pages.filter((p) => p.llms !== false && !p.noindex);
  if (listed.length) {
    L.push('');
    L.push('## Pages');
    L.push('');
    for (const p of listed) L.push(`- [${line(p.title || p.path)}](${absUrl(site, p.path)})${p.description ? `: ${line(p.description)}` : ''}`);
  }
  return L.join('\n') + '\n';
}

// The calendar date as written: "2026-03-02" and "2026-03-02T23:30:00-05:00" both read March 2.
const dateOnly = (iso) => (/^\d{4}-\d{2}-\d{2}/.test(String(iso)) ? String(iso).slice(0, 10) : String(iso));
export const fmtDate = (iso) => {
  const s = String(iso);
  const day = /^\d{4}-\d{2}-\d{2}/.test(s) ? new Date(s.slice(0, 10) + 'T12:00:00Z') : new Date(s);
  return isNaN(day) ? s : day.toLocaleDateString('en-US', { year: 'numeric', month: 'long', day: 'numeric', timeZone: 'UTC' });
};

export function postFragments(d, p) {
  const { site, owner } = d;
  const url = absUrl(site, p.url);
  const posting = {
    '@context': 'https://schema.org', '@type': 'BlogPosting', '@id': `${url}#article`,
    headline: p.title, url, mainEntityOfPage: url,
    ...(p.description ? { description: p.description } : {}),
    ...(p.datePublished ? { datePublished: p.datePublished } : {}),
    ...(p.dateModified ? { dateModified: p.dateModified } : {}),
    ...(p.image ? { image: absUrl(site, p.image) } : {}),
    author: { '@type': owner.type, '@id': ownerId(d), name: owner.name, url: `${site.url}/` },
    publisher: { '@id': ownerId(d) },
    isPartOf: { '@id': `${site.url}/#website` },
    inLanguage: site.language,
  };
  const head = [
    '<!-- seo:begin (generated by build_seo.mjs from site.json) -->',
    `<link rel="canonical" href="${escHtml(url)}">`,
    `<meta name="author" content="${escHtml(owner.name)}">`,
    '<meta property="og:type" content="article">',
    `<meta property="og:url" content="${escHtml(url)}">`,
    `<meta property="og:title" content="${escHtml(p.title)}">`,
    ...(p.description ? [`<meta name="description" content="${escHtml(p.description)}">`, `<meta property="og:description" content="${escHtml(p.description)}">`] : []),
    ...(p.image ? [`<meta property="og:image" content="${escHtml(absUrl(site, p.image))}">`] : []),
    ...(p.datePublished ? [`<meta property="article:published_time" content="${escHtml(p.datePublished)}">`] : []),
    ...(p.dateModified ? [`<meta property="article:modified_time" content="${escHtml(p.dateModified)}">`] : []),
    `<script type="application/ld+json">${jsonLdText(posting)}</script>`,
    '<!-- seo:end -->',
  ].join('\n') + '\n';
  const byline = [
    '<!-- byline:begin (generated by build_seo.mjs from site.json) -->',
    `<p class="seo-byline">By <a href="/" rel="author">${escHtml(owner.name)}</a>${p.datePublished ? ` · <time datetime="${escHtml(p.datePublished)}">${escHtml(fmtDate(p.datePublished))}</time>` : ''}</p>`,
    '<!-- byline:end -->',
  ].join('\n') + '\n';
  return { head, byline };
}

// A head block for an ordinary page (pages[] and works with their own page): description,
// canonical and Open Graph. A noindex page gets robots noindex and no canonical.
export function pageHead(d, pg) {
  const { site, owner } = d;
  const url = absUrl(site, pg.path);
  const img = pg.image || (site.ogImage && site.ogImage.url);
  const L = ['<!-- seo:begin (generated by build_seo.mjs from site.json; edit the data, not this block) -->'];
  if (pg.description) L.push(`<meta name="description" content="${escHtml(pg.description)}">`);
  if (pg.noindex) L.push('<meta name="robots" content="noindex, follow">');
  else L.push(`<link rel="canonical" href="${escHtml(url)}">`);
  L.push(`<meta name="author" content="${escHtml(owner.name)}">`);
  L.push('<meta property="og:type" content="website">');
  L.push(`<meta property="og:site_name" content="${escHtml(site.name)}">`);
  L.push(`<meta property="og:url" content="${escHtml(url)}">`);
  if (pg.title) L.push(`<meta property="og:title" content="${escHtml(pg.title)}">`);
  if (pg.description) L.push(`<meta property="og:description" content="${escHtml(pg.description)}">`);
  if (img) L.push(`<meta property="og:image" content="${escHtml(absUrl(site, img))}">`);
  L.push('<!-- seo:end -->');
  return L.join('\n') + '\n';
}

// "/about/" -> "about", "/legal/terms.html" -> "legal-terms"
const pathSlug = (path) => slugify(String(path).replace(/^\/+|\/+$/g, '').replace(/\.html?$/i, '').replace(/\//g, '-')) || 'home';

// One entry per page that should get a head fragment: pages[] first (their title and
// description are explicit), then works with a page of their own. Skips the homepage, posts,
// the blog index and absolute URLs, which have their own blocks or none.
export function pageHeadTargets(d) {
  const skip = new Set(['/', d.blog.index, ...d.posts.map((p) => p.url)]);
  const out = [];
  const used = new Set();
  const add = (pg) => {
    if (!pg.path || /^https?:/.test(pg.path) || skip.has(pg.path)) return;
    skip.add(pg.path);
    const base = pg.slug || pathSlug(pg.path);
    let slug = base;
    for (let n = 2; used.has(slug); n++) slug = `${base}-${n}`;
    used.add(slug);
    out.push({ ...pg, slug });
  };
  for (const p of d.pages) add({ path: p.path, slug: p.slug, title: p.title, description: p.description, noindex: p.noindex, image: p.image });
  for (const w of d.works) if (w.page) add({ path: w.page, title: w.pageTitle || w.name, description: w.pageDescription || w.description, image: w.image });
  return out;
}

export function buildBlogIndex(d) {
  const { site, owner } = d;
  const b = d.blog;
  const url = absUrl(site, b.index);
  const title = b.title || `Writing: ${site.name}`;
  const description = b.description || `Posts by ${owner.name}.`;
  const ld = {
    '@context': 'https://schema.org', '@type': 'CollectionPage', '@id': `${url}#page`, url, name: title,
    isPartOf: { '@id': `${site.url}/#website` }, author: { '@id': ownerId(d) },
    hasPart: d.posts.map((p) => ({ '@type': 'BlogPosting', headline: p.title, url: absUrl(site, p.url), ...(p.datePublished ? { datePublished: p.datePublished } : {}), author: { '@id': ownerId(d) } })),
  };
  return `<!DOCTYPE html>
<html lang="${escHtml(site.language)}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${escHtml(title)}</title>
<meta name="description" content="${escHtml(description)}">
<link rel="canonical" href="${escHtml(url)}">
<meta name="author" content="${escHtml(owner.name)}">
<meta property="og:type" content="website">
<meta property="og:site_name" content="${escHtml(site.name)}">
<meta property="og:url" content="${escHtml(url)}">
<meta property="og:title" content="${escHtml(title)}">
<meta property="og:description" content="${escHtml(description)}">
${site.ogImage && site.ogImage.url ? `<meta property="og:image" content="${escHtml(absUrl(site, site.ogImage.url))}">\n` : ''}<script type="application/ld+json">${jsonLdText(ld)}</script>
<style>body{margin:0 auto;max-width:44rem;padding:2rem 1.25rem;font:17px/1.6 Georgia,serif;color:#222}a{color:inherit}.meta{font:13px/1.4 ui-monospace,monospace;color:#666}article{border-top:1px solid #ddd;padding:1.25rem 0}h2{margin:.2rem 0;font-weight:normal}</style>
</head>
<body>
<header><a href="/">${escHtml(site.name)}</a></header>
<main>
<h1>${escHtml(title)}</h1>
<p>${escHtml(description)}</p>
${d.posts.map((p) => `<article>
<div class="meta">${p.datePublished ? `<time datetime="${escHtml(p.datePublished)}">${escHtml(fmtDate(p.datePublished))}</time> · ` : ''}${escHtml(owner.name)}</div>
<h2><a href="${escHtml(p.url)}">${escHtml(p.title)}</a></h2>
${p.description ? `<p>${escHtml(p.description)}</p>` : ''}
</article>`).join('\n')}
</main>
<footer>${escHtml(site.name)}${site.name !== owner.name ? ` by ${escHtml(owner.name)}` : ''} · <a href="/">${escHtml(site.url.replace(/^https?:\/\//, ''))}</a></footer>
</body>
</html>
`;
}

// ---------------------------------------------------------------- orchestration

export function buildAll(raw, opts = {}) {
  const warnings = [];
  const warn = (m) => warnings.push(m);
  const d = normalizeData(raw, warn);
  const today = todayFrom(opts);
  const lastmod = opts.lastmod || makeLastmod({ root: opts.root || '.', today, git: opts.git, useGit: opts.useGit !== false });
  for (const p of d.posts) {
    if (!p.datePublished) {
      p.datePublished = lastmod.firstAdded ? lastmod.firstAdded(p.file) : null;
      if (!p.datePublished) warn(`posts: "${p.title}" has no datePublished`);
    }
  }
  const pages = collectPages(d, lastmod);
  const ctx = { today, homeLastmod: pages.get('/').lastmod };
  const missing = lastmod.missing ? [...lastmod.missing] : [];
  if (missing.length) {
    warn(`${missing.length} file(s) listed in site.json were not found under --root ${opts.root || '.'} (file paths are relative to it): `
      + `${missing.slice(0, 6).join(', ')}${missing.length > 6 ? ', ...' : ''}`);
  }
  const undated = [...pages].filter(([, m]) => !m.lastmod).map(([p]) => p);
  if (undated.length) {
    warn(`${undated.length} sitemap URL(s) get no <lastmod> because no source file was found for them: `
      + `${undated.slice(0, 6).join(', ')}${undated.length > 6 ? ', ...' : ''}`);
  }
  const crawlers = opts.crawlers || loadCrawlers();
  const files = {
    'robots.txt': buildRobots(d, crawlers),
    'sitemap.xml': buildSitemap(d, pages),
    'llms.txt': buildLlms(d),
  };
  if (d.blog.index && d.blog.file && d.posts.length) files[d.blog.file] = buildBlogIndex(d);
  const fragments = {
    'head.html': buildHead(d, ctx),
    'prerender.html': buildPrerender(d),
    'meta.json': JSON.stringify({ title: d.site.title, description: d.site.description }, null, 2) + '\n',
  };
  for (const p of d.posts) {
    const f = postFragments(d, p);
    fragments[`posts/${p.slug}.head.html`] = f.head;
    fragments[`posts/${p.slug}.byline.html`] = f.byline;
  }
  for (const pg of pageHeadTargets(d)) fragments[`pages/${pg.slug}.head.html`] = pageHead(d, pg);
  return { files, fragments, warnings, pages, data: d };
}

function parseArgs(argv) {
  const a = { root: '.', out: '.', fragments: 'seo', git: true, dryRun: false };
  for (let i = 0; i < argv.length; i++) {
    const k = argv[i];
    const v = () => argv[++i];
    if (k === '--data') a.data = v();
    else if (k === '--root') a.root = v();
    else if (k === '--out') a.out = v();
    else if (k === '--fragments') a.fragments = v();
    else if (k === '--today') a.today = v();
    else if (k === '--no-git') a.git = false;
    else if (k === '--dry-run') a.dryRun = true;
    else if (k === '-h' || k === '--help') a.help = true;
    else throw new Error(`unknown argument ${k}`);
  }
  return a;
}

function main() {
  let a;
  try {
    a = parseArgs(process.argv.slice(2));
  } catch (e) {
    console.error(e.message);
    process.exit(2);
  }
  if (a.help || !a.data) {
    console.log('usage: node build_seo.mjs --data site.json [--root .] [--out .] [--fragments seo] [--today YYYY-MM-DD] [--no-git] [--dry-run]');
    process.exit(a.help ? 0 : 2);
  }
  let result;
  try {
    const raw = JSON.parse(readFileSync(a.data, 'utf8'));
    result = buildAll(raw, { root: a.root, today: a.today, useGit: a.git });
  } catch (e) {
    console.error(`ERROR: ${e.message}`);
    process.exit(2);
  }
  for (const w of result.warnings) console.error(`warning: ${w}`);
  const write = (base, rel, content) => {
    const p = join(base, rel);
    if (!a.dryRun) {
      mkdirSync(dirname(p), { recursive: true });
      writeFileSync(p, content);
    }
    console.log(`${a.dryRun ? 'would write' : 'wrote'} ${p} (${Buffer.byteLength(content)} bytes)`);
  };
  for (const [rel, c] of Object.entries(result.files)) write(a.out, rel, c);
  for (const [rel, c] of Object.entries(result.fragments)) write(a.fragments, rel, c);
  const live = result.data.works.filter((w) => w.status === 'live').length;
  console.log(`seo: ${result.pages.size} sitemap URLs, ${live} live works in JSON-LD, ${result.data.posts.length} posts`);
}

// Run main() only when this file is the entry point. Node resolves symlinks for the entry module
// (a skill installed as a symlink, or macOS /tmp -> /private/tmp), so compare real paths.
function isEntryPoint() {
  if (!process.argv[1]) return false;
  try {
    return pathToFileURL(realpathSync(process.argv[1])).href === import.meta.url;
  } catch {
    return false;
  }
}

if (isEntryPoint()) main();
