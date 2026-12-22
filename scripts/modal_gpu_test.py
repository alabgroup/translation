"""Step 1 of docs/cloud-server-plan.md: does Passage keep up on a cloud GPU?

Replays a section of a recorded sermon through the spoken-voice prototype
(audio-out-prototype branch) on a Modal GPU, exactly as the 4-CPU test did, and
writes the same measurements: subtitle delay, voice delay, skipped sentences.

Run by .github/workflows/gpu-test.yml, which passes the prototype checkout:

    modal run scripts/modal_gpu_test.py --proto-dir ../proto --out gpu-test

Pass condition (from the plan): the voice skips under 5% of sentences and
starts within ~6 s of each sentence ending.
"""

import json
import re
import statistics
import subprocess
import time
import threading
import sys
from pathlib import Path

import modal

SERMON_URL = ("https://mcdn.podbean.com/mf/web/4rvj26q56bw5wiug/"
              "261206_Laugh-at-the-Time-to-Come.mp3")
REPO = Path(__file__).resolve().parent.parent
GPU = "A10G"   # L4s never started for this account (see modal_gpu_probe.py)


# MeloTTS (the Korean voice) in its own virtualenv: it pins libraries that
# clash with Kokoro's. Pins worked out in scripts/modal_melo_probe.py.
MELO_SETUP = [
    "python -m venv /opt/melo",
    "/opt/melo/bin/pip install -q --upgrade pip wheel 'setuptools<81'",
    "/opt/melo/bin/pip install -q 'numpy<2' torch==2.5.1 torchaudio==2.5.1",
    "/opt/melo/bin/pip install -q git+https://github.com/myshell-ai/MeloTTS.git 'setuptools<81' torch==2.5.1 torchaudio==2.5.1",
    "/opt/melo/bin/pip install -q python-mecab-ko",
    "/opt/melo/bin/python -m unidic download",
]
# Run the worker once at build time so its models and NLTK data are in the image.
MELO_WARM = "echo | /opt/melo/bin/python /opt/melo_worker.py KR"

image = (
    modal.Image.from_registry("nvidia/cuda:12.4.1-cudnn-runtime-ubuntu22.04", add_python="3.11")
    .apt_install("ffmpeg", "espeak-ng", "libportaudio2", "curl", "git", "build-essential")
    .run_commands(*MELO_SETUP)
    .add_local_file(REPO / "scripts" / "melo_worker.py", "/opt/melo_worker.py", copy=True)
    .run_commands(MELO_WARM)
    .pip_install("numpy<2", "faster-whisper", "argostranslate", "kokoro", "soundfile",
                 "misaki[zh]", "flask", "waitress", "sounddevice",
                 "opencc-python-reimplemented")
    .env({"HF_HUB_DISABLE_XET": "1", "ARGOS_DEVICE_TYPE": "cuda"})
)

app = modal.App("passage-gpu-test")
PROTO = "/proto"


def _prepare_argos():
    """Install the es/zh packages and make their sentence splitter loadable.

    Two upstream mismatches, both seen on a fresh machine on 2026-12-21:
    the packages ship a stanza index current stanza cannot read, and the
    models stanza then downloads are in a format current torch refuses
    under weights_only. Refresh the index, re-save the official models
    (checksum-verified first) and record their new checksums.
    """
    import hashlib
    import argostranslate.package as pkg
    import stanza
    import torch
    from argostranslate.translate import get_installed_languages
    from stanza.pipeline.core import DownloadMethod

    pkg.update_package_index()
    for code in ("es", "zh", "pt", "fr", "ko", "ar", "hi"):
        if code not in {l.code for l in get_installed_languages()}:
            match = next(p for p in pkg.get_available_packages()
                         if p.from_code == "en" and p.to_code == code)
            pkg.install_from_path(match.download())

    original = stanza.Pipeline
    refresh = {"index": True}

    def downloading(*args, **kwargs):
        # First load per package: fetch a current index (the bundled one is
        # unreadable). Later loads reuse it, so the checksums written below
        # stick, while missing models are still downloaded and verified.
        # Passage itself always reuses it at run time (_keep_stanza_offline).
        kwargs["download_method"] = (DownloadMethod.DOWNLOAD_RESOURCES if refresh["index"]
                                     else DownloadMethod.REUSE_RESOURCES)
        return original(*args, **kwargs)

    stanza.Pipeline = downloading
    for package in pkg.get_installed_packages():
        stanza_dir = Path(package.package_path) / "stanza"
        (stanza_dir / "resources.json").unlink(missing_ok=True)
        refresh["index"] = True
        for attempt in range(6):
            langs = {l.code: l for l in get_installed_languages()}   # fresh, uncached
            try:
                langs["en"].get_translation(langs[package.to_code]).translate("Amen.")
                break
            except Exception as error:
                print(f"[argos] {package.to_code} attempt {attempt + 1}: {type(error).__name__}", flush=True)
            refresh["index"] = False
            index = json.loads((stanza_dir / "resources.json").read_text())
            for model in stanza_dir.glob("*/*/*.pt"):
                try:
                    torch.load(model, weights_only=True)
                    continue
                except Exception:
                    pass
                entry = index.get(model.parent.parent.name, {}).get(model.parent.name, {}).get(model.stem)
                if entry is None or hashlib.md5(model.read_bytes()).hexdigest() != entry["md5"]:
                    # Bundled with the package and not the official file:
                    # remove it, and stanza fetches and verifies the real one.
                    print(f"[argos] replacing unverified {model.relative_to(stanza_dir)}", flush=True)
                    model.unlink()
                    continue
                # Official file in the old format current torch refuses:
                # re-save it in the new format and record its new checksum.
                torch.save(torch.load(model, map_location="cpu", weights_only=False), model)
                entry["md5"] = hashlib.md5(model.read_bytes()).hexdigest()
            (stanza_dir / "resources.json").write_text(json.dumps(index))
        else:
            raise RuntimeError(f"could not load the sentence splitter for {package.to_code}")
    stanza.Pipeline = original


RUNNER = r'''
import sys
sys.path.insert(0, "/proto")
import faster_whisper
_Whisper = faster_whisper.WhisperModel

class OnGpu(_Whisper):
    def __init__(self, size, device="cpu", compute_type="int8", **kwargs):
        super().__init__(size, device="cuda", compute_type="float16", **kwargs)

faster_whisper.WhisperModel = OnGpu
import config
config.SPEECH_ENGINE = "kokoro"
config.MELO_PYTHON = "/opt/melo/bin/python"
config.MAX_UTTERANCE_SECONDS = 8.0
config.WHISPER_MODEL = sys.argv.pop(1)
sys.argv = ["run.py", *sys.argv[1:]]
import run
run.main()
'''


def _subtitle_delays(log, records):
    """Seconds from each phrase ending to its subtitle, from the run log."""
    delays, heard = [], 0.0
    for line in log.splitlines():
        m = re.match(r"\[heard [\d.]+s in ([\d.]+)s\]", line)
        if m:
            heard = float(m.group(1))
        m = re.match(r"\[[\d.]+s audio, ([\d.]+)s translating\]", line)
        if m:
            delays.append(heard + float(m.group(1)))
    return delays[:len(records)]


def _stage(message):
    """Print a timestamped progress line; Modal streams it to the workflow log live."""
    print(f"[gpu-test {time.strftime('%H:%M:%S')}] {message}", flush=True)


@app.function(image=image, gpu=GPU, timeout=3600)
def replay(proto_files: dict, start: int, seconds: int, model: str) -> dict:
    import os
    _stage(f"container up on {GPU}; writing {len(proto_files)} source files")
    for rel, data in proto_files.items():
        path = Path(PROTO) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    os.chdir(PROTO)

    _stage("downloading the sermon")
    subprocess.run(["curl", "-sL", "-o", "/tmp/sermon.mp3", SERMON_URL], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", "/tmp/sermon.mp3", "-ac", "1",
                    "-ar", "16000", "-sample_fmt", "s16", "/tmp/sermon.wav"], check=True)
    _stage("preparing the translation models")
    _prepare_argos()
    Path("/tmp/runner.py").write_text(RUNNER)

    # Stream the pipeline's output as it runs, so the workflow log shows
    # progress instead of nothing until the end. A run that overruns is
    # stopped and still reported on, rather than losing everything.
    _stage(f"replaying {seconds}s from {start}s with Whisper {model}")
    proc = subprocess.Popen(
        [sys.executable, "-u", "-W", "ignore", "/tmp/runner.py", model,
         "--replay", "/tmp/sermon.wav", "--replay-start", str(start),
         "--replay-seconds", str(seconds), "--no-autoscale"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
        env={**os.environ, "PYTHONPATH": PROTO, "PYTHONUNBUFFERED": "1"},
    )
    deadline = time.monotonic() + seconds + 900
    lines = []
    killer = threading.Timer(seconds + 900, proc.kill)
    killer.start()
    for line in proc.stdout:
        lines.append(line)
        print(line, end="", flush=True)
    proc.wait()
    killer.cancel()
    run_log = "".join(lines)
    _stage(f"pipeline exited with code {proc.returncode}"
           + (" (stopped: ran past its time limit)" if time.monotonic() > deadline else ""))

    runs = list(Path(PROTO, "output").glob("2*"))
    if not runs:
        _stage("no run output was written; returning the log only")
        return {"run.log": run_log.encode(),
                "summary.json": json.dumps({"pass": False, "error": "pipeline wrote no output",
                                            "exit_code": proc.returncode}, indent=2).encode()}
    run_dir = max(runs, key=lambda p: p.stat().st_mtime)
    report = subprocess.run(
        [sys.executable, "-W", "ignore", "scripts/speech_report.py", str(run_dir),
         "--source", "/tmp/sermon.wav", "--start", str(start)],
        capture_output=True, text=True, env={**os.environ, "PYTHONPATH": PROTO},
    ).stdout

    records = [json.loads(l) for l in (run_dir / "transcript.jsonl").read_text().splitlines() if l.strip()]
    speech = [json.loads(l) for l in (run_dir / "speech.jsonl").read_text().splitlines() if l.strip()]
    delays = _subtitle_delays(run_log, records)
    summary = {"gpu": GPU, "whisper_model": model, "lines": len(records),
               "subtitle_delay_median": round(statistics.median(delays), 1) if delays else None,
               "subtitle_delay_max": round(max(delays), 1) if delays else None}
    voiced = ("Spanish", "Chinese", "Portuguese", "French", "Hindi", "Korean")
    for language in voiced:
        mine = [s for s in speech if s["language"] == language]
        spoken = [s["lag"] for s in mine if not s["skipped"]]
        summary[language] = {
            "sentences": len(mine),
            "skipped_pct": round(100 * sum(s["skipped"] for s in mine) / max(len(mine), 1), 1),
            "voice_lag_median": round(statistics.median(spoken), 1) if spoken else None,
            "synth_seconds_median": round(statistics.median(s["synth_seconds"] for s in mine), 2) if mine else None,
        }
    passed = all(summary[l]["skipped_pct"] < 5 and (summary[l]["voice_lag_median"] or 99) <= 6
                 for l in voiced)
    # Text-only languages: every line should carry a translation.
    for language in ("Arabic", "Traditional Chinese"):
        summary[language] = {"translated_lines": sum(1 for r in records if r["translations"].get(language))}
    summary["pass"] = passed

    files = {"run.log": run_log.encode(), "report.txt": report.encode(),
             "summary.json": json.dumps(summary, indent=2, ensure_ascii=False).encode()}
    for name in ("transcript.jsonl", "speech.jsonl", "listen-Spanish.m4a", "listen-Chinese.m4a",
                 "listen-Portuguese.m4a", "listen-French.m4a"):
        if (run_dir / name).exists():
            files[name] = (run_dir / name).read_bytes()
    return files


@app.local_entrypoint()
def main(proto_dir: str = "../proto", out: str = "gpu-test",
         start: int = 600, seconds: int = 600, model: str = "small"):
    root = Path(proto_dir)
    proto_files = {
        str(p.relative_to(root)): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file() and ".git" not in p.parts and "output" not in p.parts
        and p.suffix in {".py", ".txt", ".html", ".css", ".js", ".svg", ".woff2", ".json"}
    }
    print(f"Sending {len(proto_files)} files; building the image can take 10+ minutes the first time.", flush=True)
    files = replay.remote(proto_files, start, seconds, model)
    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (out_dir / name).write_bytes(data)
    print(files["summary.json"].decode())
    if "report.txt" in files:
        print(files["report.txt"].decode())
