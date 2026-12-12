#!/usr/bin/env python3
"""
crawl_audit.py: see a site the way a crawler that does not run JavaScript sees it.

Crawls the start URL, every URL in its sitemap(s), and every same-site <a href>
found in the raw HTML. No JavaScript is executed, which is what GPTBot,
ClaudeBot, PerplexityBot, CCBot and most link unfurlers see.

Per URL: status, redirect target, title, meta description, canonical (and
whether the canonical itself answers 200 without a redirect), h1, Open Graph,
JSON-LD blocks and their types, robots meta and X-Robots-Tag, <html lang>,
viewport, visible words without JS, internal and outbound links, raw HTML bytes
against Google's documented fetch limits, inline data: image bytes, whether
<head> closes early, and how often each --entity name appears.

Site-wide: robots.txt, sitemap.xml and llms.txt (present, and not an HTML page
served by a catch-all rewrite), an AI crawler matrix (robots.txt rules per named
bot plus a live fetch of the start URL with each bot's user agent), soft 404,
http->https, www vs apex, /index.html duplicates, and optional checks that every
local page exists in production (--expect-local).

Writes audit.json and audit.md (severity-ranked findings first) to --out.

Audit only sites you run or have permission to test: the crawler uses a browser
user agent, replays crawler user agents for the matrix, and fetches
robots.txt-disallowed paths on purpose so it can report on them.

Redirects: a start URL that redirects (http -> https, apex -> www) is followed up
to 5 hops and the audit continues on the final URL (finding START_REDIRECTS).
robots.txt and sitemaps are also followed up to 5 hops, as RFC 9309 asks.

Standard library only. Python 3.9+.

Usage:
  python3 crawl_audit.py https://example.com/ --entity "Example Person" --entity "Example Studio"
  python3 crawl_audit.py http://127.0.0.1:8000/ --delay 0 --no-probes --no-ua-matrix
  python3 crawl_audit.py https://example.com/ --baseline before/audit.json --out after/
  python3 crawl_audit.py https://example.com/ --expect-local ./public --fail-on high

Exit status: 0; 1 when --fail-on is set and a finding at or above that severity
exists; 2 when the run itself failed: the start URL could not be fetched, redirects
to a URL that does not answer 200, is not an http(s) URL, or --baseline /
--expect-local / --out are unusable.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import http.client
import json
import os
import random
import re
import socket
import ssl
import string
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from collections import OrderedDict, deque
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
VERSION = "1.0"

DESKTOP_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# Google documents two limits (checked 2026-12, both applied to uncompressed bytes):
#  - Googlebot crawling for Google Search reads the first 2 MB of an HTML file.
#  - Google's crawlers and fetchers in general stop at 15 MB.
# Decimal megabytes so the warning fires early rather than late.
GOOGLE_SEARCH_HTML_CAP = 2_000_000
GOOGLE_CRAWLER_CAP = 15_000_000

SEVERITIES = ["critical", "high", "medium", "low", "info"]
SEV_RANK = {s: i for i, s in enumerate(SEVERITIES)}

REDIRECT_CODES = (301, 302, 303, 307, 308)
MOUNT_IDS = ("root", "app", "__next", "__nuxt", "svelte", "main-app")
DATA_IMG_RE = re.compile(r"data:image/[\w.+-]+;base64,[A-Za-z0-9+/=\\]{16,}")
REQUIRES_JS_RE = re.compile(
    r"(enable|requires?|needs?|turn on|activate)\s+(javascript|js)\b|javascript\s+(is\s+)?(required|disabled|needed)",
    re.I)
CHALLENGE_RE = re.compile(r"cf-chl|challenge-platform|just a moment\.\.\.|captcha|attention required", re.I)
HOST_404_RE = re.compile(r"netlify|vercel|github pages|cloudflare pages|page not found", re.I)


# --------------------------------------------------------------------------- robots.txt (RFC 9309)

class Robots:
    """robots.txt evaluator following RFC 9309, which is what Google implements.

    Differences from urllib.robotparser that matter for an audit:
      * a crawler obeys only the group(s) naming its product token exactly
        (case-insensitive); the '*' group is used only when none names it;
      * among matching rules the longest pattern wins, and Allow wins a tie
        (robotparser uses file order instead);
      * '*' and a trailing '$' in paths are supported.
    """

    def __init__(self, text: str):
        self.groups: List[Tuple[set, List[Tuple[bool, str]]]] = []
        self.sitemaps: List[str] = []
        self.unknown_lines = 0
        self._parse(text or "")

    def _parse(self, text: str) -> None:
        agents: Optional[set] = None
        rules: Optional[list] = None
        last_was_agent = False
        for raw in text.lstrip("\ufeff").splitlines():
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            if ":" not in line:
                self.unknown_lines += 1
                continue
            key, val = line.split(":", 1)
            key = key.strip().lower()
            val = val.strip()
            if key == "user-agent":
                if not last_was_agent or agents is None:
                    agents, rules = set(), []
                    self.groups.append((agents, rules))
                agents.add(val.split("/")[0].strip().lower())
                last_was_agent = True
            elif key in ("allow", "disallow"):
                last_was_agent = False
                if rules is None:
                    continue                      # rule before any user-agent line: ignored
                if key == "disallow" and val == "":
                    continue                      # "Disallow:" with no path allows everything
                rules.append((key == "allow", val))
            elif key == "sitemap":
                self.sitemaps.append(val)         # not part of any group
            else:
                last_was_agent = False            # crawl-delay, host, etc.

    def has_group_for(self, token: str) -> bool:
        t = token.lower()
        return any(t in agents for agents, _ in self.groups)

    def rules_for(self, token: str) -> List[Tuple[bool, str]]:
        t = token.lower()
        matched = [r for agents, r in self.groups if t in agents]
        if not matched:
            matched = [r for agents, r in self.groups if "*" in agents]
        return [rule for group in matched for rule in group]

    @staticmethod
    def _matches(pattern: str, path: str) -> bool:
        anchored = pattern.endswith("$")
        if anchored:
            pattern = pattern[:-1]
        rx = "^" + ".*".join(re.escape(part) for part in pattern.split("*"))
        if anchored:
            rx += "$"
        return re.match(rx, path) is not None

    def allowed(self, token: str, path: str) -> bool:
        if not path:
            path = "/"
        if path == "/robots.txt":
            return True
        best: Optional[Tuple[int, bool]] = None
        for allow, pattern in self.rules_for(token):
            if self._matches(pattern, path):
                length = len(pattern)
                if best is None or length > best[0] or (length == best[0] and allow and not best[1]):
                    best = (length, allow)
        return True if best is None else best[1]


# --------------------------------------------------------------------------- HTTP

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def _opener(insecure: bool):
    handlers: list = [_NoRedirect()]
    if insecure:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
    return urllib.request.build_opener(*handlers)


KEEP_HEADERS = ("content-type", "content-encoding", "content-length", "location", "x-robots-tag",
                "cache-control", "server", "last-modified", "link", "strict-transport-security")


class Fetched:
    def __init__(self, url: str):
        self.url = url
        self.status: Optional[int] = None
        self.headers: Dict[str, str] = {}
        self.body = b""
        self.wire_bytes = 0
        self.truncated = False
        self.error: Optional[str] = None
        self.elapsed_ms = 0

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "").split(";")[0].strip().lower()

    @property
    def location(self) -> Optional[str]:
        loc = self.headers.get("location")
        return urllib.parse.urljoin(self.url, loc) if loc else None


class Client:
    def __init__(self, ua: str, timeout: float, delay: float, max_bytes: int, insecure: bool):
        self.ua = ua
        self.timeout = timeout
        self.delay = delay
        self.max_bytes = max_bytes
        self.opener = _opener(insecure)
        self.requests = 0
        self._last = 0.0

    def get(self, url: str, ua: Optional[str] = None, max_bytes: Optional[int] = None) -> Fetched:
        if self.delay and self._last:
            wait = self.delay - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
        f = Fetched(url)
        limit = max_bytes or self.max_bytes
        req = urllib.request.Request(url, headers={
            "User-Agent": ua or self.ua,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Encoding": "gzip, deflate",
            "Accept-Language": "en",
        })
        t0 = time.time()
        raw = b""
        try:
            resp = self.opener.open(req, timeout=self.timeout)
            f.status = resp.status
            hdrs = resp.headers
            raw = resp.read(limit + 1)
            resp.close()
        except urllib.error.HTTPError as e:
            f.status = e.code
            hdrs = e.headers
            try:
                raw = e.read(limit + 1) if e.fp else b""
            except Exception:  # body unreadable; status is what matters
                raw = b""
        except (urllib.error.URLError, socket.timeout, ConnectionError, ssl.SSLError, OSError, ValueError,
                http.client.HTTPException) as e:
            reason = getattr(e, "reason", e)
            f.error = "%s: %s" % (type(e).__name__, reason)
            hdrs = None
        finally:
            self.requests += 1
            self._last = time.time()
            f.elapsed_ms = int((time.time() - t0) * 1000)
        if hdrs is not None:
            for k in KEEP_HEADERS:
                v = hdrs.get(k)
                if v is not None:
                    f.headers[k] = v
        f.wire_bytes = len(raw)
        if len(raw) > limit:
            raw = raw[:limit]
            f.truncated = True
        f.body = _decode_body(raw, f.headers.get("content-encoding", ""))
        return f


def _decode_body(raw: bytes, encoding: str) -> bytes:
    enc = encoding.lower().strip()
    if not raw or enc in ("", "identity"):
        return raw
    if enc in ("gzip", "x-gzip", "deflate"):
        for wbits in ((16 + zlib.MAX_WBITS,) if "gzip" in enc else (zlib.MAX_WBITS, -zlib.MAX_WBITS)):
            try:
                d = zlib.decompressobj(wbits)
                return d.decompress(raw) + d.flush()
            except zlib.error:
                continue
    return raw


# --------------------------------------------------------------------------- HTML analysis

HEAD_ELEMENTS = {"base", "basefont", "bgsound", "link", "meta", "noscript", "script", "style", "template", "title"}
NOSCRIPT_IN_HEAD_OK = {"link", "meta", "style", "basefont", "bgsound", "noscript"}
IMPORTANT_META_NAMES = {"description", "robots", "googlebot", "viewport", "author"}


def important_head_tag(tag: str, a: Dict[str, str]) -> Optional[str]:
    """Describe tags that only count in <head>. Body-legal ones (stylesheet links,
    microdata itemprop metas) return None."""
    if tag in ("title", "base"):
        return tag
    if tag == "meta":
        name = a.get("name", "").lower()
        prop = a.get("property", "").lower()
        if name in IMPORTANT_META_NAMES or name.startswith("twitter:"):
            return "meta " + name
        if prop.startswith(("og:", "article:")):
            return "meta " + prop
        return None
    if tag == "link":
        rel = a.get("rel", "").lower().split()
        if "canonical" in rel or "alternate" in rel:
            return "link rel=" + " ".join(rel)
    return None


class PageParser(HTMLParser):
    """Single pass over raw HTML that mirrors a parser with scripting disabled.

    The part an ordinary tag scraper gets wrong: inside <head>, any element that
    does not belong there (a <div>, an <img>, text, or such an element inside a
    <noscript>) ends <head> on the spot. Everything after it, including a later
    <meta name="description"> or <link rel="canonical">, is body content, and
    Google documents that it stops reading head metadata at the first invalid
    element. We record where that happened and which head tags came after it.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.mode = "before-head"           # before-head | in-head | after-head | in-body
        self.head_end: Optional[Dict[str, Any]] = None
        self.in_head_noscript = False
        self.noscript_depth = 0
        self.template_depth = 0
        self.lang: Optional[str] = None
        self.title: Optional[str] = None
        self._title_buf: Optional[List[str]] = None
        self.metas: List[Dict[str, Any]] = []
        self.links: List[Dict[str, Any]] = []
        self.base_href: Optional[str] = None
        self.anchors: List[str] = []
        self.h1s: List[str] = []
        self._h1_buf: Optional[List[str]] = None
        self._h1_depth = 0
        self.script_srcs: List[str] = []
        self.inline_script_bytes = 0
        self.jsonld_raw: List[str] = []
        self.bundler_template: Optional[str] = None
        self._script_type: Optional[str] = None
        self._script_buf: List[str] = []
        self._style_depth = 0
        self.text: List[str] = []
        self.noscript_text: List[str] = []
        self.late_head_tags: List[Dict[str, Any]] = []
        self.spill_text: List[str] = []      # text that fell out of a broken <head>
        self.meta_refresh: Optional[str] = None
        self.svg_depth = 0

    # -- state helpers
    def _in_head_ctx(self) -> bool:
        return self.mode in ("before-head", "in-head")

    def _end_head_implicitly(self, why: str) -> None:
        if self.head_end is None:
            self.head_end = {"how": "implicit", "by": why, "line": self.getpos()[0],
                             "head_was_open": self.mode == "in-head", "explicit_close_later": False}
        self.in_head_noscript = False
        self.mode = "in-body"

    def _where(self) -> str:
        return "head" if self.mode in ("before-head", "in-head", "after-head") else "body"

    # -- callbacks
    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        a = {k.lower(): (v if v is not None else "") for k, v in attrs}
        if tag == "html":
            if self.lang is None:
                self.lang = a.get("lang")
            return
        if tag == "head":
            if self.mode == "before-head":
                self.mode = "in-head"
            return
        if tag == "body":
            if self.mode in ("before-head", "in-head", "after-head"):
                if self.head_end is None:
                    self.head_end = {"how": "explicit", "by": "<body>", "line": self.getpos()[0]}
                self.mode = "in-body"
            return
        if self.template_depth:
            if tag == "template":
                self.template_depth += 1
            return
        if self.svg_depth or tag == "svg":
            if tag == "svg":
                self.svg_depth += 1
                if self._in_head_ctx():
                    self._end_head_implicitly("<svg>")
            return
        if self._in_head_ctx():
            if self.in_head_noscript and tag not in NOSCRIPT_IN_HEAD_OK:
                self._end_head_implicitly("<%s> inside <noscript> in <head>" % tag)
            elif not self.in_head_noscript and tag not in HEAD_ELEMENTS:
                self._end_head_implicitly("<%s>" % tag)
        elif self.mode == "after-head" and tag not in HEAD_ELEMENTS:
            self.mode = "in-body"

        where = self._where()
        if where == "body":
            desc = important_head_tag(tag, a)
            if desc:
                self.late_head_tags.append({"tag": desc, "line": self.getpos()[0]})

        if tag == "meta":
            self.metas.append({"attrs": a, "where": where})
            if a.get("http-equiv", "").lower() == "refresh":
                self.meta_refresh = a.get("content", "")
        elif tag == "link":
            self.links.append({"attrs": a, "where": where})
        elif tag == "base" and self.base_href is None and a.get("href"):
            self.base_href = a["href"]
        elif tag == "title":
            if self.title is None:
                self._title_buf = []
        elif tag == "script":
            self._script_type = (a.get("type") or "text/javascript").lower()
            self._script_buf = []
            if a.get("src"):
                self.script_srcs.append(a["src"])
        elif tag == "style":
            self._style_depth += 1
        elif tag == "template":
            self.template_depth = 1
        elif tag == "noscript":
            if self._in_head_ctx():
                self.in_head_noscript = True
            else:
                self.noscript_depth += 1
        elif tag == "a" and "href" in a:
            self.anchors.append(a["href"])
        elif tag == "h1":
            self._h1_depth += 1
            if self._h1_depth == 1:
                self._h1_buf = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "template" and self.template_depth:
            self.template_depth -= 1
            return
        if self.template_depth:
            return
        if self.svg_depth:
            if tag == "svg":
                self.svg_depth -= 1
            return
        if tag == "head":
            if self._in_head_ctx():
                self.mode = "after-head"
                if self.head_end is None:
                    self.head_end = {"how": "explicit", "by": "</head>", "line": self.getpos()[0]}
            elif self.head_end and self.head_end.get("how") == "implicit":
                self.head_end["explicit_close_later"] = True
        elif tag == "title" and self._title_buf is not None:
            self.title = re.sub(r"\s+", " ", "".join(self._title_buf)).strip()
            self._title_buf = None
        elif tag == "script" and self._script_type is not None:
            content = "".join(self._script_buf)
            if "ld+json" in self._script_type:
                self.jsonld_raw.append(content)
            elif self._script_type == "__bundler/template" and self.bundler_template is None:
                self.bundler_template = content
            else:
                self.inline_script_bytes += len(content.encode("utf-8", "replace"))
            self._script_type = None
            self._script_buf = []
        elif tag == "style" and self._style_depth:
            self._style_depth -= 1
        elif tag == "noscript":
            if self.in_head_noscript:
                self.in_head_noscript = False
            elif self.noscript_depth:
                self.noscript_depth -= 1
        elif tag == "h1" and self._h1_depth:
            self._h1_depth -= 1
            if self._h1_depth == 0 and self._h1_buf is not None:
                self.h1s.append(re.sub(r"\s+", " ", "".join(self._h1_buf)).strip())
                self._h1_buf = None

    def handle_data(self, data: str) -> None:
        if self._script_type is not None:
            self._script_buf.append(data)
            return
        if self._style_depth or self.template_depth:
            return
        if self._title_buf is not None:
            self._title_buf.append(data)
            return
        if not data.strip():
            return
        if self._in_head_ctx():
            self._end_head_implicitly("text inside <noscript> in <head>" if self.in_head_noscript else "text")
            self.spill_text.append(data.strip())
        elif self.mode == "after-head":
            self.mode = "in-body"
        self.text.append(data)
        if self.noscript_depth:
            self.noscript_text.append(data)
        if self._h1_buf is not None:
            self._h1_buf.append(data)


def count_words(text: str) -> int:
    return sum(1 for w in text.split() if re.search(r"\w", w))


def sniff_charset(headers: Dict[str, str], body: bytes) -> str:
    m = re.search(r"charset=([\w-]+)", headers.get("content-type", ""), re.I)
    if m:
        return m.group(1)
    m = re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", body[:4096], re.I)
    if m:
        return m.group(1).decode("ascii", "replace")
    return "utf-8"


def entity_pattern(name: str) -> "re.Pattern[str]":
    return re.compile(r"(?<![\w])" + re.escape(name) + r"(?![\w])", re.I)


def count_entity(name: str, text: str) -> int:
    return len(entity_pattern(name).findall(text or ""))


def jsonld_nodes(obj: Any) -> List[Dict[str, Any]]:
    """Flatten JSON-LD (arrays, @graph, nested objects) into a list of typed nodes."""
    out: List[Dict[str, Any]] = []

    def walk(o: Any) -> None:
        if isinstance(o, list):
            for x in o:
                walk(x)
        elif isinstance(o, dict):
            if "@type" in o:
                out.append(o)
            for k, v in o.items():
                if k != "@context":
                    walk(v)
    walk(obj)
    return out


def node_types(node: Dict[str, Any]) -> List[str]:
    t = node.get("@type")
    return [t] if isinstance(t, str) else [x for x in (t or []) if isinstance(x, str)]


def as_list(v: Any) -> List[Any]:
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def _head_summary(p: PageParser) -> Dict[str, Any]:
    def meta(key: str, attr: str = "name", head_only: bool = True) -> str:
        for m in p.metas:
            if m["attrs"].get(attr, "").lower() == key and (m["where"] == "head" or not head_only):
                return m["attrs"].get("content", "")
        return ""
    canon = [l["attrs"].get("href", "") for l in p.links
             if "canonical" in l["attrs"].get("rel", "").lower().split() and l["where"] == "head"]
    return {
        "title": p.title or "",
        "description": meta("description"),
        "canonical": canon[0] if canon else "",
        "og_title": meta("og:title", "property"),
        "lang": p.lang or "",
        "viewport": meta("viewport"),
    }


def analyze_html(url: str, f: Fetched, origin_netloc: str, entities: List[str]) -> Dict[str, Any]:
    raw_text = f.body.decode(sniff_charset(f.headers, f.body), errors="replace")
    p = PageParser()
    parse_error = None
    try:
        p.feed(raw_text)
        p.close()
    except Exception as e:  # HTMLParser rarely raises; keep what we have
        parse_error = "%s: %s" % (type(e).__name__, e)

    base = urllib.parse.urljoin(url, p.base_href) if p.base_href else url
    text = " ".join(p.text)
    words = count_words(text)

    def meta(key: str, attr: str = "name") -> str:
        for m in p.metas:
            if m["attrs"].get(attr, "").lower() == key:
                return m["attrs"].get("content", "")
        return ""

    def meta_where(key: str, attr: str = "name") -> str:
        for m in p.metas:
            if m["attrs"].get(attr, "").lower() == key:
                return m["where"]
        return ""

    canon_links = [l for l in p.links if "canonical" in l["attrs"].get("rel", "").lower().split()]
    canonical_raw = canon_links[0]["attrs"].get("href", "").strip() if canon_links else ""
    canonical_abs = normalize_url(urllib.parse.urljoin(base, canonical_raw)) if canonical_raw else ""

    robots_meta = ", ".join(m["attrs"].get("content", "") for m in p.metas
                            if m["attrs"].get("name", "").lower() in ("robots", "googlebot"))

    # JSON-LD
    jsonld = {"count": len(p.jsonld_raw), "types": [], "errors": [], "identity": []}
    jsonld_text_parts: List[str] = []
    for raw in p.jsonld_raw:
        src = raw.strip()
        if src.startswith("<!--"):
            src = src[4:]
        if src.endswith("-->"):
            src = src[:-3]
        try:
            data = json.loads(src)
        except ValueError as e:
            jsonld["errors"].append(str(e)[:160])
            continue
        jsonld_text_parts.append(json.dumps(data, ensure_ascii=False))
        for node in jsonld_nodes(data):
            types = node_types(node)
            jsonld["types"].extend(types)
            if any(t in ("Person", "Organization", "LocalBusiness", "Corporation") for t in types) and node.get("name"):
                jsonld["identity"].append({
                    "type": types[0], "name": node.get("name"), "@id": node.get("@id", ""),
                    "alternateName": as_list(node.get("alternateName")),
                    "sameAs": as_list(node.get("sameAs")),
                })
    jsonld["types"] = sorted(set(jsonld["types"]))

    # links
    internal, outbound = [], []
    for href in p.anchors:
        h = href.strip()
        if not h or h.startswith("#") or re.match(r"^(mailto|tel|javascript|data|sms):", h, re.I):
            continue
        absu = urllib.parse.urljoin(base, h)
        parts = urllib.parse.urlsplit(absu)
        if parts.scheme not in ("http", "https"):
            continue
        n = normalize_url(absu)
        (internal if parts.netloc.lower() == origin_netloc else outbound).append(n)
    internal = list(OrderedDict.fromkeys(internal))
    outbound = list(OrderedDict.fromkeys(outbound))

    data_imgs = DATA_IMG_RE.findall(raw_text)
    empty_mount = None
    for mid in MOUNT_IDS:
        if re.search(r"<(div|main|section)\b[^>]*\bid=[\"']?%s[\"']?[^>]*>\s*</\1>" % re.escape(mid), raw_text, re.I):
            empty_mount = mid
            break

    # A single-file bundle keeps the real page in a JSON string; report what lives only there.
    hidden_head: Dict[str, Any] = {}
    if p.bundler_template:
        try:
            inner_html = json.loads(p.bundler_template)
            if isinstance(inner_html, str):
                ip = PageParser()
                ip.feed(inner_html)
                ip.close()
                inner = _head_summary(ip)
                outer = _head_summary(p)
                hidden_head = {k: v for k, v in inner.items() if v and not outer.get(k)}
        except (ValueError, TypeError):
            hidden_head = {"error": "template is not a JSON string"}

    entity_counts = {}
    desc = meta("description")
    jsonld_text = " ".join(jsonld_text_parts)
    for e in entities:
        entity_counts[e] = {
            "visible": count_entity(e, text),
            "title": count_entity(e, p.title or ""),
            "description": count_entity(e, desc),
            "jsonld": count_entity(e, jsonld_text),
            "raw": count_entity(e, raw_text),
        }

    total_bytes = len(f.body)
    return {
        "title": p.title or "",
        "description": desc,
        "description_where": meta_where("description"),
        "canonical": canonical_abs,
        "canonical_raw": canonical_raw,
        "canonical_count": len(canon_links),
        "canonical_where": canon_links[0]["where"] if canon_links else "",
        "h1": p.h1s,
        "lang": p.lang or "",
        "viewport": meta("viewport"),
        "og": {k: meta("og:" + k, "property") for k in ("title", "description", "image", "url", "type")},
        "twitter_card": meta("twitter:card"),
        "robots_meta": robots_meta,
        "jsonld": jsonld,
        "words": words,
        "noscript_words": count_words(" ".join(p.noscript_text)),
        "text_sample": re.sub(r"\s+", " ", text).strip()[:160],
        "internal_links": internal,
        "outbound_links": outbound,
        "bytes": total_bytes,
        "inline_images": {"count": len(data_imgs), "bytes": sum(len(x) for x in data_imgs)},
        "script_srcs": len(p.script_srcs),
        "inline_script_bytes": p.inline_script_bytes,
        "empty_mount": empty_mount,
        "requires_js_text": bool(REQUIRES_JS_RE.search(text)),
        "bundler_template": p.bundler_template is not None,
        "hidden_head": hidden_head,
        "head_end": p.head_end,
        "late_head_tags": p.late_head_tags,
        "head_spill_text": " ".join(p.spill_text)[:160],
        "meta_refresh": p.meta_refresh,
        "entities": entity_counts,
        "sha1": hashlib.sha1(f.body).hexdigest(),
        "parse_error": parse_error,
    }


# --------------------------------------------------------------------------- URL helpers

def normalize_url(u: str) -> str:
    parts = urllib.parse.urlsplit(u.strip())
    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()
    if (scheme == "http" and netloc.endswith(":80")) or (scheme == "https" and netloc.endswith(":443")):
        netloc = netloc.rsplit(":", 1)[0]
    path = parts.path or "/"
    return urllib.parse.urlunsplit((scheme, netloc, path, parts.query, ""))


def path_of(u: str) -> str:
    parts = urllib.parse.urlsplit(u)
    return (parts.path or "/") + ("?" + parts.query if parts.query else "")


def is_local_host(netloc: str) -> bool:
    host = netloc.split(":")[0]
    return host in ("localhost", "127.0.0.1", "[::1]", "::1") or host.endswith(".localhost") \
        or host.endswith(".test") or re.match(r"^\d+\.\d+\.\d+\.\d+$", host) is not None


def looks_like_html(f: Fetched) -> bool:
    if "html" in f.content_type:
        return True
    head = f.body[:512].lstrip().lower()
    return head.startswith(b"<!doctype html") or head.startswith(b"<html")


# --------------------------------------------------------------------------- sitemap

def parse_sitemap(body: bytes) -> Dict[str, Any]:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError:
            return {"error": "gzip sitemap could not be decompressed", "urls": [], "children": []}
    try:
        root = ET.fromstring(body)
    except ET.ParseError as e:
        return {"error": "XML parse error: %s" % e, "urls": [], "children": []}
    tag = root.tag.split("}")[-1]
    urls, children, lastmods, images = [], [], 0, 0
    for el in root:
        name = el.tag.split("}")[-1]
        loc = None
        for ch in el:
            cname = ch.tag.split("}")[-1]
            if cname == "loc" and ch.text:
                loc = ch.text.strip()
            elif cname == "lastmod" and ch.text:
                lastmods += 1
            elif cname == "image":
                images += 1
        if not loc:
            continue
        (children if tag == "sitemapindex" and name == "sitemap" else urls).append(loc)
    return {"kind": tag, "urls": urls, "children": children, "with_lastmod": lastmods, "images": images}


# --------------------------------------------------------------------------- the audit

class Audit:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.start = normalize_url(args.start)
        sp = urllib.parse.urlsplit(self.start)
        self.origin = "%s://%s" % (sp.scheme, sp.netloc)
        self.netloc = sp.netloc
        self.client = Client(args.ua, args.timeout, args.delay, args.max_bytes, args.insecure)
        self.entities: List[str] = args.entity or []
        self.pages: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self.sources: Dict[str, set] = {}
        self.site: Dict[str, Any] = {}
        self.findings: List[Dict[str, Any]] = []
        self.crawlers = load_crawlers()
        self._extra_cache: Dict[str, Fetched] = {}
        self._prefetched: Dict[str, Fetched] = {}
        self.robots: Optional[Robots] = None
        self.robots_unreachable = False
        self.fatal: Optional[str] = None

    def log(self, msg: str) -> None:
        if not self.args.quiet:
            print(msg, file=sys.stderr)

    # -- fetching
    def fetch_one(self, url: str) -> Fetched:
        f = self._prefetched.pop(url, None)
        return f if f is not None else self.client.get(url)

    def fetch_following(self, url: str, hops: int = 5) -> Tuple[Fetched, List[Dict[str, Any]]]:
        """GET url and follow up to `hops` redirects (RFC 9309 asks for at least five).
        Returns the last response and the redirects taken. A last response that is still
        a redirect means the chain was longer than `hops`."""
        chain: List[Dict[str, Any]] = []
        f = self.client.get(url)
        while f.status in REDIRECT_CODES and f.location and len(chain) < hops:
            chain.append({"url": f.url, "status": f.status, "location": f.location})
            f = self.client.get(f.location)
        return f, chain

    def rebase(self, url: str) -> None:
        self.start = normalize_url(url)
        sp = urllib.parse.urlsplit(self.start)
        self.origin = "%s://%s" % (sp.scheme, sp.netloc)
        self.netloc = sp.netloc

    @staticmethod
    def chain_text(chain: List[Dict[str, Any]], last: Fetched) -> str:
        hops = ["%s (%s)" % (c["url"], c["status"]) for c in chain]
        return " -> ".join(hops + ["%s (%s)" % (last.url, last.status or last.error)])

    def record(self, url: str, f: Fetched) -> Dict[str, Any]:
        entry: Dict[str, Any] = {
            "url": url, "status": f.status, "error": f.error, "content_type": f.content_type,
            "location": f.location, "wire_bytes": f.wire_bytes, "bytes": len(f.body),
            "truncated": f.truncated, "x_robots_tag": f.headers.get("x-robots-tag", ""),
            "content_encoding": f.headers.get("content-encoding", ""), "elapsed_ms": f.elapsed_ms,
            "is_html": False,
        }
        if f.status and looks_like_html(f) and f.status not in REDIRECT_CODES:
            entry["is_html"] = True
            entry.update(analyze_html(url, f, self.netloc, self.entities))
        return entry

    def crawl(self) -> bool:
        a = self.args
        queue: deque = deque()

        def enqueue(u: str, source: str) -> None:
            n = normalize_url(u)
            if urllib.parse.urlsplit(n).netloc != self.netloc:
                return
            self.sources.setdefault(n, set()).add(source)
            if n not in self.pages and n not in queued:
                queued.add(n)
                queue.append(n)

        # Follow the start URL's redirects first (http -> https, apex -> www) and audit the
        # final URL; otherwise every link would be "another host" and the crawl would stop.
        first, chain = self.fetch_following(self.start)
        if chain:
            if first.status in REDIRECT_CODES:
                self.fatal = ("start URL redirects more than %d times (last hop: %s); audit the final URL directly"
                              % (len(chain), first.url))
                return False
            if first.status != 200:
                self.fatal = ("start URL redirects to %s, which answers %s; audit that URL"
                              % (first.url, first.status or first.error))
                return False
            self.site["start_redirects"] = {"from": self.start, "to": normalize_url(first.url),
                                            "chain": chain, "text": self.chain_text(chain, first)}
            self.log("start URL redirects: %s" % self.site["start_redirects"]["text"])
            self.rebase(first.url)
        self._prefetched[self.start] = first

        queued: set = set()
        enqueue(self.start, "start")
        self.check_control_files()
        for u in self.site.get("sitemap", {}).get("urls", []):
            enqueue(u, "sitemap")

        while queue and len(self.pages) < a.max_pages:
            url = queue.popleft()
            f = self.fetch_one(url)
            entry = self.record(url, f)
            self.pages[url] = entry
            self.log("  %s %s" % (f.status or "ERR", url))
            if f.status in REDIRECT_CODES and f.location:
                enqueue(f.location, "redirect")
            if entry.get("is_html") and f.status == 200:
                for link in entry["internal_links"]:
                    enqueue(link, "link")
        self.site["crawl_truncated"] = bool(queue)
        first = self.pages.get(self.start)
        return bool(first and first.get("status"))

    def fetch_cached(self, url: str) -> Fetched:
        n = normalize_url(url)
        if n not in self._extra_cache:
            self._extra_cache[n] = self.client.get(n)
        return self._extra_cache[n]

    # -- control files
    def check_control_files(self) -> None:
        robots_url = self.origin + "/robots.txt"
        rf, rchain = self.fetch_following(robots_url)
        robots: Dict[str, Any] = {"url": robots_url, "status": rf.status, "content_type": rf.content_type,
                                  "is_html": rf.status == 200 and looks_like_html(rf), "error": rf.error}
        if rchain:
            robots["redirects"] = self.chain_text(rchain, rf)
        # RFC 9309 2.3.1.4 and Google: a server error (Google: also 429) or a network failure on
        # robots.txt means "disallow everything" while it lasts. More than 5 redirects: treated as 404.
        robots["unreachable"] = rf.status is None or rf.status >= 500 or rf.status == 429
        parsed = None
        if rf.status == 200 and not robots["is_html"]:
            parsed = Robots(rf.body.decode("utf-8", "replace"))
            robots["groups"] = [sorted(g[0]) for g in parsed.groups]
            robots["sitemaps"] = parsed.sitemaps
        self.robots = parsed
        self.robots_unreachable = robots["unreachable"]
        self.site["robots"] = robots

        sitemap_urls = list(parsed.sitemaps) if parsed and parsed.sitemaps else [self.origin + "/sitemap.xml"]
        sm: Dict[str, Any] = {"declared_in_robots": bool(parsed and parsed.sitemaps), "files": [], "urls": []}
        seen_files: set = set()
        todo = deque(sitemap_urls)
        while todo and len(seen_files) < 20:
            su = todo.popleft()
            if su in seen_files:
                continue
            seen_files.add(su)
            sf, schain = self.fetch_following(su)
            info: Dict[str, Any] = {"url": su, "status": sf.status, "content_type": sf.content_type,
                                    "is_html": sf.status == 200 and looks_like_html(sf)}
            if schain:
                info["redirects"] = self.chain_text(schain, sf)
            if sf.status == 200 and not info["is_html"]:
                parsed_sm = parse_sitemap(sf.body)
                info.update({k: parsed_sm.get(k) for k in ("kind", "error", "with_lastmod", "images")})
                info["count"] = len(parsed_sm["urls"])
                sm["urls"].extend(parsed_sm["urls"])
                todo.extend(parsed_sm["children"])
            sm["files"].append(info)
        sm["urls"] = list(OrderedDict.fromkeys(sm["urls"]))
        self.site["sitemap"] = sm

        lf, _ = self.fetch_following(self.origin + "/llms.txt")
        llms: Dict[str, Any] = {"url": self.origin + "/llms.txt", "status": lf.status, "content_type": lf.content_type,
                                "is_html": lf.status == 200 and looks_like_html(lf)}
        if lf.status == 200 and not llms["is_html"]:
            body = lf.body.decode("utf-8", "replace")
            lines = [l for l in body.splitlines() if l.strip()]
            llms["bytes"] = len(lf.body)
            llms["has_h1"] = bool(lines and re.match(r"^#\s+\S", lines[0]))
            llms["has_summary"] = any(l.startswith(">") for l in lines[:6])
            llms["sections"] = sum(1 for l in lines if l.startswith("## "))
            llms["links"] = len(re.findall(r"\[[^\]]+\]\([^)]+\)", body))
            llms["entities"] = {e: count_entity(e, body) for e in self.entities}
        self.site["llms"] = llms

    # -- probes
    def probes(self) -> None:
        pr: Dict[str, Any] = {}
        token = "".join(random.choice(string.ascii_lowercase) for _ in range(10))
        f = self.client.get(self.origin + "/this-page-should-not-exist-" + token)
        body = f.body.decode("utf-8", "replace")
        pr["not_found"] = {"status": f.status, "bytes": len(f.body),
                           "looks_like_host_default": bool(f.status == 404 and HOST_404_RE.search(body) and len(f.body) < 6000)}
        if self.start.endswith("/"):
            idx = self.start + "index.html"
            fi = self.client.get(idx)
            home = self.pages.get(self.start, {})
            pr["index_html"] = {"url": idx, "status": fi.status,
                                "same_body_as_start": fi.status == 200 and hashlib.sha1(fi.body).hexdigest() == home.get("sha1")}
        host = self.netloc.split(":")[0]
        if not is_local_host(self.netloc):
            if self.start.startswith("https://"):
                fh = self.client.get("http://" + self.netloc + "/")
                pr["http"] = {"status": fh.status, "location": fh.location, "error": fh.error}
            other = host[4:] if host.startswith("www.") else "www." + host
            fw = self.client.get("%s://%s/" % (urllib.parse.urlsplit(self.start).scheme, other))
            pr["other_host"] = {"host": other, "status": fw.status, "location": fw.location, "error": fw.error}
        self.site["probes"] = pr

    # -- AI crawler matrix
    def ai_matrix(self) -> None:
        html_paths = [path_of(u) for u, p in self.pages.items() if p.get("is_html") and p.get("status") == 200]
        if not html_paths:
            html_paths = ["/"]
        start_path = path_of(self.start)
        rows = []
        baseline = self.pages.get(self.start, {})
        live_filter = set(t.lower() for t in (self.args.ua_bots.split(",") if self.args.ua_bots else []))
        for c in self.crawlers:
            row: Dict[str, Any] = {"token": c["token"], "operator": c["operator"], "purpose": c["purpose"]}
            if self.robots_unreachable:
                row["robots"] = "blocked (robots.txt unreachable)"
                row["blocked_paths"] = html_paths[:10]
                row["blocked_count"] = len(html_paths)
                row["named_group"] = False
                row["start_allowed"] = False
            elif self.robots is None:
                row["robots"] = "allowed (no robots.txt)"
                row["blocked_paths"] = []
                row["named_group"] = False
            else:
                blocked = [p for p in html_paths if not self.robots.allowed(c["token"], p)]
                row["named_group"] = self.robots.has_group_for(c["token"])
                row["start_allowed"] = self.robots.allowed(c["token"], start_path)
                row["blocked_paths"] = blocked[:10]
                row["blocked_count"] = len(blocked)
                if not blocked:
                    row["robots"] = "allowed"
                elif len(blocked) == len(html_paths):
                    row["robots"] = "blocked"
                else:
                    row["robots"] = "partly blocked (%d of %d pages)" % (len(blocked), len(html_paths))
            if self.args.ua_matrix and c.get("ua") and (not live_filter or c["token"].lower() in live_filter):
                f = self.client.get(self.start, ua=c["ua"])
                live = {"status": f.status, "bytes": len(f.body), "error": f.error}
                if f.status == 200 and looks_like_html(f):
                    body = f.body.decode("utf-8", "replace")
                    pp = PageParser()
                    try:
                        pp.feed(body)
                        pp.close()
                    except Exception:
                        pass
                    live["words"] = count_words(" ".join(pp.text))
                    live["challenge"] = bool(CHALLENGE_RE.search(body[:20000])) and live["words"] < 200
                row["live"] = live
            elif not c.get("ua"):
                row["live"] = {"status": None, "note": "robots.txt token only"}
            rows.append(row)
        self.site["ai_matrix"] = {"baseline": {"status": baseline.get("status"), "words": baseline.get("words"),
                                               "bytes": baseline.get("bytes")}, "rows": rows}

    # -- canonicals
    def check_canonicals(self) -> None:
        for url, p in self.pages.items():
            c = p.get("canonical")
            if not c:
                continue
            if c == url:
                p["canonical_status"] = p["status"]
                p["canonical_ok"] = p["status"] == 200
                continue
            target = self.pages.get(c)
            if target is None:
                if urllib.parse.urlsplit(c).netloc != self.netloc:
                    p["canonical_status"] = None
                    p["canonical_ok"] = None
                    p["canonical_note"] = "points at another host"
                    continue
                f = self.fetch_cached(c)
                status, loc = f.status, f.location
            else:
                status, loc = target.get("status"), target.get("location")
            p["canonical_status"] = status
            p["canonical_location"] = loc if status in REDIRECT_CODES else None
            p["canonical_ok"] = status == 200

    # -- expect-local
    def expect_local(self, root: str) -> None:
        missing, dupes, checked = [], [], 0
        live_dupes: List[str] = []
        # Same pattern as the documented cleanup (find -name "* [0-9]" -o -name "* [0-9].*"):
        # a space and ONE digit at the end of the name or before the extension. "report 2024.html"
        # is a real page; "index 2.html" is a sync conflict copy.
        sync_dupe = re.compile(r" [0-9](\.[^./]+)?$")
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d != "node_modules"]
            for d in list(dirnames):
                if sync_dupe.search(d):
                    dupes.append(os.path.relpath(os.path.join(dirpath, d), root).replace(os.sep, "/") + "/")
                    dirnames.remove(d)            # the cleanup removes the whole folder
            for name in filenames:
                rel = os.path.relpath(os.path.join(dirpath, name), root).replace(os.sep, "/")
                is_dupe = bool(sync_dupe.search(name))
                if is_dupe:
                    dupes.append(rel)
                if not name.lower().endswith((".html", ".htm")) or name.lower() in ("404.html", "200.html"):
                    continue
                if name.lower() == "index.html":
                    path = "/" + rel[: -len("index.html")]
                else:
                    path = "/" + rel
                url = normalize_url(self.origin + urllib.parse.quote(path))
                entry = self.pages.get(url)
                status = entry.get("status") if entry else self.fetch_cached(url).status
                checked += 1
                if is_dupe:
                    # Checked too: a duplicate that answers 200 means the stale copy shipped. One that
                    # does not is expected when the deploy step strips duplicates, so it is reported
                    # with the duplicates rather than as a missing page.
                    if status == 200:
                        live_dupes.append(rel)
                    continue
                if status != 200 and status not in REDIRECT_CODES:
                    missing.append({"file": rel, "url": url, "status": status})
        self.site["expect_local"] = {"root_name": os.path.basename(os.path.abspath(root)), "checked": checked,
                                     "missing": missing, "sync_duplicates": dupes, "live_duplicates": live_dupes}

    # -- findings
    def add(self, code: str, severity: str, title: str, fix: str, urls: Optional[List[str]] = None,
            evidence: str = "") -> None:
        self.findings.append({"code": code, "severity": severity, "title": title, "evidence": evidence,
                              "urls": (urls or [])[:25], "url_count": len(urls or []), "fix": fix})

    def build_findings(self) -> None:
        a = self.args
        pages = self.pages
        html200 = {u: p for u, p in pages.items() if p.get("is_html") and p.get("status") == 200}
        home = pages.get(self.start, {})
        sitemap_set = set(normalize_url(u) for u in self.site.get("sitemap", {}).get("urls", []))

        # --- rendering
        js_only, thin = [], []
        for u, p in html200.items():
            if p["words"] >= a.min_words:
                continue
            signals = []
            if p.get("empty_mount"):
                signals.append("empty #%s mount" % p["empty_mount"])
            if p.get("requires_js_text"):
                signals.append("'requires JavaScript' text")
            if p.get("bundler_template"):
                signals.append("single-file bundle template")
            if (p.get("script_srcs") and p["words"] < 20) or p.get("inline_script_bytes", 0) > p.get("bytes", 1) * 0.5:
                signals.append("script-driven page")
            (js_only if signals else thin).append((u, p, signals))
        if js_only:
            u, p, sig = js_only[0]
            self.add("JS_ONLY_CONTENT", "critical",
                     "%d page(s) show crawlers almost nothing without JavaScript" % len(js_only),
                     "Ship real HTML: render the content at build time (SSG/prerender) or inject a static "
                     "prerender block that the app replaces on mount (build_seo.mjs + inject_seo.py).",
                     [x[0] for x in js_only],
                     "%s: %d words without JS (%s). Text a crawler gets: \"%s\""
                     % (u, p["words"], ", ".join(sig), p.get("text_sample", "")))
        if thin:
            self.add("THIN_PAGE", "low", "%d page(s) have under %d words of text" % (len(thin), a.min_words),
                     "Fine for legal or utility pages; otherwise add real copy.", [x[0] for x in thin])

        def implicit_end(p: Dict[str, Any]) -> bool:
            return bool(p.get("head_end") and p["head_end"].get("how") == "implicit")
        broken_head = [(u, p) for u, p in html200.items() if implicit_end(p) and p.get("late_head_tags")]
        invalid_only = [(u, p) for u, p in html200.items() if implicit_end(p) and not p.get("late_head_tags")
                        and p["head_end"].get("explicit_close_later")]
        if invalid_only:
            u, p = invalid_only[0]
            spill = [x for x in invalid_only if x[1].get("head_spill_text")]
            self.add("HEAD_INVALID_ELEMENT", "medium" if spill else "low",
                     "An element that is not allowed in <head> ends it early on %d page(s)" % len(invalid_only),
                     "Nothing important is lost yet, but any tag added after that point will be. Move the element "
                     "(often a tracking <noscript><img>/<iframe> or a 'needs JavaScript' notice) to the start of <body>.",
                     [x[0] for x in invalid_only],
                     "%s: head closed by %s at line %s.%s" % (u, p["head_end"].get("by"), p["head_end"].get("line"),
                     (" Text that became body copy: \"%s\"" % p["head_spill_text"]) if p.get("head_spill_text") else ""))
        if broken_head:
            u, p = broken_head[0]
            he = p["head_end"]
            late = ", ".join(t["tag"] for t in p.get("late_head_tags", [])[:8]) or "none"
            self.add("HEAD_CLOSED_EARLY", "critical",
                     "<head> ends early on %d page(s); tags after that point are ignored" % len(broken_head),
                     "Keep only meta, link, title, style, script, base and noscript in <head>. A <noscript> in "
                     "<head> may hold only link/meta/style: move any <div> or text into a <noscript> in <body>. "
                     "inject_seo.py --fix-head-noscript does this.",
                     [x[0] for x in broken_head],
                     "%s: head closed by %s at line %s; head tags after it: %s.%s"
                     % (u, he.get("by"), he.get("line"), late,
                        (" Text that became body copy: \"%s\"" % p["head_spill_text"]) if p.get("head_spill_text") else ""))
        in_body = [(u, p) for u, p in html200.items() if p.get("late_head_tags") and (u, p) not in broken_head]
        if in_body:
            u, p = in_body[0]
            self.add("HEAD_TAGS_IN_BODY", "high", "Head tags placed in <body> on %d page(s)" % len(in_body),
                     "Move meta/link/title tags into <head>; Google only reads them there.",
                     [x[0] for x in in_body], "%s: %s" % (u, ", ".join(t["tag"] for t in p["late_head_tags"][:8])))
        hidden = [(u, p) for u, p in html200.items() if p.get("hidden_head") and "error" not in p["hidden_head"]]
        if hidden:
            u, p = hidden[0]
            self.add("HEAD_ONLY_IN_TEMPLATE", "critical",
                     "Head tags exist only inside a JSON template string on %d page(s)" % len(hidden),
                     "Repeat every crawler-facing tag (description, canonical, OG, lang, JSON-LD) in the outer "
                     "document: inject_seo.py --bundler does both layers.",
                     [x[0] for x in hidden], "%s: only inside the template: %s" % (u, ", ".join(sorted(p["hidden_head"]))))

        # --- weight
        over_crawler = [(u, p) for u, p in html200.items() if p["bytes"] > GOOGLE_CRAWLER_CAP]
        over_search = [(u, p) for u, p in html200.items() if GOOGLE_SEARCH_HTML_CAP < p["bytes"] <= GOOGLE_CRAWLER_CAP]
        heavy = [(u, p) for u, p in html200.items() if 1_000_000 < p["bytes"] <= GOOGLE_SEARCH_HTML_CAP]
        for group, sev, title in ((over_crawler, "critical", "HTML over 15 MB: every Google crawler truncates it"),
                                  (over_search, "critical", "HTML over 2 MB: Googlebot for Search reads only the first 2 MB"),
                                  (heavy, "medium", "HTML over 1 MB: heavy for crawlers and slow for visitors")):
            if group:
                u, p = max(group, key=lambda x: x[1]["bytes"])
                share = (100.0 * p["inline_images"]["bytes"] / p["bytes"]) if p["bytes"] else 0
                self.add("HTML_WEIGHT", sev, "%s (%d page(s))" % (title, len(group)),
                         "Move inline images to files, load libraries as separate cached files, precompile JSX. "
                         "Target well under 200 KB of HTML.",
                         [x[0] for x in group],
                         "%s: %s bytes uncompressed (%s on the wire, %s), %.0f%% inline data: images"
                         % (u, format(p["bytes"], ","), format(p["wire_bytes"], ","),
                            p.get("content_encoding") or "no compression", share))
        inline = [(u, p) for u, p in html200.items() if p["inline_images"]["bytes"] > a.max_inline_kb * 1024]
        if inline:
            u, p = max(inline, key=lambda x: x[1]["inline_images"]["bytes"])
            self.add("INLINE_IMAGES", "medium", "Inline base64 images bloat %d page(s)" % len(inline),
                     "Save images as files (e.g. /img/...) and reference them by URL; run check_images.py in the build.",
                     [x[0] for x in inline], "%s: %d data: images, %s bytes"
                     % (u, p["inline_images"]["count"], format(p["inline_images"]["bytes"], ",")))

        # --- indexing directives
        def noindex(p: Dict[str, Any]) -> bool:
            return "noindex" in (p.get("robots_meta", "") + " " + p.get("x_robots_tag", "")).lower()
        if home and noindex(home):
            self.add("NOINDEX", "critical", "The start page is marked noindex",
                     "Remove noindex from the robots meta tag / X-Robots-Tag header.", [self.start])
        conflict = [u for u, p in html200.items() if noindex(p) and u in sitemap_set and u != self.start]
        if conflict:
            self.add("NOINDEX_IN_SITEMAP", "high", "%d noindex page(s) are listed in the sitemap" % len(conflict),
                     "Either remove noindex or drop the URL from the sitemap.", conflict)

        # --- control files
        r = self.site.get("robots", {})
        if r.get("is_html") or any(x.get("is_html") for x in self.site.get("sitemap", {}).get("files", [])) \
                or self.site.get("llms", {}).get("is_html"):
            bad = [x["url"] for x in [r] + self.site["sitemap"]["files"] + [self.site.get("llms", {})] if x.get("is_html")]
            self.add("CONTROL_FILE_IS_HTML", "high", "A control file answers 200 with an HTML page",
                     "A catch-all SPA rewrite is serving index.html for it. Add the real file to the publish root "
                     "(real files win over rewrites) or narrow the rewrite.", bad)
        if r.get("unreachable"):
            self.add("ROBOTS_UNREACHABLE", "critical",
                     "robots.txt is unreachable (%s): crawlers treat the whole site as disallowed"
                     % (r.get("status") or r.get("error") or "no response"),
                     "Make /robots.txt answer 200 (or 404 if you have none). RFC 9309 and Google treat a server error "
                     "(Google: also 429) or a network failure on robots.txt as 'disallow everything'; Google stops "
                     "crawling the site unless it has a cached copy. Check the host, CDN rules and rate limits.",
                     [r.get("url")], r.get("redirects") or "%s -> %s" % (r.get("url"), r.get("status") or r.get("error")))
        elif self.robots is None and (r.get("status") in REDIRECT_CODES
                                      or (r.get("status") and 400 <= r["status"] < 500)):
            self.add("ROBOTS_MISSING", "medium", "No robots.txt",
                     "Publish robots.txt with a Sitemap: line (build_seo.mjs writes one). Without it every crawler "
                     "is allowed, but nothing points them at the sitemap.", [r.get("url")],
                     r.get("redirects", "") + (" (more than 5 redirects counts as missing)"
                                                if r.get("status") in REDIRECT_CODES else ""))
        if self.robots is not None:
            for token in ("Googlebot", "Bingbot"):
                if not self.robots.allowed(token, path_of(self.start)):
                    self.add("ROBOTS_BLOCKS_SEARCH", "critical", "robots.txt blocks %s from the start page" % token,
                             "Remove the Disallow that matches the start URL for this crawler.", [r.get("url")])
        sm = self.site.get("sitemap", {})
        if not sm.get("urls"):
            self.add("SITEMAP_MISSING", "high", "No usable sitemap",
                     "Publish /sitemap.xml listing every canonical 200 URL with <lastmod>, and reference it from "
                     "robots.txt. Submit it in Google Search Console and Bing Webmaster Tools.",
                     [x["url"] for x in sm.get("files", [])],
                     "; ".join("%s -> %s%s" % (x["url"], x.get("status"), (" (" + x["error"] + ")") if x.get("error") else "")
                               for x in sm.get("files", [])))
        else:
            bad_sm = [u for u in sm["urls"] if normalize_url(u) in pages and pages[normalize_url(u)].get("status") != 200]
            other_host = [u for u in sm["urls"] if urllib.parse.urlsplit(u).netloc.lower() != self.netloc]
            if bad_sm or other_host:
                self.add("SITEMAP_BAD_URLS", "medium", "Sitemap lists URLs that are not a final 200 on this host",
                         "List only the canonical URL that answers 200 without a redirect.", bad_sm + other_host,
                         ", ".join("%s -> %s" % (u, pages[normalize_url(u)].get("status")) for u in bad_sm[:5]))
            if not any(x.get("with_lastmod") for x in sm.get("files", [])):
                self.add("SITEMAP_NO_LASTMOD", "low", "Sitemap has no <lastmod> dates",
                         "Add <lastmod> from git or file dates (build_seo.mjs does this).",
                         [x["url"] for x in sm.get("files", [])])
            not_canon = [(u, pages[normalize_url(u)]["canonical"]) for u in sm["urls"]
                         if normalize_url(u) in html200 and pages[normalize_url(u)].get("canonical")
                         and normalize_url(pages[normalize_url(u)]["canonical"]) != normalize_url(u)]
            if not_canon:
                self.add("SITEMAP_NOT_CANONICAL", "medium",
                         "Sitemap lists %d URL(s) whose page names a different canonical" % len(not_canon),
                         "List the canonical URL itself. A sitemap entry and a canonical that disagree are two "
                         "conflicting signals, and the engine picks one for you.", [u for u, _ in not_canon],
                         "; ".join("%s declares %s" % (u, c) for u, c in not_canon[:5]))
            missing_sm = [u for u, p in html200.items() if u not in sitemap_set and (not p.get("canonical") or p["canonical"] == u)
                          and not noindex(p)]
            if missing_sm:
                self.add("NOT_IN_SITEMAP", "low", "%d crawlable page(s) are missing from the sitemap" % len(missing_sm),
                         "Add them, or mark them noindex if they should not be found.", missing_sm)
            def final(u):
                # follow redirects we already fetched, so a link to /a that 301s to /a/ still counts
                seen = set()
                while u in pages and pages[u].get("location") and u not in seen and len(seen) < 10:
                    seen.add(u)
                    u = normalize_url(pages[u]["location"])
                return u

            linked = set()
            for u, p in html200.items():
                for link in p.get("internal_links", []):
                    target = final(normalize_url(link))
                    if target != u:
                        linked.add(target)
                        if target in html200 and html200[target].get("canonical"):
                            linked.add(normalize_url(html200[target]["canonical"]))
            orphans = [u for u in html200 if u in sitemap_set and u != self.start and u not in linked
                       and normalize_url(html200[u].get("canonical") or u) not in linked]
            if orphans:
                self.add("ORPHAN_WITHOUT_JS", "medium",
                         "%d page(s) are reachable only through the sitemap (no plain <a href> to them)" % len(orphans),
                         "Link them from crawlable HTML (the prerender block, a footer, a blog index). Links that "
                         "exist only after JavaScript runs do not count.", orphans)
        ll = self.site.get("llms", {})
        if ll.get("status") != 200 or ll.get("is_html"):
            self.add("LLMS_MISSING", "low", "No llms.txt",
                     "Optional. llms.txt is a proposal (llmstxt.org) that no major engine has committed to reading, "
                     "but it is cheap and doubles as your canonical identity statement. build_seo.mjs writes one.",
                     [ll.get("url")])
        elif not ll.get("has_h1") or not ll.get("has_summary"):
            self.add("LLMS_FORMAT", "low", "llms.txt lacks an H1 title or a '>' summary line",
                     "Start with '# Name', then a '> one-paragraph summary', then '## Sections' of links.", [ll.get("url")])

        # --- structured data and entity
        if home.get("is_html") and not home.get("jsonld", {}).get("count"):
            self.add("NO_JSONLD_HOME", "high", "The start page has no JSON-LD",
                     "Add a JSON-LD @graph: WebSite, Person or Organization (alternateName, sameAs), ProfilePage, "
                     "ItemList of your work. build_seo.mjs generates it from site.json.", [self.start])
        bad_ld = [(u, p) for u, p in html200.items() if p.get("jsonld", {}).get("errors")]
        if bad_ld:
            u, p = bad_ld[0]
            self.add("JSONLD_INVALID", "high", "JSON-LD that does not parse on %d page(s)" % len(bad_ld),
                     "Generate JSON-LD with a serializer, never by string concatenation; escape '<' as \\u003c.",
                     [x[0] for x in bad_ld], "%s: %s" % (u, p["jsonld"]["errors"][0]))
        identities = [i for p in html200.values() for i in p.get("jsonld", {}).get("identity", [])]
        if html200 and not identities:
            self.add("NO_IDENTITY_SCHEMA", "high", "No Person or Organization in structured data on any page",
                     "Describe who runs the site once, with a stable @id, alternateName and sameAs links to your "
                     "profiles, and reference that @id from every other node.", [self.start])
        elif identities:
            thin_id = [i for i in identities if not i["sameAs"] or (len(self.entities) > 1 and not i["alternateName"])]
            if thin_id and len(thin_id) == len(identities):
                self.add("IDENTITY_SCHEMA_THIN", "medium", "Person/Organization markup lacks sameAs or alternateName",
                         "Add sameAs (profile URLs that link back) and alternateName (every name people search).",
                         [self.start], "e.g. %s: sameAs %d, alternateName %d"
                         % (thin_id[0]["name"], len(thin_id[0]["sameAs"]), len(thin_id[0]["alternateName"])))
        if self.entities and home.get("is_html"):
            primary = self.entities[0]
            ec = home.get("entities", {}).get(primary, {})
            if not ec.get("visible"):
                self.add("ENTITY_MISSING_HOME", "high",
                         "'%s' never appears in the start page's crawlable text" % primary,
                         "Add one plain identity sentence to static HTML and reuse it word for word in llms.txt, "
                         "profile bios and store listings.", [self.start],
                         "visible %d, title %d, JSON-LD %d, whole HTML source %d%s"
                         % (ec.get("visible", 0), ec.get("title", 0), ec.get("jsonld", 0), ec.get("raw", 0),
                            " (present only in scripts or attributes)" if ec.get("raw") and not ec.get("visible") else ""))
            none_pages = [u for u, p in html200.items()
                          if not any(v.get("visible") or v.get("title") for v in p.get("entities", {}).values())]
            if html200 and len(none_pages) * 2 > len(html200):
                self.add("ENTITY_SPARSE", "medium",
                         "%d of %d pages never name you" % (len(none_pages), len(html200)),
                         "Add a byline or footer line such as 'by <name> (<brand>) · <domain>' to every template.",
                         none_pages)

        # --- canonicals and duplicates
        no_canon = [u for u, p in html200.items() if not p.get("canonical") and not noindex(p)]
        if no_canon:
            sev = "medium" if self.start in no_canon else "low"
            self.add("CANONICAL_MISSING", sev, "%d page(s) have no canonical" % len(no_canon),
                     "Add <link rel=\"canonical\" href=\"<exact URL that answers 200>\"> in <head>.", no_canon)
        redir = [(u, p) for u, p in html200.items() if p.get("canonical_status") in REDIRECT_CODES]
        if redir:
            u, p = redir[0]
            self.add("CANONICAL_REDIRECTS", "medium", "%d canonical(s) point at a URL that redirects" % len(redir),
                     "A canonical must be the exact URL that answers 200 with no redirect (watch the trailing slash).",
                     [x[0] for x in redir], "%s declares %s, which answers %s -> %s"
                     % (u, p["canonical"], p["canonical_status"], p.get("canonical_location")))
        broken = [(u, p) for u, p in html200.items()
                  if p.get("canonical") and p.get("canonical_ok") is False and p.get("canonical_status") not in REDIRECT_CODES]
        if broken:
            u, p = broken[0]
            self.add("CANONICAL_BROKEN", "high", "%d canonical(s) point at an error or unreachable URL" % len(broken),
                     "Point the canonical at the live 200 URL.", [x[0] for x in broken],
                     "%s declares %s -> %s" % (u, p["canonical"], p.get("canonical_status")))
        rel = [u for u, p in html200.items() if p.get("canonical_raw") and not re.match(r"^https?://", p["canonical_raw"], re.I)]
        if rel:
            self.add("CANONICAL_RELATIVE", "low", "%d canonical(s) are relative URLs" % len(rel),
                     "Use absolute https URLs in canonicals and og:url.", rel)
        multi = [u for u, p in html200.items() if p.get("canonical_count", 0) > 1]
        if multi:
            self.add("CANONICAL_MULTIPLE", "medium", "%d page(s) declare more than one canonical" % len(multi),
                     "Keep exactly one; Google ignores conflicting canonicals. inject_seo.py removes duplicates.", multi)
        by_hash: Dict[str, List[str]] = {}
        for u, p in html200.items():
            by_hash.setdefault(p["sha1"], []).append(u)
        pr = self.site.get("probes", {})
        ix = pr.get("index_html", {})
        if ix.get("same_body_as_start") and not home.get("canonical"):
            by_hash.setdefault(home.get("sha1", ""), []).append(ix["url"])
        dups = []
        for urls in by_hash.values():
            urls = list(OrderedDict.fromkeys(urls))
            if len(urls) > 1:
                canons = set(pages[u].get("canonical") or u for u in urls if u in pages)
                if len(canons) > 1 or not canons & set(urls):
                    dups.append(urls)
        if dups:
            self.add("DUPLICATE_URLS", "medium", "%d page(s) answer 200 at more than one URL without a shared canonical" % len(dups),
                     "Pick one URL, give every copy that canonical, and 301 the others where the host allows.",
                     [u for g in dups for u in g], " | ".join(" = ".join(g) for g in dups[:3]))

        # --- basics
        def simple(code: str, sev: str, title: str, fix: str, pred) -> None:
            hit = [u for u, p in html200.items() if pred(u, p)]
            if hit:
                self.add(code, sev, title % len(hit), fix, hit)
        simple("TITLE_MISSING", "medium", "%d page(s) have no <title>", "Write a unique title per page.",
               lambda u, p: not p.get("title"))
        simple("TITLE_LENGTH", "low", "%d title(s) are under 10 or over 70 characters", "Aim for roughly 30 to 65 characters.",
               lambda u, p: p.get("title") and not (10 <= len(p["title"]) <= 70))
        simple("DESCRIPTION_MISSING", "low", "%d page(s) have no meta description",
               "Write one or two plain sentences; engines often use it as the snippet.", lambda u, p: not p.get("description"))
        simple("H1_MISSING", "low", "%d page(s) have no <h1> in raw HTML", "Give every page one visible h1.",
               lambda u, p: not p.get("h1"))
        simple("H1_MULTIPLE", "low", "%d page(s) have more than one <h1>", "Use one h1 and h2s below it.",
               lambda u, p: len(p.get("h1") or []) > 1)
        simple("LANG_MISSING", "low", "%d page(s) lack <html lang>", "Add lang=\"en\" (or yours) to <html>.",
               lambda u, p: not p.get("lang"))
        simple("VIEWPORT_MISSING", "medium", "%d page(s) have no viewport meta",
               "Add <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">; Google indexes the mobile view.",
               lambda u, p: not p.get("viewport"))
        if home.get("is_html") and not (home.get("og", {}).get("title") and home.get("og", {}).get("image")):
            self.add("OG_MISSING", "low", "The start page lacks og:title or og:image",
                     "Add Open Graph tags with an absolute 1200x630 image URL so links unfurl.", [self.start])
        simple("META_REFRESH", "low", "%d page(s) redirect with meta refresh", "Use a server-side 301 instead.",
               lambda u, p: bool(p.get("meta_refresh")))

        # --- links
        broken_links, redirect_links = {}, {}
        for u, p in html200.items():
            for link in p.get("internal_links", []):
                t = pages.get(link)
                if not t:
                    continue
                if t.get("status") in REDIRECT_CODES:
                    redirect_links.setdefault(link, u)
                elif t.get("status") is None or t.get("status", 0) >= 400:
                    broken_links.setdefault(link, u)
        if broken_links:
            self.add("BROKEN_INTERNAL_LINKS", "high", "%d internal link target(s) fail" % len(broken_links),
                     "Fix the links or add 301s for URLs that were printed elsewhere (store listings, PDFs).",
                     list(broken_links), "; ".join("%s (linked from %s) -> %s" % (k, v, pages[k].get("status") or pages[k].get("error"))
                                                   for k, v in list(broken_links.items())[:5]))
        if redirect_links:
            self.add("LINKS_TO_REDIRECTS", "low", "%d internal link(s) point at URLs that redirect" % len(redirect_links),
                     "Link to the final URL (usually the trailing-slash form).", list(redirect_links),
                     "; ".join("%s -> %s" % (k, pages[k].get("location")) for k in list(redirect_links)[:5]))
        errors = [u for u, p in pages.items() if p.get("error")]
        if errors:
            self.add("FETCH_ERRORS", "medium", "%d URL(s) could not be fetched" % len(errors),
                     "Check DNS, TLS and timeouts for these URLs.", errors,
                     "; ".join("%s: %s" % (u, pages[u]["error"]) for u in errors[:3]))

        # --- probes
        nf = pr.get("not_found", {})
        if nf.get("status") == 200:
            self.add("SOFT_404", "medium", "Unknown URLs answer 200 (soft 404)",
                     "Return a real 404 status for paths that do not exist; scope SPA rewrites to the app's own prefix.",
                     [self.origin + "/this-page-should-not-exist-*"])
        elif nf.get("looks_like_host_default"):
            self.add("DEFAULT_404_PAGE", "low", "The 404 page is the host's default",
                     "Add a branded 404.html with your name and links to the main pages.", [])
        h = pr.get("http")
        if h and h.get("status") == 200:
            self.add("HTTP_NOT_REDIRECTED", "medium", "Plain http answers 200 instead of redirecting to https",
                     "Force https at the host.", ["http://" + self.netloc + "/"])
        oh = pr.get("other_host")
        if oh and oh.get("status") == 200:
            self.add("HOST_DUPLICATE", "medium", "Both %s and %s answer 200" % (self.netloc, oh["host"]),
                     "301 one host to the other (path intact) so the site answers under exactly one name.",
                     ["https://" + oh["host"] + "/"])

        # --- AI matrix
        am = self.site.get("ai_matrix", {})
        base_status = am.get("baseline", {}).get("status")
        base_words = am.get("baseline", {}).get("words") or 0
        blocked_ans = [r["token"] for r in am.get("rows", []) if r.get("robots") == "blocked" and r["purpose"] in ("search", "answer")]
        if blocked_ans:
            self.add("AI_SEARCH_BLOCKED", "medium", "robots.txt blocks search/answer crawlers: %s" % ", ".join(blocked_ans),
                     "If you want to be cited in those products, allow them. Blocking training crawlers is a separate choice.",
                     [r.get("url")])
        blocked_train = [r["token"] for r in am.get("rows", []) if r.get("robots") == "blocked" and r["purpose"].startswith("training")]
        if blocked_train:
            self.add("AI_TRAINING_BLOCKED", "info", "robots.txt opts out of training crawlers: %s" % ", ".join(blocked_train),
                     "No action needed if intended. This does not affect search visibility.", [r.get("url")])
        live_blocked, live_diff = [], []
        for row in am.get("rows", []):
            lv = row.get("live") or {}
            st = lv.get("status")
            if st is None:
                continue
            if base_status == 200 and (st in (401, 403, 429, 503) or lv.get("challenge")):
                live_blocked.append("%s -> %s%s" % (row["token"], st, " (challenge page)" if lv.get("challenge") else ""))
            elif base_status == 200 and st == 200 and "words" in lv and base_words >= 50 \
                    and abs(lv["words"] - base_words) > max(50, 0.2 * base_words):
                live_diff.append("%s: %d words vs %d" % (row["token"], lv["words"], base_words))
        if live_blocked:
            self.add("BOT_UA_BLOCKED", "high", "The server or CDN refuses some crawler user agents",
                     "Check CDN/WAF bot settings (e.g. one-click 'block AI bots' toggles). A spoofed UA from your "
                     "machine is not the real crawler, so confirm in server logs before changing policy.",
                     [self.start], "; ".join(live_blocked))
        if live_diff:
            self.add("BOT_UA_DIFFERENT", "medium", "Crawler user agents get different content than a browser",
                     "Serve every agent the same HTML. Content shown only to bots is cloaking; content hidden from "
                     "bots is invisible to them.", [self.start], "; ".join(live_diff))

        # --- expect-local
        el = self.site.get("expect_local")
        if el:
            if el["missing"]:
                self.add("LOCAL_PAGE_MISSING", "high", "%d local page(s) are missing in production" % len(el["missing"]),
                         "The deploy step probably copies a hard-coded folder list. Publish the whole folder or add "
                         "the new folder, then re-run this check after every deploy.",
                         [m["url"] for m in el["missing"]],
                         "; ".join("%s -> %s" % (m["file"], m["status"]) for m in el["missing"][:5]))
            if el["sync_duplicates"]:
                live = el.get("live_duplicates", [])
                self.add("SYNC_DUPLICATES", "medium",
                         "%d file-sync duplicate(s) in the publish folder%s"
                         % (len(el["sync_duplicates"]), (", %d answering 200 in production" % len(live)) if live else ""),
                         "Delete 'name 2.ext' copies, ignore them in git and strip them in the build; a stale copy can ship.",
                         [], ", ".join("%s%s" % (d, " (live in production)" if d in live else "")
                                       for d in el["sync_duplicates"][:10]))

        sr = self.site.get("start_redirects")
        if sr:
            self.add("START_REDIRECTS", "info", "The start URL redirects; audited %s instead" % sr["to"],
                     "Nothing to fix if the redirect is intended (http to https, one host). Use the final URL in "
                     "canonicals, the sitemap, links and profiles so no signal goes through a redirect.",
                     [sr["from"]], sr["text"])

        self.findings.sort(key=lambda x: (SEV_RANK[x["severity"]], x["code"]))

    # -- baseline diff
    def diff_baseline(self, path: str) -> Dict[str, Any]:
        with open(path, encoding="utf-8") as fh:
            old = json.load(fh)
        old_pages = {p["url"]: p for p in old.get("pages", [])}
        changes = {"added": [], "removed": [], "status": [], "words": []}
        for u, p in self.pages.items():
            o = old_pages.get(u)
            if not o:
                changes["added"].append(u)
                continue
            if o.get("status") != p.get("status"):
                changes["status"].append({"url": u, "before": o.get("status"), "after": p.get("status")})
            ow, nw = o.get("words"), p.get("words")
            if ow is not None and nw is not None and ow != nw and abs(nw - ow) > max(10, 0.1 * max(ow, 1)):
                changes["words"].append({"url": u, "before": ow, "after": nw})
        changes["removed"] = [u for u in old_pages if u not in self.pages]
        key = lambda f: f["code"]  # noqa: E731
        old_codes = {key(f): f for f in old.get("findings", [])}
        new_codes = {key(f): f for f in self.findings}
        changes["resolved"] = [{"code": c, "title": f["title"]} for c, f in old_codes.items() if c not in new_codes]
        changes["new"] = [{"code": c, "title": f["title"]} for c, f in new_codes.items() if c not in old_codes]
        changes["baseline_generated"] = old.get("generated")
        return changes

    # -- run
    def run(self) -> Dict[str, Any]:
        a = self.args
        self.log("crawling %s (no JavaScript, UA: %s)" % (self.start, a.ua[:60]))
        ok = self.crawl()
        if not ok:
            return {}
        self.check_canonicals()
        if a.probes:
            self.probes()
        self.ai_matrix()
        if a.expect_local:
            self.expect_local(a.expect_local)
        self.build_findings()
        report = {
            "tool": "crawl_audit.py " + VERSION,
            "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "start": self.start,
            "user_agent": a.ua,
            "entities": self.entities,
            "limits": {"google_search_html_bytes": GOOGLE_SEARCH_HTML_CAP, "google_crawler_bytes": GOOGLE_CRAWLER_CAP},
            "requests": self.client.requests,
            "summary": self.summary(),
            "findings": self.findings,
            "site": self.site,
            "pages": list(self.pages.values()),
        }
        if a.baseline:
            report["baseline_diff"] = self.diff_baseline(a.baseline)
        return report

    def summary(self) -> Dict[str, Any]:
        pages = list(self.pages.values())
        return {
            "urls": len(pages),
            "html_200": sum(1 for p in pages if p.get("is_html") and p.get("status") == 200),
            "redirects": sum(1 for p in pages if p.get("status") in REDIRECT_CODES),
            "errors": sum(1 for p in pages if p.get("error") or (p.get("status") or 0) >= 400),
            "findings": {s: sum(1 for f in self.findings if f["severity"] == s) for s in SEVERITIES},
        }


def load_crawlers() -> List[Dict[str, Any]]:
    with open(os.path.join(HERE, "ai_crawlers.json"), encoding="utf-8") as fh:
        return json.load(fh)["crawlers"]


# --------------------------------------------------------------------------- Markdown

def md_escape(s: Any) -> str:
    return str(s if s is not None else "").replace("|", "\\|").replace("\n", " ")


def render_markdown(r: Dict[str, Any]) -> str:
    out: List[str] = []
    s = r["summary"]
    out.append("# Crawl audit: %s" % r["start"])
    out.append("")
    out.append("Generated %s by %s. %d URLs fetched (%d HTML pages answering 200, %d redirects, %d errors), "
               "no JavaScript executed, user agent `%s`."
               % (r["generated"], r["tool"], s["urls"], s["html_200"], s["redirects"], s["errors"], r["user_agent"]))
    out.append("")
    out.append("Findings: " + ", ".join("%d %s" % (n, k) for k, n in s["findings"].items() if n) if r["findings"] else "Findings: none.")
    out.append("")
    if r.get("baseline_diff"):
        d = r["baseline_diff"]
        out.append("## Changes since baseline (%s)" % d.get("baseline_generated"))
        out.append("")
        out.append("- Resolved: " + (", ".join("%s (%s)" % (x["code"], x["title"]) for x in d["resolved"]) or "none"))
        out.append("- New: " + (", ".join("%s (%s)" % (x["code"], x["title"]) for x in d["new"]) or "none"))
        for x in d["status"][:30]:
            out.append("- Status %s: %s -> %s" % (x["url"], x["before"], x["after"]))
        for x in d["words"][:30]:
            out.append("- Words %s: %s -> %s" % (x["url"], x["before"], x["after"]))
        if d["added"]:
            out.append("- New URLs: %d" % len(d["added"]))
        if d["removed"]:
            out.append("- URLs no longer found: %d" % len(d["removed"]))
        out.append("")
    out.append("## Findings (most severe first)")
    out.append("")
    if not r["findings"]:
        out.append("No findings.")
        out.append("")
    for i, f in enumerate(r["findings"], 1):
        out.append("### %d. [%s] %s" % (i, f["severity"], f["title"]))
        out.append("")
        out.append("Code `%s`. " % f["code"] + (("Evidence: " + f["evidence"]) if f["evidence"] else ""))
        out.append("")
        if f["urls"]:
            shown = ", ".join(f["urls"][:8])
            more = f["url_count"] - min(8, f["url_count"])
            out.append("URLs: " + shown + (" and %d more" % more if more > 0 else ""))
            out.append("")
        out.append("Fix: " + f["fix"])
        out.append("")
    site = r["site"]
    out.append("## Control files")
    out.append("")
    rb = site.get("robots", {})
    out.append("| File | Status | Notes |")
    out.append("|---|---|---|")
    out.append("| robots.txt | %s | %s |" % (rb.get("status"), md_escape(
        ("UNREACHABLE: crawlers treat the site as disallowed. " if rb.get("unreachable") else "")
        + ("via " + rb["redirects"] + ". " if rb.get("redirects") else "")
        + ("HTML page (catch-all rewrite)" if rb.get("is_html") else
           ("groups: %d, sitemaps: %d" % (len(rb.get("groups", [])), len(rb.get("sitemaps", []))) if rb.get("status") == 200 else rb.get("error") or "")))))
    for x in site.get("sitemap", {}).get("files", []):
        note = ("HTML page (catch-all rewrite)" if x.get("is_html") else
                x.get("error") or ("%s URLs, %s with lastmod, %s images" % (x.get("count"), x.get("with_lastmod"), x.get("images"))
                                   if x.get("status") == 200 else ""))
        out.append("| %s | %s | %s |" % (md_escape(x["url"]), x.get("status"), md_escape(
            ("via " + x["redirects"] + ". " if x.get("redirects") else "") + note)))
    ll = site.get("llms", {})
    out.append("| llms.txt | %s | %s |" % (ll.get("status"), md_escape(
        "HTML page (catch-all rewrite)" if ll.get("is_html") else
        ("%s bytes, H1 %s, summary %s, %s sections, %s links" % (ll.get("bytes"), ll.get("has_h1"), ll.get("has_summary"),
                                                              ll.get("sections"), ll.get("links")) if ll.get("status") == 200 else ""))))
    out.append("")
    pr = site.get("probes")
    if pr:
        bits = ["unknown path -> %s%s" % (pr.get("not_found", {}).get("status"),
                                          " (host default page)" if pr.get("not_found", {}).get("looks_like_host_default") else "")]
        if pr.get("index_html"):
            bits.append("/index.html -> %s%s" % (pr["index_html"]["status"],
                                                 " (same body as start)" if pr["index_html"]["same_body_as_start"] else ""))
        if pr.get("http"):
            bits.append("http -> %s %s" % (pr["http"].get("status"), pr["http"].get("location") or pr["http"].get("error") or ""))
        if pr.get("other_host"):
            oh = pr["other_host"]
            bits.append("%s -> %s %s" % (oh["host"], oh.get("status"), oh.get("location") or oh.get("error") or ""))
        out.append("Probes: " + "; ".join(b.strip() for b in bits) + ".")
        out.append("")
    am = site.get("ai_matrix", {})
    if am:
        out.append("## AI and search crawler matrix")
        out.append("")
        b = am.get("baseline", {})
        out.append("robots.txt rules evaluated per RFC 9309 against every crawled HTML page; live column is one fetch of "
                   "the start URL with that crawler's user agent (browser baseline: %s, %s words). A spoofed user agent "
                   "is not the real crawler: CDNs that verify by IP may treat the real one differently."
                   % (b.get("status"), b.get("words")))
        out.append("")
        out.append("| Token | Operator | Purpose | robots.txt | Named group | Live fetch |")
        out.append("|---|---|---|---|---|---|")
        for row in am.get("rows", []):
            lv = row.get("live") or {}
            if lv.get("note"):
                live = lv["note"]
            elif lv:
                live = "%s%s%s" % (lv.get("status") or lv.get("error"), (", %s words" % lv["words"]) if "words" in lv else "",
                                   ", challenge page" if lv.get("challenge") else "")
            else:
                live = "not run"
            out.append("| %s | %s | %s | %s | %s | %s |" % (row["token"], row["operator"], row["purpose"], md_escape(row.get("robots")),
                                                            "yes" if row.get("named_group") else "no", md_escape(live)))
        out.append("")
    if r.get("entities"):
        out.append("## Entity signals")
        out.append("")
        out.append("Counts per page: visible text without JS / title / JSON-LD / whole HTML source.")
        out.append("")
        out.append("| URL | " + " | ".join(md_escape(e) for e in r["entities"]) + " |")
        out.append("|---|" + "---|" * len(r["entities"]))
        for p in r["pages"]:
            if not (p.get("is_html") and p.get("status") == 200):
                continue
            cells = []
            for e in r["entities"]:
                c = p.get("entities", {}).get(e, {})
                cells.append("%d / %d / %d / %d" % (c.get("visible", 0), c.get("title", 0), c.get("jsonld", 0), c.get("raw", 0)))
            out.append("| %s | %s |" % (md_escape(p["url"]), " | ".join(cells)))
        ll = site.get("llms", {})
        if ll.get("entities"):
            out.append("| llms.txt | %s |" % " | ".join(str(ll["entities"].get(e, 0)) for e in r["entities"]))
        out.append("")
    out.append("## Pages")
    out.append("")
    out.append("| Status | URL | Title | Words (no JS) | JSON-LD | Canonical | Bytes | Notes |")
    out.append("|---|---|---|---|---|---|---|---|")
    for p in r["pages"][:500]:
        notes = []
        if p.get("status") in REDIRECT_CODES:
            notes.append("-> " + str(p.get("location")))
        if p.get("error"):
            notes.append(p["error"])
        if p.get("is_html") and p.get("status") == 200:
            if p.get("canonical") and p.get("canonical") != p["url"]:
                notes.append("canonical %s (%s)" % (p["canonical"], p.get("canonical_status") or p.get("canonical_note", "")))
            if p.get("head_end", {}) and p["head_end"].get("how") == "implicit" and p.get("late_head_tags"):
                notes.append("head ends at " + p["head_end"]["by"])
            if p.get("inline_images", {}).get("bytes"):
                notes.append("inline images %s B" % format(p["inline_images"]["bytes"], ","))
            if p.get("robots_meta"):
                notes.append("robots: " + p["robots_meta"])
        ok200 = p.get("is_html") and p.get("status") == 200
        canon = "" if not ok200 else ("self" if p.get("canonical") == p["url"] else ("other" if p.get("canonical") else "none"))
        jl = p.get("jsonld", {})
        out.append("| %s | %s | %s | %s | %s | %s | %s | %s |" % (
            p.get("status") or "ERR", md_escape(p["url"]), md_escape(p.get("title", ""))[:70],
            p.get("words", "") if p.get("is_html") else "",
            ("%d (%s)" % (jl.get("count", 0), ", ".join(jl.get("types", [])[:4]))) if jl.get("count") else ("0" if p.get("is_html") else ""),
            canon, format(p.get("bytes", 0), ","), md_escape("; ".join(notes))))
    out.append("")
    return "\n".join(out)


# --------------------------------------------------------------------------- CLI

def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Audit a site as a no-JavaScript crawler sees it.")
    ap.add_argument("start", help="start URL, e.g. https://example.com/")
    ap.add_argument("--out", default="crawl-audit", help="output directory for audit.json and audit.md")
    ap.add_argument("--entity", action="append", help="a name to count (repeatable; the first is the primary name)")
    ap.add_argument("--max-pages", type=int, default=300)
    ap.add_argument("--max-bytes", type=int, default=32_000_000, help="read at most this many bytes per response")
    ap.add_argument("--timeout", type=float, default=20.0)
    ap.add_argument("--delay", type=float, default=0.25, help="seconds between requests")
    ap.add_argument("--ua", default=DESKTOP_UA, help="user agent for the crawl (default: desktop Chrome)")
    ap.add_argument("--min-words", type=int, default=50, help="pages under this many words without JS are flagged")
    ap.add_argument("--max-inline-kb", type=int, default=100, help="flag pages with more inline data: image KB than this")
    ap.add_argument("--no-ua-matrix", dest="ua_matrix", action="store_false", help="skip live fetches with crawler UAs")
    ap.add_argument("--ua-bots", default="", help="comma-separated tokens to limit the live UA fetches to")
    ap.add_argument("--no-probes", dest="probes", action="store_false", help="skip soft-404, http, www and index.html probes")
    ap.add_argument("--expect-local", metavar="DIR", help="check every .html under DIR exists in production")
    ap.add_argument("--baseline", metavar="AUDIT_JSON", help="compare with an earlier audit.json")
    ap.add_argument("--fail-on", choices=SEVERITIES, help="exit 1 if a finding at or above this severity exists")
    ap.add_argument("--insecure", action="store_true", help="skip TLS verification (local self-signed certs)")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)

    # Everything that would stop the run exits 2, so exit 1 always means "--fail-on matched".
    def fail(msg: str) -> int:
        print("ERROR: %s" % msg, file=sys.stderr)
        return 2
    start = args.start.strip()
    if "://" not in start:
        start = "https://" + start
        print("note: no scheme in %r; auditing %s (pass http:// explicitly for a local server)" % (args.start, start),
              file=sys.stderr)
    sp = urllib.parse.urlsplit(start)
    if sp.scheme.lower() not in ("http", "https") or not sp.netloc:
        return fail("start URL must look like https://example.com/, got %r" % args.start)
    args.start = start
    if args.baseline:
        try:
            with open(args.baseline, encoding="utf-8") as fh:
                json.load(fh)
        except (OSError, ValueError) as e:
            return fail("--baseline %s is not a readable audit.json: %s" % (args.baseline, e))
    if args.expect_local and not os.path.isdir(args.expect_local):
        return fail("--expect-local %s is not a folder" % args.expect_local)
    try:
        os.makedirs(args.out, exist_ok=True)
    except OSError as e:
        return fail("cannot create --out %s: %s" % (args.out, e))

    audit = Audit(args)
    report = audit.run()
    if not report:
        if audit.fatal:
            return fail(audit.fatal)
        first = audit.pages.get(audit.start, {})
        return fail("could not fetch %s: %s" % (audit.start, first.get("error") or "no response"))
    jpath = os.path.join(args.out, "audit.json")
    mpath = os.path.join(args.out, "audit.md")
    try:
        with open(jpath, "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=1, ensure_ascii=False, default=list)
        with open(mpath, "w", encoding="utf-8") as fh:
            fh.write(render_markdown(report))
    except OSError as e:
        return fail("cannot write the report: %s" % e)
    s = report["summary"]
    print("%d URLs, %d HTML pages answering 200. Findings: %s" % (
        s["urls"], s["html_200"], ", ".join("%d %s" % (n, k) for k, n in s["findings"].items() if n) or "none"))
    for f in report["findings"]:
        if SEV_RANK[f["severity"]] <= SEV_RANK["medium"]:
            print("  [%s] %s: %s" % (f["severity"], f["code"], f["title"]))
    print("Wrote %s and %s" % (jpath, mpath))
    if args.fail_on and any(SEV_RANK[f["severity"]] <= SEV_RANK[args.fail_on] for f in report["findings"]):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
