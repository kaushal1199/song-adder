#!/bin/zsh
# Sets up Song Adder on a Mac. Usage: ./install.sh ["/path/to/your/music folder"]
set -e
DIR="${0:A:h}"
cd "$DIR"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"

for tool in ffmpeg node uv; do
  if ! command -v $tool >/dev/null; then
    if ! command -v brew >/dev/null; then
      echo "Song Adder needs $tool. Install Homebrew from https://brew.sh, then run ./install.sh again."
      exit 1
    fi
    echo "Installing $tool..."
    brew install $tool
  fi
done

LIB="$1"
if [[ -z "$LIB" && ! -f config.json ]]; then
  echo "Which folder should songs go into? Drag it here from Finder, or press Enter for ~/Music/Song Adder"
  read "LIB?> "
  LIB="${(Q)LIB}"                    # undo the escaping Finder adds when you drag a folder in
  LIB="${LIB%"${LIB##*[![:space:]]}"}"
  [[ -z "$LIB" ]] && LIB="$HOME/Music/Song Adder"
fi
if [[ -n "$LIB" ]]; then
  LIB="${LIB/#\~/$HOME}"
  mkdir -p "$LIB"
fi

echo "Setting up Python and yt-dlp..."
[[ -d .venv ]] || uv venv -q --python 3.12 .venv
uv pip install -q --python .venv/bin/python ytmusicapi
if [[ -n "$LIB" ]]; then
  .venv/bin/python -c 'import json,sys; json.dump({"library": sys.argv[1]}, open("config.json", "w"), ensure_ascii=False)' "${LIB:A}"
fi
uv tool install -q --upgrade "yt-dlp[default]"

mkdir -p "$HOME/.local/bin"
print -r -- "#!/bin/zsh
exec ${(qq)DIR}/.venv/bin/python ${(qq)DIR}/songadd.py \"\$@\"" > "$HOME/.local/bin/songadd"
chmod +x "$HOME/.local/bin/songadd" start.sh songadd.py

rm -rf "Song Adder.app"
osacompile -o "Song Adder.app" -e "do shell script quoted form of \"$DIR/start.sh\" & \" > /dev/null 2>&1\"" 2>/dev/null
ICONS="$(mktemp -d)"
if qlmanage -t -s 1024 -o "$ICONS" ui/icon.svg >/dev/null 2>&1 && [[ -f "$ICONS/icon.svg.png" ]]; then
  mkdir "$ICONS/app.iconset"
  for s in 16 32 128 256 512; do
    sips -z $s $s "$ICONS/icon.svg.png" --out "$ICONS/app.iconset/icon_${s}x${s}.png" >/dev/null
    sips -z $((s*2)) $((s*2)) "$ICONS/icon.svg.png" --out "$ICONS/app.iconset/icon_${s}x${s}@2x.png" >/dev/null
  done
  iconutil -c icns "$ICONS/app.iconset" -o "Song Adder.app/Contents/Resources/applet.icns" || true
  touch "Song Adder.app"
fi
rm -rf "$ICONS"

echo
echo "Done. Double-click \"Song Adder\" in: $DIR"
echo "In djay, open My Files, click +, and add your music folder once so new songs show up there."
