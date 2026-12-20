"""Speech-to-text using faster-whisper, running locally on the CPU."""

import os
import re
import threading

# HuggingFace's Xet download backend can hang at zero bytes on first fetch.
# Force the plain HTTP downloader, which is reliable here. Must be set before
# faster_whisper imports huggingface_hub.
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

from faster_whisper import WhisperModel

import config
from app.corrections import fix_names

_lock = threading.Lock()
_model = None
_model_size = None


def load_model():
    """Load the configured model once at startup and reuse it for every utterance."""
    return set_model_size(config.WHISPER_MODEL)


def set_model_size(size):
    """Switch the live model, e.g. under CPU pressure. A no-op if already active.

    Loading a new size takes a moment (real if never used this run, otherwise
    from Whisper's own cache) but nothing else about the pipeline restarts -
    the audio stream, translator and web server are untouched.
    """
    global _model, _model_size
    with _lock:
        if _model is not None and _model_size == size:
            return _model
        print(f"[whisper] loading model {size} ({config.WHISPER_COMPUTE})...")
        _model = WhisperModel(size, device="cpu", compute_type=config.WHISPER_COMPUTE)
        _model_size = size
        print(f"[whisper] ready ({size})")
        return _model


def current_model_size():
    return _model_size


def _is_hallucination(text):
    """True if the text is one of Whisper's stock responses to silence."""
    cleaned = text.strip().lower().strip(" .,!?\u2026\"'")
    return cleaned in config.HALLUCINATION_PHRASES


def collapse_repeats(text, keep=None):
    """Cut a word or short phrase repeated back to back down to `keep` copies.

    Whisper sometimes loops on short or sung audio and returns "Jesus." a
    hundred times for three seconds of sound. A congregation really does say
    "Jesus, Jesus, Jesus", so a few repeats are kept; a runaway loop is not.
    Phrases of up to four words are checked, longest first.
    """
    keep = config.MAX_REPEATS if keep is None else keep
    words = text.split()
    if len(words) <= keep:
        return text

    def key(word):
        return re.sub(r"[^\w']", "", word.lower())

    for size in range(4, 0, -1):
        out, i = [], 0
        while i < len(words):
            unit = [key(w) for w in words[i:i + size]]
            if len(unit) < size or not all(unit):
                out.append(words[i])
                i += 1
                continue
            run = 1
            while [key(w) for w in words[i + run * size:i + (run + 1) * size]] == unit:
                run += 1
            if run > keep:
                out.extend(words[i:i + keep * size])
                i += run * size
            else:
                out.append(words[i])
                i += 1
        words = out
    return " ".join(words)


def too_many_words(text, seconds):
    """True when the text has more words than anyone could say in `seconds`."""
    return len(text.split()) > config.MAX_WORDS_PER_SECOND * seconds + 4


def transcribe(audio):
    """Transcribe one utterance. Returns stripped text, or '' if nothing was said."""
    # Use whatever model is currently active, not necessarily config.WHISPER_MODEL:
    # autoscale can have stepped it down, and re-resolving the configured size
    # here on every utterance would silently undo that every time.
    model = _model if _model is not None else load_model()
    segments, _info = model.transcribe(
        audio,
        language=config.SOURCE_LANG,
        vad_filter=True,
        beam_size=1,
        condition_on_previous_text=False,
        initial_prompt=config.WHISPER_VOCABULARY or None,
    )

    kept = []
    for segment in segments:
        # Whisper reports how confident it is that a segment contains speech.
        # Trust that before falling back to matching known phrases.
        if getattr(segment, "no_speech_prob", 0.0) > config.MAX_NO_SPEECH_PROB:
            continue
        if getattr(segment, "avg_logprob", 0.0) < config.MIN_AVG_LOGPROB:
            continue
        text = segment.text.strip()
        if text:
            kept.append(text)

    joined = collapse_repeats(" ".join(kept).strip())
    seconds = len(audio) / config.SAMPLE_RATE if hasattr(audio, "__len__") else None
    if seconds is not None and too_many_words(joined, seconds):
        print(f"[whisper] dropped {len(joined.split())} words for {seconds:.1f}s of audio "
              f"(a Whisper loop): {joined[:60]}...")
        return ""
    # A stock phrase is only a hallucination when it is the entire utterance;
    # "thank you" inside a real sentence is fine.
    if not joined or _is_hallucination(joined):
        return ""
    # Fix misheard names before anything downstream sees the text, so the
    # transcript, every translation and the .srt files all agree.
    return fix_names(joined)
