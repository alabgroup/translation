# translation

Live translation project — real-time subtitles for services, captured from the
microphone, transcribed with Whisper, translated offline, and displayed in OBS.

Everything runs locally on the machine. No audio leaves the computer.

## How it works

```
mic → utterance segmentation → faster-whisper → Argos Translate → Flask → OBS browser source
```

A single process (`run.py`) captures audio, waits for a natural pause, transcribes
the complete phrase, translates it, and pushes it to the browser overlay pages.

## Setup (macOS)

Setting up on a brand new laptop with nothing installed yet (no Homebrew, no
git)? See [docs/laptop-setup.md](docs/laptop-setup.md) for the full
from-scratch walkthrough, including two gotchas that aren't obvious from the
steps below.

Requires Homebrew Python 3.11 and PortAudio.

```bash
brew install python@3.11 portaudio
git clone https://github.com/alabgroup/translation.git
cd translation
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

First run downloads the Whisper model and the Argos language package
(a few hundred MB); later runs start from the local cache.

## Running it unattended

`scripts/install-service.sh` installs Passage as a login service: it starts when
the Mac logs in and restarts itself if it stops, so nobody needs a terminal on a
Sunday.

```bash
./scripts/install-service.sh      # once
./scripts/uninstall-service.sh    # to undo
```

It is a LaunchAgent rather than a LaunchDaemon deliberately — only the logged-in
user's session can hold the microphone permission and see the audio devices.

**One manual step the installer cannot do for you:** macOS must grant microphone
access to `.venv/bin/python`. Run `python run.py` by hand once and allow the
prompt. Without it the service runs happily and the level meter stays at zero.

Logs go to `logs/passage.log`. To restart it by hand:

```bash
launchctl kickstart -k gui/$UID/com.alabgroup.passage
```

**[docs/sunday-runbook.md](docs/sunday-runbook.md)** is the page to hand a
volunteer: how to check it is working, switch languages, and what to do when
something looks wrong.

## Run

```bash
source .venv/bin/activate
python run.py
```

Then open the control page at http://localhost:8000/ to watch the live feed and
copy the overlay URLs.

Useful flags:

| Flag | Purpose |
| --- | --- |
| `--list-devices` | Show audio input devices and exit |
| `--device "CABLE Output"` | Pick an input by name or index |
| `--model medium` | Override the Whisper model size |
| `--no-audio` | Serve the pages only, without capturing audio |
| `--replay sermon.wav` | Feed a recorded 16 kHz WAV at real-time pace instead of a mic — rehearse on any machine, no audio device needed |
| `--no-autoscale` | Keep the Whisper model fixed (useful when comparing runs) |

Press Ctrl+C to stop.

## Run it in the cloud (no Mac)

Passage can run on a cloud GPU at Modal, with the audio sent from any browser:
a laptop at the sound desk, a phone, or a Chrome tab playing a recording.

**Each service (host):**

1. Open the front address (shown in the *Deploy to the cloud* workflow's
   summary) at `/host`, enter the host PIN and press **Start the service**.
   The server takes a minute or two to wake up.
2. Choose the audio input (a sound desk, microphone or virtual device) and
   press **Use this input** (or **Share tab audio** on desktop Chrome/Edge).
   Keep the page open. It shows the words going out in every language; click
   one to show it on screen, as the captions on the video stream (OBS).
3. Listeners open janetlee.me/passage. OBS uses `<front address>/display/active`.
4. Press **Stop** when it ends. The server shuts itself down 15 minutes after
   the audio stops, so a forgotten Stop costs little.

**Setup, once:** add repository secrets `MODAL_TOKEN_ID`, `MODAL_TOKEN_SECRET`
and `PASSAGE_HOST_PIN`, then run the *Deploy to the cloud* workflow. See
`cloud/passage_modal.py` for how it fits together. The PIN guards the control
page, settings and audio upload; listener pages and the overlay stay open.

The same host page works on the Mac too: choose **browser** as the input on the
control page, then open `http://<mac>:8000/host`.

## OBS setup

Add one **Browser Source** pointing at:

```
http://localhost:8000/display/active
```

This overlay follows whichever language is selected on the control page, so an
operator can switch languages mid-service without touching OBS. Only one
language is on screen at a time.

Set the source to the canvas size (e.g. 1920×1080). The page background is
transparent, so subtitles composite over the video.

To pin a source to one fixed language instead, use `/display/<language>` —
`/display/source`, `/display/portuguese`, `/display/spanish`, `/display/chinese`.

## Capturing computer audio instead of the mic

To subtitle audio playing on the computer (a stream, a video), route it through a
virtual audio device and select that device:

1. Install [BlackHole](https://existential.audio/blackhole/) (macOS) or
   [VB-CABLE](https://vb-audio.com/Cable/).
2. Send the app's output to that device.
3. Run `python run.py --list-devices`, then
   `python run.py --device "BlackHole 2ch"`.

## Control page

Named `Passage` — a passage of scripture, and passing speech across from one
language into another. Rename it in `config.py` via `APP_NAME` / `APP_TAGLINE`.

Each language carries a colorway (`LANGUAGE_COLORS`), and the interface eases
to whichever one is live — so the colour of the console tells you what is on
screen without reading it.



`http://localhost:8000/` is split in two: controls on the left, a live preview of
the OBS overlay on the right.

- **On screen now** — pick the language the `/display/active` overlay shows.
- **Audio input** — choose any Core Audio input, watch the level meter, and mute.
  Switching inputs reopens the capture stream without restarting the pipeline;
  muting stops transcription while leaving the meter running, so you can still
  see the feed is alive.

## Tuning during a service

The control page and the host page (`/host`) carry sliders for the settings worth
adjusting against a real room. Changes last until Passage restarts; in the cloud,
that is each time the server turns off. They apply immediately - the capture loop re-reads them every 100 ms block
and the overlay picks them up on its next poll, so nothing restarts.

| Slider | Effect |
| --- | --- |
| Pause before a phrase ends | The main latency dial. Shorter reacts faster but chops sentences mid-clause, and Argos translates fragments noticeably worse |
| Silence threshold | Set just above the room's noise floor, watching the meter. Too low and phrases never finalize; too high and quiet speech is cut off |
| Shortest phrase kept | Lower to catch short responses. "Amen" alone is roughly 0.4 s of speech |
| Longest phrase before a cut | Caps worst-case delay for a speaker who does not pause |
| Most words in one line | How long an unfinished sentence may grow while it is joined to what follows. Reaching it sends the line as it is; no words are dropped. Checked as each phrase arrives, so a line can run over |
| Longest wait to finish | An unfinished sentence goes out anyway after this long |
| Lines on the overlay | How much history stays on screen |
| Clear overlay after silence | Fades out after this long with no speech; 0 never clears. Default 60s — short values blank the panel during ordinary pauses, which reads as a fault |
| Text size | Overlay text, in percent of canvas height |

Note that the pause length and the shortest-phrase setting interact: trailing
silence is buffered into the utterance, so the speech itself only needs to clear
(shortest phrase - pause) to survive. Shortening the pause quietly raises the bar
for what counts as a real phrase.

Bounds are enforced server-side. Anything outside this list - the Whisper model,
the language set - needs a restart.

## Configuration

Settings live in `config.py`:

- `INPUT_DEVICE` — input name (e.g. `"NDI Audio"`). Use a name, never an index:
  Core Audio renumbers devices when hardware connects or disconnects. Stereo
  inputs are downmixed to mono.
- `TRANSLATION_FIXES` — per-language corrections applied after translation, for
  words Argos reliably gets wrong (it renders "Amen." as "Ámen." in Portuguese).
- `TARGET_LANGS` — display name → language code. Ships with Portuguese, Spanish
  and Chinese (Mandarin, simplified script). Every utterance is translated into
  all of them, so switching languages on the control page is instant. Add entries
  to translate into more; each gets its own `/display/<name>` page.
- `WHISPER_MODEL` — `tiny`/`base`/`small`/`medium`/`large-v3`. Bigger is more
  accurate and slower.
- `SILENCE_RMS`, `SILENCE_SECONDS` — how a pause is detected. Raise `SILENCE_RMS`
  in a noisy room if subtitles never finalize.
- `MAX_UTTERANCE_SECONDS` — force a cut for a speaker who does not pause.
- `WRITE_SRT` — write transcripts to `output/<run timestamp>/`. Each run writes
  `<language>.srt` (timed cues), `<language>.txt` (one utterance per line), and
  `transcript.jsonl` — one JSON object per utterance carrying the source, every
  translation and the timings together. Score against the JSONL; the `.txt`
  files lose the alignment between a line and its translations.
- `HALLUCINATION_PHRASES`, `MAX_NO_SPEECH_PROB`, `MIN_AVG_LOGPROB` — Whisper
  invents stock phrases ("Thank you.", "You") when handed silence. Unfiltered
  these also reset the overlay's clear timer, so subtitles never blank.

## Layout

| Path | Purpose |
| --- | --- |
| `run.py` | Entry point: starts the server and the audio loop |
| `config.py` | All tunable settings |
| `app/audio.py` | Mic capture and utterance segmentation |
| `app/transcribe.py` | faster-whisper speech-to-text |
| `app/translate.py` | Argos translation backend |
| `app/transcript.py` | Shared state and `.srt` output |
| `app/server.py` | Flask routes |
| `app/templates/` | Control page and OBS overlay |

## Sentence assembly

A preacher pausing mid-sentence for effect produces two utterances where one
sentence was meant. Translating the first half alone wrecks the grammar in
languages that inflect for what comes later, so a fragment that does not end in
terminal punctuation is held and joined to whatever follows
(`MERGE_INCOMPLETE_SENTENCES`).

Holding is bounded: a watchdog thread releases anything held longer than
`MAX_HOLD_SECONDS`, so a speaker who simply stops mid-sentence still reaches the
screen, and `MAX_MERGED_WORDS` caps how long a merged sentence can grow. This
trades a little latency on incomplete clauses for correct grammar on complete
ones.

`WHISPER_VOCABULARY` biases transcription toward names and terms Whisper would
otherwise mishear. It is a prompt, not training — free at runtime, and the first
thing to reach for when a specific name comes out wrong.

## Biblical names

Whisper mishears names it rarely encounters — "Colossians" as "Colassians",
"Habakkuk" as "Habakuk". Two layers address this:

- `WHISPER_VOCABULARY` biases transcription toward the names actually spoken,
  using the most frequent ones in the corpus. A prompt, not training.
- `app/corrections.py` repairs what still comes through wrong, matching against
  1,342 proper nouns in `app/data/bible_names.txt`.

Correction is deliberately narrow: only a word Whisper itself **capitalised**,
longer than three letters, and unlike any ordinary English word is considered.
Whisper capitalising a word is its own signal that it believes the word is a
name, so ordinary speech is never touched — "marry" is left alone while "Mary"
is checked. `NAME_MATCH_CUTOFF` controls strictness; below about 0.8 it
over-corrects.

The list is extracted from the **World English Bible**, which is public domain.
Proper-noun spellings barely differ between translations, so it serves a
congregation reading ESV or NIV — neither of which can be redistributed.
Regenerate it with:

```bash
curl -o /tmp/web.zip https://ebible.org/Scriptures/eng-web_readaloud.zip
unzip -q /tmp/web.zip -d /tmp/web
python scripts/build_bible_names.py /tmp/web
```

Names are separated from poetry capitalisation by how often a word appears
lowercase: a proper noun essentially never does, while "Therefore" and "Because"
constantly do. A dictionary cannot make that distinction — it lists "israel" and
"jesus" as words like any other.

## Evaluating accuracy

`eval.py` measures how much accuracy the live pipeline gives up for speed. It
re-transcribes a run's recorded audio with a larger Whisper model and compares
that against what the live pipeline produced.

```bash
# 1. Set RECORD_AUDIO = True in config.py, then run a service or rehearsal.
python run.py

# 2. Score the newest run.
python eval.py                       # reference: large-v3
python eval.py --model medium        # faster, cheaper reference
python eval.py output/20260913-1128  # a specific run
```

It reports word error rate split into substitutions, deletions and insertions:

- **Deletions** — speech that was said but never transcribed. Usually segmentation:
  the silence threshold is too high, or the shortest-phrase setting is dropping
  real responses.
- **Insertions** — words transcribed that were never said. Usually hallucinated
  filler on silence; extend `HALLUCINATION_PHRASES` or raise `SILENCE_RMS`.
- **Substitutions** — genuinely misheard words. This is the number a bigger
  `WHISPER_MODEL` improves.

**The bigger model is a proxy reference, not ground truth.** This answers "how
much worse is `small` than `large-v3`", which is what decides whether to change
`WHISPER_MODEL`. Absolute accuracy needs a human-written transcript — to get
that, transcribe a few minutes by hand and compare against `en.txt`.

### Translation quality

`eval_translation.py` scores the step after transcription: given the English,
how good is the Spanish and Chinese on screen. Run it before and after changing
the translation backend; one score on its own says little.

The test set is [`evals/translation.tsv`](evals/translation.tsv), one English
sentence per row. It opens in Coda, Sheets or Excel. Two kinds of column per
language:

- **`terms_<Language>`**: words that must appear, separated by `|`, such as
  the standard Bible spelling of a name (`Moisés`, `摩西`). These are scored
  straight away, as **term accuracy**.
- **`ref_<Language>`**: a translation written by a fluent speaker. Rows that
  have one are scored with **chrF** (0–100, character overlap with the
  reference, which works for Chinese without word splitting). These start
  blank: ask a bilingual member of the congregation to fill them in. Have
  them translate the English from scratch rather than correct the app's
  output, or the reference ends up agreeing with the app.

```bash
pip install sacrebleu                               # once
python eval_translation.py                          # score with Argos
python eval_translation.py --from-run output/20261220-101500
    # add a real service's sentences to the test set (references blank)
```

Each run writes `output/eval-translation/<time>-<backend>/results.tsv`, a
review sheet with the worst lines first (missing names, then lowest chrF), and
`summary.json`. To try another translation engine, add it to `BACKENDS` in
`eval_translation.py` and run with `--backend`.

## Tests

```bash
.venv/bin/python -m pytest -q
```

203 tests, no network and no model loading — they stub those boundaries and run
in under a second. They cover SRT timestamp maths and cue ordering, the output
files, hallucination filtering, settings validation, device resolution, the HTTP
API contract, and the WER maths in `eval.py`.

Several lock down bugs that actually shipped: negative SRT timestamps, output
written to a directory whose parent did not exist, alphabetically sorted
language order, settings partially applied from a rejected batch, and language
names resolving differently in URLs than in the API.

## Troubleshooting

**No subtitles appear.** Check the control page feed first. If it is empty, the mic
is not being picked up — run `--list-devices` and pass `--device`.

**Subtitles never finalize.** Background noise is keeping the level above the
silence threshold. Raise `SILENCE_RMS` in `config.py`.

**Too slow.** Use a smaller `WHISPER_MODEL` (`base` or `tiny`).

**First-run model download hangs at 0 bytes.** HuggingFace's Xet backend can stall
without an error. `app/transcribe.py` sets `HF_HUB_DISABLE_XET=1` to avoid it; if you
fetch models by hand, set that variable too.

**Microphone permission.** macOS prompts on first run. If it never prompts, enable
the terminal app under System Settings → Privacy & Security → Microphone.

## Spoken translation (prototype)

Passage can also speak each translation aloud, for listeners with headphones.
`scripts/speak_live.py` follows a running service (its `/api/lines`), voices
each new line, and serves a phone page per language — no second Whisper or
Argos runs, so the subtitles are unaffected.

```bash
# Natural neural voices (Kokoro-82M, runs locally). One-time setup:
brew install espeak-ng
python3.11 -m venv .venv-tts
.venv-tts/bin/pip install kokoro soundfile "misaki[zh]" flask waitress sounddevice faster-whisper

# During a service, alongside run.py:
PYTHONPATH=. .venv-tts/bin/python scripts/speak_live.py --engine kokoro
# or, with the built-in macOS voices and no extra install:
PYTHONPATH=. .venv/bin/python scripts/speak_live.py
```

Listeners open `http://<this-mac>:8001/listen` and tap start. The page is
written in the listener's language and shows the English under each line. The
port answers only the listener page and audio, so it is safe to expose through
a tunnel such as `cloudflared tunnel --url http://localhost:8001`.

To make it reachable from anywhere, `scripts/go_live.sh` starts the voices,
opens a Cloudflare tunnel, and points https://janetlee.me/passage at it; Ctrl+C
stops both and marks that page offline.

Play the audio through headphones, never the Mac's speakers: the microphone
would transcribe the translated voice.

The voice keeps pace with the speaker: it speeds up (pitch-preserving, via
ffmpeg) as it falls behind, and skips a sentence that could only start more
than `SPEECH_MAX_LAG_SECONDS` after it was said. `run.py --replay <wav>` replays
a recorded service in real time to measure this, and `scripts/speech_report.py`
summarises the lag and renders what a listener would have heard.
