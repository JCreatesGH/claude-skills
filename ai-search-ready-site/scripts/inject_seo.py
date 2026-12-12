#!/usr/bin/env python3
"""
inject_seo.py: put generated SEO blocks into an HTML page, idempotently.

Blocks are delimited by marker comments, so running it again replaces the
previous block instead of adding a second one:

  <!-- seo:begin ... -->        ...  <!-- seo:end -->          head tags + JSON-LD
  <!-- prerender:begin ... -->  ...  <!-- prerender:end -->    static markup in the app mount
  <!-- byline:begin ... -->     ...  <!-- byline:end -->       anything placed after the first </h1>

What it does to a page:
  * --head FILE        inserts/replaces the head block before </head>, and removes
                       tags OUTSIDE the block that the block also sets (description,
                       canonical, og:*, twitter:*, robots, author), so a page never
                       ends up with two canonicals.
  * --prerender FILE   inserts/replaces static markup inside the empty mount element
                       (default id="root"), or after --after "literal text", or at the
                       start of <body>. Refuses to overwrite a mount that already has
                       content it did not put there.
  * --after-h1 FILE    inserts/replaces a block right after the first </h1> (bylines).
  * --lang en          adds <html lang> when missing.
  * --meta FILE        meta.json from build_seo.mjs: replaces the <title> text.
  * --fix-head-noscript  splits a <noscript> in <head> so only link/meta/style stay
                       there and the rest (a <div>, text, an <img> pixel) moves to the
                       start of <body>. Otherwise a parser without JavaScript ends
                       <head> at that element and ignores every head tag after it.
  * --ensure-viewport  adds a standard viewport meta when the page has none.
  * --bundler          the page is a single-file bundle whose real document is a JSON
                       string in <script type="__bundler/template">. Applies the same
                       changes to that inner document, re-encodes it with "</" escaped
                       as "<\\/" so an inner </script> cannot end the outer tag early,
                       and ALSO applies --head and --prerender to the outer shell, which
                       is all a crawler without JavaScript ever parses.

Write with --out FILE or --in-place. --check exits 1 if the page would change
(use it in CI to catch a stale generated layer). Exit 2 means the run itself failed
(a missing page or fragment, unreadable meta.json, no </head>, a mount that already
has content), so CI can tell a broken run from a stale page.

Standard library only. Python 3.9+.

Usage:
  python3 inject_seo.py index.html --head seo/head.html --prerender seo/prerender.html \\
      --meta seo/meta.json --lang en --fix-head-noscript --in-place
  python3 inject_seo.py blog/post/index.html --head seo/posts/post.head.html \\
      --after-h1 seo/posts/post.byline.html --in-place
  python3 inject_seo.py site-standalone.html --bundler --head seo/head.html \\
      --prerender seo/prerender.html --after '<div id="__bundler_loading">' --out dist/index.html
"""
from __future__ import annotations

import argparse
import html as htmlmod
import json
import re
import sys
from html.parser import HTMLParser
from typing import Dict, List, Optional, Tuple


class InjectError(Exception):
    pass


# --------------------------------------------------------------------------- blocks

def block_name(block: str) -> Optional[str]:
    m = re.match(r"\s*<!--\s*([\w-]+):begin", block)
    return m.group(1) if m else None


def ensure_markers(block: str, name: str) -> str:
    """Wrap a fragment in name:begin/end markers unless it already has them."""
    b = block.strip()
    if block_name(b) == name and re.search(r"<!--\s*%s:end\s*-->\s*$" % re.escape(name), b):
        return b
    return "<!-- %s:begin (inserted by inject_seo.py) -->\n%s\n<!-- %s:end -->" % (name, b, name)


def find_block(doc: str, name: str) -> List[Tuple[int, int]]:
    rx = re.compile(r"<!--\s*%s:begin.*?<!--\s*%s:end\s*-->" % (re.escape(name), re.escape(name)), re.S)
    return [(m.start(), m.end()) for m in rx.finditer(doc)]


def replace_block(doc: str, name: str, block: str) -> Optional[str]:
    spans = find_block(doc, name)
    if not spans:
        return None
    if len(spans) > 1:
        raise InjectError("found %d %s blocks; expected one. Remove the extras by hand." % (len(spans), name))
    s, e = spans[0]
    return doc[:s] + block + doc[e:]


def head_span(doc: str) -> Tuple[int, int]:
    """(start of <head> content, index of </head>)."""
    m_open = re.search(r"<head\b[^>]*>", doc, re.I)
    m_close = re.search(r"</head\s*>", doc, re.I)
    if not m_close:
        raise InjectError("no </head> found")
    start = m_open.end() if m_open else 0
    return start, m_close.start()


def body_open_end(doc: str) -> int:
    m = re.search(r"<body\b[^>]*>", doc, re.I)
    if not m:
        raise InjectError("no <body> found")
    return m.end()


# --------------------------------------------------------------------------- tag keys (for dedupe)

class _TagScan(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: List[Tuple[str, Dict[str, str]]] = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, {k.lower(): (v or "") for k, v in attrs}))


def tag_key(tag: str, a: Dict[str, str]) -> Optional[str]:
    if tag == "meta":
        if a.get("name"):
            return "meta:name:" + a["name"].lower()
        if a.get("property"):
            return "meta:property:" + a["property"].lower()
    if tag == "link" and "canonical" in a.get("rel", "").lower().split():
        return "link:canonical"
    return None


def keys_in(fragment: str) -> set:
    sc = _TagScan()
    sc.feed(fragment)
    return {k for k in (tag_key(t, a) for t, a in sc.tags) if k}


def dedupe_head(doc: str, block: str, name: str = "seo") -> Tuple[str, List[str]]:
    """Remove meta/link tags in <head>, outside the named block, that the block also sets."""
    keys = keys_in(block)
    if not keys:
        return doc, []
    hs, he = head_span(doc)
    head = doc[hs:he]
    protected = find_block(head, name)
    removed: List[str] = []

    def repl(m: "re.Match[str]") -> str:
        if any(s <= m.start() < e for s, e in protected):
            return m.group(0)
        sc = _TagScan()
        sc.feed(m.group(0))
        if sc.tags:
            k = tag_key(*sc.tags[0])
            if k in keys:
                removed.append(m.group(0).strip())
                return ""
        return m.group(0)

    new_head = re.sub(r"[ \t]*<(?:meta|link)\b[^>]*>[ \t]*\n?", repl, head, flags=re.I)
    return doc[:hs] + new_head + doc[he:], removed


def rename_markers(block: str, old: str, new: str) -> str:
    return re.sub(r"<!--(\s*)%s:(begin|end)" % re.escape(old), lambda m: "<!--%s%s:%s" % (m.group(1), new, m.group(2)), block)


# --------------------------------------------------------------------------- individual edits

def inject_head(doc: str, head_block: str, name: str = "seo") -> Tuple[str, List[str]]:
    block = ensure_markers(rename_markers(head_block.strip(), "seo", name), name)
    doc, removed = dedupe_head(doc, block, name)
    replaced = replace_block(doc, name, block)
    if replaced is not None:
        return replaced, removed
    _, he = head_span(doc)
    return doc[:he] + block + "\n" + doc[he:], removed


# Skipped while matching tags: a "<div" inside a comment, script or style is not markup.
_OPAQUE_RX = r"<!--.*?-->|<script\b[^>]*>.*?</script\s*>|<style\b[^>]*>.*?</style\s*>"


def find_element(doc: str, elem_id: str) -> Optional[Tuple[int, int, int, int]]:
    """Find the element with id=elem_id. Returns (open_start, content_start, content_end, close_end).

    Counts nested open and close tags of the same name, so a mount holding
    <div class="spinner"><span>..</span></div> ends at its own </div>, not the first one.
    """
    open_rx = re.compile(r"<([a-zA-Z][\w-]*)(?=[\s>/])[^>]*?[\s\"']id\s*=\s*([\"']?)%s\2(?=[\s>/])[^>]*>"
                         % re.escape(elem_id), re.I)
    m = open_rx.search(doc)
    if not m:
        return None
    tag = m.group(1)
    if m.group(0).endswith("/>"):
        return (m.start(), m.end(), m.end(), m.end())
    scan = re.compile(r"(%s)|<(/?)%s(?=[\s>/])[^>]*>" % (_OPAQUE_RX, re.escape(tag)), re.I | re.S)
    depth = 1
    for t in scan.finditer(doc, m.end()):
        if t.group(1):
            continue
        if t.group(2):
            depth -= 1
            if depth == 0:
                return (m.start(), m.end(), t.start(), t.end())
        elif not t.group(0).endswith("/>"):
            depth += 1
    raise InjectError("<%s id=%r> has no matching </%s>" % (tag, elem_id, tag))


def inject_prerender(doc: str, prerender: str, mount: Optional[str], after: Optional[str],
                     force: bool = False, name: str = "prerender") -> str:
    block = ensure_markers(rename_markers(prerender.strip(), "prerender", name), name)
    replaced = replace_block(doc, name, block)
    if replaced is not None:
        return replaced
    if after:
        i = doc.find(after)
        if i < 0:
            raise InjectError("--after text not found: %r" % after)
        pos = i + len(after)
        lone_open = re.match(r"<([a-zA-Z][\w-]*)\b[^>]*>$", after.strip())
        if lone_open:
            # an opening tag such as <div id="loader">: insert after that element closes
            close = re.compile(r"</%s\s*>" % re.escape(lone_open.group(1)), re.I).search(doc, pos)
            if close:
                pos = close.end()
        return doc[:pos] + "\n" + block + doc[pos:]
    if mount:
        el = find_element(doc, mount)
        if not el:
            raise InjectError("no element with id=%r found (use --mount or --after)" % mount)
        _, cs, ce, _ = el
        if doc[cs:ce].strip() and not force:
            raise InjectError("#%s already has content; refusing to overwrite it (use --force-mount)" % mount)
        return doc[:cs] + "\n" + block + "\n" + doc[ce:]
    pos = body_open_end(doc)
    return doc[:pos] + "\n" + block + doc[pos:]


def inject_after_h1(doc: str, fragment: str) -> str:
    name = block_name(fragment.strip()) or "byline"
    block = ensure_markers(fragment, name)
    replaced = replace_block(doc, name, block)
    if replaced is not None:
        return replaced
    m = re.search(r"</h1\s*>", doc, re.I)
    if not m:
        raise InjectError("no </h1> found for --after-h1")
    return doc[:m.end()] + "\n" + block + doc[m.end():]


def ensure_lang(doc: str, lang: str) -> str:
    return re.sub(r"<html\b(?![^>]*\blang=)", '<html lang="%s"' % htmlmod.escape(lang, quote=True), doc, count=1, flags=re.I)


def ensure_viewport(doc: str) -> str:
    hs, he = head_span(doc)
    if re.search(r"<meta\b[^>]*name=[\"']?viewport", doc[hs:he], re.I):
        return doc
    tag = '\n<meta name="viewport" content="width=device-width, initial-scale=1">'
    m = re.search(r"<meta\b[^>]*charset[^>]*>", doc[hs:he], re.I)
    pos = hs + (m.end() if m else 0)
    return doc[:pos] + tag + doc[pos:]


def set_title(doc: str, title: str) -> str:
    esc = htmlmod.escape(title, quote=False)
    hs, he = head_span(doc)
    head = doc[hs:he]
    new_head, n = re.subn(r"(<title\b[^>]*>).*?(</title\s*>)", lambda m: m.group(1) + esc + m.group(2), head,
                          count=1, flags=re.S | re.I)
    if n == 0:
        new_head = "\n<title>%s</title>" % esc + head
    return doc[:hs] + new_head + doc[he:]


NOSCRIPT_HEAD_OK = re.compile(r"<(?:style)\b[^>]*>.*?</style\s*>|<(?:link|meta)\b[^>]*>", re.S | re.I)


def fix_head_noscript(doc: str) -> Tuple[str, int]:
    """Keep link/meta/style inside head <noscript>; move everything else to the start of <body>."""
    hs, he = head_span(doc)
    head = doc[hs:he]
    moved: List[str] = []

    def repl(m: "re.Match[str]") -> str:
        inner = m.group(2)
        keep = "".join(NOSCRIPT_HEAD_OK.findall(inner))
        rest = NOSCRIPT_HEAD_OK.sub("", inner)
        if not rest.strip():
            return m.group(0)
        moved.append("<noscript%s>%s</noscript>" % (m.group(1), rest.strip()))
        return "<noscript%s>%s</noscript>" % (m.group(1), keep) if keep.strip() else ""

    new_head = re.sub(r"<noscript\b([^>]*)>(.*?)</noscript\s*>", repl, head, flags=re.S | re.I)
    if not moved:
        return doc, 0
    doc = doc[:hs] + new_head + doc[he:]
    pos = body_open_end(doc)
    tail = doc[pos:]
    # idempotent: do not add a moved block twice
    to_add = [b for b in moved if b not in tail]
    if to_add:
        doc = doc[:pos] + "\n" + "\n".join(to_add) + doc[pos:]
    return doc, len(moved)


# --------------------------------------------------------------------------- whole-page operations

def apply(doc: str, opts: argparse.Namespace, frags: Dict[str, str], report: List[str],
          where: str = "page") -> str:
    """where: 'page' (ordinary page), 'inner' (bundle template) or 'outer' (bundle shell)."""
    tag = "" if where == "page" else " (%s)" % where
    suffix = "-outer" if where == "outer" else ""
    if opts.lang:
        doc = ensure_lang(doc, opts.lang)
    if opts.fix_head_noscript:
        doc, n = fix_head_noscript(doc)
        if n:
            report.append("moved %d <noscript> block(s) out of <head>%s" % (n, tag))
    if opts.ensure_viewport:
        doc = ensure_viewport(doc)
    if frags.get("title"):
        doc = set_title(doc, frags["title"])
    if frags.get("head"):
        doc, removed = inject_head(doc, frags["head"], "seo" + suffix)
        if removed:
            report.append("removed %d duplicate head tag(s)%s: %s" % (len(removed), tag, "; ".join(r[:80] for r in removed[:6])))
    if frags.get("prerender"):
        if where == "outer":
            doc = inject_prerender(doc, frags["prerender"], None, opts.after, opts.force_mount, "prerender-outer")
        elif where == "inner":
            doc = inject_prerender(doc, frags["prerender"], opts.mount, None, opts.force_mount)
        else:
            doc = inject_prerender(doc, frags["prerender"], None if opts.after else opts.mount, opts.after, opts.force_mount)
    if frags.get("after_h1") and where != "outer":
        doc = inject_after_h1(doc, frags["after_h1"])
    return doc


BUNDLER_RX = re.compile(r'(<script type="__bundler/template">)(.*?)(</script>)', re.S)


def process(doc: str, opts: argparse.Namespace, frags: Dict[str, str]) -> Tuple[str, List[str]]:
    report: List[str] = []
    if not opts.bundler:
        return apply(doc, opts, frags, report), report
    m = BUNDLER_RX.search(doc)
    if not m:
        raise InjectError('--bundler: no <script type="__bundler/template"> found')
    try:
        inner = json.loads(m.group(2))
    except ValueError as e:
        raise InjectError("--bundler: template is not valid JSON: %s" % e)
    if not isinstance(inner, str):
        raise InjectError("--bundler: template JSON is not a string")
    new_inner = apply(inner, opts, frags, report, where="inner")
    if new_inner != inner:
        # Re-encode in the same style as the original (ASCII-escaped or not, same surrounding
        # whitespace) so a change to one block does not rewrite every byte of the template.
        # "</" must become "<\/": a literal </script> inside the JSON would end the outer tag.
        orig = m.group(2)
        lead = orig[:len(orig) - len(orig.lstrip())]
        trail = orig[len(orig.rstrip()):]
        ascii_only = all(ord(c) < 128 for c in orig)
        encoded = lead + json.dumps(new_inner, ensure_ascii=ascii_only).replace("</", "<\\/") + trail
        doc = doc[:m.start(2)] + encoded + doc[m.end(2):]
    # The outer shell: what a crawler without JavaScript actually parses.
    doc = apply(doc, opts, frags, report, where="outer")
    return doc, report


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Inject generated SEO blocks into an HTML page between marker comments.")
    ap.add_argument("page")
    ap.add_argument("--head", help="head fragment (seo:begin/end)")
    ap.add_argument("--prerender", help="static markup fragment (prerender:begin/end)")
    ap.add_argument("--after-h1", help="fragment to place after the first </h1> (e.g. a byline)")
    ap.add_argument("--meta", help="meta.json with a 'title' to set")
    ap.add_argument("--mount", default="root", help="id of the app mount element (default: root)")
    ap.add_argument("--after", help="insert the prerender after this literal text instead of inside the mount")
    ap.add_argument("--force-mount", action="store_true", help="replace existing content inside the mount")
    ap.add_argument("--lang", help="add <html lang> when missing")
    ap.add_argument("--fix-head-noscript", action="store_true")
    ap.add_argument("--ensure-viewport", action="store_true")
    ap.add_argument("--bundler", action="store_true", help="single-file bundle with a __bundler/template")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--out", help="write the result here")
    g.add_argument("--in-place", action="store_true", help="overwrite the page")
    g.add_argument("--check", action="store_true", help="exit 1 if the page would change; write nothing")
    opts = ap.parse_args(argv)

    # Exit 2 for anything that stops the run, so --check's exit 1 always means "would change".
    frags: Dict[str, str] = {}
    try:
        with open(opts.page, encoding="utf-8") as fh:
            doc = fh.read()
        for key, path in (("head", opts.head), ("prerender", opts.prerender), ("after_h1", opts.after_h1)):
            if path:
                with open(path, encoding="utf-8") as fh:
                    frags[key] = fh.read()
        if opts.meta:
            with open(opts.meta, encoding="utf-8") as fh:
                meta = json.load(fh)
            if not isinstance(meta, dict):
                raise ValueError("%s: expected a JSON object with a \"title\"" % opts.meta)
            if meta.get("title"):
                frags["title"] = meta["title"]
    except (OSError, ValueError) as e:
        print("ERROR: %s" % e, file=sys.stderr)
        return 2
    try:
        new, report = process(doc, opts, frags)
    except InjectError as e:
        print("ERROR: %s" % e, file=sys.stderr)
        return 2
    for line in report:
        print(line)
    changed = new != doc
    if opts.check:
        print("would change" if changed else "up to date")
        return 1 if changed else 0
    if opts.in_place or opts.out:
        target = opts.page if opts.in_place else opts.out
        try:
            with open(target, "w", encoding="utf-8") as fh:
                fh.write(new)
        except OSError as e:
            print("ERROR: %s" % e, file=sys.stderr)
            return 2
        print("%s %s (%s bytes)" % ("wrote" if changed or opts.out else "unchanged", target, format(len(new.encode("utf-8")), ",")))
    else:
        sys.stdout.write(new)
    return 0


if __name__ == "__main__":
    sys.exit(main())
