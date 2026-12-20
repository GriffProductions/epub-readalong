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
    manifest, spine, title, author = {}, [], "", ""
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
    return title, author, blocks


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

    title, author, blocks = extract_blocks(args.epub)
    utts = segment(blocks)
    print(f"{title} | {author} | {len(blocks)} blocks | "
          f"{len(utts)} utterances | {sum(len(u['text']) for u in utts)} chars")

    slug = Path(args.outdir).name
    # Cache on the home disk: /tmp here is a 512MB tmpfs and WAV
    # clips for a whole book overflow it (learned 2026-12-19).
    cache = ROOT / ".local" / "pregen-clips" / (slug + "-piper-amy")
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
    pcache = ROOT / ".local" / "pregen-clips" / (slug + "-piper-amy-v2")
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
        "voice": "Piper neural en_US-amy-medium, trimmed/normalized, "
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
