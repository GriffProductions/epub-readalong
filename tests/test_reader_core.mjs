// Node tests for the reader core embedded in web/index.html.
// Run: node tests/test_reader_core.mjs
import { readFileSync } from "node:fs";
import assert from "node:assert";

const html = readFileSync(new URL("../web/index.html", import.meta.url), "utf8");
const core = html.split("/*CORE-START*/")[1].split("/*CORE-END*/")[0];
const { segmentText, splitLong, paginate, SpeechQueue, AudioEngine, ttsUrl } =
  new Function(core + "; return { segmentText, splitLong, paginate, SpeechQueue, AudioEngine, ttsUrl };")();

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
  const spoken = [], events = [];
  let cancels = 0, busy = false;
  const timers = [];
  const q = new SpeechQueue({
    synth: {
      speak: u => { spoken.push(u); busy = true; },
      cancel: () => { cancels++; busy = false; },
      isBusy: () => busy,
    },
    makeUtterance: text => ({ text }),
    delay: (fn) => timers.push(fn),
    onAdvance: () => {},
    onState: () => {},
    onEvent: (type, index, detail) => events.push([type, index, detail]),
  });
  q.setItems(Array.from({ length: n }, (_, i) => ({ text: "s" + i })));
  const flush = () => { while (timers.length) timers.shift()(); };
  return { q, spoken, events, flush, cancels: () => cancels };
}
{
  const { q, spoken, events, cancels } = fakeQueue(3);
  q.playFrom(0);
  // CRITICAL: first speak is SYNCHRONOUS (iOS user-gesture rule) —
  // no timer flush needed, and no cancel when synth is idle.
  assert.equal(q.state, "playing");
  assert.equal(spoken.length, 1, "speak() called synchronously in playFrom");
  assert.equal(cancels(), 0, "no cancel when idle");
  spoken[0].onstart();
  assert.deepEqual(events[0], ["start", 0, undefined]);
  spoken[0].onend();                 // advance
  assert.equal(spoken.length, 2);
  q.pause();                          // pause = cancel + remember
  assert.equal(q.state, "paused");
  assert.equal(q.index, 1);
  assert.equal(cancels(), 1);
  spoken[1].onerror({ error: "canceled" }); // stale callback must not advance
  assert.equal(spoken.length, 2);
  q.resume();                         // resume re-speaks, synchronously
  assert.equal(q.state, "playing");
  assert.equal(spoken.length, 3, "resume speak is synchronous");
  assert.equal(spoken[2].text, "s1");
  assert.equal(cancels(), 1, "resume after pause needs no cancel");
  spoken[2].onend();
  assert.equal(spoken[3].text, "s2");
  spoken[3].onend();                  // end of book
  assert.equal(q.state, "idle");
  assert.ok(events.some(e => e[0] === "bookend"), "bookend event fired");
}
{
  const { q, spoken, cancels } = fakeQueue(5);
  q.playFrom(2);
  assert.equal(spoken.length, 1);
  q.playFrom(0);                      // supersede while busy: cancel + sync speak
  assert.equal(cancels(), 1, "cancel issued when busy");
  assert.equal(spoken.length, 2, "superseding speak is synchronous");
  assert.equal(spoken[1].text, "s0");
  spoken[0].onend();                  // stale: must not advance
  assert.equal(spoken.length, 2);
  q.toggle(); assert.equal(q.state, "paused");
  q.toggle(); assert.equal(q.state, "playing");
  assert.equal(spoken.length, 3, "toggle-resume speak is synchronous");
}
{
  // Real speech errors surface via onEvent and skip to next sentence.
  const { q, spoken, events, flush } = fakeQueue(3);
  q.playFrom(0);
  spoken[0].onerror({ error: "synthesis-failed" });
  assert.ok(events.some(e => e[0] === "error" && e[2] === "synthesis-failed"),
    "error name forwarded, not silent");
  flush();
  assert.equal(spoken.length, 2);
  assert.equal(spoken[1].text, "s1");
}

// --- missing-speech safety: no bare speechSynthesis references.
// A bare reference throws ReferenceError in browsers without speech
// (Orion) and previously broke book opening. Only window.* access,
// comments, and strings may mention it.
for (const line of html.split("\n")) {
  const code = line.replace(/\/\/.*$/, "").replace(/"[^"]*"/g, '""');
  if (/speechSynthesis|SpeechSynthesisUtterance/.test(code)) {
    assert.ok(/window\.(speechSynthesis|SpeechSynthesisUtterance)/.test(code),
      "bare speech reference: " + line.trim());
  }
}
assert.ok(!html.includes("Speech not available"), "no no-speech dead end");
assert.ok(html.includes("audio voice"), "audio-voice fallback wired");
assert.ok(html.includes("2026-12-19c audio-voice"), "build marker present");
// Stripped chrome: no hints/taglines/counts restating the visible.
for (const gone of ["Open a book, then tap", "your books,", "Your shelf",
                    "on your shelf", "tap to open", "Tap to open"])
  assert.ok(!html.includes(gone), "chrome stripped: " + gone);
assert.ok(html.includes('id="player-status" class="hidden"'),
  "status line collapsed when idle");

// --- audio-voice fallback engine with a fake <audio> element
assert.ok(ttsUrl("a b&c").includes("q=a%20b%26c"), "tts url encodes text");
assert.ok(ttsUrl("x".repeat(200)).length > 200, "200-char utterance fits endpoint");
function fakeAudioFactory() {
  const made = [];
  const createAudio = () => {
    const a = { src: "", paused: true, ended: false, preload: "",
      playbackRate: 1, error: null, playCalls: 0,
      play() { a.playCalls++; a.paused = false; return Promise.resolve(); },
      pause() { a.paused = true; } };
    made.push(a); return a;
  };
  return { createAudio, made };
}
{
  const { createAudio, made } = fakeAudioFactory();
  const engine = new AudioEngine({ createAudio, getRate: () => 1.2 });
  const events = [];
  const q = new SpeechQueue({
    synth: engine,
    pauseImpl: () => engine.pause(),
    resumeImpl: () => engine.resume(),
    makeUtterance: text => ({ text }),
    delay: fn => fn(),
    onAdvance: i => { if (i + 1 < 3) engine.prefetch("s" + (i + 1)); },
    onState: () => {},
    onEvent: (t, i, d) => events.push([t, i, d]),
  });
  q.setItems([{ text: "s0" }, { text: "s1" }, { text: "s2" }]);
  q.playFrom(0);
  assert.equal(made.length >= 1, true);
  const first = engine.audio;
  assert.equal(first.playCalls, 1, "audio play() synchronous in tap");
  assert.ok(first.src.includes("q=s0"), "src is TTS url for sentence");
  assert.equal(first.playbackRate, 1.2, "rate applied");
  first.onplaying();
  assert.deepEqual(events[0], ["start", 0, undefined]);
  // true pause: element paused, position kept, no cancel/re-speak
  q.pause();
  assert.equal(q.state, "paused");
  assert.equal(first.paused, true, "pause() pauses the element");
  q.resume();
  assert.equal(q.state, "playing");
  assert.equal(first.playCalls, 2, "resume play() synchronous, same element");
  assert.equal(engine.audio, first, "resume keeps element/position");
  first.onplaying(); // watchdog gets its start event on resume too
  first.onended();   // advance; prefetched element reused for s1
  assert.equal(q.index, 1);
  assert.ok(engine.audio.src.includes("q=s1"), "chained to next sentence");
  assert.ok(made.some(a => a.src.includes("q=s2")), "next-next prefetched");
  // error surfaces with a real name and queue skips ahead
  engine.audio.error = { code: 2 };
  engine.audio.onerror();
  assert.ok(events.some(e => e[0] === "error" && e[2] === "audio-network"),
    "audio error name forwarded");
  assert.equal(q.index, 2, "skipped to next sentence after error");
  engine.audio.onended();
  assert.equal(q.state, "idle");
  assert.ok(events.some(e => e[0] === "bookend"), "bookend via audio");
}
{
  // >200 chars sub-splits into sequential parts, one onend at the end
  const { createAudio } = fakeAudioFactory();
  const engine = new AudioEngine({ createAudio });
  let ends = 0;
  engine.speak({ text: "word ".repeat(80).trim(),
    onstart: () => {}, onend: () => ends++, onerror: () => {} });
  let guard = 0;
  while (ends === 0 && guard++ < 10) engine.audio.onended();
  assert.equal(ends, 1, "long text plays as parts, ends once");
  // cancel stops callbacks
  engine.speak({ text: "hello", onstart: () => {}, onend: () => ends++, onerror: () => {} });
  const a = engine.audio;
  engine.cancel();
  assert.equal(a.paused, true, "cancel pauses element");
  a.onended();
  assert.equal(ends, 1, "no onend after cancel");
}

console.log("reader core: all tests pass");
