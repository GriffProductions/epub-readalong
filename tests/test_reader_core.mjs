// Node tests for the reader core embedded in web/index.html.
// Run: node tests/test_reader_core.mjs
import { readFileSync } from "node:fs";
import assert from "node:assert";

const html = readFileSync(new URL("../web/index.html", import.meta.url), "utf8");
const core = html.split("/*CORE-START*/")[1].split("/*CORE-END*/")[0];
const { segmentText, splitLong, paginate, SpeechQueue, AudioEngine, PregenPlayer, ttsUrl, TTS_SOURCES, firstIndexOfPage, decodeA85, splitWords, cleanWord, langCode, parseDefinition, addVocab, vocabToTsv, trimFrontMatter } =
  new Function(core + "; return { segmentText, splitLong, paginate, SpeechQueue, AudioEngine, PregenPlayer, ttsUrl, TTS_SOURCES, firstIndexOfPage, decodeA85, splitWords, cleanWord, langCode, parseDefinition, addVocab, vocabToTsv, trimFrontMatter };")();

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
assert.ok(html.includes("2026-12-26c audio cache-bust by manifest"), "build marker present");
assert.ok(html.includes('id="test-audio"') && html.includes('id="eventlog"'), "audio test + event log present");
assert.ok(html.includes('<article id="page-card"'), "semantic article for Speak Screen");
assert.equal(TTS_SOURCES.length, 3, "three-source fallback chain");
assert.ok(html.includes('<audio id="tts-audio"'),
  "persistent DOM audio element present (iOS unlock lives there)");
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
      playbackRate: 1, error: null, playCalls: 0, loadCalls: 0,
      rejectWith: null, // set to an Error to make play() reject
      play() { a.playCalls++;
        if (a.rejectWith) return Promise.reject(a.rejectWith);
        a.paused = false; return Promise.resolve(); },
      pause() { a.paused = true; },
      load() { a.loadCalls++; a.error = null; } };
    made.push(a); return a;
  };
  return { createAudio, made };
}
{
  const { createAudio, made } = fakeAudioFactory();
  const persistent = createAudio(); // stands in for the DOM element
  const engine = new AudioEngine({ audio: persistent, createAudio,
    getRate: () => 1.2 });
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
  const first = engine.audio;
  assert.equal(first, persistent, "plays on the persistent element");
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
  first.onended();   // advance to s1 on the SAME persistent element
  assert.equal(q.index, 1);
  assert.equal(engine.audio, persistent,
    "element never swapped (prefetch swap loses iOS unlock)");
  assert.ok(engine.audio.src.includes("q=s1"), "chained to next sentence");
  assert.ok(made.some(a => a !== persistent && a.src.includes("q=s2")),
    "next-next prefetched on a warmer element");
  assert.ok(made.filter(a => a !== persistent)
    .every(a => a.playCalls === 0), "warmer elements are never played");
  // load error falls back through every source (same sentence)
  // before surfacing; then error name forwards and queue skips
  engine.audio.error = { code: 2 }; engine.audio.onerror();
  assert.ok(engine.audio.src.includes("fanyi.baidu.com"),
    "fallback to baidu host, same sentence");
  assert.equal(q.index, 1, "no skip while fallback remains");
  engine.audio.error = { code: 2 }; engine.audio.onerror();
  assert.ok(engine.audio.src.includes("translate.googleapis.com"),
    "fallback to googleapis host");
  engine.audio.error = { code: 2 }; engine.audio.onerror();
  assert.ok(events.some(e => e[0] === "error" && e[2] === "audio-network"),
    "audio error name forwarded");
  assert.equal(q.index, 2, "skipped to next sentence after error");
  engine.audio.onended();
  assert.equal(q.state, "idle");
  assert.ok(events.some(e => e[0] === "bookend"), "bookend via audio");
}
{
  // NotAllowedError halts IN PLACE: no skip-advance, position kept,
  // tap-resume retries the same sentence on the same element.
  const { createAudio } = fakeAudioFactory();
  const persistent = createAudio();
  const blocked = new Error("blocked"); blocked.name = "NotAllowedError";
  persistent.rejectWith = blocked;
  const engine = new AudioEngine({ audio: persistent, createAudio });
  const events = [];
  const q = new SpeechQueue({
    synth: engine,
    pauseImpl: () => engine.pause(),
    resumeImpl: () => engine.resume(),
    makeUtterance: text => ({ text }),
    delay: fn => fn(),
    onEvent: (t, i, d) => events.push([t, i, d]),
  });
  q.setItems([{ text: "s0" }, { text: "s1" }, { text: "s2" }]);
  q.playFrom(0);
  await new Promise(r => setTimeout(r, 0)); // rejection lands
  assert.equal(q.state, "paused", "NotAllowedError halts playback");
  assert.equal(q.index, 0, "position kept at failed sentence, no race");
  assert.ok(events.some(e => e[0] === "halted" && e[2] === "NotAllowedError"),
    "halt surfaced for status line");
  persistent.rejectWith = null; // fresh tap unlocks the element
  q.resume();
  assert.equal(q.state, "playing");
  assert.equal(engine.audio, persistent, "retry on same element");
  assert.ok(persistent.src.includes("q=s0"), "retry same sentence");
  persistent.onplaying();
  persistent.onended();
  assert.equal(q.index, 1, "advances normally after successful retry");
}
{
  // Two consecutive errors halt; a single error skips exactly once.
  const { createAudio } = fakeAudioFactory();
  const persistent = createAudio();
  const engine = new AudioEngine({ audio: persistent, createAudio });
  const q = new SpeechQueue({
    synth: engine,
    pauseImpl: () => engine.pause(),
    resumeImpl: () => engine.resume(),
    makeUtterance: text => ({ text }),
    delay: fn => fn(),
  });
  q.setItems([{ text: "s0" }, { text: "s1" }, { text: "s2" }, { text: "s3" }]);
  const failAllSources = () => {
    for (let k = 0; k < TTS_SOURCES.length; k++) {
      persistent.error = { code: 2 }; persistent.onerror();
    }
  };
  q.playFrom(0);
  failAllSources();
  assert.equal(q.index, 1, "single error skips one sentence");
  assert.equal(q.state, "playing");
  failAllSources();
  assert.equal(q.state, "paused", "second consecutive error halts");
  assert.equal(q.index, 1, "halted at the failed sentence, no race");
  q.resume(); // retries s1; error cleared via load()
  assert.equal(q.state, "playing");
  assert.ok(persistent.src.includes("q=s1"), "resume retries failed sentence");
  persistent.onplaying(); // success resets the error counter
  persistent.onended();
  assert.equal(q.index, 2);
  failAllSources();
  assert.equal(q.index, 3, "after a success, one skip is allowed again");
  assert.equal(q.state, "playing");
}
{
  // >200 chars sub-splits into sequential parts, one onend at the end
  const { createAudio } = fakeAudioFactory();
  const engine = new AudioEngine({ audio: createAudio(), createAudio });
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

{
  // Fallback success is remembered: next sentence starts on the
  // working source; src-not-supported after all sources halts.
  const { createAudio } = fakeAudioFactory();
  const persistent = createAudio();
  const logs = [];
  const engine = new AudioEngine({ audio: persistent, createAudio,
    onLog: m => logs.push(m) });
  const events = [];
  const q = new SpeechQueue({
    synth: engine,
    pauseImpl: () => engine.pause(),
    resumeImpl: () => engine.resume(),
    makeUtterance: text => ({ text }),
    delay: fn => fn(),
    onEvent: (t, i, d) => events.push([t, i, d]),
  });
  q.setItems([{ text: "s0" }, { text: "s1" }]);
  q.playFrom(0);
  persistent.error = { code: 4 }; persistent.onerror(); // google fails
  assert.ok(persistent.src.includes("fanyi.baidu.com"), "code 4 -> next source");
  persistent.onplaying(); // baidu works
  persistent.onended();
  assert.ok(persistent.src.includes("fanyi.baidu.com"),
    "working source remembered for next sentence");
  assert.ok(logs.some(m => m.includes("fallback")), "fallback logged");
  // Now every source returns src-not-supported: halt in place.
  for (let k = 0; k < TTS_SOURCES.length; k++) {
    persistent.error = { code: 4 }; persistent.onerror();
  }
  assert.equal(q.state, "paused", "src-not-supported halts, no skip");
  assert.equal(q.index, 1, "halted at failed sentence");
  assert.ok(events.some(e => e[0] === "halted" &&
    e[2] === "audio-src-not-supported"), "halt reason surfaced");
}
// --- pre-generated chapter audio player (same-origin AAC + timings)
{
  const manifest = { segments: [
    { file: "seg00.m4a.b64", startIndex: 0, endIndex: 2,
      duration: 9, times: [0, 3, 6] },
    { file: "seg01.m4a.b64", startIndex: 3, endIndex: 4,
      duration: 5, times: [0, 2.5] },
  ]};
  const { createAudio } = fakeAudioFactory();
  const el = createAudio();
  el.currentTime = 0;
  const advances = [], events = [];
  const loaded = [];
  const player = new PregenPlayer({
    audio: el, manifest,
    loadSegment: async (seg) => { loaded.push(seg.file);
      return "blob:" + seg.file; },
    getRate: () => 1,
    onAdvance: i => advances.push(i),
    onEvent: (t, i, d) => events.push([t, i, d]),
  });
  player.setItems([0,1,2,3,4].map(i => ({ text: "s" + i })));
  // Preload then tap: play() must be synchronous in the gesture.
  await player.preload(1);
  player.playFrom(1);
  assert.equal(el.playCalls, 1, "pregen play() synchronous after preload");
  // playFrom loads async when segment not ready: attach then seek.
  await new Promise(r => setTimeout(r, 0));
  assert.equal(el.src, "blob:seg00.m4a.b64", "segment attached");
  assert.ok(Math.abs(el.currentTime - 3.01) < 0.001,
    "seeked to sentence 1 timing, got " + el.currentTime);
  el.onplaying();
  assert.deepEqual(events[0], ["start", 1, undefined]);
  // Highlight follows currentTime via the timing table.
  el.currentTime = 6.2; el.ontimeupdate();
  assert.equal(player.index, 2, "highlight advanced to sentence 2");
  el.currentTime = 6.4; el.ontimeupdate();
  assert.equal(advances.filter(i => i === 2).length, 1,
    "no duplicate advance within a sentence");
  // Pause/resume keep position on the same element.
  player.pause();
  assert.equal(player.state, "paused");
  assert.equal(el.paused, true);
  player.resume();
  assert.equal(player.state, "playing");
  // Chapter end chains into next segment from 'ended'.
  el.onended();
  await new Promise(r => setTimeout(r, 0));
  assert.equal(player.index, 3, "chained to next chapter first sentence");
  assert.equal(el.src, "blob:seg01.m4a.b64");
  assert.deepEqual(loaded, ["seg00.m4a.b64", "seg01.m4a.b64"],
    "each segment fetched once");
  // Tap a sentence in the loaded segment: immediate seek+play.
  const calls = el.playCalls;
  player.playFrom(4);
  assert.equal(el.playCalls, calls + 1, "tap-sentence plays synchronously");
  assert.ok(Math.abs(el.currentTime - 2.51) < 0.001, "seeked to sentence 4");
  // Book end.
  el.onended();
  assert.equal(player.state, "idle");
  assert.ok(events.some(e => e[0] === "bookend"), "bookend event");
  // Load failure halts in place with the real error.
  const bad = new PregenPlayer({
    audio: createAudio(), manifest,
    loadSegment: async () => { throw new Error("seg00 HTTP 404"); },
    onEvent: (t, i, d) => events.push([t, i, d]),
  });
  bad.setItems([{ text: "s0" }]);
  bad.playFrom(0);
  await new Promise(r => setTimeout(r, 0));
  assert.equal(bad.state, "paused", "load failure halts, no race");
  assert.ok(events.some(e => e[0] === "halted" &&
    String(e[2]).includes("404")), "halt reason is the real error");
  assert.ok(html.includes("audio/alice/"), "pregen book wired");
  assert.ok(html.includes("book audio"), "pregen status label present");
}
// --- page navigation seeks audio to the page's first sentence
{
  const utts = Array.from({length: 30}, (_, i) => ({ text: "Sentence number " + i + " here." }));
  const pages = paginate(utts, 120);
  assert.ok(pages.length > 2, "multi-page fixture");
  assert.equal(firstIndexOfPage(pages, 1), pages[1][0], "first index of page 2");
  assert.equal(firstIndexOfPage(pages, 999), pages[pages.length-1][0], "page clamped");

  const manifest = { segments: [
    { file: "seg00.m4a.a85", startIndex: 0, endIndex: 14, duration: 600,
      times: Array.from({length:15},(_,i)=>i*40) },
    { file: "seg01.m4a.a85", startIndex: 15, endIndex: 29, duration: 600,
      times: Array.from({length:15},(_,i)=>i*40) },
  ]};
  const { createAudio } = fakeAudioFactory();
  const el = createAudio(); el.currentTime = 0;
  const loaded = [];
  const player = new PregenPlayer({ audio: el, manifest,
    loadSegment: async (seg) => { loaded.push(seg.file); return "blob:" + seg.file; },
    getRate: () => 1 });
  player.setItems(utts);
  await player.preload(0);
  player.playFrom(0);
  await new Promise(r => setTimeout(r, 0));
  // Next page while playing: seek+play at that page's first sentence.
  const target = firstIndexOfPage(pages, 1);
  const calls = el.playCalls;
  player.seekTo(target);
  assert.equal(player.index, target, "page-next moves index to page start");
  assert.equal(el.playCalls, calls + 1, "page-next plays immediately");
  assert.ok(Math.abs(el.currentTime - (manifest.segments[0].times[target] + 0.01)) < 0.001,
    "page-next seeked to page-start timing");
  // Paused page turn: position only; resume starts there.
  player.pause();
  const target2 = firstIndexOfPage(pages, 2);
  player.seekTo(target2);
  await new Promise(r => setTimeout(r, 0)); // segment load places it
  assert.equal(player.state, "paused", "paused page turn stays paused");
  assert.equal(player.index, target2, "paused page turn moves index");
  assert.ok(Math.abs(el.currentTime - (manifest.segments[player.segmentFor(target2)].times[target2 - manifest.segments[player.segmentFor(target2)].startIndex] + 0.01)) < 0.001,
    "paused page turn positions element at page start");
  player.resume();
  assert.equal(player.state, "playing", "resume after page turn plays");
  assert.equal(player.index, target2, "resume keeps page-start index");
  // Early next-chapter preload: 90s before segment end.
  player.playFrom(14);
  await new Promise(r => setTimeout(r, 0));
  el.currentTime = 520; el.ontimeupdate();
  await new Promise(r => setTimeout(r, 0));
  assert.ok(loaded.includes("seg01.m4a.a85"), "next chapter preloaded 80s before end");
}
// --- ascii85 decode matches Python base64.a85encode
{
  const bytes = decodeA85("!!*-'\"9eu7#RLhG$k3[W&.oNg'GVB\"(`=52*$$(B+<_pR,UFcb-n-Vr/1iJ-0JP==1c70M3&s#]4?Ykm5X@_(6q'R884cEH9MJ8X:f1+h<)lt#=BSg3>[:ZC?t!MSA7]@cBPD3sCi+'.E,fo>FEMbNG^4U^I!pHnJ:W<)KS>/9Ll%\"IN/`jYOHG]iPa.Q$R$jD4S=Q7DTV8*TUnsrdW2ZetXKAY/Yd(L?['d?O\\@K2_]Y2%o^qmn*`5Ta:aN;TJbg\"GZd*^:jeCE.%f\\,!5gtgiEi8N\\UjQ5OekiqBum-X60nF?)@o_%qPq\"ad`r;HWp!!*-'\"9eu7#RLhG$k3[W&.oNg'GVB\"(`=52*$$(B+<_pR,UFcb-n-Vr/1iJ-0JP==1c70M3&s#]4?Ykm5X@_(6q'R884cEH9MJ8X:f1+h<)lt#=BSg3>[:ZC?t!MSA7]@cBPD3sCi+'.E,fo>FEMbNG^4U^I!pHnJ:W<)KS>/9Ll%\"IN/`jYOHG]iPa.Q$R$jD4S=Q7DTV8*TUnsrdW2ZetXKAY/Yd(L?['d?O\\@K2_]Y2%o^qmn*`5Ta:aN;TJbg\"GZd*^:jeCE.%f\\,!5gtgiEi8N\\UjQ5OekiqBum-X60nF?)@o_%qPq\"ad`r;HWp!!*-'\"9eu7#RLhG$k3[W&.oNg'GVB\"(`=52*$$(B+<_pR,UFcb-n-Vr/1iJ-0JP==1c70M3&s#]4?Ykm5X@_(6q'R884cEH9MJ8X:f1+h<)lt#=BSg3>[:ZC?t!MSA7]@cBPD3sCi+'.E,fo>FEMbNG^4U^I!pHnJ:W<)KS>/9Ll%\"IN/`jYOHG]iPa.Q$R$jD4S=Q7DTV8*TUnsrdW2ZetXKAY/Yd(L?['d?O\\@K2_]Y2%o^qmn*`5Ta:aN;TJbg\"GZd*^:jeCE.%f\\,!5gtgiEi8N\\UjQ5OekiqBum-X60nF?)@o_%qPq\"ad`r;HWp");
  assert.equal(bytes.length, 768, "a85 length");
  for (let i = 0; i < 768; i++) assert.equal(bytes[i], i % 256, "a85 byte " + i);
  assert.deepEqual([...decodeA85("9jqo^")], [77, 97, 110, 32], "a85 known vector");
}
console.log("reader core: all tests pass");

// --- tap-a-word definitions
assert.deepEqual(splitWords("Down the  Rabbit-Hole!").join(""), "Down the  Rabbit-Hole!", "splitWords lossless");
assert.equal(cleanWord("“curiouser,”"), "curiouser");
assert.equal(cleanWord("don't"), "don't");
assert.equal(cleanWord("—"), "");
assert.equal(langCode("en-US"), "en");
assert.equal(langCode("fr"), "fr");
assert.equal(langCode(""), "en");
assert.equal(langCode("xx"), "en");
{
  const payload = { en: [{ partOfSpeech: "Noun", definitions: [
    { definition: "a <a href=\"/wiki/hole\">hole</a> made by a rabbit" },
    { definition: "a confusing situation" } ] }] };
  const r = parseDefinition(payload, "en");
  assert.equal(r.pos, "Noun");
  assert.equal(r.text, "a hole made by a rabbit · a confusing situation");
  assert.equal(r.formOf, "");
  const form = parseDefinition({ de: [{ partOfSpeech: "Noun",
    definitions: [{ definition: "plural of <a>wolk</a>" }] }] }, "de");
  assert.equal(form.formOf, "wolk", "inflected form detected for follow-through");
  assert.deepEqual(parseDefinition(null, "en"), { pos: "", text: "", formOf: "", formText: "" });
  assert.deepEqual(parseDefinition({}, "en"), { pos: "", text: "", formOf: "", formText: "" });
  // language fallback: payload without requested code uses first group
  assert.equal(parseDefinition(payload, "fr").pos, "Noun");
}

  // form-of: person/tense pointer with lemma link (the Griff bug)
  const etions = parseDefinition({ fr: [{ partOfSpeech: "Verb", definitions: [
    { definition: '<span class="form-of-definition"><a href="/wiki/Appendix:Glossary#first_person">first-person</a> plural imperfect indicative of <span class="form-of-definition-link"><i lang="fr"><a href="/wiki/%C3%AAtre#French">être</a></i></span></span>' } ] }] }, "fr");
  assert.equal(etions.formOf, "être", "lemma extracted from form-of link");
  assert.ok(etions.formText.includes("first-person"), "form info preserved");
  // form-of detected by text alone, no markup class
  const past = parseDefinition({ es: [{ partOfSpeech: "Verb", definitions: [
    { definition: "third-person singular preterite indicative of <a href=\"/wiki/hablar#Spanish\">hablar</a>" } ] }] }, "es");
  assert.equal(past.formOf, "hablar");
  // real definition preferred over form-of when both exist
  const both = parseDefinition({ es: [{ partOfSpeech: "Noun", definitions: [
    { definition: '<span class="form-of-definition">plural of <span class="form-of-definition-link"><a href="/wiki/coraz%C3%B3n#Spanish">corazón</a></span></span>' },
    { definition: "hearts" } ] }] }, "es");
  assert.equal(both.text, "hearts", "real gloss wins over form-of");
  assert.equal(both.formOf, "");
  // diminutive / alternative form
  assert.equal(parseDefinition({ it: [{ partOfSpeech: "Noun", definitions: [
    { definition: "diminutive of casa" } ] }] }, "it").formOf, "casa");
console.log("tap-word definition tests pass");

// --- vocab capture
{
  let v = addVocab([], { word: "bohème", gloss: "Bohemian", pos: "Noun",
    lang: "fr", sentence: "La bohème", book: "Test", lastSeen: "2026-12-25" });
  assert.equal(v.length, 1);
  assert.equal(v[0].count, 1);
  v = addVocab(v, { word: "Bohème", gloss: "Bohemian", pos: "Noun",
    lang: "fr", sentence: "encore", book: "Test", lastSeen: "2026-12-26" });
  assert.equal(v.length, 1, "same word+lang dedupes case-insensitively");
  assert.equal(v[0].count, 2, "repeat lookup increments count");
  assert.equal(v[0].firstSeen, "2026-12-25", "firstSeen preserved");
  v = addVocab(v, { word: "bohème", gloss: "x", lang: "en", lastSeen: "2026-12-26" });
  assert.equal(v.length, 2, "same word in another language is separate");
  const tsv = vocabToTsv([{ word: "a\tb", gloss: "line1\nline2", pos: "Noun",
    lang: "fr", sentence: "s", book: "bk" }]);
  assert.equal(tsv, "a b\tline1 line2\tNoun\tfr\ts\tbk", "TSV escapes tabs/newlines");
  assert.equal(vocabToTsv([]), "");
  assert.equal(addVocab(null, { word: "x", lang: "en" }).length, 1, "null list tolerated");
}
console.log("vocab capture tests pass");

// --- front-matter trimmer: start at Chapter 1, no preamble
{
  const B = (text, heading=false) => ({text, heading});
  const prose = "x".repeat(300);
  let kept = trimFrontMatter([
    B("The Project Gutenberg eBook of X", true), B("Title: X"),
    B("Preface", true), B("editor blah ".repeat(50)),
    B("Contents", true), B("Chapter 1"), B("Chapter 2"),
    B("CHAPTER I", true), B(prose), B(prose)]);
  assert.equal(kept[0].text, "CHAPTER I", "en chapter 1 start");
  kept = trimFrontMatter([B("DOM CASMURRO", true), B("Indice"),
    B("I", true), B("Do titulo.", true), B(prose), B(prose)]);
  assert.equal(kept[0].text, "I", "bare roman heading start");
  kept = trimFrontMatter([B("Глава I", true),
    B("исключительного авторского права истёк"), B(prose)]);
  assert.equal(kept.length, 2, "license boilerplate dropped");
  kept = trimFrontMatter([B("A story title", true), B(prose), B(prose)]);
  assert.equal(kept.length, 3, "no front matter: keep all");
  console.log("trimFrontMatter ok");
}
