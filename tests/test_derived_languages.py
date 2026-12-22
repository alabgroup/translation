"""Traditional Chinese is made from the Chinese translation, not translated again."""

import pytest

import config
from app import server, transcript, translate

pytest.importorskip("opencc")


class _FakeTranslation:
    def __init__(self, out):
        self.out = out

    def translate(self, text):
        return self.out


def test_traditional_chinese_is_converted_from_simplified():
    t = translate.Translator.__new__(translate.Translator)
    import threading
    t._lock = threading.Lock()
    t._translations = {"Chinese": _FakeTranslation("我们的软件和信息。")}
    out = t.translate("Our software and information.")
    assert out["Traditional Chinese"] == "我們的軟體和資訊。"


def test_derived_language_resolves_from_its_url_form():
    assert transcript.resolve_language("traditional-chinese") == "Traditional Chinese"


def test_traditional_page_plays_the_mandarin_voice(monkeypatch):
    monkeypatch.setattr(server.speech, "languages", lambda: ["Chinese"])
    html = server.app.test_client().get("/listen/traditional-chinese").get_data(as_text=True)
    assert "/api/speech/chinese" in html and 'lang="zh-Hant"' in html and "繁體中文" in html
