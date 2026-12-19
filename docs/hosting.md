# Hosting: decided architecture

**Decided Dec 19, 2026: Google Drive library + IndexedDB cache +
GitHub Pages reader. Apps Script is a thin backend only; the reader
page never runs inside Apps Script.** No native iPhone app — a web page
avoids the Apple Developer Program toll ($99/year), the 7-day
free-signing expiry, and App Store review.

## Where things live

| Piece | Lives in | Why |
|---|---|---|
| Reader code (`web/index.html`) | GitHub Pages (static) | Free, no sandbox, push-to-update. Pages stores no books. |
| EPUB library | Google Drive folder | The archive. Served by `apps-script/Code.gs` (JSON list + base64 file). |
| Current book + progress | IndexedDB on the device | Resume without re-picking/re-fetching. Cache, not archive: iOS may evict it; a miss means fetch/pick again. |

Setup and the access-setting catch: [drive-library.md](drive-library.md).

## Why not the alternatives

- **Apps Script HtmlService hosting the reader** — rejected. The page
  would run inside Google's sandboxed iframe (`googleusercontent.com`),
  which constrains the APIs this reader needs, inherits Apps Script
  quotas/cold starts, and makes deployments clunky. Apps Script earns
  its place only as the Drive file server behind the reader.
- **Books stored on GitHub Pages** — impossible/pointless: Pages serves
  static repo files only; a personal library does not belong in a git
  repo.
- **Native iPhone app** — not yet. The one real advantage is lock-screen
  / background speech (below). That earns the $99/year only if
  lock-screen listening proves to be the core use case in real use.
- **PWA shell** — still available later on top of the same static page
  (home-screen install, offline shell). Note iOS PWA storage eviction
  applies to the IndexedDB cache either way.

## iOS Safari speechSynthesis quirks
- Speech must start from a user gesture (tap Play) — no autoplay.
- Voices are the system voices; quality varies, downloads managed in
  Settings → Accessibility → Read & Speak → Voices.
- Long utterances can stall; this project speaks sentence-by-sentence,
  which sidesteps most of it and is what makes page-turn sync possible.
- **Lock screen / background:** Safari suspends pages when locked or
  backgrounded; speech typically stops. Mitigations: keep screen awake
  while reading (Wake Lock API where available), resume-from-mark on
  return (the cached progress mark makes this exact).
- Highlighting and page turns are ours, so they work regardless of voice.

## Marks storage
- Progress mark: IndexedDB (with the cached book) + localStorage.
- Marks are layout-independent (spine index + character offsets), so
  the same marks work at any font size; pages are re-derived per device.
- Cross-device progress sync is not built yet; when it is, sync the
  mark alone, not the book.
