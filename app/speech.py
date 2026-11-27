"""Speak each translated sentence aloud, one voice per language.

Every language gets its own worker thread and queue, so a slow voice never
holds up the subtitles or another language. Clips are kept in memory and
served to the listener page, which plays them in order.

The hard problem is not synthesis but pace. A translation usually takes
longer to say than the English it came from (Spanish runs 15-25% longer), so
a voice reading at a natural rate falls further behind with every sentence of
a forty-minute sermon. Each worker therefore tracks a virtual listener: when
that listener would finish the clips already queued. As the backlog grows the
voice speeds up, and a sentence that could only start too long after it was
said is skipped rather than played late.

Synthesis uses the macOS `say` command: no install, no model download, and
voices for every language Passage ships. Its rate is words per minute and
scales Chinese voices the same way.
"""

import json
import queue
import subprocess
import tempfile
import threading
import time
import wave
from pathlib import Path

import config
from app import audio, transcript


def choose_rate(backlog):
    """Speaking rate for a sentence that must wait `backlog` seconds to start.

    Natural pace while the listener is keeping up, rising linearly to the
    maximum as the backlog approaches SPEECH_CATCHUP_FULL.
    """
    low, high = config.SPEECH_CATCHUP_START, config.SPEECH_CATCHUP_FULL
    if backlog <= low:
        share = 0.0
    elif backlog >= high:
        share = 1.0
    else:
        share = (backlog - low) / (high - low)
    base, top = config.SPEECH_BASE_RATE, config.SPEECH_MAX_RATE
    return round(base + share * (top - base))


def place(ready, busy_until, said_at, clip_seconds):
    """Schedule one clip for the virtual listener.

    `ready` is when the clip exists, `busy_until` when the previous clip ends,
    `said_at` when the speaker finished the sentence - all on the capture
    timeline. Returns (start, end, lag, skipped); a skipped clip leaves the
    listener's schedule untouched.
    """
    start = max(ready, busy_until)
    lag = start - said_at
    if lag > config.SPEECH_MAX_LAG_SECONDS:
        return start, busy_until, lag, True
    return start, start + clip_seconds, lag, False


def _synthesize(text, voice, rate):
    """Render `text` to WAV bytes with the macOS voice. Returns (bytes, seconds)."""
    with tempfile.NamedTemporaryFile(suffix=".wav") as out:
        subprocess.run(
            ["say", "-v", voice, "-r", str(rate), "-o", out.name,
             "--file-format=WAVE", f"--data-format=LEI16@{config.SPEECH_SAMPLE_RATE}",
             "--", text],
            check=True, capture_output=True, timeout=30,
        )
        data = Path(out.name).read_bytes()
        with wave.open(out.name, "rb") as wav:
            seconds = wav.getnframes() / wav.getframerate()
    return data, seconds


class Channel:
    """One language's voice: a queue, a worker, and the clips it produced."""

    def __init__(self, language, voice, synthesize=_synthesize, clock=None):
        self.language = language
        self.voice = voice
        self._synthesize = synthesize
        self._clock = clock or audio.timeline_now
        self._queue = queue.Queue()
        self._lock = threading.Lock()
        self._clips = []          # dicts, oldest first, capped at SPEECH_KEEP_CLIPS
        self._seq = 0
        self._busy_until = 0.0

    def submit(self, text, start, end):
        self._queue.put((text, start, end))

    def _now(self, fallback):
        now = self._clock()
        return fallback if now is None else now

    def process(self, text, start, end):
        """Synthesize and schedule one sentence. Returns the log record."""
        queued_at = self._now(end)
        rate = choose_rate(self._busy_until - queued_at)
        began = time.monotonic()
        data, seconds = self._synthesize(text, self.voice, rate)
        synth = time.monotonic() - began
        ready = self._now(end)
        play_start, busy_until, lag, skipped = place(ready, self._busy_until, end, seconds)

        with self._lock:
            self._seq += 1
            record = {
                "language": self.language, "seq": self._seq, "text": text,
                "said_start": round(start, 2), "said_end": round(end, 2),
                "ready": round(ready, 2), "synth_seconds": round(synth, 2),
                "rate": rate, "clip_seconds": round(seconds, 2),
                "play_start": round(play_start, 2), "lag": round(lag, 2),
                "skipped": skipped,
            }
            self._busy_until = busy_until
            if not skipped:
                self._clips.append({**record, "audio": data})
                del self._clips[:-config.SPEECH_KEEP_CLIPS]
        _log(record, None if skipped else data)
        return record

    def clips_after(self, seq):
        """Metadata for clips newer than `seq`, oldest first."""
        with self._lock:
            return [{k: v for k, v in clip.items() if k != "audio"}
                    for clip in self._clips if clip["seq"] > seq]

    def latest_seq(self):
        with self._lock:
            return self._seq

    def clip_audio(self, seq):
        with self._lock:
            return next((c["audio"] for c in self._clips if c["seq"] == seq), None)

    def start(self):
        def loop():
            while True:
                text, start, end = self._queue.get()
                try:
                    record = self.process(text, start, end)
                    state = "skipped" if record["skipped"] else f"rate {record['rate']}"
                    print(f"  [voice {self.language}] {record['clip_seconds']:.1f}s clip, "
                          f"{record['lag']:.1f}s behind, {state}")
                except Exception as error:   # one bad sentence must not kill the voice
                    print(f"  [voice {self.language}] failed: {error}")

        threading.Thread(target=loop, daemon=True, name=f"voice-{self.language}").start()
        return self


_channels = {}
_log_lock = threading.Lock()


def _log(record, data):
    """Append to output/<run>/speech.jsonl, and keep the clip if asked to."""
    if not config.WRITE_SRT:
        return
    with _log_lock:
        transcript.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        with open(transcript.OUTPUT_DIR / "speech.jsonl", "a", encoding="utf-8") as log:
            log.write(json.dumps(record, ensure_ascii=False) + "\n")
        if data is not None and config.SPEECH_SAVE_CLIPS:
            folder = transcript.OUTPUT_DIR / "speech" / record["language"]
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{record['seq']:05d}.wav").write_bytes(data)


def start():
    """Start a voice for every target language that has one configured."""
    for language in config.TARGET_LANGS:
        voice = config.SPEECH_VOICES.get(language)
        if voice and language not in _channels:
            _channels[language] = Channel(language, voice).start()
    return list(_channels)


def speak(text, translations, start, end):
    """Queue each translation for its language's voice."""
    for language, translated in translations.items():
        channel = _channels.get(language)
        if channel is not None and translated.strip():
            channel.submit(translated, start, end)


def channel(language):
    return _channels.get(language)


def languages():
    return list(_channels)
