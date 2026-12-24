"""The full-service transcript listeners scroll back through."""

import pytest

import config
from app import server, transcript


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(config, "WRITE_SRT", False)
    transcript.clear_lines()
    yield
    transcript.clear_lines()


def _say(n):
    for i in range(n):
        transcript.add_line(f"Line {i}.", {"Spanish": f"Línea {i}.", "Chinese": f"第{i}行。"}, i * 2.0, i * 2.0 + 1)


def test_history_outlives_the_overlays_short_feed():
    _say(transcript.MAX_LINES + 30)
    latest, lines = transcript.history_after(0, "Spanish")
    assert len(lines) == transcript.MAX_LINES + 30
    assert lines[0]["text"] == "Línea 0." and lines[0]["source"] == "Line 0."
    assert latest == lines[-1]["seq"]


def test_seq_always_increases_even_without_srt_numbering():
    _say(3)
    _, lines = transcript.history_after(0)
    seqs = [line["seq"] for line in lines]
    assert seqs == sorted(set(seqs))


def test_after_returns_only_newer_lines():
    _say(5)
    latest, lines = transcript.history_after(0, "Chinese")
    _say(2)
    _, newer = transcript.history_after(lines[2]["seq"], "Chinese")
    assert [l["text"] for l in newer] == ["第3行。", "第4行。", "第0行。", "第1行。"]


def test_endpoint_is_open_to_listeners_even_with_a_host_pin(monkeypatch):
    monkeypatch.setattr(config, "HOST_PIN", "4321")
    _say(2)
    c = server.app.test_client()
    body = c.get("/api/transcript/spanish?after=0").get_json()
    assert [l["text"] for l in body["lines"]] == ["Línea 0.", "Línea 1."]
    assert c.get("/api/transcript/klingon").status_code == 404


def test_clearing_test_lines_clears_the_history_too():
    _say(2)
    transcript.clear_lines()
    assert transcript.history_after(0)[1] == []
