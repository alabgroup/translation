"""Microphone capture and utterance segmentation.

Audio arrives as small blocks from sounddevice. We buffer blocks while
someone is speaking and yield a complete utterance once the speaker pauses,
so Whisper transcribes whole phrases instead of arbitrary time slices.

Each utterance carries its position on the capture timeline, measured by
counting frames. That is the only accurate clock available: wall-clock time
after transcription has already drifted by however long Whisper took.

The input device, mute state and signal level are live: the control page reads
and changes them while the service is running.
"""

import queue
import threading
import time
import wave

import numpy as np
import sounddevice as sd

import config

_lock = threading.Lock()
_level = 0.0                        # RMS of the most recent block, for the meter.
_muted = False
_device = config.INPUT_DEVICE       # Device name or index, as configured.
_restart = threading.Event()        # Set when the capture stream must reopen.
_origin = None                      # time.monotonic() at capture-timeline 0.

# An input named "file:<path>" replays a recorded WAV at real-time pace instead
# of opening a device. Rehearsing against a real service recording is the only
# honest way to measure lag: the pipeline cannot tell it apart from a live mic.
FILE_PREFIX = "file:"
REPLAY_START_SECONDS = 0.0          # Where in the file to start.
REPLAY_SECONDS = None               # How much to play; None plays to the end.


# An input named "browser" takes audio that a web page sends to /api/ingest:
# a laptop at the booth, a phone, or a Chrome tab playing a video. It is what
# lets Passage run on a server with no microphone of its own.
BROWSER = "browser"

# Set just before each utterance is yielded: True when the speaker paused,
# False when the utterance hit its length limit mid-flow.
last_cut_was_pause = True
_browser_sink = None                # The open _BrowserStream, if any.
_browser_last = None                # time.monotonic() of the last audio received.
BROWSER_ACTIVE_SECONDS = 15.0       # Counts as "live" this long after the last audio.


def _is_file(device):
    return isinstance(device, str) and device.startswith(FILE_PREFIX)


def push_browser_audio(pcm16):
    """Feed 16 kHz mono signed 16-bit little-endian PCM from the host page.

    Returns False when the browser is not the selected input, so the page can
    say so instead of streaming into nothing.
    """
    global _browser_last
    with _lock:
        sink = _browser_sink
    if sink is None:
        return False
    _browser_last = time.monotonic()
    sink.feed(pcm16)
    return True


def browser_ready():
    """True once the pipeline is capturing from the browser (models loaded)."""
    with _lock:
        return _browser_sink is not None


def browser_live():
    """True while a host page has sent audio recently."""
    last = _browser_last
    return last is not None and time.monotonic() - last < BROWSER_ACTIVE_SECONDS


def timeline_now():
    """Seconds on the capture timeline right now, or None before capture starts.

    Utterance times are on this timeline, so lag is "timeline_now() - end".
    """
    origin = _origin
    return None if origin is None else time.monotonic() - origin


def list_devices():
    """Return input devices as (index, name, channels) tuples."""
    devices = []
    for index, device in enumerate(sd.query_devices()):
        if device["max_input_channels"] > 0:
            devices.append((index, device["name"], device["max_input_channels"]))
    return devices


def _resolve_device(device):
    """Accept a device index, a partial name, or None for the default.

    Prefer names over indices: CoreAudio renumbers devices when something is
    plugged in or disconnected, so a literal index can silently select the
    wrong input or one with no input channels at all.
    """
    if device is None or isinstance(device, int) or _is_file(device) or device == BROWSER:
        return device
    lowered = device.lower()
    for index, name, _ in list_devices():
        if lowered in name.lower():
            return index
    available = ", ".join(name for _, name, _ in list_devices())
    raise ValueError(f"No input device matching {device!r}. Available: {available}")


def describe_device(device=None):
    """Human-readable name of the device we will actually open."""
    if device is None:
        with _lock:
            device = _device
    resolved = _resolve_device(device)
    if _is_file(resolved):
        return f"{resolved[len(FILE_PREFIX):]} (recording, replayed in real time)"
    if resolved == BROWSER:
        return "Browser (audio sent from the host page)"
    if resolved is None:
        resolved = sd.default.device[0]
    info = sd.query_devices(resolved)
    used = min(2, int(info["max_input_channels"]))
    return (f"[{resolved}] {info['name']} "
            f"({used} of {info['max_input_channels']} ch{', downmixed' if used > 1 else ''})")


# --- Live controls, called from the web server threads ---

def input_state():
    """Current device, mute state and signal level, for the control page."""
    with _lock:
        device, muted, level = _device, _muted, _level
    try:
        name = describe_device(device)
    except ValueError:
        name = f"{device} (not connected)"
    return {"device": device, "device_label": name, "muted": muted, "level": level}


def set_muted(value):
    global _muted
    with _lock:
        _muted = bool(value)
    return _muted


def set_device(device):
    """Switch inputs without restarting the pipeline."""
    global _device
    _resolve_device(device)          # Validate before committing to it.
    with _lock:
        _device = device
    _restart.set()
    return device


def _record_level(value):
    global _level
    with _lock:
        _level = value


_recorder = None


def _recording_file():
    """Lazily open one WAV per run, shared across device switches."""
    global _recorder
    if _recorder is None and config.RECORD_AUDIO:
        from app import transcript
        transcript.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        path = transcript.OUTPUT_DIR / "audio.wav"
        _recorder = wave.open(str(path), "wb")
        _recorder.setnchannels(1)
        _recorder.setsampwidth(2)          # 16-bit
        _recorder.setframerate(config.SAMPLE_RATE)
        print(f"[audio] recording to {path}")
    return _recorder


def close_recording():
    global _recorder
    if _recorder is not None:
        _recorder.close()
        _recorder = None


def utterances(stop_event):
    """Yield (audio, start_seconds, end_seconds) once per spoken utterance.

    Times are positions on the capture timeline, so they stay correct no
    matter how far transcription falls behind.
    """
    while not stop_event.is_set():
        _restart.clear()
        with _lock:
            device = _device
        try:
            yield from _capture(device, stop_event)
        except Exception as error:
            # A device can vanish mid-service. Report it and keep the pipeline
            # alive so the operator can pick another input from the web page.
            print(f"[audio] input error on {device!r}: {error}")
            _record_level(0.0)
            if not _restart.wait(timeout=2.0):
                continue


def _capture(device, stop_event):
    """Capture from one device until asked to stop or switch."""
    global _origin
    blocks = queue.Queue()
    block_frames = int(config.SAMPLE_RATE * config.BLOCK_SECONDS)
    overflows = 0

    resolved = _resolve_device(device)
    if not _is_file(resolved) and resolved != BROWSER:
        info = sd.query_devices(resolved if resolved is not None else sd.default.device[0])
        # Open every channel the device offers (capped at stereo) and average them.
        # Taking channel 0 alone would capture silence from a feed that carries the
        # programme audio only on the right channel.
        channels = min(2, int(info["max_input_channels"]))
        if channels < 1:
            raise ValueError(f"{info['name']!r} has no input channels")

    def on_audio(indata, _frames, _time, status):
        # This runs on the CoreAudio real-time thread. Do not print or block
        # here: a slow callback causes the very dropouts it would report.
        nonlocal overflows
        if status:
            overflows += 1
        mono = indata[:, 0] if indata.shape[1] == 1 else indata.mean(axis=1)
        blocks.put(mono.copy())

    if resolved == BROWSER:
        stream = _BrowserStream(block_frames, on_audio)
    elif _is_file(resolved):
        stream = _FileStream(resolved[len(FILE_PREFIX):], block_frames, on_audio,
                             on_end=stop_event.set)
    else:
        stream = sd.InputStream(
            device=resolved,
            channels=channels,
            samplerate=config.SAMPLE_RATE,
            blocksize=block_frames,
            dtype="float32",
            callback=on_audio,
        )

    silent_timeouts_before_warning = int(config.NO_AUDIO_WARN_SECONDS / 0.25)

    buffered = []
    buffered_frames = 0
    trailing_silence = 0
    captured_frames = 0
    utterance_start = 0
    idle_timeouts = 0
    reported_overflows = 0
    warned_no_audio = False

    def finish():
        audio = np.concatenate(buffered)
        return audio, utterance_start / config.SAMPLE_RATE, captured_frames / config.SAMPLE_RATE

    print(f"[audio] capturing from {describe_device(device)}")

    with stream:
        while not stop_event.is_set() and not _restart.is_set():
            try:
                block = blocks.get(timeout=0.25)
            except queue.Empty:
                # The callback has stopped firing: the device was unplugged,
                # went to sleep, or the virtual source stopped feeding.
                _record_level(0.0)
                idle_timeouts += 1
                if not warned_no_audio and idle_timeouts >= silent_timeouts_before_warning:
                    print(f"[audio] no input for {config.NO_AUDIO_WARN_SECONDS}s "
                          f"- check the input device is still connected")
                    warned_no_audio = True
                continue

            idle_timeouts = 0
            if captured_frames == 0:
                # Anchor the timeline to the first block, so lag measured
                # against it includes everything downstream of capture.
                _origin = time.monotonic() - len(block) / config.SAMPLE_RATE
            if warned_no_audio:
                print("[audio] input resumed")
                warned_no_audio = False

            # Report dropouts from this thread, never from the callback.
            if overflows > reported_overflows:
                print(f"[audio] {overflows - reported_overflows} input overflow(s)")
                reported_overflows = overflows

            # Re-read each block: these are live-tunable from the control page.
            # round(), not int(): int(0.7 / 0.1) is 6, which would cut
            # utterances a block earlier than configured.
            silence_blocks_needed = round(config.SILENCE_SECONDS / config.BLOCK_SECONDS)
            min_frames = int(config.MIN_UTTERANCE_SECONDS * config.SAMPLE_RATE)
            max_frames = int(config.MAX_UTTERANCE_SECONDS * config.SAMPLE_RATE)
            hard_max_frames = max_frames + int(config.MAX_UTTERANCE_GRACE_SECONDS * config.SAMPLE_RATE)

            captured_frames += len(block)

            recorder = _recording_file()
            if recorder is not None:
                # float32 [-1, 1] to signed 16-bit PCM.
                clipped = np.clip(block, -1.0, 1.0)
                recorder.writeframes((clipped * 32767).astype(np.int16).tobytes())

            rms = float(np.sqrt(np.mean(block ** 2)))
            _record_level(rms)       # Meter keeps moving even while muted, so
                                     # the operator can see the feed is alive.

            with _lock:
                muted = _muted
            if muted:
                # Drop anything part-way through: resuming mid-sentence would
                # splice two unrelated moments into one utterance.
                buffered, buffered_frames, trailing_silence = [], 0, 0
                continue

            if rms < config.SILENCE_RMS and buffered_frames == 0:
                continue  # Nothing started yet; drop leading silence.

            if buffered_frames == 0:
                utterance_start = captured_frames - len(block)

            buffered.append(block)
            buffered_frames += len(block)
            trailing_silence = trailing_silence + 1 if rms < config.SILENCE_RMS else 0

            # Past max_frames, a hard cutoff would slice through the middle
            # of whatever word is being spoken - it operates on raw audio,
            # before anything is transcribed, so it has no idea where word
            # boundaries are. Instead, once over the target length, cut on
            # the next silent block: even a brief gap between words. The
            # hard ceiling still guarantees termination for a speaker who
            # never pauses at all.
            should_cut = (
                trailing_silence >= silence_blocks_needed
                or (buffered_frames >= max_frames and trailing_silence >= 1)
                or buffered_frames >= hard_max_frames
            )
            if should_cut:
                if buffered_frames >= min_frames:
                    # Whether the speaker actually paused, or the length limit
                    # forced the cut mid-flow. Read by run.py's audio loop.
                    global last_cut_was_pause
                    last_cut_was_pause = trailing_silence >= silence_blocks_needed
                    yield finish()
                buffered, buffered_frames, trailing_silence = [], 0, 0

    # Reached on stop or device switch. Flush whatever was mid-sentence so the
    # last thing said is not lost. This must sit outside the `with stream`
    # block and outside any finally: yielding during generator teardown raises
    # "generator ignored GeneratorExit".
    _record_level(0.0)
    if buffered_frames >= int(config.MIN_UTTERANCE_SECONDS * config.SAMPLE_RATE):
        yield finish()


class _FileStream:
    """Stands in for sd.InputStream, feeding a WAV file at real-time pace."""

    def __init__(self, path, block_frames, callback, on_end):
        with wave.open(path, "rb") as probe:
            if probe.getframerate() != config.SAMPLE_RATE or probe.getsampwidth() != 2:
                raise ValueError(f"{path}: replay needs 16-bit {config.SAMPLE_RATE} Hz WAV")
        self._path, self._block, self._callback, self._on_end = path, block_frames, callback, on_end
        self._stop = threading.Event()

    def __enter__(self):
        threading.Thread(target=self._run, daemon=True, name="replay").start()
        return self

    def __exit__(self, *_exc):
        self._stop.set()

    def _run(self):
        with wave.open(self._path, "rb") as wav:
            channels = wav.getnchannels()
            wav.setpos(int(REPLAY_START_SECONDS * config.SAMPLE_RATE))
            remaining = None if REPLAY_SECONDS is None else int(REPLAY_SECONDS * config.SAMPLE_RATE)
            began = time.monotonic()
            sent = 0
            while not self._stop.is_set() and (remaining is None or sent < remaining):
                raw = wav.readframes(self._block)
                if not raw:
                    break
                pcm = np.frombuffer(raw, dtype=np.int16).reshape(-1, channels)
                self._callback(pcm.astype(np.float32) / 32768.0, len(pcm), None, None)
                sent += len(pcm)
                # Pace against the start, not the last block, so sleep jitter
                # never accumulates into drift.
                delay = began + sent / config.SAMPLE_RATE - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
        if not self._stop.is_set():
            print("[audio] replay finished")
            self._on_end()


class _BrowserStream:
    """Stands in for sd.InputStream, fed by push_browser_audio().

    Audio comes over the network in bursts, so it is re-cut into the blocks
    the segmenter expects. When the sender pauses (a laptop lid closed, a
    dropped connection) the gap is filled with silence: the capture timeline
    must keep pace with the clock, or every line after the gap would look
    late and the voices would skip it.
    """

    GAP_SECONDS = 2.0               # Missing audio beyond this is filled with silence.
    SLACK_SECONDS = 0.5             # Normal network jitter, left unfilled.

    def __init__(self, block_frames, callback):
        self._block, self._callback = block_frames, callback
        self._pending = np.zeros(0, dtype=np.float32)
        self._began = None
        self._frames = 0
        self._feed_lock = threading.Lock()

    def __enter__(self):
        global _browser_sink
        with _lock:
            _browser_sink = self
        return self

    def __exit__(self, *_exc):
        global _browser_sink
        with _lock:
            if _browser_sink is self:
                _browser_sink = None

    def feed(self, pcm16):
        samples = np.frombuffer(pcm16[: len(pcm16) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
        rate = config.SAMPLE_RATE
        with self._feed_lock:
            now = time.monotonic()
            if self._began is None:
                self._began = now - len(samples) / rate
            behind = (now - self._began) * rate - (self._frames + len(samples))
            if behind > self.GAP_SECONDS * rate:
                fill = int(behind - self.SLACK_SECONDS * rate)
                samples = np.concatenate([np.zeros(fill, dtype=np.float32), samples])
            self._frames += len(samples)
            self._pending = np.concatenate([self._pending, samples])
            while len(self._pending) >= self._block:
                block, self._pending = self._pending[: self._block], self._pending[self._block:]
                self._callback(block.reshape(-1, 1), len(block), None, None)
