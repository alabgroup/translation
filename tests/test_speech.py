"""Spoken translation (app/speech.py): pacing, scheduling and the listener API.

Synthesis and the capture clock are stubbed, so nothing calls `say` and no
audio device is opened.
"""

import json

import pytest

import config
from app import server, speech


@pytest.fixture
def pacing(monkeypatch):
    monkeypatch.setattr(config, "SPEECH_BASE_RATE", 180)
    monkeypatch.setattr(config, "SPEECH_MAX_RATE", 240)
    monkeypatch.setattr(config, "SPEECH_CATCHUP_START", 2.0)
    monkeypatch.setattr(config, "SPEECH_CATCHUP_FULL", 8.0)
    monkeypatch.setattr(config, "SPEECH_MAX_LAG_SECONDS", 15.0)
    monkeypatch.setattr(config, "SPEECH_MAX_TEMPO", 1.4)
    monkeypatch.setattr(config, "SPEECH_CATCHUP", "rate")


class TestChooseRate:
    def test_natural_pace_while_keeping_up(self, pacing):
        assert speech.choose_rate(-3.0) == 180
        assert speech.choose_rate(0.0) == 180
        assert speech.choose_rate(2.0) == 180

    def test_speeds_up_linearly_with_backlog(self, pacing):
        assert speech.choose_rate(5.0) == 210

    def test_never_exceeds_the_maximum(self, pacing):
        assert speech.choose_rate(8.0) == 240
        assert speech.choose_rate(60.0) == 240


class TestChooseTempo:
    def test_no_stretch_while_keeping_up(self, pacing):
        assert speech.choose_tempo(0.0) == 1.0

    def test_stretches_linearly_up_to_the_maximum(self, pacing):
        assert speech.choose_tempo(5.0) == 1.2
        assert speech.choose_tempo(30.0) == 1.4


class TestPlace:
    def test_idle_listener_starts_as_soon_as_ready(self, pacing):
        assert speech.place(ready=12.0, busy_until=0.0, said_at=10.0, clip_seconds=4.0) \
            == (12.0, 16.0, 2.0, False)

    def test_queues_behind_the_clip_still_playing(self, pacing):
        start, end, lag, skipped = speech.place(12.0, 15.0, 10.0, 4.0)
        assert (start, end, lag, skipped) == (15.0, 19.0, 5.0, False)

    def test_skips_a_sentence_that_would_start_too_late(self, pacing):
        start, end, lag, skipped = speech.place(12.0, 30.0, 10.0, 4.0)
        assert skipped and lag == 20.0
        assert end == 30.0          # the listener's schedule is unchanged


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


@pytest.fixture
def channel(pacing, transcript, monkeypatch):
    """A Spanish channel whose clips are exactly `seconds_per_word` long per word."""
    monkeypatch.setattr(config, "SPEECH_SAVE_CLIPS", False)
    clock = FakeClock()
    rates = []

    def synthesize(text, voice, rate):
        rates.append(rate)
        return b"RIFF", len(text.split()) * 0.5

    tempos = []

    def stretch(data, tempo):
        tempos.append(tempo)
        return data, stretch.last_seconds / tempo

    def synth_and_remember(text, voice, rate):
        data, seconds = synthesize(text, voice, rate)
        stretch.last_seconds = seconds
        return data, seconds

    made = speech.Channel("Spanish", "Paulina", synthesize=synth_and_remember,
                          clock=clock, stretch=stretch)
    made.clock, made.rates, made.tempos = clock, rates, tempos
    return made


class TestChannel:
    def test_back_to_back_sentences_build_a_backlog_and_speed_up(self, channel):
        # Each 12-word sentence takes 6 s to say but arrives every 3 s.
        for n in range(5):
            channel.clock.now = 3.0 * (n + 1)
            channel.process("uno dos tres cuatro cinco seis siete ocho nueve diez once doce",
                            start=3.0 * n, end=3.0 * (n + 1))
        assert channel.rates[0] == 180
        assert channel.rates[-1] > channel.rates[0]

    def test_tempo_mode_keeps_the_voice_at_natural_pace(self, channel, monkeypatch):
        monkeypatch.setattr(config, "SPEECH_CATCHUP", "tempo")
        for n in range(5):
            channel.clock.now = 3.0 * (n + 1)
            record = channel.process(
                "uno dos tres cuatro cinco seis siete ocho nueve diez once doce",
                start=3.0 * n, end=3.0 * (n + 1))
        assert set(channel.rates) == {180}            # never asks the voice to rush
        assert channel.tempos and channel.tempos[-1] > 1.0
        assert record["clip_seconds"] == round(6.0 / record["tempo"], 2)

    def test_tempo_mode_leaves_clips_alone_when_keeping_up(self, channel, monkeypatch):
        monkeypatch.setattr(config, "SPEECH_CATCHUP", "tempo")
        channel.clock.now = 2.0
        assert channel.process("hola", 0.0, 1.0)["tempo"] == 1.0
        assert channel.tempos == []

    def test_skipped_clips_are_not_served(self, channel, monkeypatch):
        monkeypatch.setattr(config, "SPEECH_MAX_LAG_SECONDS", 1.0)
        channel.clock.now = 1.0
        first = channel.process("uno dos tres cuatro", 0.0, 1.0)      # plays 1.0-3.0
        channel.clock.now = 1.5
        second = channel.process("cinco seis", 0.5, 1.5)              # would start 1.5 late
        assert not first["skipped"] and second["skipped"]
        assert [c["seq"] for c in channel.clips_after(0)] == [1]
        assert channel.clip_audio(2) is None

    def test_writes_a_log_line_per_sentence(self, channel, output_dir):
        channel.clock.now = 2.0
        channel.process("hola", 0.0, 1.0)
        records = [json.loads(l) for l in (output_dir / "speech.jsonl").read_text().splitlines()]
        assert records[0]["language"] == "Spanish" and records[0]["lag"] == 1.0

    def test_falls_back_to_sentence_end_without_a_capture_clock(self, pacing, transcript):
        made = speech.Channel("Spanish", "Paulina",
                              synthesize=lambda t, v, r: (b"x", 1.0), clock=lambda: None)
        assert made.process("hola", 4.0, 5.0)["lag"] == 0.0


@pytest.fixture
def client(channel, monkeypatch):
    monkeypatch.setattr(speech, "_channels", {"Spanish": channel})
    server.app.config["TESTING"] = True
    with server.app.test_client() as test_client:
        yield test_client


class TestListenerApi:
    def test_lists_clips_after_a_sequence(self, client, channel):
        channel.clock.now = 2.0
        channel.process("hola", 0.0, 1.0)
        channel.process("adiós", 1.0, 2.0)
        body = client.get("/api/speech/spanish?after=1").get_json()
        assert body["latest"] == 2
        assert [c["text"] for c in body["clips"]] == ["adiós"]
        assert "audio" not in body["clips"][0]

    def test_serves_clip_audio(self, client, channel):
        channel.clock.now = 2.0
        channel.process("hola", 0.0, 1.0)
        response = client.get("/api/speech/Spanish/1.wav")
        assert response.status_code == 200 and response.mimetype == "audio/wav"
        assert client.get("/api/speech/Spanish/9.wav").status_code == 404

    def test_clips_carry_the_english_they_came_from(self, client, monkeypatch):
        speech.speak("Hello.", {"Spanish": "Hola."}, 0.0, 1.0)
        text, start, end, source = speech.channel("Spanish")._queue.get_nowait()
        assert (text, source) == ("Hola.", "Hello.")

    def test_unknown_language_is_404(self, client):
        assert client.get("/api/speech/klingon").status_code == 404
        assert client.get("/listen/klingon").status_code == 404

    def test_listen_pages_render(self, client):
        assert "Español" in client.get("/listen").get_data(as_text=True)
        assert "Empezar a escuchar" in client.get("/listen/spanish").get_data(as_text=True)


def test_stretch_shortens_a_real_clip_without_changing_rate(tmp_path):
    """Runs ffmpeg for real when it is installed: atempo must shorten the clip."""
    if not speech.tempo_available():
        pytest.skip("ffmpeg not installed")
    import io, wave
    import numpy as np
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(22050)
        tone = (np.sin(np.arange(22050 * 2) * 2 * np.pi * 220 / 22050) * 8000).astype(np.int16)
        wav.writeframes(tone.tobytes())
    data, seconds = speech._stretch(buffer.getvalue(), 1.25)
    assert abs(seconds - 1.6) < 0.05
    with wave.open(io.BytesIO(data), "rb") as wav:
        assert wav.getframerate() == 22050
