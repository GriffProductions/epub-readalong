/**
 * epub-readalong — thin Drive backend.
 *
 * This Apps Script project is ONLY a file server for the reader page
 * (web/index.html, hosted on GitHub Pages). It never serves HTML, so the
 * reader never runs inside Apps Script's sandboxed iframe.
 *
 * Endpoints (GET on the deployed /exec URL):
 *   ?action=list            -> {"books":[{"id","name","size"}, ...]}
 *   ?action=file&id=<id>    -> {"id","name","base64"}   (EPUB bytes, base64)
 *
 * Only files inside DRIVE_FOLDER_ID are listed or served; a file id from
 * outside that folder is refused even if the caller knows it.
 *
 * Setup: see docs/drive-library.md. Set DRIVE_FOLDER_ID below to the id
 * of the Drive folder holding your EPUBs (the part after /folders/ in
 * the folder's Drive URL).
 */

var DRIVE_FOLDER_ID = '1Geluss_XfVaTHMwYCsi8g82Ryw2WimGG';

// Optional shared secret. Leave '' when the web app access is
// "Only myself". If you ever widen access (e.g. "Anyone with the link"
// because the browser fetch cannot carry your Google sign-in), set a
// long random token here and append ?token=<token> to the endpoint URL
// you paste into the reader. Anyone holding the URL + token can then
// list and download the EPUBs in the folder — treat it like a password.
var ACCESS_TOKEN = '';

function doGet(e) {
  try {
    var params = (e && e.parameter) || {};
    if (ACCESS_TOKEN && params.token !== ACCESS_TOKEN) {
      return json_({ error: 'unauthorized' });
    }
    if (!DRIVE_FOLDER_ID || DRIVE_FOLDER_ID.indexOf('REPLACE') === 0) {
      return json_({ error: 'DRIVE_FOLDER_ID is not set in Code.gs' });
    }
    if (params.action === 'list') return json_({ books: listBooks_() });
    if (params.action === 'file') return json_(filePayload_(params.id));
    return json_({ error: 'unknown action; use action=list or action=file&id=...' });
  } catch (err) {
    return json_({ error: String(err && err.message || err) });
  }
}

function listBooks_() {
  var folder = DriveApp.getFolderById(DRIVE_FOLDER_ID);
  var files = folder.getFiles();
  var books = [];
  while (files.hasNext()) {
    var file = files.next();
    var name = file.getName();
    if (/\.epub$/i.test(name)) {
      books.push({ id: file.getId(), name: name, size: file.getSize() });
    }
  }
  books.sort(function (a, b) { return a.name.localeCompare(b.name); });
  return books;
}

function filePayload_(id) {
  if (!id) throw new Error('missing id');
  var file = DriveApp.getFileById(id);
  if (!/\.epub$/i.test(file.getName())) {
    throw new Error('not an EPUB: ' + file.getName());
  }
  // Refuse files outside the library folder, even with a valid id.
  var parents = file.getParents();
  var inFolder = false;
  while (parents.hasNext()) {
    if (parents.next().getId() === DRIVE_FOLDER_ID) { inFolder = true; break; }
  }
  if (!inFolder) throw new Error('file is not in the library folder');

  var blob = file.getBlob();
  return {
    id: file.getId(),
    name: file.getName(),
    // Base64 inflates size ~33%; fine for typical EPUBs (a few MB).
    // Very large EPUBs may hit Apps Script response limits — the reader
    // caches the book in IndexedDB after first fetch, so this is a
    // once-per-book cost.
    base64: Utilities.base64Encode(blob.getBytes())
  };
}

function json_(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}
