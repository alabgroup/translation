"""The MeloTTS voice talks to its worker process over JSON lines."""

import os
import stat
import sys
import textwrap

import pytest

import config
from app import speech

FAKE_WORKER = textwrap.dedent('''\
    #!{python}
    import json, sys, wave
    print("Collecting some-package  (stray output the reader must skip)")
    print(json.dumps({{"ready": True}}), flush=True)
    for line in sys.stdin:
        job = json.loads(line)
        if job["text"] == "boom":
            print(json.dumps({{"ok": False, "error": "bad text"}}), flush=True); continue
        with wave.open(job["out"], "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(44100)
            w.writeframes(b"\\x00\\x00" * 44100)
        print(json.dumps({{"ok": True, "seconds": 1.0}}), flush=True)
''')


@pytest.fixture
def fake_melo(tmp_path, monkeypatch):
    exe = tmp_path / "melo-python"
    exe.write_text(FAKE_WORKER.format(python=sys.executable))
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(config, "MELO_PYTHON", str(exe))
    speech._melo.clear()
    yield
    for worker in speech._melo.values():
        worker.kill()
    speech._melo.clear()


def test_synthesize_returns_the_workers_wav(fake_melo):
    data, seconds = speech._synthesize_melo("하나님은 선하십니다.", "KR", config.SPEECH_BASE_RATE)
    assert data[:4] == b"RIFF" and seconds == 1.0


def test_the_worker_is_started_once_and_reused(fake_melo):
    speech._synthesize_melo("하나", "KR", config.SPEECH_BASE_RATE)
    first = speech._melo["KR"]
    speech._synthesize_melo("둘", "KR", config.SPEECH_BASE_RATE)
    assert speech._melo["KR"] is first


def test_a_failed_line_raises_but_the_worker_lives_on(fake_melo):
    with pytest.raises(RuntimeError, match="bad text"):
        speech._synthesize_melo("boom", "KR", config.SPEECH_BASE_RATE)
    data, _ = speech._synthesize_melo("괜찮아요", "KR", config.SPEECH_BASE_RATE)
    assert data[:4] == b"RIFF"


def test_slow_languages_are_asked_to_speak_faster(monkeypatch):
    rates = []
    channel = speech.Channel("Korean", "KR", synthesize=lambda t, v, r: (rates.append(r), (b"RIFF", 1.0))[1],
                             clock=lambda: 0.0, stretch=lambda d, t: (d, 1.0))
    channel.process("하나", 0.0, 1.0)
    assert rates == [config.SPEECH_BASE_RATE * config.VOICE_SPEED["Korean"]]
