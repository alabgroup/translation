"""When the cloud GPU turns itself off (cloud/passage_modal.py).

Modal isn't installed for the tests, so it is replaced by a stand-in; the
watcher runs against a fake clock.
"""

import importlib.util
import io
import json
import sys
import urllib.request
from pathlib import Path
from unittest.mock import MagicMock

import pytest

CLOUD = Path(__file__).resolve().parent.parent / "cloud" / "passage_modal.py"


class Exited(Exception):
    pass


@pytest.fixture
def run_watcher(monkeypatch):
    """run(live, end_at, limit) -> seconds until the GPU turned itself off."""
    modal = MagicMock()
    modal.App.return_value.function = lambda *a, **k: (lambda f: f)
    modal.concurrent = modal.web_server = modal.asgi_app = lambda *a, **k: (lambda f: f)
    monkeypatch.setitem(sys.modules, "modal", modal)
    spec = importlib.util.spec_from_file_location("passage_modal_under_test", CLOUD)
    cloud = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cloud)

    def run(live, end_at=None, limit=3600):
        start = 1_000_000.0
        clock = [start]
        cloud.state = {"running_until": start + cloud.START_GRACE_SECONDS}

        def sleep(seconds):
            before, clock[0] = clock[0], clock[0] + seconds
            if end_at is not None and before - start <= end_at < clock[0] - start:
                cloud.state["running_until"] = 0        # what /end does
            if clock[0] - start > limit:
                raise TimeoutError("still running")

        def exit_(code):
            raise Exited

        monkeypatch.setattr(cloud, "time", MagicMock(time=lambda: clock[0], sleep=sleep))
        monkeypatch.setattr(cloud.os, "_exit", exit_)
        monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: io.BytesIO(
            json.dumps({"live": live(clock[0] - start)}).encode()))
        with pytest.raises(Exited):
            cloud._keep_alive_while_audio()
        return clock[0] - start, cloud.state
    return run


def test_ending_turns_the_gpu_off_even_though_audio_only_just_stopped(run_watcher):
    # Audio counts as live for 15 s after the last of it, so the check that
    # follows End can still see "live". It must not bring the service back.
    took, state = run_watcher(live=lambda t: t < 95 + 15, end_at=95)
    assert took <= 95 + 20
    assert state["running_until"] == 0


def test_forgetting_to_end_turns_it_off_fifteen_minutes_after_the_audio(run_watcher):
    took, _ = run_watcher(live=lambda t: t < 600)
    assert 600 + 14 * 60 <= took <= 600 + 16 * 60


def test_a_long_service_is_not_cut_off(run_watcher):
    took, _ = run_watcher(live=lambda t: t < 3 * 3600, limit=5 * 3600)
    assert took > 3 * 3600
