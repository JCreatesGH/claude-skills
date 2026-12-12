"""Live smoke tests against the public APIs. Skipped unless CITECHECK_LIVE=1:

    CITECHECK_LIVE=1 python3 -m unittest tests.test_live -v

About 15 small requests. They depend on the outside world: if a record changes (a new notice, a re-indexed DOI) a test
can fail without any bug in the scripts. Uses a throwaway cache so earlier runs cannot hide a problem.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

LIVE = os.environ.get("CITECHECK_LIVE") == "1"


@unittest.skipUnless(LIVE, "set CITECHECK_LIVE=1 to run live API tests")
class Live(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = tempfile.mkdtemp(prefix="citecheck-live-")
        import scholarly
        cls.sc = scholarly
        scholarly.HOME = cls.home
        scholarly.settings["log_path"] = os.path.join(cls.home, "log.jsonl")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.home, ignore_errors=True)

    def test_retracted_paper_pubmed_and_crossref(self):
        rec = self.sc.pubmed_fetch(["9500320"])["9500320"]
        kinds = [n["kind"] for n in rec["notices"]]
        self.assertIn("retraction", kinds)
        self.assertIn("Retracted Publication", rec["pubtypes"])
        cr = self.sc.crossref_work(rec["doi"])
        self.assertTrue(any(n["kind"] == "retraction" for n in cr["notices"]))
        self.assertFalse(cr["title"].upper().startswith("RETRACTED"))  # prefix stripped

    def test_fabricated_doi_does_not_exist(self):
        self.assertIsNone(self.sc.crossref_work("10.1056/NEJMoa1899999"))
        self.assertFalse(self.sc.doi_registered("10.1056/NEJMoa1899999"))

    def test_datacite_doi(self):
        self.assertIsNone(self.sc.crossref_work("10.48550/arXiv.1706.03762"))
        self.assertTrue(self.sc.doi_registered("10.48550/arXiv.1706.03762"))
        self.assertIn("Attention", self.sc.datacite_work("10.48550/arXiv.1706.03762")["title"])

    def test_trial_registry(self):
        self.assertIsNotNone(self.sc.ctgov_study("NCT04368728"))
        self.assertIsNone(self.sc.ctgov_study("NCT99999999"))

    def test_europe_pmc_maps_doi_to_pmid(self):
        got = self.sc.epmc_lookup(["10.1371/journal.pmed.0020124"], [], tag="live-test")
        self.assertEqual(got["10.1371/journal.pmed.0020124"]["pmid"], "16060722")


if __name__ == "__main__":
    unittest.main()
