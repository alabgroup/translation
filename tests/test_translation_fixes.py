"""Per-language corrections applied to Argos output (config.TRANSLATION_FIXES).

The Chinese cases are real Argos output from a recorded sermon.
"""

import pytest

from app.translate import _apply_fixes


@pytest.mark.parametrize("argos, expected", [
    ("真主与他的宗族对话", "神与他的宗族对话"),
    ("相信上帝控制了一切", "相信神控制了一切"),
    ("看起来不像是上帝掌管教堂.", "看起来不像是神掌管教会."),
    ("耶稣和马修。", "耶稣和马太。"),
    ("哈巴克库克在抱怨", "哈巴谷在抱怨"),
    ("有一系列关于一个叫赛勒斯的人的诗句.", "有一系列关于一个叫古列的人的经文."),
])
def test_chinese_output_uses_the_churchs_terms(argos, expected):
    assert _apply_fixes("Chinese", argos) == expected


def test_chinese_fixes_leave_correct_names_alone():
    text = "耶利米,以赛亚,当然是以西结"
    assert _apply_fixes("Chinese", text) == text


def test_spanish_is_untouched_by_the_chinese_fixes():
    assert _apply_fixes("Spanish", "Dios y la iglesia") == "Dios y la iglesia"
