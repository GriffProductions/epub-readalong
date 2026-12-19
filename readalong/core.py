"""Core: EPUB -> spine documents -> utterances -> locator marks -> pages.

An EPUB has no fixed pages; pagination depends on viewport, font, and
margins. So a "book point" is not a page number. It is a stable locator:
(spine index, character offset range within that document, global offset).
Page boundaries are *derived* from layout parameters (chars per page) at
read time. A TTS queue walks utterances in order; when the current
utterance's mark crosses into the next estimated page, the reader turns
the page. Marks survive re-layout because they address text, not pages.

Stdlib only. No DRM handling: works on EPUB files the user possesses.
"""
from __future__ import annotations

import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET

NS = {
    "container": "urn:oasis:names:tc:opendocument:xmlns:container",
    "opf": "http://www.idpf.org/2007/opf",
    "dc": "http://purl.org/dc/elements/1.1/",
    "xhtml": "http://www.w3.org/1999/xhtml",
}

# Block-level elements whose text forms reading-order paragraphs.
BLOCK_TAGS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote", "div", "section", "article"}

_SENTENCE_RE = re.compile(r"[^.!?…]+[.!?…]+[\"'”’)\]]*\s*|[^.!?…]+$", re.DOTALL)
_WS_RE = re.compile(r"\s+")


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


@dataclass
class SpineItem:
    index: int
    href: str          # path inside the zip
    idref: str
    text: str = ""     # extracted plain text, paragraphs joined by \n\n
    paragraphs: list = field(default_factory=list)  # list[(element_path, text)]


@dataclass
class EpubBook:
    path: str
    title: str = ""
    creator: str = ""
    spine: list = field(default_factory=list)  # list[SpineItem]


def open_epub(path: str | Path) -> EpubBook:
    """Open an EPUB, resolve container -> OPF -> spine, extract text."""
    path = str(path)
    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
        if "META-INF/container.xml" not in names:
            raise ValueError("not an EPUB: missing META-INF/container.xml")
        container = ET.fromstring(zf.read("META-INF/container.xml"))
        rootfile = container.find(".//container:rootfile", NS)
        if rootfile is None:
            raise ValueError("container.xml has no rootfile")
        opf_path = rootfile.get("full-path")
        opf = ET.fromstring(zf.read(opf_path))
        opf_dir = posixpath.dirname(opf_path)

        book = EpubBook(path=path)
        title_el = opf.find(".//dc:title", NS)
        creator_el = opf.find(".//dc:creator", NS)
        book.title = (title_el.text or "").strip() if title_el is not None else ""
        book.creator = (creator_el.text or "").strip() if creator_el is not None else ""

        manifest = {}
        for item in opf.findall(".//opf:manifest/opf:item", NS):
            manifest[item.get("id")] = item.get("href")

        spine_el = opf.find(".//opf:spine", NS)
        if spine_el is None:
            raise ValueError("OPF has no spine")
        for idx, itemref in enumerate(spine_el.findall("opf:itemref", NS)):
            idref = itemref.get("idref")
            href = manifest.get(idref, "")
            zip_path = posixpath.normpath(posixpath.join(opf_dir, href)) if opf_dir else href
            item = SpineItem(index=idx, href=zip_path, idref=idref)
            if zip_path in names:
                item.paragraphs = _extract_paragraphs(zf.read(zip_path))
                item.text = "\n\n".join(t for _, t in item.paragraphs)
            book.spine.append(item)
    return book


def _extract_paragraphs(xhtml_bytes: bytes) -> list:
    """Extract (element_path, text) for leaf block elements in order.

    Element path is a CFI-flavoured address like /html/body/section[1]/p[3],
    stable enough to re-locate the paragraph in the source document.
    """
    try:
        root = ET.fromstring(xhtml_bytes)
    except ET.ParseError:
        # Fall back to tag-stripping for malformed documents.
        text = re.sub(r"<[^>]+>", " ", xhtml_bytes.decode("utf-8", "replace"))
        text = _WS_RE.sub(" ", text).strip()
        return [("/text", text)] if text else []

    out = []

    def walk(el, path):
        tag = _local(el.tag)
        children = list(el)
        child_blocks = [c for c in children if _local(c.tag) in BLOCK_TAGS]
        if tag in BLOCK_TAGS and not child_blocks:
            text = _WS_RE.sub(" ", "".join(el.itertext())).strip()
            if text:
                out.append((path, text))
            return
        counts = {}
        for child in children:
            ctag = _local(child.tag)
            counts[ctag] = counts.get(ctag, 0) + 1
            walk(child, f"{path}/{ctag}[{counts[ctag]}]")

    walk(root, "/" + _local(root.tag))
    if not out:
        text = _WS_RE.sub(" ", "".join(root.itertext())).strip()
        if text:
            out.append(("/" + _local(root.tag), text))
    return out


def segment_utterances(text: str) -> list:
    """Split text into sentence utterances: list[(start, end, utterance)]."""
    utterances = []
    for m in _SENTENCE_RE.finditer(text):
        raw = m.group(0)
        stripped = raw.strip()
        if not stripped:
            continue
        start = m.start() + (len(raw) - len(raw.lstrip()))
        utterances.append((start, start + len(stripped), stripped))
    return utterances


def build_marks(book: EpubBook, chars_per_page: int = 1800) -> dict:
    """Build the marks file: utterance -> locator mark -> estimated page.

    Page numbers are estimates derived from chars_per_page; the marks
    themselves (spine index + offsets) are layout-independent.
    """
    if chars_per_page <= 0:
        raise ValueError("chars_per_page must be positive")
    utterances = []
    global_offset = 0
    for item in book.spine:
        # Map paragraph spans inside item.text for element-path lookup.
        para_spans = []
        cursor = 0
        for element_path, ptext in item.paragraphs:
            para_spans.append((cursor, cursor + len(ptext), element_path))
            cursor += len(ptext) + 2  # "\n\n" joiner
        for start, end, text in segment_utterances(item.text):
            element_path = next(
                (p for s, e, p in para_spans if s <= start < e), None
            )
            g_start = global_offset + start
            utterances.append({
                "index": len(utterances),
                "text": text,
                "mark": {
                    "spine_index": item.index,
                    "href": item.href,
                    "element_path": element_path,
                    "char_start": start,
                    "char_end": end,
                    "global_start": g_start,
                    "global_end": global_offset + end,
                },
                "page": g_start // chars_per_page,
            })
        global_offset += len(item.text) + 2
    total_chars = max(global_offset - 2, 0)
    return {
        "format": "epub-readalong-marks/1",
        "title": book.title,
        "creator": book.creator,
        "layout": {"chars_per_page": chars_per_page},
        "total_chars": total_chars,
        "estimated_pages": (total_chars + chars_per_page - 1) // chars_per_page if total_chars else 0,
        "spine": [{"index": i.index, "href": i.href, "chars": len(i.text)} for i in book.spine],
        "utterances": utterances,
    }


def page_turn_events(marks: dict) -> list:
    """Utterance indices where playback crosses into a new page.

    This is the event stream a reader consumes: speak utterances in order;
    before speaking an utterance whose index is in this list (and not the
    first), turn the page.
    """
    events = []
    prev_page = None
    for u in marks["utterances"]:
        if prev_page is not None and u["page"] != prev_page:
            events.append(u["index"])
        prev_page = u["page"]
    return events
