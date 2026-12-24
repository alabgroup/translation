"""The browser audio input and the host PIN that guards it in the cloud."""

import time

import numpy as np
import pytest

import config
from app import audio, server, transcript


def _pcm(seconds, value=0.25):
    n = int(seconds * config.SAMPLE_RATE)
    return (np.full(n, value) * 32767).astype("<i2").tobytes()


@pytest.fixture
def stream():
    blocks = []
    s = audio._BrowserStream(int(config.SAMPLE_RATE * config.BLOCK_SECONDS),
                             lambda data, *_: blocks.append(data[:, 0].copy()))
    with s:
        yield s, blocks


def test_audio_is_recut_into_blocks(stream):
    s, blocks = stream
    s.feed(_pcm(0.25))
    assert len(blocks) == 2                       # two whole 0.1 s blocks, 0.05 s held back
    s.feed(_pcm(0.05))
    assert len(blocks) == 3
    assert all(len(b) == 1600 for b in blocks)
    assert blocks[0][0] == pytest.approx(0.25, abs=1e-3)


def test_a_pause_is_filled_with_silence_so_the_timeline_keeps_pace(stream, monkeypatch):
    s, blocks = stream
    clock = [1000.0]
    monkeypatch.setattr(audio.time, "monotonic", lambda: clock[0])
    s.feed(_pcm(1.0))
    clock[0] += 11.0                              # sender went quiet for ten seconds
    s.feed(_pcm(1.0))
    total = sum(len(b) for b in blocks) / config.SAMPLE_RATE
    assert 11.0 <= total <= 12.0                  # caught up to the clock, less the jitter slack
    assert np.allclose(blocks[15], 0.0)           # the gap is silence


def test_ordinary_jitter_is_not_padded(stream, monkeypatch):
    s, blocks = stream
    clock = [1000.0]
    monkeypatch.setattr(audio.time, "monotonic", lambda: clock[0])
    s.feed(_pcm(0.5))
    clock[0] += 1.5                               # a late packet, not a pause
    s.feed(_pcm(0.5))
    assert sum(len(b) for b in blocks) == config.SAMPLE_RATE


def test_push_is_refused_when_the_browser_is_not_the_input():
    assert audio.push_browser_audio(_pcm(0.1)) is False


def test_push_reaches_the_open_stream_and_marks_it_live(stream):
    s, blocks = stream
    assert audio.push_browser_audio(_pcm(0.2)) is True
    assert len(blocks) == 2
    assert audio.browser_live()


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(config, "HOST_PIN", "4321")
    return server.app.test_client()


def test_listeners_and_overlay_need_no_pin(client):
    assert client.get("/api/status").status_code == 200
    assert client.get("/health").status_code == 200
    assert client.get("/api/lines").status_code == 200
    assert client.get("/display/active").status_code == 200


def test_controls_and_upload_need_the_pin(client):
    assert client.get("/").status_code == 302
    assert client.post("/api/settings", json={"x": 1}).status_code == 401
    assert client.post("/api/ingest", data=_pcm(0.1)).status_code == 401
    assert client.post("/api/test-clear").status_code == 401


def test_wrong_pin_is_refused_and_right_pin_lets_the_host_in(client):
    page = client.post("/host", data={"pin": "0000"})
    assert b"didn't match" in page.data
    assert client.post("/api/ingest", data=_pcm(0.1)).status_code == 401
    assert client.post("/host", data={"pin": "4321"}).status_code == 302
    # In, but the browser isn't the selected input yet: told so, not ignored.
    assert client.post("/api/ingest", data=_pcm(0.1)).status_code == 409


@pytest.fixture
def browser_selected(monkeypatch):
    monkeypatch.setattr(audio, "_device", audio.BROWSER)


def test_while_models_load_the_upload_is_told_to_wait(client, browser_selected):
    client.post("/host", data={"pin": "4321"})
    assert client.get("/api/status").get_json()["ready"] is False
    assert client.post("/api/ingest", data=_pcm(0.1)).status_code == 503


def test_upload_reaches_the_pipeline_once_logged_in(client, stream, browser_selected):
    s, blocks = stream
    assert client.get("/api/status").get_json()["ready"] is True
    client.post("/host", data={"pin": "4321"})
    assert client.post("/api/ingest", data=_pcm(0.3)).status_code == 204
    assert len(blocks) == 3


def test_oversized_upload_is_refused(client):
    client.post("/host", data={"pin": "4321"})
    assert client.post("/api/ingest", data=b"\0" * (config.INGEST_MAX_BYTES + 2)).status_code == 413


def test_no_pin_configured_means_no_guard(monkeypatch):
    monkeypatch.setattr(config, "HOST_PIN", None)
    c = server.app.test_client()
    assert c.get("/host").status_code == 200
    assert c.post("/api/test-clear").status_code == 200


def test_tuning_is_on_the_host_page_only_once_logged_in(client):
    assert b'id="tuning"' not in client.get("/host").data
    assert client.get("/api/settings").status_code == 401
    client.post("/host", data={"pin": "4321"})
    assert b'id="tuning"' in client.get("/host").data
    assert "MAX_MERGED_WORDS" in client.get("/api/settings").get_json()


def test_host_page_knows_every_language_it_may_show(client):
    client.post("/host", data={"pin": "4321"})
    page = client.get("/host").get_data(as_text=True)
    for name in transcript.languages():
        assert f'"{name}": {{' in page
