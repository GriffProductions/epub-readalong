"""Tests with a synthetic EPUB built in-test. Run: python -m pytest tests/
or plain: python -m unittest discover tests"""
import json
import os
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from readalong import build_marks, open_epub, segment_utterances
from readalong.core import page_turn_events

CONTAINER = """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""

OPF = """<?xml version="1.0"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="id">urn:uuid:test</dc:identifier>
    <dc:title>Test Book</dc:title><dc:creator>Test Author</dc:creator>
    <dc:language>en</dc:language>
  </metadata>
  <manifest>
    <item id="ch2" href="ch2.xhtml" media-type="application/xhtml+xml"/>
    <item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine><itemref idref="ch1"/><itemref idref="ch2"/></spine>
</package>"""

CH1 = """<html xmlns="http://www.w3.org/1999/xhtml"><body>
<h1>Chapter One</h1>
<p>It was a bright day. The reader opened the book! Would the page turn itself?</p>
<p>Yes. It would.</p>
</body></html>"""

CH2 = """<html xmlns="http://www.w3.org/1999/xhtml"><body>
<h1>Chapter Two</h1>
<p>""" + ("A sentence that keeps the second chapter going. " * 40) + """</p>
</body></html>"""


def make_epub(path):
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml", CONTAINER)
        zf.writestr("OEBPS/content.opf", OPF)
        zf.writestr("OEBPS/ch1.xhtml", CH1)
        zf.writestr("OEBPS/ch2.xhtml", CH2)


class TestReadalong(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.epub = os.path.join(self.tmp.name, "book.epub")
        make_epub(self.epub)
        self.book = open_epub(self.epub)

    def tearDown(self):
        self.tmp.cleanup()

    def test_spine_order_follows_opf_not_manifest(self):
        self.assertEqual([i.href for i in self.book.spine],
                         ["OEBPS/ch1.xhtml", "OEBPS/ch2.xhtml"])
        self.assertEqual(self.book.title, "Test Book")
        self.assertEqual(self.book.creator, "Test Author")

    def test_text_extraction(self):
        self.assertIn("Chapter One", self.book.spine[0].text)
        self.assertIn("Would the page turn itself?", self.book.spine[0].text)

    def test_segmentation(self):
        utts = segment_utterances("One. Two! Three? Four")
        self.assertEqual([u[2] for u in utts], ["One.", "Two!", "Three?", "Four"])
        for start, end, text in utts:
            self.assertEqual("One. Two! Three? Four"[start:end], text)

    def test_marks_monotonic_and_offsets_valid(self):
        marks = build_marks(self.book, chars_per_page=200)
        prev = -1
        for u in marks["utterances"]:
            m = u["mark"]
            self.assertGreater(m["global_start"], prev)
            prev = m["global_start"]
            spine_text = self.book.spine[m["spine_index"]].text
            self.assertEqual(spine_text[m["char_start"]:m["char_end"]], u["text"])
            self.assertIsNotNone(m["element_path"])

    def test_page_assignment_and_turn_events(self):
        marks = build_marks(self.book, chars_per_page=200)
        pages = [u["page"] for u in marks["utterances"]]
        self.assertEqual(pages, sorted(pages))          # never goes backwards
        self.assertGreater(marks["estimated_pages"], 5)
        events = page_turn_events(marks)
        self.assertEqual(len(events), len(set(pages)) - 1)
        for idx in events:                              # each event starts a new page
            self.assertNotEqual(marks["utterances"][idx]["page"],
                                marks["utterances"][idx - 1]["page"])

    def test_marks_json_roundtrip(self):
        marks = build_marks(self.book)
        self.assertEqual(json.loads(json.dumps(marks))["format"],
                         "epub-readalong-marks/1")

    def test_rejects_non_epub(self):
        bad = os.path.join(self.tmp.name, "bad.epub")
        with zipfile.ZipFile(bad, "w") as zf:
            zf.writestr("hello.txt", "hi")
        with self.assertRaises(ValueError):
            open_epub(bad)


if __name__ == "__main__":
    unittest.main()
