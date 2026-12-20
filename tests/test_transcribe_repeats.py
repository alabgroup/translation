"""Whisper repetition loops (app/transcribe.py): collapse_repeats and too_many_words."""

from app.transcribe import collapse_repeats, too_many_words


def test_a_runaway_loop_is_cut_to_three():
    assert collapse_repeats(" ".join(["Jesus."] * 100)) == "Jesus. Jesus. Jesus."


def test_real_worship_repetition_survives():
    assert collapse_repeats("Jesus, Jesus, Jesus, Jordan.") == "Jesus, Jesus, Jesus, Jordan."


def test_repeated_phrases_are_cut_too():
    looped = "Come on. " * 20 + "Let's sing."
    assert collapse_repeats(looped) == "Come on. Come on. Come on. Let's sing."


def test_ordinary_sentences_are_untouched():
    text = "That that is, is. The Lord is good, and his mercy endures forever."
    assert collapse_repeats(text) == text


def test_word_rate_limit():
    assert too_many_words(" ".join(["word"] * 100), 2.8)
    assert not too_many_words("A normal sentence spoken at a normal pace today.", 2.8)
