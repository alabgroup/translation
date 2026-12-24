"""Central configuration for the live translation pipeline."""

import os

# --- Audio capture ---
# Prefer a NAME over an index: CoreAudio renumbers devices when something is
# plugged in or unplugged, so an index can select the wrong input on a later run.
# PASSAGE_INPUT overrides it: the cloud server sets "browser".
INPUT_DEVICE = os.environ.get("PASSAGE_INPUT", "NDI Audio")
NO_AUDIO_WARN_SECONDS = 30   # Warn if the input device stops delivering audio.
SAMPLE_RATE = 16000        # Whisper expects 16 kHz mono.
BLOCK_SECONDS = 0.1        # Size of each captured audio block.

# --- Utterance segmentation ---
SILENCE_RMS = 0.010        # Below this RMS a block counts as silence.
SILENCE_SECONDS = 0.7      # Silence needed to close an utterance.
MIN_UTTERANCE_SECONDS = 1.0
MAX_UTTERANCE_SECONDS = 8.0     # 12 gave ~36-word lines and ~16 s delay on a real sermon; 8 gave 26 words, ~11 s.
# Past MAX_UTTERANCE_SECONDS, wait for the next word gap instead of cutting
# instantly - the hard cutoff used to slice through the middle of a word.
# This bounds how much longer that can take before cutting anyway.
MAX_UTTERANCE_GRACE_SECONDS = 3.0

# --- Transcription ---
WHISPER_MODEL = "small"    # tiny | base | small | medium | large-v3
WHISPER_COMPUTE = os.environ.get("PASSAGE_WHISPER_COMPUTE", "int8")   # int8: fast CPU default on Apple silicon.
WHISPER_DEVICE = os.environ.get("PASSAGE_WHISPER_DEVICE", "cpu")      # "cuda" on the cloud GPU (with float16).
SOURCE_LANG = "en"

# --- Adaptive model scaling ---
# Whisper shares the machine with other live, CPU-bound software (OBS, a
# presentation app). Under sustained pressure it can transcribe slower than
# real time, and the service falls further and further behind. Trading
# WHISPER_MODEL down for speed keeps it live; this never escalates past that
# configured size - it is a ceiling, not a target to scale up to.
AUTOSCALE_MODEL = True             # Operators can flip this live from the control page.
CPU_CHECK_SECONDS = 10
CPU_DOWNGRADE_LOAD_PER_CORE = 2.5  # Sustained load above this: step the model down.
CPU_UPGRADE_LOAD_PER_CORE = 1.2    # Sustained load below this: step back up.
CPU_DOWNGRADE_SUSTAINED_CHECKS = 2 # ~20s of real trouble before reacting.
CPU_UPGRADE_SUSTAINED_CHECKS = 6   # ~60s of calm before trusting it is over.

# --- Sentence assembly ---
# A speaker who pauses mid-sentence for effect would otherwise have the
# fragment translated on its own, which wrecks grammar in languages that need
# the whole clause. Hold a fragment that does not end in terminal punctuation
# and join it to what follows before translating.
MERGE_INCOMPLETE_SENTENCES = True
SENTENCE_ENDINGS = ".?!\u2026\u3002\uff1f\uff01"
MAX_HOLD_SECONDS = 10.0      # Emit a held fragment anyway after this long (one chunk plus transcription).
MAX_MERGED_WORDS = 60        # Never let a merged sentence grow past this.

# Biases Whisper toward names and terms it would otherwise mishear. This is a
# prompt, not training: cheap, immediate, and it costs nothing at runtime.
WHISPER_VOCABULARY = (
    "Alabaster Group. A sermon reading from the Bible. Matthew, Mark, Luke, "
    "John, Acts, Romans, Corinthians, Galatians, Ephesians, Philippians, "
    "Colossians, Thessalonians, Timothy, Hebrews, James, Peter, Revelation, "
    "Genesis, Exodus, Psalms, Proverbs, Isaiah, Jeremiah, Daniel, Israel, "
    "David, Jerusalem, Jesus, Judah, Moses, Egypt, Christ, Jews, Jacob, "
    "Saul, Aaron, Babylon, Solomon, Pharaoh, Levites, Abraham, Philistines, "
    "Joseph, Joshua, Jonathan, Jordan, Samuel, Zion, Ephraim, Moab, "
    "Benjamin, Paul, Judas, Simon, Sabbath, Isaac, Manasseh, Joab, Meeting, "
    "Nebuchadnezzar, Gilead, Hezekiah, Gentiles, Samaria, Assyria, Esther, "
    "Mordecai, Beth. Amen. Hallelujah. Gospel. Congregation. Scripture."
)


# --- Biblical name correction ---
# Whisper mishears names it rarely encounters. Corrects only words Whisper
# itself capitalised mid-sentence and that are not ordinary English, so it
# cannot reach into normal speech. Names come from the public-domain World
# English Bible and match any translation read from the pulpit.
CORRECT_BIBLE_NAMES = True
NAME_MATCH_CUTOFF = 0.84     # Higher is stricter. Below ~0.8 it over-corrects.

# --- Hallucination filtering ---
# Whisper invents stock phrases when handed silence or non-speech noise.
# Unfiltered they reset the overlay's clear timer, so subtitles never blank.
MAX_NO_SPEECH_PROB = 0.6     # Reject a segment Whisper itself doubts is speech.
MIN_AVG_LOGPROB = -1.0       # Reject low-confidence output.

# Exact matches (case- and punctuation-insensitive) that are dropped outright.
# Only phrases meaningless on their own as a whole utterance belong here.
HALLUCINATION_PHRASES = {
    "you", "thank you", "thanks", "thank you very much", "thanks for watching",
    "thank you for watching", "please subscribe", "bye", "bye bye", "okay",
    "the end", "subtitles by the amara.org community", "music", "applause",
    "silence", "beep", "blank_audio",
}

# --- Overlay formatting ---
# A silence at least this long between two utterances reads as a paragraph
# break on screen - an extra blank line, instead of stacking unrelated
# sentences with no visual seam between them.
PARAGRAPH_GAP_SECONDS = 3.0

# --- Translation ---
# Display name -> target language code, used by the translator and the display page.
# Names are used in the overlay URLs (/display/spanish), so keep them URL-friendly.
# "zh" is Mandarin Chinese in simplified script.
TARGET_LANGS = {
    "Spanish": "es",
    "Chinese": "zh",
    "Portuguese": "pt",
    "French": "fr",
    "Korean": "ko",
    "Arabic": "ar",
    "Hindi": "hi",
}

# Languages made from another language's translation rather than translated
# separately: name -> (made from, OpenCC conversion, page code).
# Traditional Chinese uses Taiwan wording (s2twp); "s2hk" would suit Hong Kong.
# It plays the Chinese (Mandarin) voice, since the words spoken are the same.
DERIVED_LANGS = {
    "Traditional Chinese": ("Chinese", "s2twp", "zh-tw"),
}
# Portuguese is installed and configured below; add "Portuguese": "pt" back
# here to bring it on screen again.

# --- Live-tunable settings ---
# Exposed as sliders on the control page and changed while the service runs.
# Bounds are enforced server-side; anything not listed here needs a restart.
# `group` is the heading a setting sits under on the host page.
TUNABLE = {
    "SILENCE_SECONDS": dict(
        group="Where lines are cut", label="Pause before a phrase ends", unit="s", min=0.2, max=2.5, step=0.05,
        help="Shorter reacts faster but chops sentences, which translates worse."),
    "SILENCE_RMS": dict(
        group="What counts as speech", label="Silence threshold", unit="", min=0.001, max=0.08, step=0.001,
        help="Set just above the room's noise floor. Watch the meter."),
    "MIN_UTTERANCE_SECONDS": dict(
        group="What counts as speech", label="Shortest phrase kept", unit="s", min=0.2, max=3.0, step=0.1,
        help="Lower this to catch short responses like 'Amen'."),
    "MAX_UTTERANCE_SECONDS": dict(
        group="Where lines are cut", label="Longest phrase before a cut", unit="s", min=3, max=30, step=1,
        help="Caps the delay for a speaker who never pauses. On a real sermon, "
             "8 s gave lines of about 26 words and 12 s about 36."),
    "MAX_MERGED_WORDS": dict(
        group="Where lines are cut", label="Most words in one line", unit="words", min=10, max=100, step=1,
        help="An unfinished sentence is held and joined to what follows until it "
             "reaches this many words, then sent as it is. No words are dropped. Checked as each "
             "phrase arrives, so a line can run over."),
    "MAX_HOLD_SECONDS": dict(
        group="Where lines are cut", label="Longest wait to finish", unit="s", min=1, max=20, step=0.5,
        help="An unfinished sentence goes out anyway after this long. Shorter is "
             "quicker but translates more half sentences."),
    "VISIBLE_LINES": dict(
        group="On-screen captions (OBS)", label="Lines on the overlay", unit="", min=1, max=12, step=1),
    "CLEAR_SUBTITLES_AFTER_SECONDS": dict(
        group="On-screen captions (OBS)", label="Clear overlay after silence", unit="s", min=0, max=300, step=5,
        help="Fades out after this long with no speech. 0 never clears."),
    "FONT_SIZE_VH": dict(
        group="On-screen captions (OBS)", label="Text size", unit="vh", min=1.5, max=8.0, step=0.1),
}

# --- Translation corrections ---
# Argos gets a few high-frequency words wrong, and in a service they are the
# ones said most. Each entry is (pattern, replacement) applied to that
# language's output with word boundaries. Keep this list short and specific:
# broad rewrites do more damage than the errors they fix.
TRANSLATION_FIXES = {
    # "Amen" alone translates correctly, but Whisper supplies a full stop and
    # "Amen." comes back as "Ámen." - not a Portuguese word.
    "Portuguese": [(r"\bÁmen\b", "Amém"), (r"\bAmen\b", "Amém")],
    "Spanish": [(r"\bAmen\b", "Amén")],
    # Found replaying a real sermon (2026-12-06). No \b here: Python treats
    # every Chinese character as a word character, so \b never matches
    # between two of them. Names follow the Chinese Union Version, and the
    # church uses 神 rather than 上帝 for God.
    "Chinese": [
        (r"真主", "神"),          # Argos sometimes uses the Islamic word for Allah.
        (r"上帝", "神"),
        (r"教堂", "教会"),        # The building, not the people; sermons mean the people.
        (r"诗句", "经文"),        # "Verses" as lines of a poem.
        (r"马修", "马太"),        # Matthew
        (r"哈巴克库克", "哈巴谷"),  # Habakkuk
        (r"赛勒斯", "古列"),       # Cyrus
    ],
}

# --- Branding ---
# Shown on the control page. A passage of scripture, and passing speech
# across from one language into another.
APP_NAME = "Passage"
APP_TAGLINE = "live translation"

# Colorway per language, used for the accent wash on the control page.
# Muted, desaturated tones - they tint the interface, never shout.
LANGUAGE_COLORS = {
    "Source":     "#8E9AAF",   # Granite
    "Spanish":    "#E8875A",   # Sorrento Tangerine
    "Chinese":    "#5FB79A",   # Eucalyptus
    "Portuguese": "#A896E8",   # Luberon Lavender
    "French":     "#5B8FD9",   # Riviera Blue
    "Korean":     "#D9647A",   # Camellia
    "Arabic":     "#C9A24A",   # Saffron
    "Hindi":      "#D98A3F",   # Marigold
    "Traditional Chinese": "#3FA68F",   # Jade
}
LANGUAGE_COLOR_FALLBACK = "#8E9AAF"

# --- Server ---
HOST = "0.0.0.0"
PORT = 8000

# Set PASSAGE_HOST_PIN when Passage is reachable from the internet (the cloud
# server). Then the control page, settings and the audio upload ask for the
# PIN; listener pages, the OBS overlay and /health stay open. Unset (the Mac on
# a local network), nothing asks for it, as before.
HOST_PIN = os.environ.get("PASSAGE_HOST_PIN") or None
# Largest audio upload accepted from the host page in one request (bytes):
# 4 s of 16 kHz 16-bit mono. The page sends about a quarter second at a time.
INGEST_MAX_BYTES = 4 * 16000 * 2

# --- Display ---
# Clear subtitles from the overlay after this many seconds with no new speech.
# Set to 0 to leave the last lines on screen indefinitely.
CLEAR_SUBTITLES_AFTER_SECONDS = 60
VISIBLE_LINES = 8    # How many recent lines the overlay shows at once.
FONT_SIZE_VH = 4.4   # Overlay text size, in percent of canvas height.

# --- Output ---
WRITE_SRT = True           # Write transcript/translation .srt files next to the app.

# Record the captured audio to output/<run>/audio.wav. Needed to evaluate
# accuracy afterwards, since eval.py re-transcribes that audio with a larger
# model. Off by default: it records everything the microphone hears, and at
# roughly 115 MB per hour an always-on service would fill the disk.
RECORD_AUDIO = False

# --- Spoken translation (prototype) ---
# Each target language with a voice here is also spoken aloud, and served to
# phones at /listen/<language>. Voices are macOS system voices: `say -v '?'`
# lists them. Download higher-quality ("Enhanced"/"Premium") variants under
# System Settings > Accessibility > Spoken Content > System Voice > Manage Voices.
SPEECH_ENABLED = True
SPEECH_VOICES = {
    "Spanish": "Eddy (Spanish (Mexico))",          # male, es_MX
    "Chinese": "Eddy (Chinese (China mainland))",  # male, Mandarin
    "Portuguese": "Luciana",    # pt_BR
    "French": "Thomas",         # fr_FR
    "Arabic": "Majed",
}
SPEECH_SAMPLE_RATE = 22050
# "say" uses the macOS voices above. "kokoro" uses Kokoro-82M, a local neural
# voice model that sounds far more natural; it needs the kokoro package, so run
# with .venv-tts (see scripts/speak_live.py --engine kokoro).
SPEECH_ENGINE = os.environ.get("PASSAGE_SPEECH_ENGINE", "say")
KOKORO_SPEED = 1.2                     # Kokoro's natural pace reads slow for a sermon; 1.2 leaves headroom with six voices.
# Extra speed per language, on top of KOKORO_SPEED. Measured on the 2026-12-06
# sermon (A10G): Hindi's voice ran 1.13x and Korean's 1.19x as long as the
# speaker, so they fell behind and skipped 20-29% of sentences; the others
# ran 0.85-0.90x. These bring both to about 0.95x.
VOICE_SPEED = {"Hindi": 1.2, "Korean": 1.4}   # Korean at 1.25 still ran 1.03x (MeloTTS speed is not linear).
KOKORO_VOICES = {
    "Spanish": ("e", "em_alex"),       # male
    "Chinese": ("z", "zm_yunjian"),    # male, Mandarin
    "Portuguese": ("p", "pm_alex"),    # male, Brazilian
    "French": ("f", "ff_siwis"),       # female: Kokoro's only French voice
    "Hindi": ("h", "hm_omega"),        # male
    # Korean and Arabic: Kokoro has no voice for them. Korean uses MeloTTS
    # (MELO_VOICES); Arabic is text only (captions and the listener transcript).
}

# Voices from MeloTTS, for languages Kokoro lacks. MeloTTS needs older
# libraries than Kokoro, so it runs in its own virtualenv as a worker process
# (scripts/melo_worker.py); PASSAGE_MELO_PYTHON points at that venv's python.
MELO_VOICES = {"Korean": "KR"}     # female: MeloTTS's only Korean voice
MELO_PYTHON = os.environ.get("PASSAGE_MELO_PYTHON") or None
# Words per minute for `say`. The voice speeds up from BASE toward MAX as the
# listener falls behind: natural pace below CATCHUP_START seconds of backlog,
# full speed at CATCHUP_FULL.
SPEECH_BASE_RATE = 200
SPEECH_MAX_RATE = 280           # "rate" catch-up only.
# How the voice catches up: "tempo" time-stretches the finished clip with
# ffmpeg, keeping pitch and natural phrasing; "rate" makes the voice talk
# faster. Falls back to "rate" when ffmpeg is not installed.
SPEECH_CATCHUP = "tempo"
SPEECH_MAX_TEMPO = 1.4          # "tempo" catch-up: 1.4x = the same headroom as 200 -> 280 wpm.
SPEECH_CATCHUP_START = 1.5
SPEECH_CATCHUP_FULL = 6.0
# A sentence that could only start this long after it was said is skipped:
# hearing it that late is more confusing than missing it.
SPEECH_MAX_LAG_SECONDS = 15.0
SPEECH_KEEP_CLIPS = 60          # Clips held in memory for listeners to fetch.
SPEECH_SAVE_CLIPS = False       # Also write each clip to output/<run>/speech/ (replay turns this on).

# Listener-page wording in each spoken language: the people using /listen are
# exactly the ones who may not read English. Languages missing here fall back
# to English.
LISTEN_STRINGS = {
    "Spanish": dict(name="Español", start="Empezar a escuchar", tap="Toca abajo para empezar.",
                    listening="Escuchando…", waiting="Escuchando — esperando a quien habla",
                    live="En vivo", behind="{s} s detrás de quien habla",
                    resume="Toca para continuar", reconnecting="Reconectando…",
                    hint="Si estás en la sala, usa audífonos.", earlier="Desliza hacia arriba para leer lo anterior.", back="Volver a en vivo", offline="Todavía no está en vivo. Deja esta página abierta: se conecta sola."),
    "Chinese": dict(name="中文", start="开始收听", tap="点击下方开始。",
                    listening="正在收听…", waiting="正在收听 — 等待讲员",
                    live="直播中", behind="比讲员慢 {s} 秒",
                    resume="点击继续", reconnecting="正在重新连接…",
                    hint="如果你在现场，请戴耳机。", earlier="向上滑动可查看之前的内容。", back="回到直播", offline="现在还没有开始直播。保持此页面打开，开始后会自动连接。"),
}
LISTEN_STRINGS.update({
    "Portuguese": dict(name="Português", start="Começar a ouvir", tap="Toque abaixo para começar.",
                       listening="Ouvindo…", waiting="Ouvindo — esperando quem fala",
                       live="Ao vivo", behind="{s} s atrás de quem fala",
                       resume="Toque para continuar", reconnecting="Reconectando…",
                       hint="Se estiver no local, use fones de ouvido.",
                       earlier="Deslize para cima para ler o que foi dito antes.", back="Voltar ao vivo", offline="Ainda não está ao vivo. Deixe esta página aberta: ela se conecta sozinha.",
                       textonly="Somente texto"),
    "French": dict(name="Français", start="Commencer l'écoute", tap="Touchez ci-dessous pour commencer.",
                   listening="Écoute…", waiting="Écoute — en attente de l'orateur",
                   live="En direct", behind="{s} s de retard sur l'orateur",
                   resume="Touchez pour reprendre", reconnecting="Reconnexion…",
                   hint="Sur place, utilisez des écouteurs.",
                   earlier="Faites défiler vers le haut pour relire.", back="Revenir au direct", offline="Pas encore en direct. Laissez cette page ouverte : elle se connecte toute seule.",
                   textonly="Texte seulement"),
    "Korean": dict(name="한국어", start="듣기 시작", tap="아래를 눌러 시작하세요.",
                   listening="듣는 중…", waiting="말씀을 기다리는 중",
                   live="실시간", behind="{s}초 지연",
                   resume="눌러서 계속", reconnecting="다시 연결 중…",
                   hint="현장에 계시면 이어폰을 사용하세요.",
                   earlier="위로 스크롤하면 이전 내용을 볼 수 있습니다.", back="실시간으로 돌아가기", offline="아직 시작되지 않았습니다. 이 페이지를 열어 두면 자동으로 연결됩니다.",
                   textonly="자막만"),
    "Arabic": dict(name="العربية", start="ابدأ الاستماع", tap="اضغط أدناه للبدء.",
                   listening="جارٍ الاستماع…", waiting="في انتظار المتحدث",
                   live="مباشر", behind="متأخر {s} ث",
                   resume="اضغط للمتابعة", reconnecting="جارٍ إعادة الاتصال…",
                   hint="النص فقط، بدون صوت.",
                   earlier="مرّر لأعلى لقراءة ما قيل سابقًا.", back="العودة إلى البث المباشر", offline="لم يبدأ البث بعد. اترك هذه الصفحة مفتوحة وستتصل تلقائيًا.",
                   textonly="نص فقط"),
    "Hindi": dict(name="हिन्दी", start="सुनना शुरू करें", tap="शुरू करने के लिए नीचे टैप करें।",
                  listening="सुन रहे हैं…", waiting="सुन रहे हैं — वक्ता की प्रतीक्षा",
                  live="लाइव", behind="वक्ता से {s} सेकंड पीछे",
                  resume="जारी रखने के लिए टैप करें", reconnecting="फिर से जुड़ रहे हैं…",
                  hint="अगर आप वहीं मौजूद हैं, तो ईयरफ़ोन लगाएँ।",
                  earlier="पहले कही गई बातें पढ़ने के लिए ऊपर स्क्रॉल करें।", back="लाइव पर लौटें",
                  offline="अभी लाइव नहीं है। यह पेज खुला रखें: यह अपने आप जुड़ जाएगा।",
                  textonly="केवल टेक्स्ट"),
    "Traditional Chinese": dict(name="繁體中文", start="開始收聽", tap="點擊下方開始。",
                  listening="正在收聽…", waiting="正在收聽 — 等待講者",
                  live="直播中", behind="比講者慢 {s} 秒",
                  resume="點擊繼續", reconnecting="正在重新連線…",
                  hint="如果你在現場，請戴耳機。",
                  earlier="向上滑動可查看之前的內容。", back="回到直播",
                  offline="現在還沒有開始直播。保持此頁面開啟，開始後會自動連線。",
                  textonly="僅文字"),
})
for _strings in LISTEN_STRINGS.values():
    _strings.setdefault("textonly", "Text only")

LISTEN_STRINGS_DEFAULT = dict(name=None, start="Start listening", tap="Tap below to start listening.",
                              listening="Listening…", waiting="Listening — waiting for the speaker",
                              live="Live", behind="{s}s behind the speaker",
                              resume="Tap start to resume", reconnecting="Reconnecting…",
                              hint="In the room? Use earbuds.",
                              earlier="Scroll up to read what was said earlier.", back="Back to live",
                              textonly="Text only",
                              offline="Not live yet. Leave this page open: it connects by itself.")
