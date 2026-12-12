"""Offline tests: no network. Run from the skill folder with

    python3 -m unittest discover -s tests -v

Network calls are replaced by a fake scholarly._fetch that serves synthetic fixtures (no real abstracts are shipped).
"""
from __future__ import annotations

import atexit
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
SCRIPTS = os.path.join(SKILL, "scripts")
sys.path.insert(0, SCRIPTS)
if "CITECHECK_HOME" not in os.environ:  # never touch the user's real cache
    os.environ["CITECHECK_HOME"] = tempfile.mkdtemp(prefix="citecheck-test-home-")
    atexit.register(shutil.rmtree, os.environ["CITECHECK_HOME"], True)

import scholarly as sc  # noqa: E402
import extract_citations as ex  # noqa: E402
import check_citations as cc  # noqa: E402
import make_batches as mb  # noqa: E402
import compile_report as cr  # noqa: E402
import cite_format as cf  # noqa: E402
import litsearch as ls  # noqa: E402

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


# ------------------------------------------------------------------------------------------ fixtures

PUBMED_XML = """<?xml version="1.0" ?>
<PubmedArticleSet>
<PubmedArticle><MedlineCitation><PMID>11111111</PMID><Article>
 <Journal><JournalIssue><Volume>12</Volume><Issue>3</Issue><PubDate><Year>2019</Year><Month>Mar</Month></PubDate></JournalIssue>
  <Title>Journal of Examples</Title><ISOAbbreviation>J Ex</ISOAbbreviation></Journal>
 <ArticleTitle>A Randomized Trial of Example Therapy in Example Patients.</ArticleTitle>
 <Pagination><MedlinePgn>1234-9</MedlinePgn></Pagination>
 <Abstract><AbstractText Label="RESULTS">Example therapy reduced the example outcome by 20%.</AbstractText></Abstract>
 <AuthorList><Author><LastName>Garcia-Lopez</LastName><ForeName>Ana</ForeName><Initials>A</Initials></Author>
  <Author><LastName>Okafor</LastName><ForeName>Chidi</ForeName><Initials>C</Initials></Author>
  <Author><CollectiveName>Example Trial Group</CollectiveName></Author></AuthorList>
 <PublicationTypeList><PublicationType>Journal Article</PublicationType><PublicationType>Retracted Publication</PublicationType></PublicationTypeList>
 <ArticleDate DateType="Electronic"><Year>2018</Year><Month>12</Month><Day>20</Day></ArticleDate>
</Article><MedlineJournalInfo><MedlineTA>J Ex</MedlineTA></MedlineJournalInfo>
<CommentsCorrectionsList>
 <CommentsCorrections RefType="RetractionIn"><RefSource>J Ex. 2021;14(1):5. doi: 10.5555/retract.1</RefSource><PMID>22222222</PMID></CommentsCorrections>
 <CommentsCorrections RefType="ErratumIn"><RefSource>J Ex. 2019;12(5):99.</RefSource><PMID>33333333</PMID></CommentsCorrections>
 <CommentsCorrections RefType="CommentIn"><RefSource>J Ex. 2019;12(4):50.</RefSource><PMID>44444444</PMID></CommentsCorrections>
</CommentsCorrectionsList></MedlineCitation>
<PubmedData><History><PubMedPubDate PubStatus="pubmed"><Year>2019</Year><Month>1</Month><Day>4</Day></PubMedPubDate></History>
<ArticleIdList><ArticleId IdType="pubmed">11111111</ArticleId><ArticleId IdType="doi">10.5555/EX.2019.001</ArticleId>
<ArticleId IdType="pmc">PMC1000001</ArticleId></ArticleIdList></PubmedData></PubmedArticle>
<PubmedArticle><MedlineCitation><PMID>55555555</PMID><Article>
 <Journal><JournalIssue><Volume>3</Volume><PubDate><MedlineDate>2015 Jan-Feb</MedlineDate></PubDate></JournalIssue>
  <Title>Example Reviews</Title><ISOAbbreviation>Ex Rev</ISOAbbreviation></Journal>
 <ArticleTitle>Clean record with no notices.</ArticleTitle>
 <AuthorList><Author><LastName>Nguyen</LastName><ForeName>Binh</ForeName><Initials>B</Initials></Author></AuthorList>
 <PublicationTypeList><PublicationType>Review</PublicationType></PublicationTypeList>
</Article><MedlineJournalInfo><MedlineTA>Ex Rev</MedlineTA></MedlineJournalInfo></MedlineCitation>
<PubmedData><ArticleIdList><ArticleId IdType="pubmed">55555555</ArticleId></ArticleIdList></PubmedData></PubmedArticle>
</PubmedArticleSet>"""

CROSSREF_OK = {"message": {"DOI": "10.5555/clean.2", "title": ["Clean Crossref Work"], "type": "journal-article",
                           "author": [{"family": "Ibarra", "given": "Lucia"}], "issued": {"date-parts": [[2020, 5]]},
                           "container-title": ["Example Letters"], "short-container-title": ["Ex Lett"], "volume": "7", "page": "10-20"}}
CROSSREF_RETRACTED = {"message": {"DOI": "10.5555/EX.2019.001", "title": ["RETRACTED: A randomized trial of example therapy in example patients"],
                                  "type": "journal-article", "author": [{"family": "Garcia-Lopez", "given": "Ana"}],
                                  "issued": {"date-parts": [[2019, 3]]}, "container-title": ["Journal of Examples"],
                                  "updated-by": [{"DOI": "10.5555/retract.1", "type": "retraction", "label": "Retraction",
                                                  "source": "retraction-watch", "updated": {"date-parts": [[2021, 1, 5]]}}]}}


class FakeNet:
    """Routes URLs to fixtures and counts calls."""

    def __init__(self):
        self.calls = []

    def __call__(self, url, headers, timeout):
        self.calls.append(url)
        if "efetch.fcgi" in url:
            return 200, PUBMED_XML.encode(), {}
        if "api.crossref.org/works/10.5555/clean.2" in url:
            return 200, json.dumps(CROSSREF_OK).encode(), {}
        if "api.crossref.org/works/10.5555/ex.2019.001" in url:
            return 200, json.dumps(CROSSREF_RETRACTED).encode(), {}
        if "api.crossref.org/works/" in url:
            return 404, b"Resource not found.", {}
        if "api.crossref.org/works?" in url:  # bibliographic search: one unrelated hit
            return 200, json.dumps({"message": {"total-results": 1, "items": [
                {"DOI": "10.5555/other", "title": ["Something else entirely about soil"], "author": [{"family": "Zed"}],
                 "issued": {"date-parts": [[2001]]}, "score": 30}]}}).encode(), {}
        if "doi.org/api/handles/" in url:
            return 404, json.dumps({"responseCode": 100}).encode(), {}
        if "europepmc" in url and "search" in url:
            res = []
            if "ex.2019.001" in url.lower():
                res.append({"doi": "10.5555/EX.2019.001", "pmid": "11111111", "pmcid": "PMC1000001", "isOpenAccess": "Y", "source": "MED",
                            "pubType": "journal article; retracted publication"})
            return 200, json.dumps({"hitCount": len(res), "resultList": {"result": res}}).encode(), {}
        return 404, b"", {}


def build_docx(path):
    """A small .docx with headings, superscript citations (direct and through a character style), a unit
    superscript, a footnote, a Zotero field, a table and an auto-numbered reference list (numbers not in the text)."""
    def run(text, sup=False, style=None):
        rpr = '<w:rPr><w:vertAlign w:val="superscript"/></w:rPr>' if sup else ""
        if style:
            rpr = '<w:rPr><w:rStyle w:val="%s"/></w:rPr>' % style
        return '<w:r>%s<w:t xml:space="preserve">%s</w:t></w:r>' % (rpr, text)

    csl = json.dumps({"citationItems": [{"itemData": {"type": "article-journal", "title": "Clean Crossref Work",
                                                      "author": [{"family": "Ibarra", "given": "Lucia"}],
                                                      "issued": {"date-parts": [[2020]]}, "DOI": "10.5555/clean.2",
                                                      "container-title": "Example Letters"}}]})
    field = ('<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> ADDIN ZOTERO_ITEM CSL_CITATION %s </w:instrText></w:r>'
             '<w:r><w:fldChar w:fldCharType="separate"/></w:r>%s<w:r><w:fldChar w:fldCharType="end"/></w:r>') % (
        csl.replace("&", "&amp;").replace("<", "&lt;").replace('"', "&quot;"), run("(Ibarra, 2020)"))
    body = "".join([
        '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr>%s</w:p>' % run("Introduction"),
        "<w:p>%s%s%s%s%s</w:p>" % (run("Example therapy reduced the outcome by 20%"), run("1,2", sup=True),
                                   run(". The dose was 10"), run("3", sup=True), run(" mg per day.")),
        "<w:p>%s%s%s</w:p>" % (run("A clean letter agrees "), field, run(".")),
        '<w:p>%s<w:r><w:footnoteReference w:id="2"/></w:r>%s</w:p>' % (run("A footnoted claim"), run(".")),
        "<w:p>%s%s%s</w:p>" % (run("Severe cases were rare"), run("2", style="CiteRef"), run(".")),
        "<w:p>%s</w:p>" % run("Data were collected in [2020] across sites."),
        "<w:tbl><w:tr><w:tc><w:p>%s</w:p></w:tc><w:tc><w:p>%s</w:p></w:tc></w:tr></w:tbl>" % (run("Example trial [1]"), run("n = 40")),
        '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr>%s</w:p>' % run("References"),
        '<w:p><w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr>%s</w:p>' % run(
            "Garcia-Lopez A, Okafor C. A randomized trial of example therapy in example patients. J Ex. 2019;12(3):1234-1239. doi:10.5555/EX.2019.001"),
        '<w:p><w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr>%s</w:p>' % run(
            "Nguyen B. Clean record with no notices. Ex Rev. 2015;3. PMID: 55555555"),
    ])
    doc = '<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="%s"><w:body>%s</w:body></w:document>' % (W, body)
    styles = ('<?xml version="1.0" encoding="UTF-8"?><w:styles xmlns:w="%s"><w:style w:type="paragraph" w:styleId="Heading1">'
              '<w:name w:val="heading 1"/></w:style>'
              '<w:style w:type="character" w:styleId="EndnoteReference"><w:name w:val="endnote reference"/>'
              '<w:rPr><w:vertAlign w:val="superscript"/></w:rPr></w:style>'
              '<w:style w:type="character" w:styleId="CiteRef"><w:name w:val="Cite Ref"/><w:basedOn w:val="EndnoteReference"/></w:style>'
              '</w:styles>') % W
    notes = ('<?xml version="1.0" encoding="UTF-8"?><w:footnotes xmlns:w="%s"><w:footnote w:type="separator" w:id="-1"><w:p>%s</w:p></w:footnote>'
             '<w:footnote w:id="2"><w:p>%s</w:p></w:footnote></w:footnotes>') % (W, run("----"), run("Ibarra L. Clean Crossref Work. Ex Lett. 2020;7:10-20. doi:10.5555/clean.2"))
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", doc)
        z.writestr("word/styles.xml", styles)
        z.writestr("word/footnotes.xml", notes)


def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def dump(obj, path):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)


def quiet(fn, *a, **k):
    """Run fn with stdout captured (returned) and stderr swallowed."""
    buf = io.StringIO()
    with redirect_stdout(buf), redirect_stderr(io.StringIO()):
        rc = fn(*a, **k)
    return rc, buf.getvalue()


# ------------------------------------------------------------------------------------------ tests


class TextHelpers(unittest.TestCase):
    def test_normalize_doi(self):
        self.assertEqual(sc.normalize_doi("https://doi.org/10.1016/S0140-6736(97)11096-0."), "10.1016/s0140-6736(97)11096-0")
        self.assertEqual(sc.normalize_doi("doi: 10.1000/ABC);"), "10.1000/abc")
        self.assertEqual(sc.normalize_doi("(see doi:10.1000/xyz)"), "10.1000/xyz")
        self.assertEqual(sc.normalize_doi("not a doi"), "")

    def test_title_similarity_strips_retracted_prefix(self):
        self.assertGreaterEqual(sc.title_similarity("RETRACTED: A trial of X in Y", "A trial of X in Y."), 0.99)
        self.assertGreaterEqual(sc.title_similarity("Drug development: raise standards for preclinical research",
                                                    "Drug development: raise standards for preclinical research and more"), 0.9)
        self.assertLess(sc.title_similarity("Replication failures across the sciences", "Safety and efficacy of a vaccine"), 0.5)

    def test_surname_and_journal(self):
        self.assertTrue(sc.surname_match("Muller", "Müller"))
        self.assertTrue(sc.surname_match("Berg", "van den Berg"))
        self.assertTrue(sc.surname_match("Garcia Lopez", "Garcia-Lopez"))
        self.assertFalse(sc.surname_match("Smith", "Polack"))
        self.assertTrue(sc.journal_match("N Engl J Med", "The New England journal of medicine"))
        self.assertTrue(sc.journal_match("Lancet", "Lancet (London, England)"))
        self.assertFalse(sc.journal_match("Nature", "Science"))


class Extraction(unittest.TestCase):
    def test_sample_manuscript(self):
        d = ex.extract_document(os.path.join(SKILL, "examples", "sample_manuscript.md"), 1)
        self.assertEqual(len(d["entries"]), 7)
        styles = [u["style"] for u in d["uses"]]
        self.assertEqual(styles.count("numbered"), 8)
        self.assertIn("identifier", styles)
        multi = [u for u in d["uses"] if u["marker"] == "[1,6]"][0]
        self.assertEqual([t["entry"] for t in multi["targets"]], ["D1:1", "D1:6"])
        two = [u for u in d["uses"] if u["marker"] == "[3]"]
        self.assertTrue(two[0]["clause"].endswith("against Covid-19 [3]"))
        self.assertTrue(two[1]["clause"].startswith("and the vaccine eliminated"))
        e7 = d["entries"][6]["parsed"]
        self.assertEqual((e7["first_author"], e7["year"], e7["ids"]), ("Begley", "2012", {}))

    def test_author_year(self):
        d = ex.extract_document(os.path.join(SKILL, "examples", "sample_author_year.md"), 2)
        ay = [u for u in d["uses"] if u["style"] == "author_year"]
        self.assertEqual(len(ay), 3)
        self.assertEqual(ay[0]["targets"], [{"entry": "D2:2"}])  # group author
        self.assertIn("argued that bias", ay[1]["clause"])  # narrative clause follows the marker
        msgs = " ".join(p["message"] for p in d["problems"])
        self.assertIn("(Polack 2021)", msgs)
        self.assertIn("listed but never cited", msgs)

    def test_parse_reference_styles(self):
        p = ex.parse_reference("Ioannidis, J. P. A. (2005). Why most published research findings are false. PLoS Medicine, 2(8), e124. https://doi.org/10.1371/journal.pmed.0020124")
        self.assertEqual((p["first_author"], p["year"], p["journal"]), ("Ioannidis", "2005", "PLoS Medicine"))
        self.assertEqual(p["ids"]["doi"], "10.1371/journal.pmed.0020124")
        p = ex.parse_reference('J. Smith and K. Lee, "Graph methods for citation checks," in Proc. Example Conf., 2021, pp. 1-9.')
        self.assertEqual((p["first_author"], p["title"]), ("Smith", "Graph methods for citation checks,"[:-1]))
        p = ex.parse_reference("Vaswani A, Shazeer N. Attention is all you need. arXiv. 2017. doi:10.48550/arXiv.1706.03762")
        self.assertEqual((p["title"], p["journal"], p["kind"]), ("Attention is all you need", "arXiv", "preprint"))
        p = ex.parse_reference("World Health Organization. Example fact sheet. Published 2023. https://www.example.org/fact-sheet")
        self.assertEqual(p["kind"], "web")
        p = ex.parse_reference("Doe J. Statistics for Examples. 2nd ed. Example City: Example Press; 2010.")
        self.assertEqual(p["kind"], "book")

    def test_sentences_and_superscripts(self):
        t = "Smith et al. found a drop of 2.5 points (e.g. in adults).[4] J. Lee disagreed [5]. Next one."
        spans = ex.sentence_spans(t)
        self.assertEqual(len(spans), 3)
        self.assertTrue(t[spans[0][0]:spans[0][1]].endswith("[4]"))
        self.assertEqual(ex.superscripts_to_brackets("as shown<sup>1-3</sup> before"), "as shown[1-3] before")
        self.assertEqual(ex.superscripts_to_brackets("risk fell¹² sharply"), "risk fell[12] sharply")
        self.assertEqual(ex.superscripts_to_brackets("an area of 5 m²"), "an area of 5 m²")
        self.assertEqual(ex.superscripts_to_brackets("reported^2,4^ here"), "reported[2,4] here")

    def test_reference_kinds_and_years(self):
        # a made-up journal article with a publisher URL is an article (searched), not a web page
        p = ex.parse_reference("Okonkwo, R., & Hale, T. (2021). Short sleep duration doubles depressive symptoms in adolescents. "
                               "Journal of Adolescent Health, 68(4), 712-719. https://www.example.org/article/S1054-139X(20)30999-9/fulltext")
        self.assertEqual((p["kind"], p["year"]), ("article", "2021"))
        # "pressure" is not "press": a Lancet article about blood pressure is not a book
        p = ex.parse_reference("Hartwell JP, Okafor L. Intermittent fasting lowers blood pressure in older adults: a randomized trial. "
                               "Lancet. 2019;393(10180):1321-1330.")
        self.assertEqual((p["kind"], p["year"]), ("article", "2019"))
        # a year in the title must not beat the publication year in the AMA position
        p = ex.parse_reference("GBD 2019 Diseases and Injuries Collaborators. Global burden of 369 diseases and injuries in 204 countries "
                               "and territories, 1990-2019: a systematic analysis for the Global Burden of Disease Study 2019. "
                               "Lancet. 2020;396(10258):1204-1222.")
        self.assertEqual(p["year"], "2020")
        self.assertEqual(ex.parse_reference("Polack FP. Safety. N Engl J Med. 2020 Dec 31;383(27):2603-2615.")["year"], "2020")
        self.assertEqual(ex.parse_reference("Smith J. Changes since 2008. J Ex. 2012.")["year"], "2012")  # last candidate
        self.assertEqual(ex.parse_reference("Smith, J., Lee, K., 2012. Changes since 2008. J Ex 45, 1999-2005.")["year"], "2012")  # Harvard
        self.assertEqual(ex.parse_reference("World Health Organization. Example fact sheet. Published 2023. https://www.example.org/x")["kind"], "web")

    def test_hard_wrapped_author_year_list(self):
        tmp = tempfile.mkdtemp()
        try:
            doc = os.path.join(tmp, "ay.md")
            with open(doc, "w") as fh:
                fh.write("Effects were small (Smith & Lee, 2019). Other work agreed (Garcia, 2018).\n\n## References\n\n"
                         "Smith, J., & Lee, K. (2019). Effects of things on other things. Journal of Examples, 12(Suppl),\n"
                         "2019 Supplement 1, 1-10.\n\n"
                         "Garcia, M. (2018). Another title about examples. Journal of Tests, 5(2), 1-5.\n")
            d = ex.extract_document(doc, 1)
            self.assertEqual(len(d["entries"]), 2)
            self.assertEqual([p["message"] for p in d["problems"] if p["severity"] != "info"], [])
            self.assertEqual([t for u in d["uses"] for t in u["targets"]], [{"entry": "D1:1"}, {"entry": "D1:2"}])
        finally:
            shutil.rmtree(tmp)

    def test_numbered_list_after_preamble(self):
        lines = ["References are numbered in order of citation.", "", "1. Smith J. Alpha. J Ex. 2019;1:1.", "2. Lee K. Beta. J Ex. 2020;2:2.", ""]
        self.assertEqual(ex.split_entries(lines), [("1", "Smith J. Alpha. J Ex. 2019;1:1."), ("2", "Lee K. Beta. J Ex. 2020;2:2.")])

    def test_superscript_after_year_is_a_citation(self):
        skipped = []
        self.assertEqual(ex.superscripts_to_brackets("guidance updated in 2021<sup>3</sup>.", skipped), "guidance updated in 2021[3].")
        self.assertEqual(skipped, [])
        self.assertEqual(ex.superscripts_to_brackets("a dose of 10<sup>3</sup> cells", skipped), "a dose of 10<sup>3</sup> cells")
        self.assertEqual(skipped, [("3", "10")])

    def test_docx(self):
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, "paper.docx")
            build_docx(path)
            d = ex.extract_document(path, 1)
            labels = [e["label"] for e in d["entries"]]
            self.assertEqual(labels[:2], ["1", "2"])  # auto-numbered list: numbers inferred
            self.assertIn("fn2", labels)
            self.assertTrue(any(e["source"] == "citation_field" and e["parsed"]["ids"].get("doi") == "10.5555/clean.2" for e in d["entries"]))
            markers = [u["marker"] for u in d["uses"]]
            self.assertIn("[1,2]", markers)  # superscript run became a citation
            self.assertNotIn("[3]", markers)  # "10" + superscript 3 is a unit, not a citation
            self.assertIn("(Ibarra, 2020)", markers)  # Zotero field, display text kept, not double counted
            self.assertEqual(sum(1 for m in markers if "Ibarra" in m), 1)
            self.assertIn("[^fn2]", markers)
            self.assertFalse(any("2020]" in m for m in markers))  # bracketed year is not a citation
            rare = [u for u in d["uses"] if "Severe cases were rare" in u["context"]]
            self.assertEqual([u["marker"] for u in rare], ["[2]"])  # superscript through a character style (basedOn)
            info = [p["message"] for p in d["problems"] if p["severity"] == "info"]
            self.assertTrue(any("superscript 3 after '10'" in m and "exponent" in m for m in info), info)
            table = [u for u in d["uses"] if u["in_table"]]
            self.assertEqual(len(table), 1)
            self.assertEqual(table[0]["location"], "Table 1 row 1")
        finally:
            shutil.rmtree(tmp)


class Parsers(unittest.TestCase):
    def test_pubmed_xml(self):
        recs = sc.parse_pubmed_xml(PUBMED_XML)
        r = recs["11111111"]
        self.assertEqual(r["doi"], "10.5555/ex.2019.001")  # from ArticleIdList, lower-cased
        self.assertEqual(r["doi_display"], "10.5555/EX.2019.001")
        self.assertEqual(r["pages"], "1234-1239")
        self.assertEqual(r["epub"], [2018, 12, 20])
        self.assertEqual(r["epub_source"], "electronic")
        self.assertEqual(r["years"], ["2018", "2019"])
        kinds = sorted(n["kind"] for n in r["notices"])
        self.assertEqual(kinds, ["correction", "retraction"])  # CommentIn ignored; pub type not double counted
        self.assertTrue(r["authors"][2]["collective"])
        self.assertEqual(recs["55555555"]["year"], "2015")  # MedlineDate

    def test_pubmed_republished_notice_types(self):
        xml = PUBMED_XML.replace('RefType="ErratumIn"', 'RefType="CorrectedandRepublishedIn"').replace(
            'RefType="RetractionIn"', 'RefType="RetractedandRepublishedIn"')
        kinds = sorted(n["kind"] for n in sc.parse_pubmed_xml(xml)["11111111"]["notices"])
        self.assertEqual(kinds, ["correction", "retraction"])
        self.assertNotIn("PartialRetractionIn", sc.PUBMED_NOTICE)  # not a PubMed RefType

    def test_short_pages(self):
        self.assertEqual([cf.short_pages(x) for x in ("1204-1222", "123-129", "100-110", "99-101", "1234-9", "e124", "S12-S19")],
                         ["1204-22", "123-9", "100-10", "99-101", "1234-9", "e124", "S12-S19"])
        r = dict(sc.parse_pubmed_xml(PUBMED_XML)["11111111"], pages_raw="1204-1222")
        self.assertIn(";12(3):1204-22.", cf.vancouver(r))
        self.assertIn(":1204-1222.", cf.ama(dict(r, pages="1204-1222")))

    def test_crossref_notices(self):
        r = sc.parse_crossref_work(CROSSREF_RETRACTED["message"])
        self.assertEqual(r["title"], "A randomized trial of example therapy in example patients")
        self.assertEqual(r["notices"][0]["kind"], "retraction")
        self.assertEqual(r["notices"][0]["via"], "crossref:retraction-watch")

    def test_cite_format(self):
        r = sc.parse_pubmed_xml(PUBMED_XML)["11111111"]
        a = cf.ama(r)
        self.assertTrue(a.startswith("Garcia-Lopez A, Okafor C, Example Trial Group. A randomized trial of example therapy in example patients."))
        self.assertIn("J Ex. 2019;12(3):1234-1239. doi:10.5555/EX.2019.001", a)
        self.assertIn("2019;12(3):1234-9.", cf.vancouver(r))
        many = dict(r, authors=[{"family": "A%d" % i, "initials": "B", "collective": False} for i in range(8)], volume="", epub=[2024, 7, 20])
        self.assertIn("A0 B, A1 B, A2 B, et al.", cf.ama(many))
        self.assertIn("Published online July 20, 2024.", cf.ama(many))


class Network(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.saved = (sc.HOME, sc._fetch, sc.SPACING.copy(), dict(sc.settings), time.sleep)
        sc.HOME = self.home
        for k in sc.SPACING:
            sc.SPACING[k] = 0.0
        sc.settings["log_path"] = os.path.join(self.home, "log.jsonl")

    def tearDown(self):
        sc.HOME, sc._fetch, spacing, settings, sleep = self.saved
        sc.SPACING.update(spacing)
        sc.settings.clear()
        sc.settings.update(settings)
        time.sleep = sleep
        shutil.rmtree(self.home)

    def test_cache_and_404(self):
        net = FakeNet()
        sc._fetch = net
        self.assertIsNotNone(sc.crossref_work("10.5555/clean.2"))
        self.assertIsNotNone(sc.crossref_work("10.5555/clean.2"))
        self.assertIsNone(sc.crossref_work("10.5555/missing"))
        self.assertIsNone(sc.crossref_work("10.5555/missing"))
        self.assertEqual(len(net.calls), 2)  # both answers (including the 404) came from cache the second time
        sc.settings["cache_read"] = False
        sc.crossref_work("10.5555/clean.2")
        self.assertEqual(len(net.calls), 3)

    def test_backoff_on_429(self):
        seq = [(429, b"", {"Retry-After": "0"}), (503, b"", {}), (200, b'{"ok": 1}', {})]
        sc._fetch = lambda url, h, t: seq.pop(0)
        sleeps = []
        time.sleep = lambda s: sleeps.append(s)
        self.assertEqual(sc.get("https://example.org/x", "crossref", use_cache=False), '{"ok": 1}')
        self.assertEqual(len(sleeps), 2)
        self.assertGreater(sleeps[1], sleeps[0])  # exponential

    def test_no_contact_email_by_default(self):
        env = dict(os.environ)
        env.pop("CITECHECK_MAILTO", None)
        code = ("import sys; sys.path.insert(0, %r); import scholarly as s; "
                "print(s._eu_params({}).get('email'), s._crossref_params({}).get('mailto'))") % SCRIPTS
        out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True).stdout.split()
        self.assertEqual(out, ["None", "None"])
        env["CITECHECK_MAILTO"] = "someone@example.org"
        out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True).stdout.split()
        self.assertEqual(out, ["someone@example.org", "someone@example.org"])

    @unittest.skipIf(sc.fcntl is None, "flock not available on this platform")
    def test_throttle_is_shared_across_processes(self):
        code = ("import sys, time; sys.path.insert(0, %r); import scholarly as s; s.HOME=%r; s.SPACING['t']=0.25; "
                "[s.throttle('t') for _ in range(2)]") % (SCRIPTS, self.home)
        t0 = time.time()
        procs = [subprocess.Popen([sys.executable, "-c", code]) for _ in range(3)]
        for p in procs:
            p.wait()
        # 6 requests in all, 0.25 s apart across processes: at least 5 gaps
        self.assertGreaterEqual(time.time() - t0, 5 * 0.25 - 0.05)

    def test_check_citations_end_to_end(self):
        sc._fetch = FakeNet()
        tmp = os.path.join(self.home, "work")
        os.makedirs(tmp)
        doc = os.path.join(tmp, "doc.md")
        with open(doc, "w") as fh:
            fh.write("# Paper\n\nTherapy cut the outcome by 20% [1]. A clean letter agrees [2]. Made up [3]. Wrong ids [4]. Also [5].\n\n"
                     "## References\n\n"
                     "1. Garcia-Lopez A, Okafor C. A randomized trial of example therapy in example patients. J Ex. 2019;12(3):1234-1239. PMID: 11111111\n"
                     "2. Ibarra L. Clean Crossref work. Ex Lett. 2020;7:10-20. doi:10.5555/clean.2\n"
                     "3. Ghost Q, Phantom R. A study that never happened in invented patients. Imag J. 2022;1:1-2. doi:10.5555/does.not.exist\n"
                     "4. Garcia-Lopez A. A randomized trial of example therapy in example patients. J Ex. 2019. PMID: 11111111 doi:10.5555/clean.2\n"
                     "5. Nobody N. Soil chemistry of imaginary islands. Fake Rev. 2003;9:1-2.\n")
        rc, _ = quiet(ex.main, [doc, "--out", os.path.join(tmp, "citations.json")])
        self.assertEqual(rc, 0)
        rc, _ = quiet(cc.main, [os.path.join(tmp, "citations.json"), "--out", tmp])
        self.assertEqual(rc, 1)
        data = load(os.path.join(tmp, "sources.json"))
        by_label = {s["variants"][0]["label"]: s for s in data["sources"]}
        self.assertEqual(by_label["1"]["status"], "error")
        self.assertTrue(any("RETRACTED" in c["detail"] and "retraction-watch" in c["detail"] for c in by_label["1"]["checks"]))
        self.assertEqual(by_label["2"]["status"], "ok")
        self.assertTrue(any(c["check"] == "resolves" and c["result"] == "fail" for c in by_label["3"]["checks"]))
        self.assertTrue(any(c["check"] == "ids_agree" and c["result"] == "fail" for c in by_label["4"]["checks"]))
        # the bad entry 4 shares a PMID with entry 1 but must not drag its wrong DOI into entry 1's source
        self.assertFalse(any(c["check"] == "ids_agree" for c in by_label["1"]["checks"]))
        self.assertNotEqual(by_label["1"]["sid"], by_label["4"]["sid"])
        self.assertTrue(any(c["check"] == "found_by_search" and c["result"] == "fail" for c in by_label["5"]["checks"]))
        report = read(os.path.join(tmp, "mechanical_report.md"))
        self.assertIn("Possible fabricated", report)
        self.assertTrue(os.path.getsize(os.path.join(tmp, "search_log.jsonl")) > 0)


    def _doc(self, name, text):
        tmp = os.path.join(self.home, name)
        os.makedirs(tmp)
        doc = os.path.join(tmp, "doc.md")
        with open(doc, "w") as fh:
            fh.write(text)
        quiet(ex.main, [doc, "--out", os.path.join(tmp, "citations.json")])
        return tmp

    def test_journal_refs_with_url_or_pressure_are_searched_and_fail(self):
        sc._fetch = FakeNet()
        tmp = self._doc("w3", "Short sleep doubles symptoms [1]. Fasting lowers pressure [2].\n\n## References\n\n"
                        "1. Okonkwo R, Hale T. Short sleep duration doubles depressive symptoms in adolescents. J Adolesc Health. "
                        "2021;68(4):712-719. https://www.example.org/article/fulltext\n"
                        "2. Hartwell JP, Okafor L. Intermittent fasting lowers blood pressure in older adults: a randomized trial. "
                        "Lancet. 2019;393(10180):1321-1330.\n")
        rc, _ = quiet(cc.main, [os.path.join(tmp, "citations.json"), "--out", tmp])
        self.assertEqual(rc, 1)
        srcs = load(os.path.join(tmp, "sources.json"))["sources"]
        self.assertEqual([s["status"] for s in srcs], ["error", "error"])
        for s in srcs:
            self.assertTrue(any(c["check"] == "found_by_search" and c["result"] == "fail" for c in s["checks"]))

    def test_web_source_is_searched_and_warned(self):
        sc._fetch = FakeNet()
        tmp = self._doc("w4", "A fact sheet says so [1].\n\n## References\n\n1. World Health Organization. Example fact sheet. "
                        "Published 2023. https://www.example.org/fact-sheet\n")
        rc, _ = quiet(cc.main, [os.path.join(tmp, "citations.json"), "--out", tmp])
        self.assertEqual(rc, 0)
        src = load(os.path.join(tmp, "sources.json"))["sources"][0]
        self.assertEqual(src["status"], "warn")
        self.assertTrue(any(c["check"] == "found_by_search" and "open the URL" in c["detail"] for c in src["checks"]))
        rc, _ = quiet(cc.main, [os.path.join(tmp, "citations.json"), "--out", tmp, "--no-search"])
        self.assertEqual(load(os.path.join(tmp, "sources.json"))["sources"][0]["status"], "unchecked")
        self.assertIn("INFO found_by_search: web source", read(os.path.join(tmp, "mechanical_report.md")))  # info shown

    def test_no_search_is_a_warning_not_a_fabrication(self):
        sc._fetch = FakeNet()
        tmp = self._doc("w5", "Only 6 of 53 were confirmed [1].\n\n## References\n\n1. Begley CG, Ellis LM. Drug development: raise "
                        "standards for preclinical cancer research. Nature. 2012;483(7391):531-533.\n")
        rc, _ = quiet(cc.main, [os.path.join(tmp, "citations.json"), "--out", tmp, "--no-search"])
        self.assertEqual(rc, 0)
        src = load(os.path.join(tmp, "sources.json"))["sources"][0]
        self.assertEqual(src["status"], "warn")
        self.assertNotIn("Possible fabricated", read(os.path.join(tmp, "mechanical_report.md")))

    def test_failed_lookup_is_incomplete_not_missing(self):
        class Down(FakeNet):
            def __call__(self, url, headers, timeout):
                if "clinicaltrials.gov" in url or "efetch.fcgi" in url:
                    self.calls.append(url)
                    return 503, b"", {}
                return FakeNet.__call__(self, url, headers, timeout)
        sc._fetch = Down()
        time.sleep = lambda s: None
        tmp = self._doc("w6", "Registered as NCT04368728. Clean letter [1]. Trial [2].\n\n## References\n\n"
                        "1. Ibarra L. Clean Crossref work. Ex Lett. 2020;7:10-20. doi:10.5555/clean.2\n"
                        "2. Nguyen B. Clean record with no notices. Ex Rev. 2015;3. PMID: 55555555\n")
        rc, out = quiet(cc.main, [os.path.join(tmp, "citations.json"), "--out", tmp])
        self.assertEqual(rc, 2)
        self.assertTrue(os.path.exists(os.path.join(tmp, "sources.json")))
        report = read(os.path.join(tmp, "mechanical_report.md"))
        self.assertIn("Incomplete run", report)
        self.assertNotIn("NOT FOUND", report)  # a failed lookup is never reported as a missing record
        srcs = {s["key"]: s for s in load(os.path.join(tmp, "sources.json"))["sources"]}
        self.assertEqual(srcs["doi:10.5555/clean.2"]["status"], "ok")
        for key in ("nct:NCT04368728", "pmid:55555555"):
            self.assertTrue(any(c["check"] == "lookup" for c in srcs[key]["checks"]), key)
            self.assertEqual(srcs[key]["status"], "warn")

    @unittest.skipIf(sc.fcntl is None, "flock not available on this platform")
    def test_crossref_lock_is_held_for_the_whole_request(self):
        held = {}

        def probe(url, headers, timeout):
            with open(os.path.join(self.home, "ratelimit", "crossref.inflight.lock"), "a+") as fh:
                try:
                    sc.fcntl.flock(fh, sc.fcntl.LOCK_EX | sc.fcntl.LOCK_NB)
                    sc.fcntl.flock(fh, sc.fcntl.LOCK_UN)
                    held[url] = False
                except OSError:
                    held[url] = True
            return 200, b"{}", {}
        os.makedirs(os.path.join(self.home, "ratelimit"), exist_ok=True)
        sc._fetch = probe
        sc.get("https://api.crossref.org/works/10.5555/x", "crossref", use_cache=False)
        sc.get("https://api.crossref.org/works?query=x", "crossref_search", use_cache=False)
        sc.get("https://www.ebi.ac.uk/europepmc/x", "epmc", use_cache=False)
        self.assertEqual(list(held.values()), [True, True, False])

    def test_cite_format_json_exit_code(self):
        sc._fetch = FakeNet()
        rc, out = quiet(cf.main, ["--json", "99999999"])
        self.assertEqual(rc, 1)
        self.assertIsNone(json.loads(out)["99999999"])
        rc, out = quiet(cf.main, ["--json", "55555555"])
        self.assertEqual(rc, 0)

    def test_litsearch_argument_errors(self):
        sc._fetch = FakeNet()
        self.assertEqual(quiet(ls.main, ["log", "--log", os.path.join(self.home, "none.jsonl")])[0], 1)
        self.assertEqual(quiet(ls.main, ["doi", "notadoi"])[0], 2)
        self.assertEqual(len(sc._fetch.calls), 0)

    def test_retracted_source_cited_by_doi_and_pmid_is_one_source(self):
        sc._fetch = FakeNet()
        tmp = os.path.join(self.home, "work2")
        os.makedirs(tmp)
        a, b = os.path.join(tmp, "a.md"), os.path.join(tmp, "b.md")
        with open(a, "w") as fh:
            fh.write("Claim one [1].\n\n## References\n\n1. Garcia-Lopez A. A randomized trial of example therapy in example patients. "
                     "J Ex. 2019. PMID: 11111111\n")
        with open(b, "w") as fh:
            fh.write("Claim two [1].\n\n## References\n\n1. Garcia-Lopez A. A randomized trial of example therapy in example patients. "
                     "J Ex. 2019. doi:10.5555/EX.2019.001\n")
        quiet(ex.main, [a, b, "--out", os.path.join(tmp, "citations.json")])
        quiet(cc.main, [os.path.join(tmp, "citations.json"), "--out", tmp])
        srcs = load(os.path.join(tmp, "sources.json"))["sources"]
        self.assertEqual(len(srcs), 1)
        self.assertEqual(srcs[0]["key"], "pmid:11111111")
        self.assertEqual(len(srcs[0]["uses"]), 2)
        self.assertEqual(sum(1 for c in srcs[0]["checks"] if c["check"] == "notice" and c["result"] == "fail"), 1)


class BatchAndCompile(unittest.TestCase):
    def make_work(self):
        tmp = tempfile.mkdtemp()

        def src(sid, key, status, checks, uses, record=True):
            return {"sid": sid, "key": key, "status": status, "checks": checks, "notices": [], "ids": {},
                    "variants": [{"text": "typed " + sid, "doc": "d.md", "label": sid, "entry_id": "D1:" + sid, "source": "reference_list"}],
                    "record": {"title": "T " + sid, "abstract": "A " + sid, "url": "https://example.org/" + sid} if record else None,
                    "uses": [{"use_id": u, "doc": "d.md", "location": "Intro ¶1", "marker": "[1]", "context": "Sentence %s." % u,
                              "clause": "Clause %s" % u, "paragraph": "P", "in_table": u.endswith("T")} for u in uses]}
        data = {"meta": {}, "problems": [], "sources": [
            src("S0001", "pmid:1", "ok", [], ["U0001", "U0002", "U0003T"]),
            dict(src("S0002", "doi:10.1/x", "error", [{"check": "notice", "result": "fail", "detail": "RETRACTED"}], ["U0004"]),
                 notices=[{"kind": "retraction", "label": "RetractionIn", "ref": "Ex J. 2021;1:1.", "via": "pubmed"}]),
            src("S0003", "ref:d.md:3", "error", [{"check": "resolves", "result": "fail", "detail": "missing"}], ["U0005"], record=False),
            src("S0004", "pmid:4", "error", [{"check": "first_author", "result": "fail", "detail": "x"}], ["U0006"]),
        ]}
        with open(os.path.join(tmp, "sources.json"), "w") as fh:
            json.dump(data, fh)
        return tmp

    def test_batches_verdicts_and_delta(self):
        tmp = self.make_work()
        try:
            rc, out = quiet(mb.main, [tmp, "--skip-tables", "--max-uses", "2"])
            claims = {c["claim_id"]: c for c in load(os.path.join(tmp, "claims.json"))}
            self.assertTrue(claims["U0001.S0001"]["verify"])
            self.assertFalse(claims["U0003T.S0001"]["verify"])  # table row
            self.assertTrue(claims["U0004.S0002"]["verify"])  # retracted sources are still checked
            self.assertFalse(claims["U0005.S0003"]["verify"])  # unresolved
            self.assertFalse(claims["U0006.S0004"]["verify"])  # metadata mismatch
            manifest = load(os.path.join(tmp, "batches", "manifest.json"))
            self.assertEqual([m["claims"] for m in manifest], [2, 1])  # whole sources, first-fit decreasing
            prompt = read(os.path.join(tmp, "prompts", "verify_batch_01.md"))
            self.assertNotIn("{{", prompt)
            self.assertIn(os.path.join(tmp, "verdicts", "verify_batch_01.json"), prompt)
            rc, out = quiet(cr.main, [tmp, "--status"])
            self.assertEqual(rc, 1)
            self.assertIn("needs verify", out)
            V = os.path.join(tmp, "verdicts")
            dump({"batch": "batch_01", "pass": "verify", "results": [
                {"claim_id": "U0001.S0001", "verdict": "supported", "evidence": "A S0001", "evidence_location": "abstract", "basis": "abstract"},
                {"claim_id": "U0002.S0001", "verdict": "partially_supported", "evidence": "A S0001", "evidence_location": "abstract", "basis": "abstract",
                 "problem": "overstated", "suggested_fix": "softer"},
                {"claim_id": "U9999.S0001", "verdict": "supported", "evidence": "x", "evidence_location": "abstract", "basis": "abstract"},
            ]}, os.path.join(V, "verify_batch_01.json"))
            dump({"batch": "batch_01", "pass": "challenge", "results": [
                {"claim_id": "U0002.S0001", "verdict": "supported", "evidence": "A S0001", "evidence_location": "full text", "basis": "full_text"}]},
                os.path.join(V, "challenge_batch_01.json"))
            rc, out = quiet(cr.main, [tmp])
            rows = {r["claim_id"]: r for r in load(os.path.join(tmp, "final_results.json"))}
            self.assertEqual(rows["U0002.S0001"]["final"], "supported")  # challenger wins
            self.assertEqual(rows["U0002.S0001"]["decided_by"], "challenge")
            self.assertEqual(rows["U0004.S0002"]["final"], "not_checked")  # batch_02 never ran: partial run still compiles
            self.assertEqual(rc, 1)
            report = read(os.path.join(tmp, "verification_report.md"))
            self.assertIn("unknown claim_id 'U9999.S0001'", report)
            self.assertIn("cited at d.md Intro ¶1: Clause U0004", report)  # fix-first names where the bad source is cited
            self.assertIn("cited at d.md Intro ¶1: Clause U0005", report)
            self.assertIn("contradicted", "".join(cr.VERDICTS))
            # delta round: same words -> carried; changed words -> verified again
            prev = os.path.join(tmp, "final_results.json")
            data = load(os.path.join(tmp, "sources.json"))
            data["sources"][0]["uses"][1]["clause"] = "Clause U0002 rewritten"
            dump(data, os.path.join(tmp, "sources.json"))
            quiet(mb.main, [tmp, "--skip-tables", "--previous", prev])
            claims = {c["claim_id"]: c for c in load(os.path.join(tmp, "claims.json"))}
            self.assertFalse(claims["U0001.S0001"]["verify"])
            self.assertEqual(claims["U0001.S0001"]["carried"]["final"], "supported")
            self.assertTrue(claims["U0002.S0001"]["verify"])
            self.assertTrue(os.path.isdir(os.path.join(tmp, "verdicts.prev")))  # batches changed: old verdicts set aside
        finally:
            shutil.rmtree(tmp)

    def test_claim_citing_retracted_source_is_open_even_if_supported(self):
        tmp = self.make_work()
        try:
            quiet(mb.main, [tmp])
            batches = load(os.path.join(tmp, "batches", "manifest.json"))
            V = os.path.join(tmp, "verdicts")
            for m in batches:
                b = load(os.path.join(tmp, "batches", m["batch"] + ".json"))
                dump({"batch": m["batch"], "pass": "verify", "results": [
                    {"claim_id": c["claim_id"], "verdict": "supported", "evidence": "A", "evidence_location": "abstract", "basis": "abstract"}
                    for src in b["sources"] for c in src["claims"]]}, os.path.join(V, "verify_%s.json" % m["batch"]))
            rc, _ = quiet(cr.main, [tmp])
            items = load(os.path.join(tmp, "open_items.json"))
            self.assertEqual([c["claim_id"] for c in items["claims"]], ["U0004.S0002"])
            self.assertTrue(items["claims"][0]["source_retracted"])
            report = read(os.path.join(tmp, "verification_report.md"))
            self.assertIn("Supported; source RETRACTED", report)
            self.assertIn("Source is retracted: replace it.", report)
            rc, out = quiet(cr.main, [tmp, "--status"])
            self.assertEqual(rc, 0, out)
        finally:
            shutil.rmtree(tmp)

    def test_delta_ignores_renumbered_markers(self):
        tmp = self.make_work()
        try:
            data = load(os.path.join(tmp, "sources.json"))
            u = data["sources"][0]["uses"][0]
            u["marker"], u["clause"] = "[3]", "Vaccine efficacy was 95% [3]"
            dump(data, os.path.join(tmp, "sources.json"))
            prev = os.path.join(tmp, "prev.json")
            dump([{"source_key": "pmid:1", "clause": "Vaccine efficacy was 95% [3]", "marker": "[3]", "context": "x",
                   "final": "supported", "evidence": "95%"}], prev)
            u["marker"], u["clause"] = "[4]", "Vaccine efficacy was 95% [4]"  # a reference was inserted above
            dump(data, os.path.join(tmp, "sources.json"))
            quiet(mb.main, [tmp, "--previous", prev])
            c = {x["claim_id"]: x for x in load(os.path.join(tmp, "claims.json"))}["U0001.S0001"]
            self.assertFalse(c["verify"])
            self.assertEqual(c["carried"]["final"], "supported")
            self.assertEqual(mb.claim_key("Rates fell [2-4] sharply [^3]"), mb.claim_key("Rates fell [5-7] sharply [^4]"))
        finally:
            shutil.rmtree(tmp)

    def test_prompts_log_agent_lookups_to_the_work_folder(self):
        tmp = self.make_work()
        try:
            quiet(mb.main, [tmp])
            prompt = read(os.path.join(tmp, "prompts", "verify_batch_01.md"))
            self.assertIn('CITECHECK_LOG="%s"' % os.path.join(os.path.abspath(tmp), "search_log.jsonl"), prompt)
        finally:
            shutil.rmtree(tmp)

    def test_malformed_verdict_files_and_status(self):
        tmp = self.make_work()
        try:
            quiet(mb.main, [tmp])
            V = os.path.join(tmp, "verdicts")
            dump([{"claim_id": "U0001.S0001"}], os.path.join(V, "verify_batch_01.json"))  # a bare list
            rc, out = quiet(cr.main, [tmp, "--status"])
            self.assertIn("verify file malformed", out)
            dump({"batch": "batch_01", "pass": "verify", "results": ["supported", {"claim_id": "U0001.S0001", "verdict": "supported",
                  "evidence": "A", "evidence_location": "abstract", "basis": "abstract"}]}, os.path.join(V, "verify_batch_01.json"))
            with open(os.path.join(V, "challenge_batch_09.json"), "w") as fh:
                fh.write("[]")
            rc, out = quiet(cr.main, [tmp])  # must not crash
            report = read(os.path.join(tmp, "verification_report.md"))
            self.assertIn("non-object result ignored", report)
            self.assertIn("challenge_batch_09.json: expected an object with a results list", report)
            # right count, wrong ids: still incomplete
            b1 = load(os.path.join(tmp, "batches", "batch_01.json"))
            n = sum(len(src["claims"]) for src in b1["sources"])
            dump({"batch": "batch_01", "pass": "verify", "results": [{"claim_id": "U0001.S0001", "verdict": "supported"}] * n},
                 os.path.join(V, "verify_batch_01.json"))
            rc, out = quiet(cr.main, [tmp, "--status"])
            self.assertIn("batch_01", out.split("pending:")[1])
            if n > 1:
                self.assertIn("verify incomplete", out)
        finally:
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
