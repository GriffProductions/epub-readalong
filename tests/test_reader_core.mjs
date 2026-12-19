// Node tests for the reader core embedded in web/index.html.
// Run: node tests/test_reader_core.mjs
import { readFileSync } from "node:fs";
import assert from "node:assert";

const html = readFileSync(new URL("../web/index.html", import.meta.url), "utf8");
const core = html.split("/*CORE-START*/")[1].split("/*CORE-END*/")[0];
const { segmentText, splitLong, paginate, SpeechQueue } =
  new Function(core + "; return { segmentText, splitLong, paginate, SpeechQueue };")();

// --- segmentation: the old bug merged a whole chapter into one utterance
const chapter = "Down the Rabbit-Hole Alice was beginning to get very tired " +
  "of sitting by her sister on the bank, and of having nothing to do: once " +
  "or twice she had peeped into the book her sister was reading, but it " +
  "had no pictures or conversations in it, 'and what is the use of a book,' " +
  "thought Alice 'without pictures or conversations?' So she was considering " +
  "in her own mind (as well as she could, for the hot day made her feel very " +
  "sleepy and stupid), whether the pleasure of making a daisy-chain would be " +
  "worth the trouble of getting up and picking the daisies, when suddenly a " +
  "White Rabbit with pink eyes ran close by her.";
const segs = segmentText(chapter);
assert.ok(segs.length >= 3, "chapter splits into sentences, got " + segs.length);
assert.ok(segs.every(s => s.length <= 210), "no utterance over ~200 chars");
assert.deepEqual(segmentText("Mr. Darcy met Dr. Watson. They talked."),
  ["Mr. Darcy met Dr. Watson.", "They talked."]);
assert.ok(splitLong("word ".repeat(200)).every(s => s.length <= 200));

// --- pagination: no empty/skipped pages (the page-2 bug)
function checkPages(utts, cpp, label) {
  const pages = paginate(utts, cpp);
  assert.ok(pages.length > 0, label + ": has pages");
  pages.forEach((p, i) => {
    assert.ok(p.length > 0, label + ": page " + i + " not empty");
    p.forEach(idx => assert.equal(utts[idx].page, i, label + ": page assignment"));
  });
  const flat = pages.flat();
  assert.deepEqual(flat, utts.map((_, i) => i), label + ": every utterance exactly once, in order");
  return pages;
}
// Old sample shape: few huge utterances
const oldShape = [321, 738, 590, 520, 554].map(n => ({ text: "x".repeat(n) }));
checkPages(oldShape, 528, "old-sample-shape");
// Full-book shape: ~1900 short utterances
const book = Array.from({ length: 1900 }, (_, i) =>
  ({ text: "Sentence number " + i + " with some ordinary book text in it." }));
const bookPages = checkPages(book, 850, "full-book");
assert.ok(bookPages.length > 100, "full book is hundreds of pages, got " + bookPages.length);
// Headings start fresh pages, never empty ones
const withHeadings = [
  { text: "CHAPTER I", heading: true },
  ...Array.from({ length: 40 }, () => ({ text: "y".repeat(90) })),
  { text: "CHAPTER II", heading: true },
  ...Array.from({ length: 40 }, () => ({ text: "z".repeat(90) })),
];
checkPages(withHeadings, 850, "headings");

// --- speech queue state machine with a fake synth
function fakeQueue(n) {
  const spoken = [];
  let cancels = 0;
  const timers = [];
  const q = new SpeechQueue({
    synth: { speak: u => spoken.push(u), cancel: () => cancels++ },
    makeUtterance: text => ({ text }),
    delay: (fn) => timers.push(fn),
    onAdvance: () => {},
    onState: () => {},
  });
  q.setItems(Array.from({ length: n }, (_, i) => ({ text: "s" + i })));
  const flush = () => { while (timers.length) timers.shift()(); };
  return { q, spoken, flush, cancels: () => cancels };
}
{
  const { q, spoken, flush } = fakeQueue(3);
  q.playFrom(0); flush();
  assert.equal(q.state, "playing");
  assert.equal(spoken.length, 1);
  spoken[0].onend();                 // advance
  assert.equal(spoken.length, 2);
  q.pause();                          // pause = cancel + remember
  assert.equal(q.state, "paused");
  assert.equal(q.index, 1);
  spoken[1].onerror({ error: "canceled" }); // stale callback must not advance
  assert.equal(spoken.length, 2);
  q.resume(); flush();                // resume re-speaks current sentence
  assert.equal(q.state, "playing");
  assert.equal(spoken[2].text, "s1");
  spoken[2].onend();
  assert.equal(spoken[3].text, "s2");
  spoken[3].onend();                  // end of book
  assert.equal(q.state, "idle");
}
{
  const { q, spoken, flush } = fakeQueue(5);
  q.playFrom(2); flush();
  q.playFrom(0); flush();             // supersede: old queue dies
  spoken[0].onend();
  assert.equal(spoken.length, 2);
  assert.equal(spoken[1].text, "s0");
  q.toggle(); assert.equal(q.state, "paused");
  q.toggle(); flush(); assert.equal(q.state, "playing");
}

console.log("reader core: all tests pass");
