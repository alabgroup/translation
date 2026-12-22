"""MeloTTS voice worker, for languages Kokoro has no voice for (Korean).

MeloTTS pins old library versions that clash with Kokoro's, so it lives in
its own virtualenv and runs as a separate process. Protocol: one JSON object
per line on stdin, {"text": ..., "out": "/path.wav", "speed": 1.0}; one JSON
reply per line on stdout, {"ok": true, "seconds": ...} or {"ok": false,
"error": ...}. The first line it writes is {"ready": true}.

    /opt/melo/bin/python scripts/melo_worker.py KR
"""

import json
import os
import sys
import wave


def main():
    language = sys.argv[1] if len(sys.argv) > 1 else "KR"
    # Melo and its libraries print freely; keep stdout for the protocol only.
    reply = os.fdopen(os.dup(sys.stdout.fileno()), "w", buffering=1)
    # Point file descriptor 1 itself at stderr too, so anything a library or
    # a subprocess it starts prints can never mix into the replies.
    os.dup2(sys.stderr.fileno(), 1)
    sys.stdout = sys.stderr

    from melo.api import TTS
    model = TTS(language=language, device="auto")
    speaker = model.hps.data.spk2id[language]
    model.tts_to_file("준비", speaker, "/tmp/melo-warmup.wav", quiet=True)   # load BERT now
    reply.write(json.dumps({"ready": True}) + "\n")

    for line in sys.stdin:
        try:
            job = json.loads(line)
            model.tts_to_file(job["text"], speaker, job["out"], speed=job.get("speed", 1.0), quiet=True)
            with wave.open(job["out"], "rb") as wav:
                seconds = wav.getnframes() / wav.getframerate()
            reply.write(json.dumps({"ok": True, "seconds": seconds}) + "\n")
        except Exception as error:          # one bad line must not end the voice
            reply.write(json.dumps({"ok": False, "error": repr(error)}) + "\n")


if __name__ == "__main__":
    main()
