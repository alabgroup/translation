"""Does MeloTTS speak Korean on a Modal GPU, and how fast? Run: modal run scripts/modal_melo_probe.py"""

import json
import pathlib
import subprocess
import time

import modal

REPO = pathlib.Path(__file__).resolve().parent.parent

# The same recipe the engine image uses (cloud/passage_modal.py).
MELO_SETUP = [
    "python -m venv /opt/melo",
    # librosa 0.9 (pinned by MeloTTS) imports pkg_resources, gone from setuptools 81.
    "/opt/melo/bin/pip install -q --upgrade pip wheel 'setuptools<81'",
    # Newer torch dropped torch.jit.script, which MeloTTS uses; 2.5.1 matches CUDA 12.4.
    "/opt/melo/bin/pip install -q 'numpy<2' torch==2.5.1 torchaudio==2.5.1",
    "/opt/melo/bin/pip install -q git+https://github.com/myshell-ai/MeloTTS.git 'setuptools<81' torch==2.5.1 torchaudio==2.5.1",
    # g2pkk installs this on first use otherwise, at run time.
    "/opt/melo/bin/pip install -q python-mecab-ko",
    "/opt/melo/bin/python -m unidic download",
]

image = (
    modal.Image.from_registry("nvidia/cuda:12.4.1-cudnn-runtime-ubuntu22.04", add_python="3.11")
    .apt_install("git", "build-essential", "ffmpeg")
    .run_commands(*MELO_SETUP)
    .add_local_file(REPO / "scripts" / "melo_worker.py", "/opt/melo_worker.py")
)
app = modal.App("passage-melo-probe")

SENTENCES = [
    "하나님은 선하십니다.",
    "많은 사람들이 하나님을 신뢰하지 않습니다. 그들이 이 땅에서 일어나는 일들을 보기 때문입니다.",
    "그것은 그의 것이고 그는 당신을 그 안으로 초대합니다.",
]


@app.function(image=image, gpu=["A10G", "T4"], timeout=1200)
def probe():
    began = time.time()
    errlog = open("/tmp/melo-stderr.log", "w")
    worker = subprocess.Popen(["/opt/melo/bin/python", "/opt/melo_worker.py", "KR"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errlog, text=True)
    first = worker.stdout.readline()
    while first and not first.lstrip().startswith("{"):     # skip stray lines
        first = worker.stdout.readline()
    load = time.time() - began
    print(f"worker said {first.strip()!r} after {load:.1f}s", flush=True)
    if "ready" not in first:
        worker.wait(timeout=30)
        tail = pathlib.Path("/tmp/melo-stderr.log").read_text()[-6000:]
        print("WORKER FAILED TO START. Its output:\n" + tail, flush=True)
        return {"load_seconds": round(load, 1), "error": tail}, {}
    results, clips = [], {}
    for i, text in enumerate(SENTENCES):
        t = time.time()
        worker.stdin.write(json.dumps({"text": text, "out": f"/tmp/k{i}.wav"}) + "\n")
        worker.stdin.flush()
        line = worker.stdout.readline()
        while line and not line.lstrip().startswith("{"):
            line = worker.stdout.readline()
        answer = json.loads(line)
        answer["synth_seconds"] = round(time.time() - t, 2)
        answer["text"] = text
        print(answer, flush=True)
        results.append(answer)
        if answer.get("ok"):
            clips[f"k{i}.wav"] = pathlib.Path(f"/tmp/k{i}.wav").read_bytes()
    worker.stdin.close()
    return {"load_seconds": round(load, 1), "results": results}, clips


@app.local_entrypoint()
def main():
    summary, clips = probe.remote()
    out = pathlib.Path("melo-probe")
    out.mkdir(exist_ok=True)
    for name, data in clips.items():
        (out / name).write_bytes(data)
    (out / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    print(json.dumps(summary, indent=2, ensure_ascii=False))
