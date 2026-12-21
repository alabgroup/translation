#!/usr/bin/env python3
"""Start a real cloud service, feed it a minute of sermon, check what comes out.

    PASSAGE_HOST_PIN=... python scripts/cloud_smoke_test.py https://<front>

Does what a host does: enters the PIN, waits for the GPU to wake, streams
audio at real-time pace in quarter-second uploads, then checks the website's
"live" signal, the translated lines and a spoken clip, and ends the service.
Standard library and ffmpeg only.
"""

import http.cookiejar
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

SERMON = ("https://mcdn.podbean.com/mf/web/4rvj26q56bw5wiug/"
          "261206_Laugh-at-the-Time-to-Come.mp3")
RATE, CHUNK = 16000, 4000          # quarter-second uploads, as the host page sends


def log(message):
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def main(front, seconds=75, start=600):
    pin = os.environ["PASSAGE_HOST_PIN"]
    jar = http.cookiejar.CookieJar()
    web = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def get(path, timeout=30):
        try:
            with web.open(front + path, timeout=timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def post(path, data, kind="application/octet-stream", timeout=60):
        req = urllib.request.Request(front + path, data=data, headers={"Content-Type": kind})
        try:
            with web.open(req, timeout=timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    results = {}
    log("fetching the sermon")
    pcm = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(start), "-t", str(seconds), "-i", SERMON,
                          "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"],
                         check=True, capture_output=True).stdout

    form = "application/x-www-form-urlencoded"
    post("/start", urllib.parse.urlencode({"pin": "wrong-pin"}).encode(), form)
    results["wrong_pin_logged_in"] = any(c.name == "passage_host" for c in jar)
    post("/start", urllib.parse.urlencode({"pin": pin}).encode(), form)
    results["logged_in"] = any(c.name == "passage_host" for c in jar)
    post("/end", b"", form)                 # start from a clean "off", whatever came before
    time.sleep(4)
    results["status_before"] = json.loads(get("/status")[1])
    results["overlay_while_off"] = get("/api/lines")[0]          # 503, without waking the GPU
    log(f"off: {results['status_before']}, overlay answers {results['overlay_while_off']}")

    post("/start", urllib.parse.urlencode({"pin": pin}).encode(), form)
    log(f"started; logged in: {results['logged_in']}")

    def engine_log(tail=25):
        code, body = get("/debug")
        if code != 200:
            return [f"/debug answered {code}"]
        return json.loads(body).get("engine_log", [])[-tail:]

    began, shown = time.time(), 0
    while True:
        try:
            ready = json.loads(get("/ready", timeout=30)[1])
        except Exception as e:
            ready = {"error": str(e)}
        if ready.get("ready"):
            break
        waited = time.time() - began
        if waited - shown >= 60:
            shown = waited
            log(f"waiting {waited:.0f} s for the GPU; engine says:")
            for line in engine_log(8):
                print("    " + line, flush=True)
        if waited > 600:
            print("\nGPU not ready after 10 minutes. Engine's last output:", flush=True)
            for line in engine_log(80):
                print("    " + line, flush=True)
            post("/end", b"", "application/x-www-form-urlencoded")
            raise SystemExit(1)
        time.sleep(5)
    results["wake_seconds"] = round(time.time() - began)
    log(f"GPU ready after {results['wake_seconds']} s")

    sent, t0, codes = 0, time.time(), {}
    while sent < len(pcm):
        chunk = pcm[sent:sent + CHUNK * 2]
        code, _ = post("/api/ingest", chunk)
        codes[code] = codes.get(code, 0) + 1
        sent += len(chunk)
        delay = t0 + sent / 2 / RATE - time.time()
        if delay > 0:
            time.sleep(delay)
        if sent % (RATE * 2 * 15) < CHUNK * 2:
            log(f"sent {sent / 2 / RATE:.0f} s; upload results {codes}")
    results["upload_codes"] = codes
    results["status_during"] = json.loads(get("/status")[1])   # front reads shared state
    time.sleep(25)                                              # let the last sentences finish

    lines = json.loads(get("/api/lines")[1])["lines"]
    results["lines"] = len(lines)
    results["sample"] = [{"en": l["source"], **l["translations"]} for l in lines[:4]]
    speech = {}
    for lang in ("spanish", "chinese"):
        try:
            data = json.loads(get(f"/api/speech/{lang}")[1])
            speech[lang] = len(data.get("clips", []))
        except Exception as e:
            speech[lang] = f"error: {e}"
    results["voice_clips"] = speech
    results["status_after_audio"] = json.loads(get("/status")[1])

    post("/end", b"", "application/x-www-form-urlencoded")
    time.sleep(5)
    results["status_after_end"] = json.loads(get("/status")[1])
    results["api_after_end"] = post("/api/ingest", b"\0\0")[0]

    ok = (results["logged_in"] and not results["wrong_pin_logged_in"] and results["lines"] >= 3
          and codes.get(204, 0) > 0.9 * sum(codes.values())
          and all(isinstance(n, int) and n > 0 for n in speech.values())
          and not results["status_after_end"]["running"])
    results["pass"] = ok
    if not ok:
        results["engine_log"] = engine_log(40)
    print(json.dumps(results, indent=2, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1].rstrip("/")))
