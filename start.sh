#!/bin/zsh
# Starts the Song Adder server (if it isn't running) and opens its window.
DIR="${0:A:h}"
URL="http://127.0.0.1:8765"
export PATH="$HOME/.local/bin:/usr/local/bin:/opt/homebrew/bin:$PATH"
if ! curl -fs "$URL/api/ping" >/dev/null 2>&1; then
  nohup "$DIR/.venv/bin/python" "$DIR/server.py" >"$DIR/server.log" 2>&1 &
  for i in {1..150}; do curl -fs "$URL/api/ping" >/dev/null 2>&1 && break; sleep 0.2; done
fi
if [[ "$1" == "--no-window" ]]; then exit 0; fi
if [[ -d "/Applications/Google Chrome.app" ]]; then
  open -na "Google Chrome" --args --app="$URL" --window-size=1120,780
else
  open "$URL"
fi
