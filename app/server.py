"""Flask app serving the OBS overlay pages and the live transcript API."""

import hashlib
import hmac
import threading
import time
from pathlib import Path

from flask import Flask, Response, jsonify, redirect, render_template, request, abort

import config
from app import audio, autoscale, settings, speech, transcript

# Set from run.py once the translator has finished loading. Used by the
# language manager and by /api/test-line, which pushes a manual line through
# the real pipeline without a microphone.
_translator = None


def set_translator(translator):
    global _translator
    _translator = translator


# Kept so anything still importing the old name keeps working.
set_test_translator = set_translator

TEMPLATE_DIR = Path(__file__).resolve().parent / "templates"
STATIC_DIR = Path(__file__).resolve().parent / "static"

app = Flask(__name__, template_folder=str(TEMPLATE_DIR),
            static_folder=str(STATIC_DIR), static_url_path="/static")
# Reload templates from disk on each request so overlay tweaks during a
# rehearsal take effect on refresh, without restarting the pipeline.
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.jinja_env.auto_reload = True
# Preserve insertion order in JSON responses: sorted keys would list the
# languages differently from the configured order the interface uses.
app.json.sort_keys = False

# Set by run.py once the translator exists. The language endpoints need it;
# everything else works without one, so the screenshot harness and the tests
# can serve the app standalone.
_translator = None


def set_translator(translator):
    global _translator
    _translator = translator


# --- Host PIN, for a server reachable from the internet ---------------------
#
# With config.HOST_PIN set, everything that changes the service (the control
# page, settings, languages, the audio upload) needs the PIN. Listeners and
# the OBS overlay only read, so they stay open. With no PIN (the Mac on a
# local network), nothing is guarded, as before.

HOST_COOKIE = "passage_host"
OPEN_PATHS = ("/listen", "/api/speech/", "/api/transcript", "/static/", "/health", "/api/status",
              "/display/", "/host", "/favicon")


def _host_token():
    return hmac.new(config.HOST_PIN.encode(), b"passage-host", hashlib.sha256).hexdigest()


def is_host():
    if not config.HOST_PIN:
        return True
    given = request.cookies.get(HOST_COOKIE) or request.headers.get("X-Passage-Pin-Token") or ""
    return hmac.compare_digest(given, _host_token())


@app.before_request
def require_host_pin():
    if not config.HOST_PIN or is_host():
        return None
    if request.path.startswith(OPEN_PATHS):
        return None
    if request.path == "/api/lines" and request.method == "GET":
        return None                       # The overlay reads it.
    if request.path.startswith("/api/"):
        return jsonify({"error": "host PIN needed"}), 401
    return redirect("/host")


@app.route("/host", methods=["GET", "POST"])
def host():
    """Where the person running a service starts it, from any browser."""
    wrong = False
    if request.method == "POST" and config.HOST_PIN:
        pin = (request.form.get("pin") or "").strip()
        if hmac.compare_digest(pin, config.HOST_PIN):
            response = redirect("/host")
            response.set_cookie(HOST_COOKIE, _host_token(), max_age=12 * 3600,
                                httponly=True, secure=request.is_secure, samesite="Lax")
            return response
        time.sleep(1)                     # Slow down guessing.
        wrong = True
    return render_template("host.html", authed=is_host(), wrong=wrong,
                           app_name=config.APP_NAME,
                           direct=[*config.TARGET_LANGS.items(), *((n, d[2]) for n, d in config.DERIVED_LANGS.items())],
                           langs=_language_info(),
                           browser_selected=audio.input_state()["device"] == audio.BROWSER)


def _language_info():
    """Colour and language code per language, for the host page's live words."""
    codes = {"Source": config.SOURCE_LANG, **config.TARGET_LANGS,
             **{name: made[2] for name, made in config.DERIVED_LANGS.items()}}
    return {name: {"color": color, "code": codes.get(name, "")} for name, color in _colors().items()}


@app.route("/api/ingest", methods=["POST"])
def api_ingest():
    """Audio from the host page: 16 kHz mono 16-bit little-endian PCM."""
    data = request.get_data(cache=False)
    if len(data) > config.INGEST_MAX_BYTES:
        return jsonify({"error": "too much audio in one request"}), 413
    if audio.input_state()["device"] != audio.BROWSER:
        return jsonify({"error": "The browser is not the selected input. "
                                 "Choose 'browser' as the input on the control page."}), 409
    if not audio.push_browser_audio(data):
        return jsonify({"error": "Still starting: the models are loading."}), 503
    return ("", 204)


@app.route("/api/status")
def api_status():
    """Public: is a service live, and which voices are there. The website polls this."""
    device = audio.input_state()["device"]
    browser = device == audio.BROWSER
    return jsonify({
        "live": audio.browser_live() if browser else True,
        # Models loaded and capture running: the host page can send audio.
        "ready": audio.browser_ready() if browser else True,
        "listen": speech.languages(),
    })


@app.route("/")
def index():
    return render_template(
        "index.html",
        languages=transcript.languages(),
        port=config.PORT,
        model=config.WHISPER_MODEL,
        app_name=config.APP_NAME,
        tagline=config.APP_TAGLINE,
        colors={name: config.LANGUAGE_COLORS.get(name, config.LANGUAGE_COLOR_FALLBACK)
                for name in transcript.languages()},
    )


@app.route("/display/active")
def display_active():
    """Overlay that follows whichever language the control page selected."""
    return render_template("display.html", language="active",
                           preview=request.args.get("preview") == "1")


@app.route("/display/<language>")
def display(language):
    """Overlay pinned to one language, regardless of the control page."""
    match = transcript.resolve_language(language)
    if match is None:
        abort(404, f"Unknown language {language!r}. Available: {', '.join(transcript.languages())}")
    return render_template("display.html", language=match,
                           preview=request.args.get("preview") == "1")


@app.route("/api/lines")
def api_lines():
    revision, lines, active = transcript.snapshot()
    return jsonify({
        "revision": revision,
        "lines": lines,
        "active": active,
        "languages": transcript.languages(),
        "settings": settings.values(),
    })


@app.route("/api/active", methods=["POST"])
def api_set_active():
    requested = (request.get_json(silent=True) or {}).get("language")
    if not requested:
        return jsonify({"error": "missing 'language'"}), 400
    try:
        active = transcript.set_active_language(requested)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    return jsonify({"active": active})


@app.route("/api/settings")
def api_settings():
    return jsonify(settings.snapshot())


@app.route("/api/settings", methods=["POST"])
def api_update_settings():
    payload = request.get_json(silent=True) or {}
    if not payload:
        return jsonify({"error": "nothing to change"}), 400
    try:
        return jsonify(settings.update(payload))
    except ValueError as error:
        return jsonify({"error": str(error)}), 400


@app.route("/api/audio")
def api_audio():
    """Input device, level and mute state, polled by the meter."""
    state = audio.input_state()
    try:
        found = audio.list_devices()
    except Exception:                     # A server with no audio system at all.
        found = []
    state["devices"] = [
        {"name": name, "index": index, "channels": channels}
        for index, name, channels in found
    ] + [{"name": audio.BROWSER, "index": audio.BROWSER, "channels": 1}]
    return jsonify(state)


@app.route("/api/audio", methods=["POST"])
def api_set_audio():
    payload = request.get_json(silent=True) or {}
    changed = {}
    if "muted" in payload:
        changed["muted"] = audio.set_muted(payload["muted"])
    if payload.get("device"):
        try:
            changed["device"] = audio.set_device(payload["device"])
        except ValueError as error:
            return jsonify({"error": str(error)}), 400
    if not changed:
        return jsonify({"error": "nothing to change"}), 400
    return jsonify(changed)


@app.route("/api/languages")
def api_languages():
    """Every language Argos offers, with what is downloaded and what is live."""
    if _translator is None:
        return jsonify({"languages": [], "error": "translator not ready"})
    options, error = _translator.available()
    for option in options:
        option["status"] = _translator.status.get(option["name"], "")
    return jsonify({"languages": options, "error": error})


@app.route("/api/languages", methods=["POST"])
def api_add_language():
    """Add or remove a language while the service runs.

    Installing downloads a package, which can take a minute, so it happens on
    a worker thread and the control page polls /api/languages for progress.
    """
    if _translator is None:
        return jsonify({"error": "translator not ready"}), 503

    payload = request.get_json(silent=True) or {}
    name, code = payload.get("name"), payload.get("code")
    if not name:
        return jsonify({"error": "missing 'name'"}), 400

    if payload.get("remove"):
        if len(config.TARGET_LANGS) <= 1:
            return jsonify({"error": "at least one language must stay active"}), 400
        _translator.remove_language(name)
        if transcript.active_language() == name:
            transcript.set_active_language("Source")
        return jsonify({"removed": name})

    if not code:
        return jsonify({"error": "missing 'code'"}), 400
    if name in config.TARGET_LANGS:
        return jsonify({"error": f"{name} is already active"}), 400

    _translator.status[name] = "installing"
    threading.Thread(target=_translator.add_language, args=(name, code),
                     daemon=True, name=f"install-{code}").start()
    return jsonify({"adding": name, "code": code}), 202
@app.route("/api/autoscale")
def api_autoscale():
    """Whether adaptive model sizing is on, and its current state."""
    return jsonify(autoscale.status())


@app.route("/api/autoscale", methods=["POST"])
def api_set_autoscale():
    payload = request.get_json(silent=True) or {}
    if "enabled" not in payload:
        return jsonify({"error": "missing 'enabled'"}), 400
    autoscale.set_enabled(payload["enabled"])
    return jsonify(autoscale.status())


@app.route("/api/test-line", methods=["POST"])
def api_test_line():
    """Push one line through the real translator, bypassing the microphone."""
    if _translator is None:
        return jsonify({"error": "translator not ready yet"}), 503
    payload = request.get_json(silent=True) or {}
    text = (payload.get("text") or "").strip()
    if not text:
        return jsonify({"error": "missing 'text'"}), 400
    translations = _translator.translate(text)
    now = time.time()
    transcript.add_line(text, translations, now, now + 1)
    return jsonify({"source": text, "translations": translations})


@app.route("/api/test-clear", methods=["POST"])
def api_test_clear():
    """Wipe the feed and overlay, undoing /api/test-line."""
    transcript.clear_lines()
    return jsonify({"cleared": True})


def _colors():
    return {name: config.LANGUAGE_COLORS.get(name, config.LANGUAGE_COLOR_FALLBACK)
            for name in transcript.languages()}


@app.route("/listen")
@app.route("/listen/<language>")
def listen(language=None):
    """Listener page for one language: the transcript, plus the voice if it has one."""
    voiced = speech.languages()
    offered = [name for name in transcript.languages() if name != "Source"]
    match = transcript.resolve_language(language) if language else None
    if language and match not in offered:
        abort(404, f"No language {language!r}. Offered: {', '.join(offered)}")
    return render_listen_page(match, offered, voiced)


def slug(name):
    """URL form of a language name: "Traditional Chinese" -> "traditional-chinese"."""
    return name.lower().replace(" ", "-")


def render_listen_page(language, offered, voiced, api_base="", static_base="/static",
                       home_url="https://janetlee.me/passage/", link_for=None):
    """The listener page. Also rendered ahead of time, with api_base pointing at
    the cloud, as the static pages on janetlee.me (scripts/build_listener_pages.py)."""
    def words(name):
        return {**config.LISTEN_STRINGS_DEFAULT, **config.LISTEN_STRINGS.get(name, {})}
    link_for = link_for or {n: f"/listen/{slug(n)}" for n in offered}
    # Counts as voiced if its own voice, or the one it is made from, is running.
    voiced = [n for n in offered if config.DERIVED_LANGS.get(n, (n,))[0] in voiced]
    # A derived language (Traditional Chinese) plays its source language's voice.
    voice_of = config.DERIVED_LANGS.get(language, (language,))[0]
    return render_template("listen.html", language=language, languages=offered, voiced=voiced,
                           has_voice=voice_of in voiced, voice_slug=slug(voice_of) if voice_of else None, app_name=config.APP_NAME, colors=_colors(),
                           t=words(language), names={n: words(n)["name"] or n for n in offered},
                           api_base=api_base, static_base=static_base, home_url=home_url,
                           link_for=link_for)


@app.route("/api/transcript")
@app.route("/api/transcript/<language>")
def api_transcript(language=None):
    """Everything said since ?after=<seq>, so listeners can scroll back."""
    match = transcript.resolve_language(language) if language else None
    if language and match is None:
        return jsonify({"error": f"unknown language {language!r}"}), 404
    latest, lines = transcript.history_after(request.args.get("after", default=0, type=int),
                                             None if match in (None, "Source") else match)
    return jsonify({"latest": latest, "lines": lines})


@app.route("/api/speech/<language>")
def api_speech(language):
    """Clips newer than ?after=<seq>, plus the capture clock for lag display."""
    channel = speech.channel(transcript.resolve_language(language))
    if channel is None:
        return jsonify({"error": f"no voice for {language!r}"}), 404
    after = request.args.get("after", default=0, type=int)
    return jsonify({
        "now": audio.timeline_now(),
        "latest": channel.latest_seq(),
        "clips": channel.clips_after(after),
    })


@app.route("/api/speech/<language>/<int:seq>.wav")
def api_speech_clip(language, seq):
    channel = speech.channel(transcript.resolve_language(language))
    data = channel.clip_audio(seq) if channel else None
    if data is None:
        abort(404)
    return Response(data, mimetype="audio/wav",
                    headers={"Cache-Control": "public, max-age=3600"})


@app.route("/health")
def health():
    return jsonify({
        "status": "ok",
        "languages": transcript.languages(),
        "active": transcript.active_language(),
    })
