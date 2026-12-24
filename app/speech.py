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
voices for every language Passage ships.

There are two ways to speed up (SPEECH_CATCHUP). "rate" asks the voice to talk
faster, which pushes `say` into a clipped, robotic delivery past ~230 wpm.
"tempo" always synthesises at the natural rate, then time-stretches the
finished clip with ffmpeg's atempo filter, which keeps the pitch and the
voice's own phrasing and only shortens the audio.
"""

import json
import queue
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from pathlib import Path

import config
from app import audio, transcript


def _catchup_share(backlog):
    """0 while the listener keeps up, rising linearly to 1 at SPEECH_CATCHUP_FULL."""
    low, high = config.SPEECH_CATCHUP_START, config.SPEECH_CATCHUP_FULL
    if backlog <= low:
        return 0.0
    if backlog >= high:
        return 1.0
    return (backlog - low) / (high - low)


def choose_rate(backlog):
    """Speaking rate ("rate" catch-up) for a sentence `backlog` seconds behind."""
    base, top = config.SPEECH_BASE_RATE, config.SPEECH_MAX_RATE
    return round(base + _catchup_share(backlog) * (top - base))


def choose_tempo(backlog):
    """Time-stretch factor ("tempo" catch-up) for a clip `backlog` seconds behind."""
    return round(1.0 + _catchup_share(backlog) * (config.SPEECH_MAX_TEMPO - 1.0), 2)


def tempo_available():
    return shutil.which("ffmpeg") is not None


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


def _stretch(data, tempo):
    """Shorten a WAV clip by `tempo` without changing its pitch. Returns (bytes, seconds)."""
    with tempfile.TemporaryDirectory() as folder:
        source, out = Path(folder) / "in.wav", Path(folder) / "out.wav"
        source.write_bytes(data)
        subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-y", "-i", str(source),
             "-filter:a", f"atempo={tempo}", "-c:a", "pcm_s16le", str(out)],
            check=True, capture_output=True, timeout=30,
        )
        stretched = out.read_bytes()
        with wave.open(str(out), "rb") as wav:
            seconds = wav.getnframes() / wav.getframerate()
    return stretched, seconds


_kokoro = {}
_kokoro_lock = threading.Lock()


def _synthesize_kokoro(text, voice, rate):
    """Render with Kokoro-82M, a small neural voice model run locally.

    `voice` is (language code, Kokoro voice), e.g. ("e", "em_alex"). The
    pipeline is loaded once per language and reused. Needs the kokoro package
    (see .venv-tts); speed scales like `say`'s words per minute.
    """
    import io
    import numpy as np
    from kokoro import KPipeline
    code, name = voice
    with _kokoro_lock:
        pipeline = _kokoro.get(code)
        if pipeline is None:
            pipeline = _kokoro[code] = KPipeline(lang_code=code, repo_id="hexgrad/Kokoro-82M")
        chunks = [np.asarray(audio) for _, _, audio in
                  pipeline(text, voice=name,
                           speed=config.KOKORO_SPEED * rate / config.SPEECH_BASE_RATE)]
    pcm = (np.clip(np.concatenate(chunks), -1, 1) * 32767).astype(np.int16)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(24000)
        wav.writeframes(pcm.tobytes())
    return buffer.getvalue(), len(pcm) / 24000


_melo = {}
_melo_lock = threading.Lock()


def _melo_worker(language):
    """Start (once) the MeloTTS worker for `language`, e.g. "KR". Returns the process."""
    worker = _melo.get(language)
    if worker is not None and worker.poll() is None:
        return worker
    script = Path(__file__).resolve().parent.parent / "scripts" / "melo_worker.py"
    worker = subprocess.Popen([config.MELO_PYTHON, str(script), language],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    line = worker.stdout.readline()
    while line and not line.lstrip().startswith("{"):
        line = worker.stdout.readline()
    if '"ready"' not in line:
        raise RuntimeError(f"MeloTTS {language} worker did not start")
    print(f"[speech] MeloTTS {language} ready")
    _melo[language] = worker
    return worker


def _synthesize_melo(text, voice, rate):
    """Render with MeloTTS through its worker process. Returns (bytes, seconds)."""
    with _melo_lock, tempfile.NamedTemporaryFile(suffix=".wav") as out:
        worker = _melo_worker(voice)
        speed = config.KOKORO_SPEED * rate / config.SPEECH_BASE_RATE
        worker.stdin.write(json.dumps({"text": text, "out": out.name, "speed": speed}) + "\n")
        worker.stdin.flush()
        line = worker.stdout.readline()
        while line and not line.lstrip().startswith("{"):
            line = worker.stdout.readline()
        answer = json.loads(line or '{"ok": false, "error": "worker exited"}')
        if not answer.get("ok"):
            raise RuntimeError(f"MeloTTS: {answer.get('error')}")
        return Path(out.name).read_bytes(), answer["seconds"]


class Channel:
    """One language's voice: a queue, a worker, and the clips it produced."""

    def __init__(self, language, voice, synthesize=_synthesize, clock=None, stretch=_stretch):
        self.language = language
        self.voice = voice
        self._synthesize = synthesize
        self._stretch = stretch
        self._clock = clock or audio.timeline_now
        self._queue = queue.Queue()
        self._lock = threading.Lock()
        self._clips = []          # dicts, oldest first, capped at SPEECH_KEEP_CLIPS
        self._seq = 0
        self._busy_until = 0.0

    def submit(self, text, start, end, source=""):
        self._queue.put((text, start, end, source))

    def _now(self, fallback):
        now = self._clock()
        return fallback if now is None else now

    def process(self, text, start, end, source=""):
        """Synthesize and schedule one sentence. Returns the log record."""
        by_tempo = config.SPEECH_CATCHUP == "tempo"
        backlog = self._busy_until - self._now(end)
        rate = config.SPEECH_BASE_RATE if by_tempo else choose_rate(backlog)
        began = time.monotonic()
        # Some languages take longer to say the same thing (Hindi, Korean);
        # their voices start a little faster so they don't fall behind.
        data, seconds = self._synthesize(text, self.voice, rate * config.VOICE_SPEED.get(self.language, 1.0))
        tempo = 1.0
        if by_tempo:
            # Measured after synthesis, so the factor reflects the backlog the
            # clip will actually face, not the one when the sentence arrived.
            tempo = choose_tempo(self._busy_until - self._now(end))
            if tempo > 1.0:
                data, seconds = self._stretch(data, tempo)
        synth = time.monotonic() - began
        ready = self._now(end)
        play_start, busy_until, lag, skipped = place(ready, self._busy_until, end, seconds)

        with self._lock:
            self._seq += 1
            record = {
                "language": self.language, "seq": self._seq, "text": text,
                "source": source,
                "said_start": round(start, 2), "said_end": round(end, 2),
                "ready": round(ready, 2), "synth_seconds": round(synth, 2),
                "rate": rate, "tempo": tempo, "clip_seconds": round(seconds, 2),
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
                text, start, end, source = self._queue.get()
                try:
                    record = self.process(text, start, end, source)
                    state = ("skipped" if record["skipped"]
                             else f"rate {record['rate']}, tempo {record['tempo']}x")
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
    if config.SPEECH_CATCHUP == "tempo" and not tempo_available():
        print("[speech] ffmpeg not found - catching up by speaking rate instead "
              "(brew install ffmpeg for pitch-preserving tempo)")
        config.SPEECH_CATCHUP = "rate"
    kokoro = config.SPEECH_ENGINE == "kokoro"
    voices = config.KOKORO_VOICES if kokoro else config.SPEECH_VOICES
    synthesize = _synthesize_kokoro if kokoro else _synthesize
    for language in config.TARGET_LANGS:
        voice = voices.get(language)
        if voice and language not in _channels:
            _channels[language] = Channel(language, voice, synthesize=synthesize).start()
    if kokoro and config.MELO_PYTHON:
        for language, voice in config.MELO_VOICES.items():
            if language in config.TARGET_LANGS and language not in _channels:
                _channels[language] = Channel(language, voice, synthesize=_synthesize_melo).start()
                # Load it now (about 20 s), not on the first sentence.
                threading.Thread(target=_warm_melo, args=(voice,), daemon=True).start()
    return list(_channels)


def _warm_melo(voice):
    try:
        with _melo_lock:
            _melo_worker(voice)
    except Exception as error:
        print(f"[speech] MeloTTS failed to start: {error}")


def speak(text, translations, start, end):
    """Queue each translation for its language's voice."""
    for language, translated in translations.items():
        channel = _channels.get(language)
        if channel is not None and translated.strip():
            channel.submit(translated, start, end, source=text)


def channel(language):
    return _channels.get(language)


def languages():
    return list(_channels)
