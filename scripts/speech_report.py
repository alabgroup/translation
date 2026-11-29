#!/usr/bin/env python3
"""Summarise a spoken-translation run and render what a listener heard.

    python scripts/speech_report.py output/<run> --source output/<rec>/audio.wav --start 7200

Reads output/<run>/speech.jsonl and prints, per language: how far behind the
speaker the voice ran, how often it had to speed up, and how many sentences
were skipped. With --source (the recording the run replayed) it also writes
output/<run>/listen-<Language>.m4a: the room audio, ducked, with each spoken
clip placed exactly when the listener's phone would have played it. That file
is the honest answer to "what would this sound like in earbuds".
"""

import argparse
import json
import shutil
import statistics
import subprocess
import wave
from pathlib import Path

import numpy as np

ROOM_GAIN = 0.22          # the preacher, heard through the room, under the earbuds


def quantiles(values):
    if len(values) < 2:
        return values * 3
    q = statistics.quantiles(values, n=10)
    return [q[0], statistics.median(values), q[-1]]


def read_wav(path, start=0.0, seconds=None):
    with wave.open(str(path), "rb") as wav:
        rate, channels = wav.getframerate(), wav.getnchannels()
        wav.setpos(int(start * rate))
        frames = wav.getnframes() - int(start * rate) if seconds is None else int(seconds * rate)
        pcm = np.frombuffer(wav.readframes(frames), dtype=np.int16).reshape(-1, channels)
    return pcm.mean(axis=1).astype(np.float32) / 32768.0, rate


def resample(signal, rate, target):
    if rate == target:
        return signal
    positions = np.arange(0, len(signal), rate / target)
    return np.interp(positions, np.arange(len(signal)), signal).astype(np.float32)


def summarise(records):
    by_lang = {}
    for record in records:
        by_lang.setdefault(record["language"], []).append(record)
    for language, rows in by_lang.items():
        played = [r for r in rows if not r["skipped"]]
        said = sum(r["said_end"] - r["said_start"] for r in rows)
        spoken = sum(r["clip_seconds"] for r in played)
        lag = quantiles([r["lag"] for r in played])
        base_rate = min(r["rate"] for r in rows)
        sped = sum(1 for r in played if r["rate"] > base_rate or r.get("tempo", 1.0) > 1.0)
        tempos = [r.get("tempo", 1.0) for r in played if r.get("tempo", 1.0) > 1.0]
        print(f"\n{language}: {len(rows)} sentences, {len(rows) - len(played)} skipped "
              f"({(len(rows) - len(played)) / max(1, len(rows)):.0%})")
        print(f"  lag behind speaker (start of clip after sentence ends): "
              f"p10 {lag[0]:.1f}s · median {lag[1]:.1f}s · p90 {lag[2]:.1f}s · "
              f"max {max(r['lag'] for r in played):.1f}s")
        print(f"  speech length vs English: {spoken / max(said, 1e-9):.2f}x "
              f"({spoken:.0f}s spoken for {said:.0f}s said)")
        print(f"  synthesis: median {statistics.median(r['synth_seconds'] for r in rows):.2f}s; "
              f"sped up for {sped}/{len(played)} sentences, top rate {max(r['rate'] for r in rows)} wpm"
              + (f", tempo median {statistics.median(tempos):.2f}x max {max(tempos):.2f}x" if tempos else ""))
    return by_lang


def render(run, language, rows, source, start):
    clips_dir = run / "speech" / language
    end = max(r["play_start"] + r["clip_seconds"] for r in rows if not r["skipped"]) + 2
    room, rate = read_wav(source, start, end)
    mix = room * ROOM_GAIN
    for r in rows:
        clip_path = clips_dir / f"{r['seq']:05d}.wav"
        if r["skipped"] or not clip_path.exists():
            continue
        clip, clip_rate = read_wav(clip_path)
        clip = resample(clip, clip_rate, rate)
        at = int(r["play_start"] * rate)
        clip = clip[: max(0, len(mix) - at)]
        mix[at: at + len(clip)] += clip
    mix = np.clip(mix, -1, 1)
    out = run / f"listen-{language}.wav"
    with wave.open(str(out), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes((mix * 32767).astype(np.int16).tobytes())
    if shutil.which("ffmpeg"):
        m4a = out.with_suffix(".m4a")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(out),
                        "-c:a", "aac", "-b:a", "64k", str(m4a)], check=True)
        out.unlink()
        out = m4a
    print(f"  wrote {out}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run", type=Path)
    parser.add_argument("--source", type=Path, help="the recording the run replayed")
    parser.add_argument("--start", type=float, default=0.0, help="the run's --replay-start")
    args = parser.parse_args()

    records = [json.loads(line) for line in open(args.run / "speech.jsonl", encoding="utf-8")]
    by_lang = summarise(records)
    if args.source:
        print()
        for language, rows in by_lang.items():
            render(args.run, language, rows, args.source, args.start)


if __name__ == "__main__":
    main()
