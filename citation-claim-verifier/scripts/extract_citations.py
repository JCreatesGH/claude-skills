#!/usr/bin/env python3
"""Extract every citation, the sentence that makes it, and the reference-list entries from .md, .txt and .docx files.

  extract_citations.py DOC [DOC ...] --out WORK/citations.json [--paren-numbers]

Body-text citation styles recognized:
  numbered        [1]  [1, 3]  [2-5]  <sup>1,2</sup>  ^1^  Unicode superscripts  .docx superscript runs
                  (1, 2) only with --paren-numbers, because "(1, 2)" is too often not a citation
  author-year     (Smith, 2020)  (Smith et al., 2020a; Lee & Park 2019)  Smith et al. (2020)
  identifiers     PMID 12345678  [PMID:12345678]  doi:10.1000/xyz  https://doi.org/10.1000/xyz
                  PMC1234567  NCT01234567  pubmed.ncbi.nlm.nih.gov/12345678
  notes           Markdown footnotes [^1] and Word footnotes / endnotes
  fields          Zotero and Mendeley citation fields in .docx (their embedded DOI/PMID/title is used)
The reference list is the section under a heading such as References, Bibliography, Works Cited or Literature Cited.
Output: one JSON file with documents, reference entries (with parsed author/year/title/journal/identifiers),
citation uses (each with document, location, citing sentence and paragraph) and linkage problems.
No network access. Python 3.9+, standard library only.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import zipfile
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from scholarly import VERSION, normalize_doi, norm, strip_accents  # noqa: E402

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
UPPER = "A-ZÀ-ÖØ-ÞĀ-Ž"
REF_HEADINGS = {"references", "reference list", "bibliography", "works cited", "literature cited", "cited literature",
                "sources", "citations", "references and notes", "notes and references", "literature", "endnotes"}
SECTION_WORDS = REF_HEADINGS | {"abstract", "introduction", "background", "methods", "materials and methods", "results",
                                "discussion", "conclusion", "conclusions", "acknowledgments", "acknowledgements", "appendix",
                                "funding", "limitations", "summary", "key points", "supplementary material", "notes"}
UNITS = {"m", "cm", "mm", "km", "kg", "g", "mg", "s", "ms", "h", "min", "l", "ml", "dl", "mol", "mmol", "in", "ft",
         "yd", "x", "e", "n", "r", "p"}
SUP_MAP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻", "0123456789-")
TOKEN_RE = re.compile(r"⟦csl(\d+)⟧")

# ------------------------------------------------------------------------------------------- patterns

NUM_LIST = r"\d{1,4}(?:\s*[-–\u2014]\s*\d{1,4})?(?:\s*[,;]\s*\d{1,4}(?:\s*[-–\u2014]\s*\d{1,4})?)*"
BRACKET_NUM = re.compile(r"\[(" + NUM_LIST + r")\](?![(:])")
PAREN_NUM = re.compile(r"\((" + NUM_LIST + r")\)")
NOTE_REF = re.compile(r"\[\^([^\]\s]+)\](?!:)")
PMID_RE = re.compile(r"\bPMIDs?\s*:?\s*(\d{1,9}(?:\s*(?:,|;|and)\s*(?:PMID\s*:?\s*)?\d{1,9})*)", re.I)
PUBMED_URL = re.compile(r"pubmed\.ncbi\.nlm\.nih\.gov/(\d{1,9})", re.I)
DOI_RE = re.compile(r"(?:\bdoi:\s*|https?://(?:dx\.)?doi\.org/)?\b(10\.\d{4,9}/[^\s\"<>\]]+)", re.I)
PMCID_RE = re.compile(r"\b(PMC\d{4,9})\b")
NCT_RE = re.compile(r"\b(NCT\d{8})\b")
URL_RE = re.compile(r"https?://[^\s<>\")\]]+")

PARTICLE = r"(?:(?:van|von|de|der|den|du|da|di|del|della|la|le|dos|das|ter|ten|el|al)\s+)*"
NAME = PARTICLE + r"[" + UPPER + r"][\w'’\-]+(?:[\s-][" + UPPER + r"][\w'’\-]+)?"
YEAR = r"(?:1[5-9]\d{2}|20\d{2})[a-z]?"
GROUP_NAME = PARTICLE + r"[" + UPPER + r"][\w'\u2019\-]+(?:[\s-][" + UPPER + r"][\w'\u2019\-]+){0,4}"  # "Open Science Collaboration"
NAMES = GROUP_NAME + r"(?:\s*(?:,|and|&)\s*" + NAME + r")*(?:,?\s+et\s+al\.?)?"
AY_PART = re.compile(r"^(?:(?:see also|see|e\.g\.,?|eg,?|cf\.|for example,?|reviewed in|but see)\s+)?(?P<names>" + NAMES +
                     r")(?:['’]s)?\s*,?\s+(?P<years>" + YEAR + r"(?:\s*,\s*" + YEAR + r")*)(?:\s*,\s*(?:p|pp)\.?\s*[\d\-–]+)?\s*$")
AY_NARRATIVE = re.compile(r"(?P<names>" + NAME + r"(?:\s+(?:and|&)\s+" + NAME + r")?(?:\s+et\s+al\.?)?)(?:['’]s)?\s+\((?P<years>" +
                          YEAR + r"(?:\s*[,;]\s*" + YEAR + r")*)\)")
NARRATIVE_STOP = {"in", "the", "since", "from", "during", "until", "before", "after", "by", "as", "table", "figure", "fig",
                  "appendix", "section", "model", "version", "year", "years", "phase", "stage", "study", "trial", "cohort",
                  "january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
                  "november", "december", "spring", "summer", "autumn", "fall", "winter"}

ABBREV = {"al", "eg", "e.g", "ie", "i.e", "vs", "fig", "figs", "ref", "refs", "no", "nos", "approx", "cf", "dr", "mr", "mrs",
          "ms", "prof", "st", "jr", "sr", "inc", "ltd", "co", "eq", "eqs", "vol", "pp", "p", "ch", "sec", "suppl", "jan", "feb",
          "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec", "u.s", "u.k", "et", "ca", "resp"}
TRAIL = r"(?:\s*(?:\[\d[\d,;\s\-–\u2014]*\]|\[\^[^\]\s]+\]|⟦csl\d+⟧))*"
BOUNDARY = re.compile(r"([.!?])([\"'”’)\]]*)(" + TRAIL + r")\s+")
HARD_BREAK = re.compile(r"\n(?=\s*(?:[-*+•]\s|\d{1,3}[.)]\s|\n))|\n\s*\n")


# ------------------------------------------------------------------------------------------- helpers


def expand_numbers(s):
    out = []
    for part in re.split(r"\s*[,;]\s*", s.strip()):
        m = re.fullmatch(r"(\d+)\s*[-–\u2014]\s*(\d+)", part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if a <= b and b - a <= 200:
                out.extend(range(a, b + 1))
            else:
                out.extend([a, b])
        elif part.isdigit():
            out.append(int(part))
    return out


def heading_name(text):
    t = re.sub(r"^[\s#*_]+|[\s*_:.]+$", "", text or "")
    t = re.sub(r"^(?:\d+(?:\.\d+)*\.?|[IVX]+\.)\s+", "", t)
    return t.strip().lower()


def looks_like_heading(line):
    """Plain-text heading heuristic: a short line that is a known section name, or a short ALL-CAPS line."""
    s = line.strip()
    if not s or len(s) > 70 or "\n" in s:
        return False
    name = heading_name(s)
    if name in SECTION_WORDS:
        return True
    letters = re.sub(r"[^A-Za-z]", "", s)
    return len(letters) >= 4 and letters.isupper() and len(s.split()) <= 8 and not s.endswith((".", ","))


def is_unit_context(before):
    """True when a superscript number right after `before` is more likely an exponent or unit power than a citation:
    after a number (10<sup>3</sup>) or a short unit (m<sup>2</sup>). A four-digit year is not an exponent base, so
    'updated in 2021<sup>3</sup>' stays a citation."""
    b = before.rstrip()
    if not b:
        return True
    if b[-1].isdigit():
        return not re.search(r"(?<![\d.,])(?:1[5-9]\d{2}|20\d{2})$", b)
    m = re.search(r"([A-Za-z]+)$", b)
    return bool(m and (m.group(1).lower() in UNITS and (len(m.group(1)) <= 3)))


def _last_token(before):
    m = re.search(r"(\S{1,20})\s*$", before or "")
    return m.group(1) if m else ""


def superscripts_to_brackets(text, skipped=None):
    """'<sup>1,2</sup>', '^1-3^' and Unicode superscript digits become '[1,2]' when they look like citations.
    Numeric superscripts kept as exponents are appended to `skipped` as (number, preceding token)."""
    def repl(m, inner):
        inner_n = inner.translate(SUP_MAP)
        if re.fullmatch(r"\s*" + NUM_LIST + r"\s*", inner_n):
            if not is_unit_context(text[:m.start()]):
                return "[" + inner_n.strip() + "]"
            if skipped is not None:
                skipped.append((inner_n.strip(), _last_token(text[:m.start()])))
        return m.group(0)

    text = re.sub(r"<sup>([^<]{1,40})</sup>", lambda m: repl(m, m.group(1)), text, flags=re.I)
    text = re.sub(r"\^([0-9,\-–\s]{1,40})\^", lambda m: repl(m, m.group(1)), text)
    sup = "[⁰¹²³⁴-⁹]"
    text = re.sub(sup + r"+(?:[,⁻\-–]" + sup + r"+)*", lambda m: repl(m, m.group(0)), text)
    return text


def sentence_spans(text):
    spans = []
    seg_start = 0
    segments = []
    for m in HARD_BREAK.finditer(text):
        segments.append((seg_start, m.start()))
        seg_start = m.end()
    segments.append((seg_start, len(text)))
    for a, b in segments:
        start = a
        for m in BOUNDARY.finditer(text, a, b):
            punct = m.start(1)
            wm = re.search(r"([\w.]+)$", text[start:punct])
            word = wm.group(1) if wm else ""
            nxt = text[m.end():m.end() + 1]
            if m.group(1) == "." and (word.lower().rstrip(".") in ABBREV or (len(word) == 1 and word.isupper())
                                       or re.fullmatch(r"(?:[A-Za-z]\.)+[A-Za-z]", word)):
                continue
            if nxt and nxt.islower():
                continue
            spans.append((start, m.end(3)))
            start = m.end()
        if start < b:
            spans.append((start, b))
    return [(s, e) for s, e in spans if text[s:e].strip()] or [(0, len(text))]


def restore(text, displays):
    return TOKEN_RE.sub(lambda m: displays.get(m.group(0), ""), text)


def clean_ws(s):
    return re.sub(r"\s+", " ", s or "").strip()


# ------------------------------------------------------------------------------------------- reference parsing

# AMA/Vancouver: the publication year sits right before ';volume', optionally with a month and day ("2020 Dec 19;").
AMA_YEAR_RE = re.compile(r"\b(1[5-9]\d{2}|20\d{2})([a-z])?(?=(?:\s+[A-Z][a-z]{2}(?:\s+\d{1,2})?)?\s*;\s*\S)")
# Any year followed by punctuation, a month, or the end; not a year that ends a range ("1990-2019") or a page (":2005").
YEAR_RE = re.compile(r"(?<![-\u2013\u2014:/])\b(1[5-9]\d{2}|20\d{2})([a-z])?(?=\s*[;:.,(]|\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\b|\s*$)")


def _fallback_year(core):
    """Without an AMA ';volume' anchor: a year straight after the author list (", 2012.", Harvard/Elsevier and IEEE
    styles) wins; otherwise the last candidate, because titles come before the year in Vancouver-like entries."""
    cands = list(YEAR_RE.finditer(core))
    if not cands:
        return None
    if core[:cands[0].start()].rstrip().endswith(","):
        return cands[0]
    return cands[-1]


LABEL_RE = re.compile(r"^\s*(?:\[(\d{1,4})\]\s*|\((\d{1,4})\)\s+|(\d{1,4})[.)]\s+|(\d{1,4})\s+(?=[" + UPPER + r"])|[-*+•]\s+)")


def find_ids(text):
    ids = {}
    m = PMID_RE.search(text) or PUBMED_URL.search(text)
    if m:
        ids["pmid"] = re.findall(r"\d{1,9}", m.group(1))[0]
    m = DOI_RE.search(text)
    if m:
        d = normalize_doi(m.group(1))
        if d:
            ids["doi"] = d
    m = PMCID_RE.search(text)
    if m:
        ids["pmcid"] = m.group(1).upper()
    m = NCT_RE.search(text)
    if m:
        ids["nct"] = m.group(1).upper()
    return ids


def first_author(core):
    s = core.strip().lstrip("•*- ").strip()
    m = re.match(r"^((?:[" + UPPER + r"][a-z]?\.\s*-?\s*){1,4})(" + PARTICLE + r"[" + UPPER + r"][\w'’\-]+)", s)
    if m:  # IEEE / given-first: "J. P. A. Ioannidis, ..."
        return m.group(2)
    chunk = re.split(r"[,;(]|\.\s|\.$", s, maxsplit=1)[0].strip()
    chunk = re.sub(r"\s+(?:[" + UPPER + r"]{1,4}|[" + UPPER + r"]\.(?:\s*[" + UPPER + r"]\.)*)$", "", chunk)  # trailing initials
    chunk = re.sub(r"\s+et\s+al$", "", chunk)
    return chunk.strip(" .")


KEEP_ABBREV = {"vs", "e.g", "i.e", "cf", "approx", "no", "st", "dr", "mr", "ms", "fig", "sp", "spp", "var", "ssp", "ed", "vol"}


def split_segments(core):
    """Split a reference into '. '-separated segments, keeping abbreviations like 'vs.' inside a title.
    Splits before lowercase words too, because journals such as arXiv, eLife and mBio start lowercase."""
    segs, start = [], 0
    for m in re.finditer(r"(?<=[.?!])\s+(?=\S)", core):
        prev = re.search(r"([\w.]+)[.?!]$", core[start:m.start()])
        word = (prev.group(1) if prev else "").lower()
        if word in KEEP_ABBREV:
            continue  # "vs." inside a title is not a segment end
        segs.append(core[start:m.start()].strip())
        start = m.end()
    segs.append(core[start:].strip())
    return [x for x in segs if x]


# Volume/issue/pages as journals print them: "2019;393(10180):1321" (AMA/Vancouver) or "68(4), 712" (APA).
JOURNAL_SIGNAL = re.compile(r"\b\d{4}\s*;\s*\d|\b\d+\s*\(\d+\)\s*,\s*e?\d")


def parse_reference(text):
    """Heuristic field parse of one reference entry. Fields feed tolerant comparisons, so 'roughly right' is enough."""
    raw = clean_ws(text)
    ids = find_ids(raw)
    urls = URL_RE.findall(raw)
    core = URL_RE.sub(" ", raw)
    core = re.sub(r"\b(?:doi|PMID|PMCID)\s*:?\s*\S+", " ", core, flags=re.I)
    core = re.sub(r"\b(?:Available (?:at|from)|Accessed|Retrieved)\b.*$", " ", core, flags=re.I)
    core = clean_ws(core)
    year, suffix, style = "", "", "other"
    m = re.search(r"\((" + r"1[5-9]\d{2}|20\d{2}" + r")([a-z])?(?:[,;][^)]*)?\)", core)
    if m:
        year, suffix, style = m.group(1), m.group(2) or "", "author-date"
    else:
        m = AMA_YEAR_RE.search(core) or _fallback_year(core)
        if m:
            year, suffix = m.group(1), m.group(2) or ""
    title, journal = "", ""
    q = re.search(r"[\"“]([^\"”]{8,})[\"”]", core)
    if q:
        title = q.group(1)
        style = "quoted-title"
    elif style == "author-date":
        after = core[m.end():].lstrip(" .")
        parts = split_segments(after)
        title = parts[0] if parts else ""
        rest = " ".join(parts[1:])
        jm = re.match(r"([^,]+?)(?:,\s*\d|\.\s|$)", rest)
        journal = jm.group(1) if jm else ""
    else:
        segs = split_segments(core)
        # Vancouver/AMA: authors. title. journal. year;vol(issue):pages.
        if len(segs) >= 3:
            title, journal = segs[1], segs[2]
        elif len(segs) == 2:
            title = segs[1]
        style = "vancouver-like" if re.search(r"\b\d{4}\s*;\s*\d", core) else style
    title = clean_ws(title).rstrip(" .,;:")
    journal = re.sub(r"\s*\d{4}.*$", "", clean_ws(journal)).rstrip(" .;,")
    low = raw.lower()
    if "nct" in ids and not ids.get("doi") and not ids.get("pmid"):
        kind = "trial"
    elif re.search(r"\b(?:isbn|press|publishers?|publishing|edition)\b|\(eds?\.\)|\beds?\.\)", low) and not JOURNAL_SIGNAL.search(raw):
        kind = "book"  # word boundaries matter: "blood pressure" is not a publisher
    elif re.search(r"arxiv|biorxiv|medrxiv|ssrn|preprint|research square", low):
        kind = "preprint"
    elif urls and not ids.get("doi") and not ids.get("pmid") and not JOURNAL_SIGNAL.search(raw):
        kind = "web"  # a URL alone does not make a web page: a journal reference with a publisher link is an article
    else:
        kind = "article"
    return {"first_author": first_author(core), "year": year, "year_suffix": suffix, "title": title, "journal": journal,
            "ids": ids, "urls": urls, "kind": kind, "style": style}


STRICT_LABEL = re.compile(r"^\s*(?:\[\d{1,4}\]|\(\d{1,4}\)\s|\d{1,4}[.)]\s)")
BARE_LABEL = re.compile(r"^\s*(?!(?:1[5-9]|20)\d\d\s)\d{1,4}\s+(?=[" + UPPER + r"])")  # "12 Smith J", never "2019 Supplement"


def _label_mode(lines):
    """'strict' when entries are labeled [1] / (1) / 1. / 1), 'bare' when they are labeled '1 Smith', else None.
    Decided from the first line of each block, so one wrapped continuation line that happens to start with a number
    ("2019 Supplement 1, 1-10.") cannot switch a whole author-year list to numbered mode."""
    starts = [ln for i, ln in enumerate(lines) if ln.strip() and (i == 0 or not lines[i - 1].strip())]
    if not starts:
        return None
    if sum(1 for ln in starts if STRICT_LABEL.match(ln)) * 2 >= len(starts):
        return "strict"
    nums = [int(re.match(r"^\s*[\[(]?(\d+)", ln).group(1)) for ln in lines if STRICT_LABEL.match(ln)]
    if len(nums) >= 2 and nums[:2] == [1, 2]:
        return "strict"  # a numbered list after one or more unnumbered intro paragraphs
    if sum(1 for ln in starts if BARE_LABEL.match(ln)) * 2 >= len(starts):
        return "bare"
    return None


def split_entries(lines):
    """Group reference-section lines into entries. Returns [(label or None, text)]."""
    mode = _label_mode(lines)
    entries = []
    force_new = True
    for ln in lines:
        if not ln.strip():
            force_new = True
            continue
        m = LABEL_RE.match(ln)
        bullet = bool(m) and ln.lstrip()[:1] in "-*+\u2022"
        if mode:
            lm = STRICT_LABEL.match(ln) or (BARE_LABEL.match(ln) if mode == "bare" else None)
            num = re.match(r"^\s*[\[(]?(\d+)", ln).group(1) if lm else None
            if num:
                entries.append([num.lstrip("0") or "0", ln[lm.end():].strip()])
            elif not entries and not bullet:
                continue  # preamble before entry 1 ("References are numbered in order of citation.")
            elif entries and not bullet:
                entries[-1][1] += " " + ln.strip()
            else:
                entries.append([None, ln[m.end():].strip() if m else ln.strip()])
        else:
            sm = STRICT_LABEL.match(ln) or (m if bullet else None)
            starts_new = force_new or bool(sm) or not entries or not ln[:1].isspace() and entries[-1][1].rstrip().endswith(
                (".", ")", "]")) or bool(re.search(r"(?:doi\.org/|doi:)\S+$|https?://\S+$", entries[-1][1].strip()))
            if starts_new:
                lab = sm or BARE_LABEL.match(ln)
                entries.append([None, ln[lab.end():].strip() if lab else ln.strip()])
            else:
                entries[-1][1] += " " + ln.strip()
        force_new = False
    return [(a, b) for a, b in entries if b]


# ------------------------------------------------------------------------------------------- readers


def read_text_doc(text, markdown=True):
    """Return (blocks, notes). Blocks: dicts with kind heading/para/table, text, level."""
    blocks, notes = [], {}
    para = []
    in_code = False
    last_note = None

    def flush():
        if para:
            if looks_like_heading(para[0]) and (len(para) == 1 or heading_name(para[0]) in SECTION_WORDS):
                blocks.append({"kind": "heading", "level": 1, "text": re.sub(r"^[\s#*_]+|[\s*_:]+$", "", para[0]).strip()})
                del para[0]
            if para:
                blocks.append({"kind": "para", "text": "\n".join(para)})
            para.clear()

    for ln in text.splitlines():
        if markdown and ln.strip().startswith(("```", "~~~")):
            flush()
            in_code = not in_code
            continue
        if in_code:
            continue
        if markdown:
            m = re.match(r"^\s*\[\^([^\]]+)\]:\s*(.*)$", ln)
            if m:
                flush()
                notes[m.group(1)] = m.group(2).strip()
                last_note = m.group(1)
                continue
            if last_note and ln.startswith(("    ", "\t")) and ln.strip():
                notes[last_note] += " " + ln.strip()
                continue
            h = re.match(r"^(#{1,6})\s+(.*?)\s*#*\s*$", ln)
            if h:
                flush()
                blocks.append({"kind": "heading", "level": len(h.group(1)), "text": h.group(2).strip()})
                last_note = None
                continue
            if re.match(r"^\s*(=+|-+)\s*$", ln) and len(para) == 1:
                t = para.pop()
                blocks.append({"kind": "heading", "level": 1 if "=" in ln else 2, "text": t.strip()})
                continue
            if ln.lstrip().startswith("|"):
                flush()
                if not re.match(r"^\s*\|?\s*:?-{3,}", ln):
                    blocks.append({"kind": "table", "text": ln.strip()})
                continue
        if not ln.strip():
            flush()
            last_note = None
            continue
        para.append(ln)
    flush()
    return blocks, notes


def _style_names(z):
    names = {}
    if "word/styles.xml" in z.namelist():
        for s in ET.fromstring(z.read("word/styles.xml")).iter(W + "style"):
            nm = s.find(W + "name")
            names[s.get(W + "styleId")] = (nm.get(W + "val") if nm is not None else s.get(W + "styleId") or "").lower()
    return names


def _superscript_styles(z):
    """Character styles that make text superscript (Word's 'Endnote Reference', journal template citation styles),
    following basedOn. A run that uses one of these is superscript even without its own w:vertAlign."""
    if "word/styles.xml" not in z.namelist():
        return frozenset()
    own, based = {}, {}
    for st in ET.fromstring(z.read("word/styles.xml")).iter(W + "style"):
        if st.get(W + "type") not in ("character", None):
            continue
        sid = st.get(W + "styleId")
        va = st.find(W + "rPr/" + W + "vertAlign")
        own[sid] = None if va is None else va.get(W + "val") == "superscript"
        b = st.find(W + "basedOn")
        if b is not None:
            based[sid] = b.get(W + "val")
    out = set()
    for sid in own:
        cur, seen = sid, set()
        while cur in own and own[cur] is None and cur in based and cur not in seen:
            seen.add(cur)
            cur = based[cur]
        if own.get(cur):
            out.add(sid)
    return frozenset(out)


def _csl_entry(item):
    """CSL-JSON itemData -> (display text, parsed fields)."""
    au = item.get("author") or item.get("editor") or []
    fam = [a.get("family") or a.get("literal") or "" for a in au]
    issued = item.get("issued") or {}
    year = ""
    try:
        year = str(issued["date-parts"][0][0])
    except (KeyError, IndexError, TypeError):
        m = re.search(r"\d{4}", str(issued.get("literal") or issued.get("raw") or ""))
        year = m.group(0) if m else ""
    ids = {}
    if item.get("DOI"):
        ids["doi"] = normalize_doi(item["DOI"])
    if item.get("PMID"):
        ids["pmid"] = re.sub(r"\D", "", str(item["PMID"]))
    if item.get("PMCID"):
        ids["pmcid"] = str(item["PMCID"]).upper()
    title = clean_ws(item.get("title", ""))
    journal = clean_ws(item.get("container-title", ""))
    text = "%s. %s. %s. %s%s" % (", ".join(f for f in fam[:6] if f) + (", et al" if len(fam) > 6 else ""), title, journal, year,
                                 (" doi:" + ids["doi"]) if ids.get("doi") else "")
    parsed = {"first_author": fam[0] if fam else "", "year": year, "year_suffix": "", "title": title, "journal": journal,
              "ids": ids, "urls": [item["URL"]] if item.get("URL") else [], "kind": "article" if item.get("type", "").startswith("article") else (item.get("type") or "article"),
              "style": "csl-field"}
    return text, parsed


def read_docx(path):
    """Return (blocks, notes, csl_fields, displays). Reads word/document.xml, styles, footnotes and endnotes."""
    z = zipfile.ZipFile(path)
    styles = _style_names(z)
    sup_styles = _superscript_styles(z)
    notes = {}
    for part, prefix in (("word/footnotes.xml", "fn"), ("word/endnotes.xml", "en")):
        if part in z.namelist():
            for n in ET.fromstring(z.read(part)):
                if n.get(W + "type") in ("separator", "continuationSeparator", "continuationNotice"):
                    continue
                txt = clean_ws(" ".join(_runs_text(p, {}, {}, None, sup_styles)[0] for p in n.iter(W + "p")))
                if txt:
                    notes[prefix + (n.get(W + "id") or "")] = txt
    body = ET.fromstring(z.read("word/document.xml")).find(W + "body")
    blocks, csl, displays = [], {}, {}
    state = {"stack": [], "table": 0, "exponents": []}

    def take_exponents():
        out, state["exponents"] = state["exponents"], []
        return out

    def para_block(p):
        text, _ = _runs_text(p, csl, displays, state, sup_styles)
        ppr = p.find(W + "pPr")
        level = None
        if ppr is not None:
            ps = ppr.find(W + "pStyle")
            name = styles.get(ps.get(W + "val"), ps.get(W + "val", "").lower()) if ps is not None else ""
            m = re.match(r"heading\s*(\d)", name or "")
            if m:
                level = int(m.group(1))
            elif name in ("title", "subtitle"):
                level = 1
            ol = ppr.find(W + "outlineLvl")
            if level is None and ol is not None and (ol.get(W + "val") or "").isdigit() and int(ol.get(W + "val")) < 9:
                level = int(ol.get(W + "val")) + 1
        if level is None and looks_like_heading(text):
            level = 1
        if level is not None and text.strip():
            take_exponents()
            return {"kind": "heading", "level": level, "text": re.sub(r"[\s:]+$", "", text.strip())}
        return {"kind": "para", "text": text, "exponents": take_exponents()}

    def walk(container):
        for child in container:
            if child.tag == W + "p":
                blocks.append(para_block(child))
            elif child.tag == W + "tbl":
                state["table"] += 1
                for ri, tr in enumerate(child.findall(W + "tr"), 1):
                    cells = []
                    for tc in tr.findall(W + "tc"):
                        cells.append(" ".join(_runs_text(p, csl, displays, state, sup_styles)[0] for p in tc.iter(W + "p")).strip())
                    blocks.append({"kind": "table", "text": " | ".join(cells), "location": "Table %d row %d" % (state["table"], ri),
                                   "exponents": take_exponents()})
            elif child.tag in (W + "sdt", W + "customXml", W + "sdtContent"):
                walk(child.find(W + "sdtContent") if child.tag == W + "sdt" and child.find(W + "sdtContent") is not None else child)

    walk(body)
    return blocks, notes, csl, displays


def _runs_text(p, csl, displays, state, sup_styles=frozenset()):
    """Paragraph text with superscript citations as [n], note references as [^fnN], and CSL fields as tokens.
    A run is superscript through its own w:vertAlign or through a character style (w:rStyle) in sup_styles.
    Numeric superscripts kept as exponents are recorded in state["exponents"] so the caller can report them."""
    out = []
    stack = state["stack"] if state else []
    sup_buf = []

    def flush_sup():
        if not sup_buf:
            return
        inner = "".join(sup_buf)
        sup_buf.clear()
        before = "".join(out)
        numeric = re.fullmatch(r"\s*" + NUM_LIST + r"\s*", inner)
        if numeric and not is_unit_context(before):
            out.append("[" + inner.strip() + "]")
        else:
            if numeric and state is not None:
                state.setdefault("exponents", []).append((inner.strip(), _last_token(before)))
            out.append("^" + inner)  # an exponent or ordinal, kept readable: 10^3

    for r in p.iter(W + "r"):
        rpr = r.find(W + "rPr")
        va = rpr.find(W + "vertAlign") if rpr is not None else None
        if va is not None:
            sup = va.get(W + "val") == "superscript"  # direct formatting overrides the character style
        else:
            rs = rpr.find(W + "rStyle") if rpr is not None else None
            sup = rs is not None and rs.get(W + "val") in sup_styles
        for ch in r:
            tag = ch.tag
            if tag == W + "fldChar":
                kind = ch.get(W + "fldCharType")
                if kind == "begin":
                    flush_sup()
                    stack.append({"instr": "", "phase": "instr", "start": None, "para": id(p)})
                elif kind == "separate" and stack:
                    flush_sup()
                    stack[-1]["phase"] = "result"
                    stack[-1]["start"] = len("".join(out))
                elif kind == "end" and stack:
                    flush_sup()
                    f = stack.pop()
                    if "CSL_CITATION" in f["instr"] and f["para"] == id(p) and f["start"] is not None and csl is not None:
                        s = f["instr"]
                        try:
                            data = json.loads(s[s.index("{"): s.rindex("}") + 1])
                            items = [ci.get("itemData") or {} for ci in data.get("citationItems", [])]
                        except (ValueError, AttributeError):
                            items = []
                        if items:
                            full = "".join(out)
                            k = len(csl) + 1
                            token = "⟦csl%d⟧" % k
                            csl[k] = items
                            displays[token] = full[f["start"]:]
                            out[:] = [full[:f["start"]], token]
                continue
            if tag == W + "instrText":
                if stack and stack[-1]["phase"] == "instr":
                    stack[-1]["instr"] += ch.text or ""
                continue
            if stack and stack[-1]["phase"] == "instr":
                continue  # inside field code
            if tag == W + "t":
                if sup:
                    sup_buf.append(ch.text or "")
                else:
                    flush_sup()
                    out.append(ch.text or "")
            elif tag == W + "tab":
                flush_sup()
                out.append("\t")
            elif tag in (W + "br", W + "cr"):
                flush_sup()
                out.append("\n")
            elif tag == W + "footnoteReference":
                flush_sup()
                out.append("[^fn%s]" % ch.get(W + "id"))
            elif tag == W + "endnoteReference":
                flush_sup()
                out.append("[^en%s]" % ch.get(W + "id"))
        if not sup:
            flush_sup()
    flush_sup()
    return "".join(out), None


# ------------------------------------------------------------------------------------------- per-document extraction


def extract_document(path, doc_index, paren_numbers=False):
    name = os.path.basename(path)
    ext = os.path.splitext(path)[1].lower()
    csl, displays = {}, {}
    if ext == ".docx":
        blocks, notes, csl, displays = read_docx(path)
    elif ext in (".md", ".markdown", ".txt", ".text", ""):
        with open(path, encoding="utf-8", errors="replace") as fh:
            blocks, notes = read_text_doc(fh.read(), markdown=ext in (".md", ".markdown"))
    else:
        raise SystemExit("unsupported file type: %s (use .md, .txt or .docx; export other formats to one of these)" % name)
    did = "D%d" % doc_index
    problems = []

    # reference sections
    ref_idx = set()
    for i, b in enumerate(blocks):
        if b["kind"] == "heading" and heading_name(b["text"]) in REF_HEADINGS:
            lvl = b.get("level", 1)
            j = i + 1
            while j < len(blocks) and not (blocks[j]["kind"] == "heading" and blocks[j].get("level", 1) <= lvl):
                ref_idx.add(j)
                j += 1
    lines = []
    for j in sorted(ref_idx):
        if blocks[j]["kind"] != "heading":
            lines.extend(blocks[j]["text"].split("\n"))
            lines.append("")  # block boundary
    entries = {}
    order = []
    split = split_entries(lines)
    any_explicit = any(lab for lab, _ in split)
    seq = 0
    for lab, text in split:
        seq += 1
        label = lab if (lab and any_explicit) else str(seq)
        if label in entries:
            problems.append({"severity": "warn", "doc": name, "message": "reference list has two entries numbered %s" % label})
            continue
        entries[label] = {"entry_id": "%s:%s" % (did, label), "doc": name, "label": label, "label_inferred": not lab,
                          "source": "reference_list", "text": restore(text, displays), "parsed": parse_reference(restore(text, displays))}
        order.append(label)
    for nlabel, ntext in notes.items():
        lab = nlabel if nlabel.startswith(("fn", "en")) else "^" + nlabel
        entries[lab] = {"entry_id": "%s:%s" % (did, lab), "doc": name, "label": lab, "label_inferred": False, "source": "note",
                        "text": ntext, "parsed": parse_reference(ntext)}
    csl_entry_for = {}
    for k, items in csl.items():
        labs = []
        for it in items:
            text, parsed = _csl_entry(it)
            ident = parsed["ids"].get("doi") or parsed["ids"].get("pmid") or norm(parsed["first_author"] + " " + parsed["year"] + " " + parsed["title"])[:80]
            lab = csl_entry_for.get(ident)
            if lab is None:
                lab = "csl%d" % (len(csl_entry_for) + 1)
                csl_entry_for[ident] = lab
                entries[lab] = {"entry_id": "%s:%s" % (did, lab), "doc": name, "label": lab, "label_inferred": False,
                                "source": "citation_field", "text": text, "parsed": parsed}
            labs.append(lab)
        csl[k] = labs

    id_index = {}
    for lab, e in entries.items():
        for t, v in e["parsed"]["ids"].items():
            id_index.setdefault((t, v), lab)
    ay_index = {}
    for lab, e in entries.items():
        if e["source"] == "reference_list":
            key = (norm(e["parsed"]["first_author"]).replace(" ", ""), e["parsed"]["year"])
            ay_index.setdefault(key, []).append(lab)

    uses = []
    cited = set()
    numeric_first = []
    heading = ""
    para_no = 0
    for i, b in enumerate(blocks):
        if i in ref_idx:
            continue
        if b["kind"] == "heading":
            heading = clean_ws(restore(b["text"], displays))[:80]
            para_no = 0
            continue
        para_no += 1
        exponents = list(b.get("exponents") or [])
        raw = superscripts_to_brackets(b["text"], exponents)
        location = b.get("location") or ("%s ¶%d" % (heading, para_no) if heading else "¶%d" % para_no)
        if b["kind"] == "table" and not b.get("location"):
            location = "%s table row %d" % (heading, para_no) if heading else "table row %d" % para_no
        for num, prev in exponents:
            problems.append({"severity": "info", "doc": name, "message": "superscript %s after '%s' at %s treated as an exponent; "
                             "confirm it is not a citation" % (num, restore(prev, displays), location)})
        found = []  # (start, end, style, marker, targets)
        for m in TOKEN_RE.finditer(raw):
            labs = csl.get(int(m.group(1)), [])
            found.append((m.start(), m.end(), "citation_field", displays.get(m.group(0), ""), [{"entry": entries[x]["entry_id"]} for x in labs]))
        for m in NOTE_REF.finditer(raw):
            lab = m.group(1) if m.group(1).startswith(("fn", "en")) else "^" + m.group(1)
            if lab in entries:
                found.append((m.start(), m.end(), "note", m.group(0), [{"entry": entries[lab]["entry_id"]}]))
            else:
                problems.append({"severity": "error", "doc": name, "message": "note marker %s at %s has no note text" % (m.group(0), location)})
        num_patterns = [BRACKET_NUM] + ([PAREN_NUM] if paren_numbers else [])
        for pat in num_patterns:
            for m in pat.finditer(raw):
                nums = expand_numbers(m.group(1))
                if not nums or (max(nums) >= 1000 and len(order) < 1000):
                    continue  # "[2020]" is a year, not citation 2020
                targets = []
                for n in nums:
                    numeric_first.append(n)
                    if str(n) in entries:
                        targets.append({"entry": entries[str(n)]["entry_id"]})
                    else:
                        targets.append({"missing": "[%d]" % n})
                        problems.append({"severity": "error", "doc": name, "message": "citation [%d] at %s has no reference entry %d (list has %d entries)"
                                         % (n, location, n, len(order))})
                found.append((m.start(), m.end(), "numbered", m.group(0), targets))
        taken = [(s, e) for s, e, *_ in found]
        for m in re.finditer(r"\(([^()]{3,300})\)", raw):
            if any(s < m.end() and m.start() < e for s, e in taken):
                continue
            targets = []
            for part in re.split(r"\s*;\s*", m.group(1)):
                pm = AY_PART.match(part.strip())
                if not pm:
                    continue
                surname = clean_surname(pm.group("names"))
                for y in re.split(r"\s*,\s*", pm.group("years")):
                    t = _ay_target(surname, y, ay_index, entries, problems, name, location)
                    if t:
                        targets.append(t)
            if targets:
                found.append((m.start(), m.end(), "author_year", m.group(0), targets))
                taken.append((m.start(), m.end()))
        for m in AY_NARRATIVE.finditer(raw):
            if any(s < m.end() and m.start() < e for s, e in taken):
                continue
            surname = clean_surname(m.group("names"))
            if surname.lower() in NARRATIVE_STOP:
                continue
            targets = [t for t in (_ay_target(surname, y, ay_index, entries, problems, name, location)
                                   for y in re.split(r"\s*[,;]\s*", m.group("years"))) if t]
            if not targets:
                continue
            found.append((m.start(), m.end(), "author_year", m.group(0), targets))
            taken.append((m.start(), m.end()))
        for pat, typ in ((PMID_RE, "pmid"), (PUBMED_URL, "pmid"), (DOI_RE, "doi"), (PMCID_RE, "pmcid"), (NCT_RE, "nct")):
            for m in pat.finditer(raw):
                vals = re.findall(r"\d{1,9}", m.group(1)) if typ == "pmid" else [normalize_doi(m.group(1)) if typ == "doi" else m.group(1).upper()]
                targets = []
                for v in vals:
                    if not v:
                        continue
                    lab = id_index.get((typ, v))
                    targets.append({"entry": entries[lab]["entry_id"]} if lab else {typ: v})
                if targets:
                    found.append((m.start(), m.end(), "identifier", m.group(0), targets))
        spans = sentence_spans(raw)
        para_text = clean_ws(restore(raw, displays))
        prev_end = {}
        for s, e, style, marker, targets in sorted(found, key=lambda x: x[0]):
            sent = next(((a, z) for a, z in spans if a <= s < z), (0, len(raw)))
            for t in targets:
                if "entry" in t:
                    cited.add(t["entry"])
            clause_start = max(sent[0], prev_end.get(sent, sent[0]))
            prev_end[sent] = e
            clause_end = e
            if style == "author_year" and not marker.startswith("("):
                clause_start, clause_end = s, sent[1]  # narrative: "Smith (2020) showed X" -> the claim follows the marker
            uses.append({"doc": name, "location": location, "style": style, "marker": clean_ws(restore(marker, displays)),
                         "targets": targets, "context": clean_ws(restore(raw[sent[0]:sent[1]], displays))[:900],
                         "clause": clean_ws(restore(raw[clause_start:clause_end], displays)).lstrip(",;: ")[:600],
                         "paragraph": para_text[:1800], "in_table": b["kind"] == "table"})

    styles_used = {u["style"] for u in uses}
    for lab in order:
        e = entries[lab]
        if e["entry_id"] not in cited and (styles_used & {"numbered", "author_year", "note"}):
            problems.append({"severity": "warn", "doc": name, "message": "reference %s is listed but never cited: %s" % (lab, e["text"][:120])})
    if any(u["style"] == "numbered" for u in uses) and not order:
        problems.append({"severity": "error", "doc": name, "message": "numbered citations found but no reference list was detected (add a 'References' heading)"})
    seen, expected = [], 1
    for n in numeric_first:
        if n in seen:
            continue
        if n != expected:
            problems.append({"severity": "info", "doc": name, "message": "numbered citations are not in order of first appearance: [%d] appears before [%d]" % (n, expected)})
            break
        seen.append(n)
        expected += 1
    return {"doc": name, "doc_id": did, "entries": [entries[k] for k in order] + [v for k, v in entries.items() if k not in order],
            "uses": uses, "problems": problems, "blocks": len(blocks), "reference_section_found": bool(ref_idx)}


def clean_surname(names):
    """'In Smith et al.' -> 'Smith'; 'See Lee and Park' -> 'Lee'."""
    first = re.split(r"\s*(?:,|\band\b|&|\bet\s+al)\s*", names)[0].strip()
    words = first.split()
    while len(words) > 1 and (words[0].lower() in NARRATIVE_STOP or words[0].lower() in ("see", "also", "cf", "eg")):
        words.pop(0)
    return " ".join(words)


def _ay_target(surname, year, ay_index, entries, problems, doc, location):
    key = (norm(surname).replace(" ", ""), year[:4])
    cands = [lab for (s, y), labs in ay_index.items() for lab in labs if y == key[1] and s and key[0] and (s == key[0] or s.endswith(key[0]) or key[0].endswith(s))]
    suffix = year[4:]
    if suffix:
        cands = [lab for lab in cands if entries[lab]["parsed"]["year_suffix"] == suffix] or cands
    if len(cands) == 1:
        return {"entry": entries[cands[0]]["entry_id"]}
    if len(cands) > 1:
        problems.append({"severity": "warn", "doc": doc, "message": "(%s %s) at %s matches %d reference entries; add a/b suffixes" % (surname, year, location, len(cands))})
        return {"entry": entries[cands[0]]["entry_id"], "ambiguous": [entries[c]["entry_id"] for c in cands]}
    if not ay_index:
        return None  # no author-date reference list: this "citation" is probably ordinary prose
    problems.append({"severity": "error", "doc": doc, "message": "(%s %s) at %s has no matching entry in the reference list" % (surname, year, location)})
    return {"missing": "%s %s" % (surname, year)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("docs", nargs="+", help=".md, .txt or .docx files")
    ap.add_argument("--out", required=True, help="output JSON path, e.g. work/citations.json")
    ap.add_argument("--paren-numbers", action="store_true", help="also treat (1, 2) and (3-5) as numbered citations")
    a = ap.parse_args(argv)
    docs = []
    for i, p in enumerate(a.docs, 1):
        docs.append(extract_document(p, i, a.paren_numbers))
    n = 0
    uses = []
    for d in docs:
        for u in d.pop("uses"):
            n += 1
            u["use_id"] = "U%04d" % n
            uses.append(u)
    out = {"tool": "extract_citations", "version": VERSION,
           "documents": [{"doc": d["doc"], "doc_id": d["doc_id"], "reference_section_found": d["reference_section_found"],
                          "entries": len(d["entries"])} for d in docs],
           "entries": [e for d in docs for e in d["entries"]], "uses": uses,
           "problems": [p for d in docs for p in d["problems"]]}
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1, ensure_ascii=False)
    by_style = {}
    for u in uses:
        by_style[u["style"]] = by_style.get(u["style"], 0) + 1
    print("%d document(s), %d reference entries, %d citation uses %s, %d linkage problems -> %s" % (
        len(docs), len(out["entries"]), len(uses), json.dumps(by_style), len(out["problems"]), a.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
