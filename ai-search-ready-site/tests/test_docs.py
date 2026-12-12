"""Checks on the skill's own Markdown. Run: python3 -m unittest discover -s tests -v

  * an escape instruction must change something: "`<` as `<`" means an escape sequence such as
    \\u003c was decoded when the file was written;
  * a path to a file in this skill (scripts/..., references/..., examples/...) must exist;
  * examples/generated/ must be exactly what the command in examples/README.md produces today.
"""
from __future__ import annotations

import filecmp
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import make_fixture as fx  # noqa: E402

SKILL = os.path.dirname(HERE)
TOP_DIRS = ("scripts", "references", "templates", "examples", "tests")


def markdown_files():
    for dirpath, dirnames, filenames in os.walk(SKILL):
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d != "__pycache__"]
        for name in filenames:
            if name.endswith(".md"):
                yield os.path.join(dirpath, name)


class DocsTests(unittest.TestCase):
    def test_escape_instructions_are_not_no_ops(self):
        same = re.compile(r"`([<>&])` as `\1`")
        for path in markdown_files():
            with open(path, encoding="utf-8") as fh:
                for n, line in enumerate(fh, 1):
                    self.assertIsNone(same.search(line), "%s:%d: %s" % (os.path.relpath(path, SKILL), n, line.strip()))
        with open(os.path.join(SKILL, "SKILL.md"), encoding="utf-8") as fh:
            self.assertIn("`\\u003c`", fh.read())
        with open(os.path.join(SKILL, "references", "gotchas.md"), encoding="utf-8") as fh:
            self.assertIn("`\\u003c`, `\\u003e`, `\\u0026`", fh.read())

    def test_skill_relative_paths_exist(self):
        # backticked or linked paths such as `examples/generated/public/llms.txt` or (references/x.md)
        token = re.compile(r"[`(]((?:%s)/[^`()\s*<>{}$]+)[`)]" % "|".join(TOP_DIRS))
        missing = []
        for path in markdown_files():
            base = os.path.dirname(path)
            with open(path, encoding="utf-8") as fh:
                for n, line in enumerate(fh, 1):
                    for ref in token.findall(line):
                        ref = ref.rstrip(".,:;")
                        if not (os.path.exists(os.path.join(SKILL, ref)) or os.path.exists(os.path.join(base, ref))):
                            missing.append("%s:%d: %s" % (os.path.relpath(path, SKILL), n, ref))
        self.assertEqual(missing, [])

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_examples_generated_are_current(self):
        with tempfile.TemporaryDirectory() as d:
            tree = fx.build_sample_tree(os.path.join(d, "sample-site"))
            out = os.path.join(d, "generated")
            gen = subprocess.run(
                ["node", os.path.join(SKILL, "scripts", "build_seo.mjs"), "--data",
                 os.path.join(SKILL, "templates", "site.example.json"), "--root", tree,
                 "--out", os.path.join(out, "public"), "--fragments", os.path.join(out, "seo"),
                 "--today", "2026-06-01", "--no-git"], capture_output=True, text=True)
            self.assertEqual(gen.returncode, 0, gen.stderr)
            shipped = os.path.join(SKILL, "examples", "generated")

            def files(root):
                return sorted(os.path.relpath(os.path.join(dp, f), root)
                              for dp, _, fs in os.walk(root) for f in fs)
            self.assertEqual(files(out), files(shipped))
            stale = [f for f in files(out) if not filecmp.cmp(os.path.join(out, f), os.path.join(shipped, f), shallow=False)]
            self.assertEqual(stale, [], "regenerate examples/generated with the command in examples/README.md")


if __name__ == "__main__":
    unittest.main()
