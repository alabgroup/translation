"""Passage in the cloud: no Mac needed.

Two parts, deployed together with `modal deploy cloud/passage_modal.py`:

* ``front`` - a small, cheap web app at a fixed address. It is the only
  address anyone is given. It answers the website's "are we live?" check,
  lets the host start a service with the PIN, and passes everything else
  (listeners, the OBS overlay, the host's audio) through to the GPU, but only
  while a service is running. A listener tab or OBS window left open all
  week therefore never wakes the GPU.
* ``engine`` - a GPU (A10G, else T4) running the unchanged ``run.py`` (Whisper, Argos,
  Kokoro voices), taking its audio from the host page instead of a
  microphone. It keeps the service marked as running while audio arrives
  and shuts itself down 15 minutes after the audio stops.

Needs a Modal secret named ``passage-host`` holding ``PASSAGE_HOST_PIN``.
The deploy workflow (.github/workflows/deploy-cloud.yml) creates it from the
GitHub secret of the same name.
"""

import hashlib
import hmac
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import modal

REPO = Path(__file__).resolve().parent.parent
# L4s never started for this account (GPU probe, 2026-12-21); A10G and T4 start in seconds.
GPU = ["A10G", "T4"]
PORT = 8000
IDLE_SHUTDOWN_SECONDS = 15 * 60     # No host audio this long ends the service.
START_GRACE_SECONDS = 20 * 60       # Time from "Start" to the first audio.
SITE = "https://janetlee.me/passage/"

app = modal.App("passage")
state = modal.Dict.from_name("passage-state", create_if_missing=True)
pin_secret = modal.Secret.from_name("passage-host")


def _prepare_models():
    """Bake every model into the image, so a cold start only loads from disk.

    Argos's es/zh packages need two repairs on current stanza and torch; see
    scripts/modal_gpu_test.py, where they were worked out.
    """
    sys.path.insert(0, "/tmp/build")
    from modal_gpu_test import _prepare_argos   # noqa: E402
    _prepare_argos()
    from faster_whisper import WhisperModel
    WhisperModel("small", device="cpu", compute_type="int8")
    from huggingface_hub import snapshot_download
    snapshot_download("hexgrad/Kokoro-82M")



# MeloTTS (the Korean voice) in its own virtualenv: it pins libraries that
# clash with Kokoro's. Pins worked out in scripts/modal_melo_probe.py.
MELO_SETUP = [
    "python -m venv /opt/melo",
    "/opt/melo/bin/pip install -q --upgrade pip wheel 'setuptools<81'",
    "/opt/melo/bin/pip install -q 'numpy<2' torch==2.5.1 torchaudio==2.5.1",
    "/opt/melo/bin/pip install -q git+https://github.com/myshell-ai/MeloTTS.git 'setuptools<81' torch==2.5.1 torchaudio==2.5.1",
    "/opt/melo/bin/pip install -q python-mecab-ko",
    "/opt/melo/bin/python -m unidic download",
]
# Run the worker once at build time so its models and NLTK data are in the image.
MELO_WARM = "echo | /opt/melo/bin/python /opt/melo_worker.py KR"

engine_image = (
    modal.Image.from_registry("nvidia/cuda:12.4.1-cudnn-runtime-ubuntu22.04", add_python="3.11")
    .apt_install("ffmpeg", "espeak-ng", "libportaudio2", "curl", "git", "build-essential")
    .run_commands(*MELO_SETUP)
    .add_local_file(REPO / "scripts" / "melo_worker.py", "/opt/melo_worker.py", copy=True)
    .run_commands(MELO_WARM)
    .pip_install("numpy<2", "faster-whisper", "argostranslate", "kokoro", "soundfile",
                 "misaki[zh]", "flask", "waitress", "sounddevice", "huggingface_hub",
                 "opencc-python-reimplemented")
    .env({"HF_HUB_DISABLE_XET": "1"})
    .add_local_file(REPO / "scripts" / "modal_gpu_test.py", "/tmp/build/modal_gpu_test.py", copy=True)
    .run_function(_prepare_models)
    .env({
        "ARGOS_DEVICE_TYPE": "cuda",
        "PASSAGE_INPUT": "browser",
        "PASSAGE_WHISPER_DEVICE": "cuda",
        "PASSAGE_WHISPER_COMPUTE": "float16",
        "PASSAGE_SPEECH_ENGINE": "kokoro",
        "PASSAGE_MELO_PYTHON": "/opt/melo/bin/python",
        "PYTHONUNBUFFERED": "1",
    })
    # Code last, so a code change does not rebuild the models above.
    .add_local_dir(REPO, "/passage", ignore=[".git", ".github", "output", "tests", "evals",
                                             "docs", "**/__pycache__", ".venv*", "cloud"])
)

front_image = modal.Image.debian_slim(python_version="3.11").pip_install("fastapi[standard]", "httpx")


def _token(pin):
    """Same cookie value app/server.py expects, so one login covers both."""
    return hmac.new(pin.encode(), b"passage-host", hashlib.sha256).hexdigest()




# --- GPU engine ---------------------------------------------------------------

@app.function(image=engine_image, gpu=GPU, secrets=[pin_secret], max_containers=1,
              scaledown_window=5 * 60, timeout=8 * 3600)
@modal.concurrent(max_inputs=500)
@modal.web_server(PORT, startup_timeout=600)
def engine():
    os.chdir("/passage")
    _report("container started")
    proc = subprocess.Popen([sys.executable, "-u", "run.py", "--no-autoscale"],
                            env={**os.environ, "PYTHONPATH": "/passage"},
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    threading.Thread(target=_relay_output, args=(proc,), daemon=True).start()
    threading.Thread(target=_keep_alive_while_audio, daemon=True).start()


_recent = []


def _report(line):
    """Keep the engine's last lines in shared state, where the front door's
    /debug page (host only) can show them: the only window into a container
    that fails before it can answer a request."""
    _recent.append(f"{time.strftime('%H:%M:%S')} {line.rstrip()}"[:300])
    del _recent[:-80]
    try:
        state["engine_log"] = list(_recent)
    except Exception:
        pass


def _relay_output(proc):
    last_push = 0.0
    for line in proc.stdout:
        print(line, end="", flush=True)
        _recent.append(f"{time.strftime('%H:%M:%S')} {line.rstrip()}"[:300])
        del _recent[:-80]
        if time.time() - last_push > 3 or "error" in line.lower() or "Traceback" in line:
            last_push = time.time()
            try:
                state["engine_log"] = list(_recent)
            except Exception:
                pass
    _report(f"run.py exited with code {proc.wait()}")


def _keep_alive_while_audio():
    """Extend the service while the host sends audio; end it when they stop."""
    import json
    import urllib.request

    began = last_audio = time.time()
    while True:
        time.sleep(20)
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/status", timeout=5) as r:
                live = json.load(r)["live"]
        except Exception:
            live = False                         # still loading, or restarting
        now = time.time()
        # Checked before extending: audio counts as live for some seconds after
        # it stops, and extending on that would undo the host's End.
        if (state.get("running_until") or 0) < now:
            print("[cloud] the host ended the service: shutting down", flush=True)
            os._exit(0)
        if live:
            last_audio = now
            state["running_until"] = now + IDLE_SHUTDOWN_SECONDS
            state["live_until"] = now + 30
        quiet_for = now - last_audio
        limit = START_GRACE_SECONDS if last_audio == began else IDLE_SHUTDOWN_SECONDS
        if quiet_for > limit:
            print(f"[cloud] no host audio for {quiet_for / 60:.0f} min: ending the service", flush=True)
            state["running_until"] = 0
            state["live_until"] = 0
            os._exit(0)


# --- Front door ---------------------------------------------------------------

@app.function(image=front_image, secrets=[pin_secret], scaledown_window=60)
@modal.concurrent(max_inputs=200)
@modal.asgi_app()
def front():
    import asyncio

    import httpx
    from fastapi import FastAPI, Request
    from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

    pin = os.environ["PASSAGE_HOST_PIN"]
    engine_url = engine.get_web_url()
    client = httpx.AsyncClient(base_url=engine_url, timeout=httpx.Timeout(30, connect=300))
    web = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    open_to = {"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"}

    def authed(request):
        return hmac.compare_digest(request.cookies.get("passage_host", ""), _token(pin))

    # Every listener request asks "is a service running?"; read the shared
    # state at most every few seconds rather than on each one.
    cache = {"at": 0.0, "running": False, "live": False}

    async def current(fresh=False):
        if fresh or time.time() - cache["at"] > 3:
            now = time.time()
            cache["running"] = (await state.get.aio("running_until") or 0) > now
            cache["live"] = (await state.get.aio("live_until") or 0) > now
            cache["at"] = now
        return cache

    @web.get("/status")
    async def status():
        """Polled by janetlee.me/passage."""
        c = await current()
        return JSONResponse({"live": c["live"], "running": c["running"]}, headers=open_to)

    @web.post("/start")
    async def start(request: Request):
        form = await request.form()
        if not hmac.compare_digest(str(form.get("pin", "")).strip(), pin):
            await asyncio.sleep(1)               # slow down guessing
            return RedirectResponse("/host?wrong=1", status_code=303)
        if not (await current(fresh=True))["running"]:
            await state.put.aio("engine_log", [])     # progress starts from scratch
            await state.put.aio("started_at", time.time())
        await state.put.aio("running_until", time.time() + START_GRACE_SECONDS)
        await current(fresh=True)
        # Straight to the loading screen, without first asking a sleeping GPU.
        response = RedirectResponse("/host?waiting=1", status_code=303)
        response.set_cookie("passage_host", _token(pin), max_age=12 * 3600,
                            httponly=True, secure=True, samesite="lax")
        return response

    @web.get("/ready")
    async def ready():
        """Whether the GPU has finished loading. The start page polls this."""
        if not (await current())["running"]:
            return JSONResponse({"ready": False, "running": False})
        lines = await state.get.aio("engine_log") or []
        stage = 0
        for i, (_, marker) in enumerate(STAGES):
            if marker and any(marker in line for line in lines):
                stage = i + 1
        try:
            r = await client.get("/api/status", timeout=httpx.Timeout(8, connect=8))
            ready = r.status_code == 200 and r.json().get("ready", False)
        except (httpx.HTTPError, ValueError):
            ready = False
        return JSONResponse({"ready": ready, "running": True,
                             "stage": len(STAGES) if ready else min(stage, len(STAGES) - 1),
                             "elapsed": max(0, round(time.time() - (await state.get.aio("started_at") or time.time()))),
                             "failed": not ready and any("run.py exited" in line for line in lines)})

    @web.get("/debug")
    async def debug(request: Request):
        """Host only: the engine's recent output and the shared state."""
        if not authed(request):
            return JSONResponse({"error": "host PIN needed"}, status_code=401)
        now = time.time()
        return JSONResponse({
            "running_for_another_s": round((await state.get.aio("running_until") or 0) - now),
            "live": (await state.get.aio("live_until") or 0) > now,
            "engine_log": await state.get.aio("engine_log") or [],
        })

    @web.post("/end")
    async def end(request: Request):
        if not authed(request):
            return JSONResponse({"error": "host PIN needed"}, status_code=401)
        await state.put.aio("running_until", 0)
        await state.put.aio("live_until", 0)
        await current(fresh=True)
        return RedirectResponse("/host", status_code=303)

    @web.api_route("/{path:path}", methods=["GET", "POST"])
    async def through(path: str, request: Request):
        is_host_page = path == "host"
        if not (await current())["running"]:
            if is_host_page:
                return HTMLResponse(_start_page(wrong="wrong" in request.query_params,
                                                logged_in=authed(request)))
            if path.startswith("api/") or path == "health":
                return JSONResponse({"live": False, "error": "no service running"},
                                    status_code=503, headers=open_to)
            return HTMLResponse(_offline_page(), status_code=503)
        if is_host_page and authed(request) and request.query_params.get("waiting") != "0":
            # The GPU may still be loading: show progress instead of a blank page.
            if request.query_params.get("waiting") == "1":
                return HTMLResponse(_warming_page())
            try:
                r = await client.get("/api/status", timeout=httpx.Timeout(3, connect=3))
                loaded = r.status_code == 200 and r.json().get("ready", False)
            except (httpx.HTTPError, ValueError):
                loaded = False
            if not loaded:
                return HTMLResponse(_warming_page())
        upstream = await client.request(
            request.method, "/" + path, params=request.query_params,
            content=await request.body(),
            headers={k: v for k, v in request.headers.items()
                     if k.lower() in ("content-type", "cookie", "accept", "range")},
        )
        headers = {k: v for k, v in upstream.headers.items()
                   if k.lower() in ("content-type", "cache-control", "set-cookie", "location")}
        if request.method == "GET" and path.startswith(("api/transcript", "api/speech/")):
            # The listener pages live on janetlee.me and read these from there.
            headers["Access-Control-Allow-Origin"] = "*"
        return Response(upstream.content, status_code=upstream.status_code, headers=headers)

    return web


# What the host sees while the GPU wakes, and the engine output that marks
# each step as done (matched against the engine's own start-up lines).
STAGES = [
    ("Waking the server", "container started"),
    ("Starting Passage", "Control page:"),
    ("Loading the translations", "[argos] ready"),
    ("Loading speech recognition", "[whisper] ready"),
    ("Loading the voices", "Spoken:"),
    ("Connecting the audio", "capturing from Browser"),
]

_STYLE = """<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">
<link rel="icon" type="image/svg+xml" href="https://janetlee.me/passage/favicon.svg">
<style>
/* The same tokens as janetlee.me/passage. */
:root{color-scheme:light;--bg:#f7f6f3;--card:#fff;--card2:#f0eee9;--line:#e5e2dc;--fg:#16181c;--fg2:#4f555e;--fg3:#6f747d;
  --ok:#3E9C7D;--bad:#B83A2E;--shadow:0 1px 2px rgba(22,24,28,.04),0 8px 24px rgba(22,24,28,.06)}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--bg:#15171b;--card:#1d2026;--card2:#272b33;--line:#2e323a;
  --fg:#f3f4f6;--fg2:#b6bcc6;--fg3:#8a909b;--ok:#5FB79A;--bad:#E06C5F;--shadow:0 1px 2px rgba(0,0,0,.2)}}
*{box-sizing:border-box}
body::before{content:"";position:fixed;inset:0 0 auto 0;height:3px;z-index:10;pointer-events:none;
  background:linear-gradient(90deg,#5FB79A 0%,#5FB79A 58%,#E8B85A 80%,#E86A5A 100%)}
body{margin:0;min-height:100dvh;color:var(--fg);font:17px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
  -webkit-font-smoothing:antialiased;
  background:radial-gradient(40rem 22rem at 10% -6rem,rgba(95,183,154,.14),transparent 70%),
             radial-gradient(36rem 20rem at 95% -6rem,rgba(232,135,90,.11),transparent 70%),var(--bg)}
.w{max-width:520px;margin:0 auto;padding:calc(env(safe-area-inset-top) + 22px) 20px 48px}
.brand{display:flex;align-items:center;gap:10px;font-weight:650;font-size:18px;color:var(--fg);text-decoration:none;margin-bottom:40px}
.mark{width:28px;height:28px;border-radius:8px;flex:none;
  background:linear-gradient(90deg,#5FB79A 0%,#5FB79A 58%,#E8B85A 80%,#E86A5A 100%)}
.c{background:var(--card);border:1px solid var(--line);border-radius:20px;padding:24px;box-shadow:var(--shadow)}
h1{font-size:clamp(30px,8vw,38px);line-height:1.1;letter-spacing:-.025em;margin:0 0 10px;font-weight:750}
p{color:var(--fg2);margin:0 0 20px}
label{display:block;font-weight:600;font-size:15px;margin-bottom:8px}
input{font:inherit;width:100%;padding:14px 16px;border-radius:12px;border:1px solid var(--line);
  background:var(--card2);color:var(--fg);font-size:22px;letter-spacing:.3em;margin:0 0 14px}
input:focus{outline:2px solid var(--ok);outline-offset:1px}
button{font:inherit;width:100%;padding:16px;border-radius:14px;border:0;background:var(--fg);color:var(--bg);
  font-weight:650;font-size:18px;cursor:pointer;transition:transform .12s ease}
button:active{transform:scale(.985)}
.e{color:var(--bad);font-size:15px;margin:-6px 0 14px}a{color:inherit}
.foot{font-size:15px;color:var(--fg3);margin-top:22px}
</style>"""

_BRAND = f'<a class="brand" href="{SITE}"><span class="mark" aria-hidden="true"></span>Passage</a>'


# "Welcome" in each language the service speaks, in that language's colour
# (the colours of config.LANGUAGE_COLORS). The loading screen turns through them.
WELCOME = [
    ("en", "Welcome", "#8E9AAF"), ("es", "Bienvenidos", "#E8875A"), ("zh", "欢迎", "#5FB79A"),
    ("pt", "Bem-vindos", "#A896E8"), ("fr", "Bienvenue", "#5B8FD9"), ("ko", "환영합니다", "#D9647A"),
    ("ar", "أهلاً وسهلاً", "#C9A24A"), ("hi", "स्वागत है", "#D98A3F"), ("zh-TW", "歡迎", "#3FA68F"),
]

# The host's screens before the console opens: the console's own dark look, so
# PIN, loading and console read as one place.
_HOST_STYLE = _STYLE + """<style>
@property --accent{syntax:'<color>';inherits:true;initial-value:#E8875A}
:root,:root:root{color-scheme:dark;--bg:#0c0d10;--card:#16181c;--card2:#1e2126;--line:rgba(140,150,168,.16);
  --fg:#f2f3f5;--fg2:#a3a9b5;--fg3:#858c99;--ok:#5FB79A;--bad:#E86A5A;--shadow:none;
  transition:--accent 1.1s cubic-bezier(.32,.72,0,1)}
body::before{content:none}
body{min-height:100dvh;display:flex;flex-direction:column;
  background:radial-gradient(60rem 34rem at 50% -12rem,color-mix(in oklab,var(--accent) 24%,transparent),transparent 70%),var(--bg)}
.brand{position:absolute;top:calc(env(safe-area-inset-top) + 20px);left:22px;margin:0;gap:9px}
.mark{width:22px;height:22px;border-radius:6px;box-shadow:0 2px 10px rgba(232,106,90,.22)}
.w{flex:1;width:100%;max-width:440px;display:flex;flex-direction:column;justify-content:center;padding-block:76px 48px}
.go{color:#17110d;background:linear-gradient(145deg,color-mix(in oklab,var(--accent) 88%,white 14%),color-mix(in oklab,var(--accent) 92%,black 10%));
  box-shadow:0 2px 16px color-mix(in oklab,var(--accent) 28%,transparent)}
.go:disabled{opacity:.65;cursor:default}
input:focus{outline-color:var(--accent)} :is(button,a):focus-visible{outline:2px solid var(--accent);outline-offset:3px}
@media (prefers-reduced-motion:reduce){*,:root:root{animation:none!important;transition:none!important}}
</style>"""


def _start_page(wrong=False, logged_in=False):
    error = '<p class="e" role="alert">That PIN didn\'t match. Try again.</p>' if wrong else ""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Passage · Start</title>{_HOST_STYLE}</head>
<body>{_BRAND}<div class="w"><h1>Start the service</h1>
<p>Wakes the translation server. It takes a minute or two, then the console opens.</p>
<form class="c" method="post" action="/start"><label for="pin">Host PIN</label>
<input id="pin" type="password" name="pin" inputmode="numeric" autocomplete="current-password" autofocus required>{error}
<button class="go" type="submit">Start</button></form>
<p class="foot">Listeners open <a href="{SITE}">janetlee.me/passage</a>.</p></div>
<script>
const go = document.querySelector('.go');
document.querySelector('form').addEventListener('submit', () => {{ go.disabled = true; go.textContent = 'Starting…'; }});
addEventListener('pageshow', () => {{ go.disabled = false; go.textContent = 'Start'; }});   // back button
</script></body></html>"""


def _warming_page():
    import json
    segments = "<i><b></b></i>" * len(STAGES)
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Passage · Starting</title>{_HOST_STYLE}
<style>
body{{background:radial-gradient(46rem 26rem at 50% 32%,color-mix(in oklab,var(--accent) 20%,transparent),transparent 72%),var(--bg)}}
.w{{max-width:560px;text-align:center}}
#word{{height:1.5em;margin:0 0 clamp(36px,9vh,76px);font:500 clamp(48px,11vw,84px)/1.5 Georgia,"Songti SC","Songti TC","Noto Serif",serif;
  letter-spacing:-.02em;white-space:nowrap;color:color-mix(in oklab,var(--accent) 42%,var(--fg));
  transition:opacity .45s ease,transform .45s ease,filter .45s ease}}
#word:not(:lang(en),:lang(es),:lang(pt),:lang(fr)){{letter-spacing:0}}
#word.out{{opacity:0;transform:translateY(-10px);filter:blur(6px)}} #word.in{{opacity:0;transform:translateY(12px);filter:blur(6px);transition:none}}
h1{{font-size:19px;font-weight:620;letter-spacing:-.01em;margin:0 0 4px;min-height:1.3em}}
#lead{{font-size:14.5px;margin:0;min-height:3em;text-wrap:balance}}
.bar{{display:grid;grid-template-columns:repeat({len(STAGES)},1fr);gap:6px;margin:18px 0 10px}}
.bar i{{height:4px;border-radius:2px;background:#2a2e35;overflow:hidden}}
.bar b{{display:block;height:100%;width:0;border-radius:2px;background:var(--accent);transition:width .8s ease}}
.meta{{display:flex;justify-content:space-between;font-size:12.5px;color:var(--fg3);font-variant-numeric:tabular-nums}}
form{{margin-top:clamp(24px,5vh,44px)}}
.quiet{{width:auto;background:none;color:var(--fg3);font-size:13.5px;font-weight:520;padding:8px 14px;border-radius:9px}}
.quiet:hover{{background:var(--card2);color:var(--fg)}}
.failed #word{{display:none}} .failed .bar b{{background:var(--bad)}}
</style></head>
<body>{_BRAND}<div class="w">
<div id="word" aria-hidden="true" lang="en">Welcome</div>
<h1 id="step" role="status">{STAGES[0][0]}</h1>
<p id="lead">Audio can't come in yet. This usually takes a minute or two, then the console opens by itself.</p>
<div class="bar" id="bar" role="progressbar" aria-label="Starting" aria-valuemin="0" aria-valuemax="{len(STAGES)}">{segments}</div>
<div class="meta"><span id="count"></span><span id="t">0:00</span></div>
<form method="post" action="/end"><button class="quiet" id="cancel">Cancel</button></form>
</div>
<script>
const STEPS = {json.dumps([name for name, _ in STAGES])}, WORDS = {json.dumps(WELCOME, ensure_ascii=False)};
const $ = (id) => document.getElementById(id), n = STEPS.length, fills = [...document.querySelectorAll('.bar b')];
let t0 = Date.now(), stage = 0, stageAt = t0, done = false, failed = false, misses = 0;

function paint() {{
  const s = Math.max(0, (Date.now() - t0) / 1000);
  // Finished steps are full. The current one creeps, so a long load never
  // looks frozen, but it only fills when the server says the step is done.
  const creep = 90 * (1 - Math.exp(-(Date.now() - stageAt) / 1000 / 25));
  fills.forEach((f, i) => f.style.width = (i < stage ? 100 : i === stage ? Math.max(4, creep) : 0) + '%');
  $('bar').setAttribute('aria-valuenow', stage);
  $('t').textContent = Math.floor(s / 60) + ':' + String(Math.floor(s % 60)).padStart(2, '0');
  $('count').textContent = done ? '' : `Step ${{Math.min(stage + 1, n)}} of ${{n}}`;
  const step = done ? 'Ready' : failed ? "The server couldn't start" : STEPS[Math.min(stage, n - 1)];
  if ($('step').textContent !== step) $('step').textContent = step;       // announce changes only
  $('lead').textContent = done ? 'Opening the console.'
    : failed ? 'It stopped while loading. Go back and start it again.'
    : misses > 3 ? "Can't reach the server. Check this device's internet connection. It keeps trying."
    : s > 240 ? 'This is taking longer than usual. It keeps trying; if nothing changes in a few minutes, cancel and start again.'
    : "Audio can't come in yet. This usually takes a minute or two, then the console opens by itself.";
}}

async function poll() {{
  try {{
    const res = await fetch('/ready', {{cache: 'no-store'}});
    if (!res.ok) throw new Error(res.status);
    const r = await res.json();
    if (!r.running) return location.replace('/host');
    misses = 0;
    if (typeof r.elapsed === 'number') t0 = Date.now() - r.elapsed * 1000;     // survives a reload
    if (r.stage > stage) {{ stage = r.stage; stageAt = Date.now(); }}
    failed = !!r.failed;
    document.body.classList.toggle('failed', failed);
    $('cancel').textContent = failed ? 'Go back' : 'Cancel';
    if (r.ready) {{ done = true; stage = n; paint(); return setTimeout(() => location.replace('/host?waiting=0'), 900); }}
  }} catch (e) {{ misses++; }}
  paint();
  setTimeout(poll, 2000);
}}

let at = 0;
document.documentElement.style.setProperty('--accent', WORDS[0][2]);
setInterval(() => {{
  if (failed || document.hidden) return;
  const word = $('word'), [lang, text, color] = WORDS[at = (at + 1) % WORDS.length];
  word.className = 'out';
  document.documentElement.style.setProperty('--accent', color);
  setTimeout(() => {{ word.className = 'in'; word.lang = lang; word.textContent = text; void word.offsetWidth; word.className = ''; }}, 450);
}}, 2800);
setInterval(paint, 500); paint(); poll();
</script></body></html>"""


def _offline_page():
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Passage</title>{_STYLE}</head>
<body><div class="w">{_BRAND}<h1>Not live right now</h1><p>Passage is on during services and classes.
Open <a href="{SITE}">janetlee.me/passage</a> when it starts; it connects by itself.</p></div></body></html>"""
