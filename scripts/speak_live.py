#!/usr/bin/env python3
"""Speak a running Passage service's translations, without a second pipeline.

    python scripts/speak_live.py                  # reads localhost:8000, serves :8001

Polls the live service's /api/lines and hands each new line to the voices,
then serves the listener page on its own port. No Whisper and no Argos run
here, so it adds only the cost of the voices to a machine already busy
subtitling a service. Lag is measured from when a line reached the live
service's screen, not from when it was said.
"""

import argparse
import json
import threading
import time
import urllib.request

from flask import abort, request
from waitress import serve

import config
from app import speech
from app.server import app

_began = time.monotonic()

# This process may be exposed publicly (e.g. through a tunnel), so it answers
# only the listener page and its audio - never the control endpoints the
# shared Flask app also defines.
LISTENER_PATHS = ("/listen", "/api/speech/", "/static/", "/health")


@app.before_request
def listener_only():
    if not request.path.startswith(LISTENER_PATHS):
        abort(404)


def clock():
    return time.monotonic() - _began


def follow(source):
    seen = None
    while True:
        try:
            with urllib.request.urlopen(f"{source}/api/lines", timeout=3) as response:
                lines = json.load(response)["lines"]
            if seen is None:
                seen = max((line["id"] for line in lines), default=0)  # join live
            for line in lines:
                if line["id"] > seen:
                    seen = line["id"]
                    now = clock()
                    print(f"[live] {line['source'][:80]}")
                    speech.speak(line["source"], line["translations"], now, now)
        except Exception as error:
            print(f"[live] waiting for {source}: {error}")
        time.sleep(0.5)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", default="http://localhost:8000")
    parser.add_argument("--port", type=int, default=8001)
    parser.add_argument("--engine", choices=["say", "kokoro"], default=config.SPEECH_ENGINE)
    args = parser.parse_args()
    config.SPEECH_ENGINE = args.engine

    config.SPEECH_SAVE_CLIPS = True     # keep every clip to hear back afterwards
    for channel_language in speech.start():
        speech.channel(channel_language)._clock = clock
    threading.Thread(target=follow, args=(args.source,), daemon=True).start()
    print(f"Listen: http://<this-mac>:{args.port}/listen")
    serve(app, host=config.HOST, port=args.port, threads=8, _quiet=True)


if __name__ == "__main__":
    main()
