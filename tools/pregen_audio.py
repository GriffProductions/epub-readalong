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
       -> per-chapter AAC (.m4a, 32 kbps mono) via ffmpeg concat
       -> base64 text files (the GitHub connector snapshot push is
          UTF-8-only, so binary audio ships as .b64 and the reader
          decodes it to a Blob) + manifest.json with per-sentence
          start times.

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
    todo = [(u, c) for u, c in zip(utts, clips)
            if not (c.exists() and c.stat().st_size > 1000)]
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

    with concurrent.futures.ThreadPoolExecutor(16) as ex:
        durations = list(ex.map(duration, clips))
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
            f"file '{clips[i]}'\n" for i in range(a, b)))
        m4a = cache / f"seg{si:02d}.m4a"
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
             "-i", str(listfile), "-c:a", "aac", "-b:a", args.bitrate,
             "-ac", "1", "-ar", "24000", "-movflags", "+faststart",
             str(m4a)], check=True)
        real = duration(m4a)
        b64 = base64.b64encode(m4a.read_bytes()).decode()
        fname = f"seg{si:02d}.m4a.b64"
        (outdir / fname).write_text(b64)
        segments.append({
            "file": fname, "startIndex": a, "endIndex": b - 1,
            "chapter": utts[a]["chapter"], "duration": round(real, 3),
            "bytes": m4a.stat().st_size, "times": times,
        })
        print(f"seg{si:02d} utts {a}-{b - 1} {real / 60:.1f}min "
              f"{m4a.stat().st_size / 1e6:.2f}MB AAC "
              f"({len(b64) / 1e6:.2f}MB b64) {utts[a]['chapter'][:50]}")

    def text_hash(i):
        return hashlib.sha256(utts[i]["text"].encode()).hexdigest()[:16]

    manifest = {
        "title": title, "author": author,
        "utteranceCount": len(utts),
        "voice": "Piper neural en_US-amy-medium, pre-generated AAC "
                 f"{args.bitrate} mono",
        "samples": {str(i): text_hash(i) for i in
                    [0, len(utts) // 2, len(utts) - 1]},
        "segments": segments,
    }
    (outdir / "manifest.json").write_text(json.dumps(manifest))
    total_b64 = sum(len((outdir / s["file"]).read_text()) for s in segments)
    print(f"manifest: {len(segments)} segments, "
          f"{total_b64 / 1e6:.1f}MB base64 total")


if __name__ == "__main__":
    main()
