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
        if live:
            last_audio = now
            state["running_until"] = now + IDLE_SHUTDOWN_SECONDS
            state["live_until"] = now + 30
        quiet_for = now - last_audio
        limit = START_GRACE_SECONDS if last_audio == began else IDLE_SHUTDOWN_SECONDS
        ended = not live and (state.get("running_until") or 0) < now
        if ended:
            print("[cloud] the host ended the service: shutting down", flush=True)
            os._exit(0)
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
        await state.put.aio("running_until", time.time() + START_GRACE_SECONDS)
        await current(fresh=True)
        response = RedirectResponse("/host", status_code=303)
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
                             "stages": [name for name, _ in STAGES]})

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
    ("Starting a GPU machine", "container started"),
    ("Starting Passage", "Control page:"),
    ("Loading translation", "[argos] ready"),
    ("Loading speech recognition", "[whisper] ready"),
    ("Loading voices", "Spoken:"),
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


def _start_page(wrong=False, logged_in=False):
    error = '<p class="e">That PIN didn\'t match. Try again.</p>' if wrong else ""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Passage · Start</title>{_STYLE}</head>
<body><div class="w">{_BRAND}<h1>Start the service</h1>
<p>Wakes the translation server. It's ready in about a minute, then you send the audio from the next page.</p>
<form class="c" method="post" action="/start"><label for="pin">Host PIN</label>
<input id="pin" type="password" name="pin" inputmode="numeric" autocomplete="current-password" autofocus required>{error}
<button type="submit">Start</button></form>
<p class="foot">Listeners open <a href="{SITE}">janetlee.me/passage</a>.</p></div></body></html>"""


def _warming_page():
    steps = "".join(f'<li data-i="{i}"><span class="ic"></span><span>{name}</span></li>'
                    for i, (name, _) in enumerate(STAGES))
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Passage · Starting</title>{_STYLE}
<style>
.brand .mark{{animation:breathe 2.4s ease-in-out infinite}}
@keyframes breathe{{50%{{transform:scale(.9);opacity:.75}}}}
.bar{{height:8px;border-radius:6px;background:var(--line);overflow:hidden;margin:6px 0 4px}}
.bar{{container-type:inline-size}}
.bar i{{display:block;height:100%;width:3%;border-radius:6px;transition:width .8s ease;
  background:linear-gradient(90deg,#5FB79A 0%,#5FB79A 58%,#E8B85A 80%,#E86A5A 100%);background-size:100cqw 100%}}
.meta{{display:flex;justify-content:space-between;color:var(--fg2);font-size:14px;margin-bottom:18px}}
ol{{list-style:none;margin:0;padding:0;display:grid;gap:12px}}
li{{display:flex;align-items:center;gap:12px;color:var(--fg2)}}
.ic{{width:22px;height:22px;border-radius:50%;flex:none;border:2px solid var(--line);box-sizing:border-box;position:relative}}
li.now{{color:var(--fg);font-weight:600}}
li.now .ic{{border-color:var(--ok);border-right-color:transparent;animation:spin .8s linear infinite}}
li.done{{color:var(--fg)}}
li.done .ic{{background:var(--ok);border-color:var(--ok)}}
li.done .ic::after{{content:"";position:absolute;left:6px;top:2px;width:5px;height:10px;border:solid #fff;
  border-width:0 2px 2px 0;transform:rotate(45deg)}}
@keyframes spin{{to{{transform:rotate(360deg)}}}}
.tip{{font-size:15px;margin-top:22px;color:var(--fg3)}}
@media (prefers-reduced-motion:reduce){{.mark,li.now .ic{{animation:none}}}}
</style></head>
<body><div class="w">{_BRAND}
<h1>Starting Passage</h1><p id="lead">Waking the translation server. This usually takes a minute or two.</p>
<div class="c"><div class="bar"><i id="bar"></i></div>
<div class="meta"><span id="step">Starting a GPU machine</span><span id="t">0:00</span></div>
<ol id="steps">{steps}</ol></div>
<p class="tip">Meanwhile, open <b>janetlee.me/passage</b> on your phone to check it as a listener.</p>
<script>
const t0 = Date.now(), items = [...document.querySelectorAll('#steps li')], n = items.length;
let stage = 0;
function paint(){{
  items.forEach((li, i) => li.className = i < stage ? 'done' : i === stage ? 'now' : '');
  // Each step owns an equal share of the bar; within a step it creeps forward
  // so the bar never looks frozen while a model loads.
  const s = (Date.now() - t0) / 1000, creep = 1 - Math.exp(-s / 40);
  const pct = Math.min(99, (stage + 0.85 * creep) / n * 100);
  document.getElementById('bar').style.width = Math.max(3, pct) + '%';
  document.getElementById('t').textContent = Math.floor(s / 60) + ':' + String(Math.floor(s % 60)).padStart(2, '0');
  if (items[stage]) document.getElementById('step').textContent = items[stage].textContent;
  if (s > 240) document.getElementById('lead').textContent = 'Taking longer than usual. It keeps trying; if nothing changes in a few more minutes, reload this page.';
}}
async function poll(){{
  try {{
    const r = await (await fetch('/ready', {{cache: 'no-store'}})).json();
    if (!r.running) return location.replace('/host');
    if (typeof r.stage === 'number') stage = Math.max(stage, r.stage);
    if (r.ready) {{ stage = n; paint(); document.getElementById('bar').style.width = '100%';
                   document.getElementById('step').textContent = 'Ready';
                   return setTimeout(() => location.replace('/host?waiting=0'), 700); }}
  }} catch (e) {{}}
  setTimeout(poll, 2000);
}}
setInterval(paint, 500); paint(); poll();
</script></div></body></html>"""


def _offline_page():
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Passage</title>{_STYLE}</head>
<body><div class="w">{_BRAND}<h1>Not live right now</h1><p>Passage is on during services and classes.
Open <a href="{SITE}">janetlee.me/passage</a> when it starts; it connects by itself.</p></div></body></html>"""
