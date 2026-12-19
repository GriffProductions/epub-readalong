# Drive library: EPUBs in Google Drive, reader on GitHub Pages

Decided architecture (Dec 19, 2026):

- **Library** — EPUB files live in a Google Drive folder.
- **Backend** — `apps-script/Code.gs`, a thin Apps Script web app that
  only lists and serves those files as JSON. It serves no HTML, so the
  reader never runs inside Apps Script's sandboxed iframe.
- **Reader** — `web/index.html` as a static page (GitHub Pages). It
  fetches a book from the backend, parses it on-device, and caches the
  raw bytes + title + progress mark in IndexedDB, so reopening the page
  resumes without re-fetching. iOS may evict that cache under storage
  pressure; a cache miss just means fetch/pick the book again.

GitHub Pages cannot store the books — it only serves the reader code.
Drive is the archive; IndexedDB is the on-device cache; neither is the
other.

## One-time setup

1. **Drive folder — done Dec 19, 2026.** Folder `epub-library` exists
   in Drive (ID `1Geluss_XfVaTHMwYCsi8g82Ryw2WimGG`, already set in
   `apps-script/Code.gs`), seeded with a sample EPUB so the shelf is
   not empty. Put your own EPUBs in that folder.
2. **Apps Script project.** Go to script.google.com → New project.
   Delete the default code and paste in the deploy copy of `Code.gs`
   (folder ID set, `ACCESS_TOKEN` filled in — kept out of git in
   `.local/Code.gs` on the build machine; the repo copy has the token
   blank).
3. **Deploy as web app.** Deploy → New deployment → type **Web app**.
   - Execute as: **Me**
   - Who has access: **Anyone with the link** (the token is the lock;
     see the access-setting catch below)
   - Deploy, authorize when prompted (it needs Drive read access), and
     copy the **/exec URL**.
4. **Point the reader at it.** Open the reader page, paste the /exec
   URL with `?token=<ACCESS_TOKEN>` appended into the Drive library
   panel, tap **Save** (stored in the browser's localStorage on that
   device), then **List books**.

## The access-setting catch (read this before widening anything)

"Only myself" means Google requires your signed-in session to run the
script. A `fetch()` from the GitHub Pages origin does not reliably
carry that session cross-origin, so the reader may receive a Google
sign-in page instead of JSON. The reader detects this and says so
("endpoint did not return JSON…") rather than failing silently.

If that happens, the options, in order of preference:

1. **Keep "Only myself"** and use the file picker / IndexedDB cache
   path: download the EPUB from the Drive app to Files once, pick it
   in the reader, and it is cached on-device from then on. The Drive
   panel simply stays unused.
2. **Widen access to "Anyone with the link" + token.** Set
   `ACCESS_TOKEN` in `Code.gs` to a long random string, redeploy,
   and paste the endpoint into the reader as
   `https://script.google.com/macros/s/.../exec?token=<token>`.
   Understand the trade: anyone holding that URL can list and download
   every EPUB in the folder. The folder restriction in `Code.gs`
   still applies (nothing outside the folder is served), but the
   token is the only lock. Do not widen access without the token.

Do not set access to "Anyone" (public) — there is no reason for this
endpoint to be discoverable.

## Notes

- **Base64 payloads.** `action=file` returns the EPUB base64-encoded
  (~33% larger). Fine for typical EPUBs; very large ones may hit Apps
  Script response-size/quotas. First fetch per book only — after that
  the IndexedDB cache serves it.
- **Updating Code.gs.** After editing, Deploy → Manage deployments →
  edit → New version. The /exec URL stays the same.
- **Progress** is stored on-device (IndexedDB + localStorage), not in
  Drive, so phone and desktop do not yet agree. Cross-device progress
  is a later step; marks are layout-independent, so it can sync the
  mark alone.
