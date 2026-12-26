#!/usr/bin/env python3
"""Pre-generate chapter AAC audio + sentence timing for a book.

Why: per-sentence cross-origin TTS streaming fails on iOS Lockdown
Mode (web speech API disabled; cross-origin MP3 loads error out).
Pre-generated AAC served same-origin from GitHub Pages removes the
host, codec, and per-sentence-request variables.

Pipeline:
  EPUB -> blocks (same leaf-block extraction as web/index.html)
       -> utterances (segmented by the reader's own JS segmentText,
          extracted from web/index.html and run under node, so indices
          match the reader exactly)
       -> per-utterance WAV clips (Piper neural en_US-amy-medium, local;
          edge-tts websocket is blocked by this network's proxy and
          Google Translate voice quality was rejected)
       -> post-process each clip: trim Piper's built-in silence
          (measured 2026-12-19: 0.25s lead + 0.44s trail per clip =
          0.69s median dead air between sentences, the choppiness
          Griff rejected), loudness-normalize, insert exact natural
          pauses (0.14s clause / 0.24s sentence / 0.45s paragraph /
          0.70s heading)
       -> per-chapter AAC (.m4a, 32 kbps mono) via ffmpeg concat
       -> ascii85 text files (the GitHub connector snapshot push is
          UTF-8-only; a85 overhead +25% vs base64 +33%) + manifest
          with per-sentence start times.

Usage:
  python3 tools/pregen_audio.py book.epub web/audio/<slug> [--bitrate 32k]
Clips are cached in .local/pregen-clips/<slug>-piper-amy/ (home disk,
not /tmp tmpfs) so re-runs are cheap.
"""
import argparse
import base64
import concurrent.futures
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BLOCK = {"h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "blockquote"}


def local(tag):
    return tag.rsplit("}", 1)[-1]


def extract_blocks(epub_path):
    """Mirror parseEpub() in web/index.html: spine order, leaf blocks."""
    z = zipfile.ZipFile(epub_path)
    cont = ET.fromstring(z.read("META-INF/container.xml"))
    opf_path = [e.get("full-path") for e in cont.iter()
                if local(e.tag) == "rootfile"][0]
    opf_dir = opf_path.rsplit("/", 1)[0] + "/" if "/" in opf_path else ""
    opf = ET.fromstring(z.read(opf_path))
    manifest, spine, title, author, language = {}, [], "", "", ""
    for e in opf.iter():
        lt = local(e.tag)
        if lt == "item":
            manifest[e.get("id")] = e.get("href")
        elif lt == "itemref" and e.get("linear") != "no":
            spine.append(e.get("idref"))
        elif lt == "title" and not title:
            title = (e.text or "").strip()
        elif lt == "creator" and not author:
            author = (e.text or "").strip()
        elif lt == "language" and not language:
            language = (e.text or "").strip().lower().split("-")[0]
    blocks = []
    for idref in spine:
        href = opf_dir + urllib.parse.unquote(manifest.get(idref, ""))
        try:
            root = ET.fromstring(z.read(href))
        except Exception:
            continue
        body = next((e for e in root.iter() if local(e.tag) == "body"), None)
        if body is None:
            continue

        def walk(el):
            lt = local(el.tag)
            if lt in ("nav", "script", "style"):
                return
            if lt in BLOCK:
                has_block_child = any(
                    local(d.tag) in BLOCK for d in el.iter() if d is not el)
                if not has_block_child:
                    text = re.sub(r"\s+", " ", "".join(el.itertext())).strip()
                    if text:
                        blocks.append({"text": text,
                                       "heading": lt.startswith("h")})
                    return
            for c in el:
                walk(c)

        walk(body)
    return title, author, blocks, language


# --- front-matter trimmer (Griff 2026-12-25: start at Chapter 1, no preamble) ---
# Mirrored in web/index.html core as trimFrontMatter(); keep logic identical
# so pregen utterance indices match the reader exactly.
_CH1 = re.compile(
    r"^(chapter|chapitre|cap[ií]tulo|capitolo|kapitel|глава|stave|letter|"
    r"lettre|carta|brief|livre|libro|livro|buch|parte|part|часть|книга|"
    r"tratado|conto|cuento|novella|erzählung|рассказ)\s+"
    r"(1|i|one|premier|première|primero|primeiro|primo|erste[rs]?|"
    r"первая|первый|первое|один)\b", re.I)
_CH1_B = re.compile(
    r"^(premier|première|primero|primeiro|primo|erste[rs]?|первая|первый)\s+"
    r"(chapitre|cap[ií]tulo|capitolo|kapitel|глава|letter|lettre|carta)\b", re.I)
_FRONT = re.compile(
    r"^(preface|préface|prefacio|prefazione|prefácio|vorwort|предисловие|"
    r"introduction|introducción|introduzione|introdução|einleitung|введение|"
    r"prologue|prólogo|prologo|prólogo|prolog|пролог|"
    r"contents|table of contents|sommaire|table des matières|índice|indice|"
    r"índice|inhaltsverzeichnis|inhalt|оглавление|содержание|"
    r"dedication|dédicace|dedicatoria|dedica|dedicatória|widmung|посвящение|"
    r"epigraph|épigraphe|epígrafe|epigrafe|motto|эпиграф|"
    r"foreword|avant-propos|prólogo|vorbemerkung|"
    r"editor|éditeur|nota del editor|nota dell'editore|nota do editor|"
    r"anmerkung des herausgebers|от редактора|"
    r"translator|traducteur|traductor|traduttore|tradutor|übersetzer|переводчик|"
    r"copyright|droits réservés|derechos reservados|diritti riservati|"
    r"alle rechte vorbehalten|все права|"
    r"the project gutenberg|project gutenberg|gutenberg|"
    r"illustrations?|liste des illustrations|lista de ilustraciones|"
    r"elenco delle illustrazioni|lista de ilustrações|"
    r"abbildungsverzeichnis|список иллюстраций|advertencia|advertência|"
    r"noticia|notícia|anmerkungen|notes?|notas|note)\b", re.I)
_GUT_START = re.compile(r"\*\*\*\s*START OF", re.I)
_GUT_END = re.compile(r"\*\*\*\s*END OF|project gutenberg\W{0,3}(license|licence)", re.I)


def _is_ch1(block):
    t = block["text"].strip()
    if len(t) > 120:
        return False
    if _CH1.match(t) or _CH1_B.match(t):
        return True
    # Bare numeral heading: "I", "1.", "I. <chapter title>" (fr/it/ru)
    if block.get("heading") and re.fullmatch(r"(I|1)\.?", t):
        return True
    if block.get("heading") and re.match(r"(I|1)\.\s+\S", t):
        return True
    return False


def trim_front_matter(blocks, title=""):
    """Drop preamble; start at Chapter 1 (or first real content).

    Returns (kept_blocks, report dict). Conservative: never trims past
    60% of the book; if no chapter-1 marker and no clear front matter,
    keeps everything.
    """
    n = len(blocks)
    if n == 0:
        return blocks, {"dropped": 0, "reason": "empty", "opening": ""}
    start = 0
    reason = "none"
    # 1. Gutenberg header
    for i, b in enumerate(blocks[:60]):
        if _GUT_START.search(b["text"]):
            start, reason = i + 1, "gutenberg-header"
            break
    # 2. Chapter-1 heading within first 60% (skip TOC lookalikes: a real
    #    chapter start is followed by prose, a TOC entry by more entries)
    limit = int(n * 0.6) if n > 200 else n
    for i in range(start, min(limit, start + 600)):
        if not _is_ch1(blocks[i]):
            continue
        following = blocks[i + 1:i + 7]
        prose = sum(len(b["text"]) for b in following if not b.get("heading"))
        short = sum(1 for b in following if len(b["text"]) < 80)
        if prose >= 120 and short <= 4 and (blocks[i].get('heading') or
                (following and len(following[0]['text']) > 200 and
                 not following[0].get('heading'))):
            start, reason = i, f"chapter-1 heading: {blocks[i]['text'][:60]}"
            break
    # 3. Fallback: walk past front-matter sections to first real content
    if reason in ("none", "gutenberg-header"):
        i = start
        in_front = False
        while i < min(n, start + 120):
            t = blocks[i]["text"].strip()
            if _FRONT.match(t) or _GUT_START.search(t):
                in_front = True
                i += 1
                continue
            if in_front:
                # Inside front matter (incl. title page): skip short
                # blocks/headings until real prose; keep a heading that
                # directly precedes it (first story/chapter title).
                if len(t) > 400 and not blocks[i].get("heading"):
                    if i > start and blocks[i - 1].get("heading") and \
                            not _FRONT.match(blocks[i - 1]["text"].strip()):
                        i -= 1
                    break
                i += 1
                continue
            break
        if i > start:
            start, reason = i, "front-matter sections skipped"
    # Per-title start overrides (prologues that mimic chapter 1)
    _OVERRIDES = [("azul", "EL REY BURGU", 0),
                  ("sombrero", "DE CUÁNDO SUCEDIÓ", 2),
                  ("lettres de mon moulin", "INSTALLATION", 1),
                  ("papeis avulsos", "O ALIENISTA", 0),
                  ("werther", "Am 4. Mai 1771", 1),
                  ("werther", "Am 20. Oktober 1771", 1),
                  ("fedele", "FEDELE.", 0, 2),
                  ("ricordi", "I primi anni.", 0),
                  ("eh! la vita", "PASQUA SENZ'ALLELUJA", 0)]
    for ov in _OVERRIDES:
        key, marker, back = ov[0], ov[1], ov[2]
        occ = ov[3] if len(ov) > 3 else 1
        if key in title.lower():
            seen = 0
            for i, b in enumerate(blocks):
                if b["text"].strip().startswith(marker):
                    seen += 1
                    if seen < occ:
                        continue
                    start = max(0, i - back)
                    reason = f"override: start at {marker}"
                    break
            else:
                continue
            break
    kept = blocks[start:]
    _BACK = re.compile(r"^(notes?|notas|note|vocabulary|vocabulario|"
                       r"vocabolario|vocabulário|vokabular|footnotes?|"
                       r"anmerkungen|примечания|словарь)\b", re.I)
    for i, b in enumerate(kept):
        if i > len(kept) * 0.4 and b.get("heading") and _BACK.match(b["text"].strip()):
            kept = kept[:i]
            reason += "; back matter trimmed"
            break
    _BOILER = re.compile(
        r"исключительного авторского права|public domain in the united states|"
        r"this ebook is for the use of anyone|produced by .*project gutenberg", re.I)
    kept = [b for j, b in enumerate(kept)
            if not ((j < 30 or j > len(kept) - 30) and _BOILER.search(b["text"]))]
    # 4. Trailing Gutenberg license / END marker
    for i, b in enumerate(kept):
        if i > len(kept) * 0.5 and _GUT_END.search(b["text"]):
            kept = kept[:i]
            reason += "; gutenberg tail trimmed"
            break
    opening = kept[0]["text"][:160] if kept else ""
    if len(kept) > 1 and kept[0].get("heading"):
        opening += " || " + kept[1]["text"][:160]
    return kept, {"dropped": start, "reason": reason, "opening": opening}


def segment(blocks):
    """Run the reader's own segmentText under node: identical indices."""
    script = """
const fs = require("fs");
const html = fs.readFileSync(process.argv[1], "utf8");
const core = html.split("/*CORE-START*/")[1].split("/*CORE-END*/")[0];
const { segmentText } = new Function(core + "; return { segmentText };")();
const blocks = JSON.parse(fs.readFileSync(0, "utf8"));
const utts = []; let chapter = "";
blocks.forEach((b, bi) => {
  if (b.heading && b.text.length <= 90) chapter = b.text;
  for (const s of segmentText(b.text))
    utts.push({ index: utts.length, text: s, heading: b.heading,
                block: bi, chapter });
});
process.stdout.write(JSON.stringify(utts));
"""
    out = subprocess.run(
        ["node", "-e", script, str(ROOT / "web" / "index.html")],
        input=json.dumps(blocks), capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


_VOICE = None


def synth_clip(job):
    """Worker: load the Piper neural model once per process.

    Voice: en_US-amy-medium (Piper/VITS neural, natural prosody).
    edge-tts (Microsoft neural) is blocked here — the network proxy
    mangles its websocket upgrade — and Google Translate's voice was
    rejected on quality, so local neural synthesis it is.
    """
    global _VOICE
    text, dest, heading, model = job
    dest = Path(dest)
    if dest.exists() and dest.stat().st_size > 1000:
        return dest
    if _VOICE is None:
        from piper import PiperVoice
        _VOICE = PiperVoice.load(model)
    import wave as wavemod
    with wavemod.open(str(dest), "wb") as wf:
        _VOICE.synthesize_wav(text, wf)
    # Append a breath: 0.15s after sentences, 0.6s after headings.
    # The timing table uses ffprobe durations, so pads stay in sync.
    with wavemod.open(str(dest), "rb") as wf:
        params, frames = wf.getparams(), wf.readframes(wf.getnframes())
    pad = int(params.framerate * (0.6 if heading else 0.15))
    with wavemod.open(str(dest), "wb") as wf:
        wf.setparams(params)
        wf.writeframes(frames + b"\x00\x00" * pad)
    return dest


def pause_after(utts, i):
    u = utts[i]
    if i + 1 >= len(utts):
        return 0.2
    if u["heading"]:
        return 0.70
    if utts[i + 1]["block"] != u["block"]:
        return 0.45
    if u["text"].rstrip('\"\u201d\u2019)]').endswith((",", ";", ":", "\u2014")):
        return 0.14
    return 0.24


def process_clip(job):
    """Trim silence, normalize loudness, append exact pause.

    Returns duration seconds (exact from sample count, no ffprobe).
    """
    import wave as wavemod
    import numpy as np
    src, dest, pause = job
    dest = Path(dest)
    with wavemod.open(str(src), "rb") as wf:
        sr, n = wf.getframerate(), wf.getnframes()
        x = np.frombuffer(wf.readframes(n), dtype=np.int16).astype(np.float64)
    nz = np.nonzero(np.abs(x) > 250)[0]
    if len(nz):
        a = max(0, nz[0] - int(0.035 * sr))
        b = min(len(x), nz[-1] + int(0.05 * sr))
        x = x[a:b]
    rms = float(np.sqrt(np.mean(x * x))) if len(x) else 0.0
    if rms > 0:
        gain = min(1.5, max(0.7, 4300.0 / rms))
        peak = np.max(np.abs(x)) * gain
        if peak > 31000:
            gain *= 31000 / peak
        x = x * gain
    fade = min(int(0.004 * sr), len(x) // 2)
    if fade > 0:
        ramp = np.linspace(0.0, 1.0, fade)
        x[:fade] *= ramp
        x[-fade:] *= ramp[::-1]
    x = np.concatenate([x, np.zeros(int(pause * sr))])
    with wavemod.open(str(dest), "wb") as wf:
        wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(sr)
        wf.writeframes(np.clip(x, -32768, 32767).astype(np.int16).tobytes())
    return len(x) / sr


def duration(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True)
    return float(out.stdout.strip())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("epub")
    ap.add_argument("outdir")
    ap.add_argument("--bitrate", default="32k")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--model",
                    default=str(ROOT / ".local" / "piper-voices" / "en_US-amy-medium.onnx"))
    args = ap.parse_args()

    title, author, blocks, language = extract_blocks(args.epub)
    model_name = Path(args.model).stem
    model_lang = model_name.split("_")[0].lower()
    if language and model_lang != language:
        raise SystemExit(f"VOICE MISMATCH: book language {language} vs model {model_name} — refusing to generate wrong-language audio")
    print(f"voice guard OK: book {language} / model {model_name}")
    blocks, trim_report = trim_front_matter(blocks, title)
    print(f"front matter: dropped {trim_report['dropped']} blocks "
          f"({trim_report['reason']}); opening: {trim_report['opening'][:120]}")
    utts = segment(blocks)
    print(f"{title} | {author} | {len(blocks)} blocks | "
          f"{len(utts)} utterances | {sum(len(u['text']) for u in utts)} chars")

    slug = Path(args.outdir).name
    # Cache on the home disk: /tmp here is a 512MB tmpfs and WAV
    # clips for a whole book overflow it (learned 2026-12-19).
    cache = ROOT / ".local" / "pregen-clips" / (slug + "-" + model_name)
    cache.mkdir(parents=True, exist_ok=True)
    clips = [cache / f"{u['index']:05d}.wav" for u in utts]
    def clip_ok(c):
        # A truncated/empty WAV in cache (found 2026-12-19: one
        # sentence shipped as silence) must re-synthesize.
        if not (c.exists() and c.stat().st_size > 1000):
            return False
        try:
            import wave as wavemod
            with wavemod.open(str(c), "rb") as wf:
                return wf.getnframes() > wf.getframerate() // 4
        except Exception:
            return False
    todo = [(u, c) for u, c in zip(utts, clips) if not clip_ok(c)]
    print(f"clips: {len(clips) - len(todo)} cached, {len(todo)} to synthesize")
    with concurrent.futures.ProcessPoolExecutor(args.workers) as ex:
        futs = {ex.submit(synth_clip,
                          (u["text"], str(c), u["heading"], args.model)):
                u["index"] for u, c in todo}
        done = 0
        for f in concurrent.futures.as_completed(futs):
            f.result()  # raise on failure
            done += 1
            if done % 200 == 0:
                print(f"  synthesized {done}/{len(todo)}", flush=True)

    # Post-process: trim/normalize/pause into a v2 cache. Cheap
    # (numpy, no re-synthesis) so pause tuning is a fast re-run.
    pcache = ROOT / ".local" / "pregen-clips" / (slug + "-" + model_name + "-v2")
    pcache.mkdir(parents=True, exist_ok=True)
    pclips = [pcache / f"{u['index']:05d}.wav" for u in utts]
    jobs = [(str(c), str(pc), pause_after(utts, u["index"]))
            for u, c, pc in zip(utts, clips, pclips)]
    with concurrent.futures.ProcessPoolExecutor(args.workers) as ex:
        durations = list(ex.map(process_clip, jobs, chunksize=64))
    print(f"total speech: {sum(durations) / 3600:.2f} h")

    # Segments: split at CHAPTER headings; front matter is segment 0.
    starts = [0]
    for u in utts:
        if u["index"] > 0 and u["heading"] and \
                re.match(r"CHAPTER\b", u["text"], re.I):
            starts.append(u["index"])
    # Also cap segment length ~12 min: books without CHAPTER headings
    # (Lazarillo, Kafka) would otherwise emit one >16MB a85 file that
    # exceeds the GitHub connector snapshot limit.
    capped = [starts[0]]
    acc = 0.0
    for i in range(len(utts)):
        if i in starts[1:] or (acc > 720 and i > capped[-1]):
            capped.append(i); acc = 0.0
        acc += durations[i]
    starts = capped
    starts.append(len(utts))
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    segments = []
    for si in range(len(starts) - 1):
        a, b = starts[si], starts[si + 1]
        times, t = [], 0.0
        for i in range(a, b):
            times.append(round(t, 3))
            t += durations[i]
        listfile = cache / f"seg{si:02d}.txt"
        listfile.write_text("".join(
            f"file '{pclips[i]}'\n" for i in range(a, b)))
        m4a = cache / f"seg{si:02d}.m4a"
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
             "-i", str(listfile), "-c:a", "aac", "-b:a", args.bitrate,
             "-ac", "1", "-ar", "24000", "-movflags", "+faststart",
             str(m4a)], check=True)
        real = duration(m4a)
        b64 = base64.a85encode(m4a.read_bytes()).decode()
        fname = f"seg{si:02d}.m4a.a85"
        (outdir / fname).write_text(b64)
        segments.append({
            "file": fname, "startIndex": a, "endIndex": b - 1,
            "chapter": utts[a]["chapter"], "duration": round(real, 3),
            "bytes": m4a.stat().st_size, "times": times,
        })
        print(f"seg{si:02d} utts {a}-{b - 1} {real / 60:.1f}min "
              f"{m4a.stat().st_size / 1e6:.2f}MB AAC "
              f"({len(b64) / 1e6:.2f}MB a85) {utts[a]['chapter'][:50]}")

    def text_hash(i):
        return hashlib.sha256(utts[i]["text"].encode()).hexdigest()[:16]

    manifest = {
        "title": title, "author": author,
        "utteranceCount": len(utts),
        "voice": f"Piper neural {model_name}, trimmed/normalized, "
                 "pre-generated AAC "
                 f"{args.bitrate} mono",
        "samples": {str(i): text_hash(i) for i in
                    [0, len(utts) // 2, len(utts) - 1]},
        "segments": segments,
    }
    (outdir / "manifest.json").write_text(json.dumps(manifest))
    total_b64 = sum(len((outdir / s["file"]).read_text()) for s in segments)
    print(f"manifest: {len(segments)} segments, "
          f"{total_b64 / 1e6:.1f}MB ascii85 total")


if __name__ == "__main__":
    main()
