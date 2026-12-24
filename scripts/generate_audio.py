#!/usr/bin/env python3
"""Generate any missing Brazilian Portuguese audio clips for the Portuguese Language Lab.

The page (index.html) plays "audio/<clipName(text)>.mp3" for every spoken string,
where clipName is a 32-bit FNV-1a hash of the exact string passed to speak().
Spoken strings are:
  * item["speak"] for every lesson item that has one (the "Hear it" button), and
  * pair["pt"] for every pair in a "pairs" item (spoken when the pair is matched).

This script extracts those strings, computes the same clip names, and creates
only the clips that do not exist yet in audio/, using edge-tts with the
pt-BR-FranciscaNeural voice (then re-encodes to the same mono 24 kHz 64 kbps
MP3 format as the existing clips when ffmpeg is available).

Usage:
  python scripts/generate_audio.py              # generate missing clips
  python scripts/generate_audio.py --dry-run    # only list missing clips
Options:
  --index PATH       path to index.html (default: <repo>/index.html)
  --audio-dir PATH   path to the audio folder (default: <repo>/audio)
  --list-expected    print every expected clip file name and exit
"""

import argparse
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

VOICE = "pt-BR-FranciscaNeural"
LAB_DATA_RE = re.compile(
    r'<script[^>]*\bid="lab-data"[^>]*>(.*?)</script>', re.S
)


def clip_name(text):
    """Port of clipName(text) in index.html: 32-bit FNV-1a over UTF-16 code units."""
    h = 2166136261
    data = text.encode("utf-16-le")
    for i in range(0, len(data), 2):
        h ^= data[i] | (data[i + 1] << 8)
        h = (h * 16777619) & 0xFFFFFFFF
    return format(h, "x")  # same as (hash >>> 0).toString(16): no zero padding


def load_lab_data(index_path):
    with open(index_path, encoding="utf-8") as fh:
        html = fh.read()
    m = LAB_DATA_RE.search(html)
    if not m:
        raise SystemExit(f'Could not find <script type="application/json" id="lab-data"> in {index_path}')
    return json.loads(m.group(1))


def spoken_strings(data):
    """Every string the page can pass to speak(), in document order, de-duplicated."""
    out = []
    seen = set()

    def add(value):
        # JS truthiness for strings: non-empty strings only.
        if isinstance(value, str) and value != "" and value not in seen:
            seen.add(value)
            out.append(value)

    for lesson in data.get("lessons", []):
        for item in lesson.get("items", []):
            add(item.get("speak"))
            pairs = item.get("pairs")
            if isinstance(pairs, list):
                for pair in pairs:
                    if isinstance(pair, dict):
                        add(pair.get("pt"))
    return out


def expected_clips(data):
    """Ordered dict-like list of (file_name, text), one entry per unique clip name."""
    clips = {}
    for text in spoken_strings(data):
        clips.setdefault(clip_name(text) + ".mp3", text)
    return clips


async def synthesize(text, dest):
    import edge_tts

    last_err = None
    for attempt in range(4):
        try:
            tmp_raw = dest + ".raw.mp3"
            await edge_tts.Communicate(text, VOICE).save(tmp_raw)
            if os.path.getsize(tmp_raw) < 1000:
                raise RuntimeError("edge-tts returned an empty or tiny file")
            ffmpeg = shutil.which("ffmpeg")
            if ffmpeg:
                tmp_out = dest + ".tmp.mp3"
                subprocess.run(
                    [ffmpeg, "-v", "error", "-y", "-i", tmp_raw, "-ac", "1", "-ar", "24000",
                     "-b:a", "64k", "-map_metadata", "-1", "-write_id3v2", "0",
                     "-id3v2_version", "0", "-write_xing", "0", "-c:a", "libmp3lame", tmp_out],
                    check=True,
                )
                os.replace(tmp_out, dest)
                os.remove(tmp_raw)
            else:
                os.replace(tmp_raw, dest)
            return
        except Exception as err:  # noqa: BLE001 - retry transient network errors
            last_err = err
            for p in (dest + ".raw.mp3", dest + ".tmp.mp3"):
                if os.path.exists(p):
                    os.remove(p)
            await asyncio.sleep(2 * (attempt + 1))
    raise RuntimeError(f"Failed to generate audio for {text!r}: {last_err}")


async def generate_all(missing, audio_dir):
    sem = asyncio.Semaphore(4)

    async def one(name, text):
        async with sem:
            await synthesize(text, os.path.join(audio_dir, name))
            print(f"generated {name}  {text}", flush=True)

    await asyncio.gather(*(one(n, t) for n, t in missing))


def main():
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--index", default=os.path.join(repo, "index.html"))
    ap.add_argument("--audio-dir", default=os.path.join(repo, "audio"))
    ap.add_argument("--dry-run", action="store_true", help="list missing clips without generating")
    ap.add_argument("--list-expected", action="store_true", help="print all expected clip names and exit")
    args = ap.parse_args()

    data = load_lab_data(args.index)
    clips = expected_clips(data)
    if args.list_expected:
        for name in clips:
            print(name)
        return 0

    os.makedirs(args.audio_dir, exist_ok=True)
    present = set(os.listdir(args.audio_dir))
    missing = [(n, t) for n, t in clips.items() if n not in present or os.path.getsize(os.path.join(args.audio_dir, n)) == 0]

    print(f"Spoken strings map to {len(clips)} clips; {len(missing)} missing in {args.audio_dir}.")
    for name, text in missing:
        print(f"missing {name}  {text}")
    if args.dry_run or not missing:
        return 0

    if not shutil.which("ffmpeg"):
        print("note: ffmpeg not found; saving edge-tts output as-is.", file=sys.stderr)
    asyncio.run(generate_all(missing, args.audio_dir))

    still = [n for n, _ in missing if not os.path.exists(os.path.join(args.audio_dir, n))]
    if still:
        print(f"ERROR: {len(still)} clips still missing: {still}", file=sys.stderr)
        return 1
    print(f"Generated {len(missing)} clip(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
