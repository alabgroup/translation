"""Replaying a recorded WAV in place of the microphone (run.py --replay).

Rehearsing against a recording is how the pipeline is tested on a machine
with no audio input, so the file stream must deliver every frame, at the
configured block size, and say when it has finished.
"""

import threading
import wave

import numpy as np
import pytest

import config
from app import audio


def write_wav(path, samples, rate=None):
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate or config.SAMPLE_RATE)
        wav.writeframes(samples.astype(np.int16).tobytes())
    return path


def test_replay_delivers_every_frame_then_signals_the_end(tmp_path, monkeypatch):
    monkeypatch.setattr(audio, "REPLAY_START_SECONDS", 0.0)
    monkeypatch.setattr(audio, "REPLAY_SECONDS", None)
    samples = (np.sin(np.arange(4000) / 10) * 10000)       # 0.25 s at 16 kHz
    path = write_wav(tmp_path / "clip.wav", samples)
    received, ended = [], threading.Event()

    stream = audio._FileStream(str(path), 1600, lambda block, *_: received.append(block),
                               on_end=ended.set)
    with stream:
        assert ended.wait(5)

    joined = np.concatenate(received)[:, 0]
    assert len(joined) == len(samples)
    assert all(len(block) <= 1600 for block in received)
    assert np.allclose(joined, samples.astype(np.int16) / 32768.0)


def test_replay_refuses_a_file_at_the_wrong_sample_rate(tmp_path):
    path = write_wav(tmp_path / "cd.wav", np.zeros(100), rate=44100)

    with pytest.raises(ValueError, match="16-bit"):
        audio._FileStream(str(path), 1600, lambda *_: None, on_end=lambda: None)


def test_a_file_input_is_described_without_querying_audio_devices():
    label = audio.describe_device(audio.FILE_PREFIX + "/rehearsal/sermon.wav")

    assert label == "/rehearsal/sermon.wav (recording, replayed in real time)"
