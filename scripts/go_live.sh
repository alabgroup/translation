#!/bin/zsh
# Start the spoken-translation voices, open a public tunnel to them, and point
# janetlee.me/passage at it. Ctrl+C stops everything and marks the page offline.
#
#   ./scripts/go_live.sh            # Kokoro voices (needs .venv-tts)
#   ENGINE=say ./scripts/go_live.sh # macOS voices
#
# Needs: the Passage service running (port 8000), cloudflared, and push access
# to the janetlee.me repo at $SITE (default ~/janetlee-site).
set -u
cd "${0:A:h}/.."
SITE=${SITE:-$HOME/janetlee-site}
ENGINE=${ENGINE:-kokoro}
PY=.venv-tts/bin/python; [[ $ENGINE == say ]] && PY=.venv/bin/python
mkdir -p output
LOG=output/go-live-$(date +%Y%m%d-%H%M%S)

publish() {   # $1 = true/false, $2 = url
  printf '{"live": %s, "url": "%s", "updated": "%s"}\n' "$1" "$2" "$(date -u +%FT%TZ)" \
    > "$SITE/passage/backend.json"
  git -C "$SITE" pull -q --rebase origin master
  git -C "$SITE" commit -q -m "Passage $([[ $1 == true ]] && echo live || echo offline)" passage/backend.json \
    && git -C "$SITE" push -q origin master
}

PYTHONPATH=. $PY scripts/speak_live.py --engine $ENGINE > $LOG-voices.log 2>&1 &
VOICES=$!
cloudflared tunnel --no-autoupdate --url http://localhost:8001 > $LOG-tunnel.log 2>&1 &
TUNNEL=$!

stop() {
  echo "\nStopping..."
  kill $VOICES $TUNNEL 2>/dev/null
  publish false ""
  echo "janetlee.me/passage now says 'not live'."
  exit 0
}
trap stop INT TERM

URL=""
for i in {1..30}; do
  URL=$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' $LOG-tunnel.log | head -1)
  [[ -n $URL ]] && break
  sleep 2
done
[[ -z $URL ]] && { echo "Tunnel did not start; see $LOG-tunnel.log"; stop; }

publish true "$URL"
echo "Live:    https://janetlee.me/passage   (GitHub Pages takes ~1 min to update)"
echo "Direct:  $URL/listen"
echo "Ctrl+C to stop."
wait $VOICES
stop
