# epub-readalong

Open-source EPUB read-aloud with page-turn synchronization — built out of
frustration with Kindle + iPhone Speak Screen: Speak Screen reads the
visible page and stops, because it has no model of the book underneath.
Amazon's Assistive Reader works only on Amazon's terms (eligible books,
their player, their voices). This project owns the whole loop instead:
your EPUB file, your marks, your voice, pages that turn themselves.

No DRM stripping. Works on EPUB files you possess.

## The idea: book points, not pages

An EPUB has no fixed pages — pagination depends on screen size, font, and
margins. So the stable unit is a **mark** (locator): spine index +
character offset range + element path, a CFI-style address into the text.
Marks are computed once and stored. Page boundaries are *derived* from
layout parameters (viewport, font size → chars per page) at read time.

Playback is an utterance queue: the book is segmented into sentences, each
sentence carries its mark, text-to-speech speaks them in order, and when
the current utterance's mark crosses into the next derived page, the
reader turns the page and highlights the sentence being spoken. Resize
the font and the marks still point at the same words; only the derived
pages change.

## Architecture

```
EPUB file
  └─ container.xml → OPF → spine (reading order)
       └─ XHTML documents → block text extraction (element paths kept)
            └─ sentence segmentation → utterances
                 └─ marks: {spine_index, href, element_path,
                            char_start, char_end, global_start, global_end}
                      └─ page derivation from layout (chars/page)
                           └─ TTS queue → highlight + page-turn events
```

Two implementations of the same model:

- **`readalong/`** — Python package, stdlib only. Computes and stores the
  marks file (JSON) from an EPUB:
  `python -m readalong book.epub --chars-per-page 1800 -o marks.json`
- **`web/index.html`** — single-page reader, no build step, no CDN (zip
  inflation via `DecompressionStream`). Utterances with marks → pages
  from viewport/font → `speechSynthesis` queue with sentence
  highlighting and automatic page turns.
- **`apps-script/Code.gs`** — thin Drive backend: lists/serves EPUBs
  from one Drive folder as JSON. Serves no HTML.

**Decided architecture (Dec 19, 2026):** Google Drive is the library,
the reader is a static page on GitHub Pages, and the current book
(raw bytes + title + progress mark) is cached in IndexedDB on the
device so reopening resumes without re-picking or re-fetching. Apps
Script is backend only — the reader never runs in its sandboxed
iframe. GitHub Pages stores no books; it serves only the reader code.
Setup: [docs/drive-library.md](docs/drive-library.md). Why a website
beats an iPhone app first (no $99/year toll, no 7-day signing expiry),
and the honest limits (iOS lock-screen/background speech, cache
eviction): [docs/hosting.md](docs/hosting.md).

## Marks file format

```json
{
  "format": "epub-readalong-marks/1",
  "title": "...", "creator": "...",
  "layout": {"chars_per_page": 1800},
  "total_chars": 412345, "estimated_pages": 230,
  "spine": [{"index": 0, "href": "OEBPS/ch1.xhtml", "chars": 18234}],
  "utterances": [
    {"index": 0, "text": "It was a bright day.",
     "mark": {"spine_index": 0, "href": "OEBPS/ch1.xhtml",
              "element_path": "/html/body[1]/p[1]",
              "char_start": 0, "char_end": 20,
              "global_start": 0, "global_end": 20},
     "page": 0}
  ]
}
```

## Quick start

```sh
python -m readalong your-book.epub --summary
python -m readalong your-book.epub --chars-per-page 1800 -o marks.json
python -m unittest discover tests   # synthetic-EPUB test suite

# web prototype: open web/index.html, or serve it:
python -m http.server --directory web 8000
```

## Pre-generated chapter audio

iOS Lockdown Mode disables the Web Speech API, and per-sentence
cross-origin TTS streaming proved unreliable there. Books with
pre-generated audio instead ship whole-chapter AAC (Apple's native
codec) same-origin under `web/audio/<slug>/`, with a sentence timing
table in `manifest.json` driving highlight + auto page-turn — no
speech API, no TTS host, no per-sentence requests. Voice: Piper
neural `en_US-amy-medium`, synthesized locally. Audio files are
base64 text (`.m4a.b64`) because the repo push route is UTF-8-only;
the reader decodes each chapter to a Blob before playback.

Generate for a book (needs `piper-tts` + the voice model, ffmpeg,
node):

```bash
python3 tools/pregen_audio.py book.epub web/audio/<slug>
```

Then register the title in `PREGEN_BOOKS` in `web/index.html`.
Books without pre-generated audio fall back to device voice /
streaming audio voice; the **All** view + Speak Screen native path
always works.

## Roadmap

1. **Marks engine** (this repo): EPUB → utterances → marks → derived
   pages → page-turn events. ✅ beginning infrastructure
2. **Web reader prototype**: file input, TTS queue, highlight, auto
   page-turn, progress saved as a mark. ✅ prototype in `web/`
3. **Hosting decision** ✅ decided Dec 19, 2026: Drive library +
   IndexedDB cache + GitHub Pages reader; Apps Script thin backend
   only. Implemented in `web/` + `apps-script/`; deployment steps in
   `docs/drive-library.md`. Remaining: publish the repo and enable
   Pages.
4. Better segmentation (abbreviations, dialogue), word-level highlight
   where the speech engine reports boundaries.
5. Library: multiple books, marks import/export, resume across devices.
6. Native wrapper only if lock-screen background playback proves
   essential in real use.

## Prior art this builds on

Readium (read-aloud navigator, locators), epub.js / foliate-js (CFI
locations, pagination), Thorium Reader, Readest. The locator-not-page
model is the established solution; this project is a small, owned,
end-to-end implementation of it.

## License

MIT. See [LICENSE](LICENSE).
