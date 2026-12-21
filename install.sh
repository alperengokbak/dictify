#!/usr/bin/env bash
set -euo pipefail

if ! command -v brew >/dev/null 2>&1; then
  echo "Homebrew not found. Install it first from https://brew.sh, then re-run this script." >&2
  exit 1
fi

echo "==> Installing Homebrew packages (whisper-cpp, ollama, portaudio, ffmpeg)"
brew install whisper-cpp ollama portaudio ffmpeg

echo "==> Starting the Ollama background service"
brew services start ollama

echo "==> Pulling local cleanup model (qwen2.5:3b)"
ollama pull qwen2.5:3b

echo "==> Downloading the Whisper large-v3-turbo multilingual model"
MODEL_DIR="$HOME/.config/dictify/models"
mkdir -p "$MODEL_DIR"
chmod 700 "$HOME/.config/dictify"
MODEL_PATH="$MODEL_DIR/ggml-large-v3-turbo-q8_0.bin"
# Same revision and SHA-256 as in whisper_models.py.
MODEL_URL="https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/ggml-large-v3-turbo-q8_0.bin"
MODEL_SHA256="317eb69c11673c9de1e1f0d459b253999804ec71ac4c23c17ecf5fbe24e259a1"
if [ ! -f "$MODEL_PATH" ]; then
  curl -fL -o "$MODEL_PATH.part" "$MODEL_URL"
  if ! echo "$MODEL_SHA256  $MODEL_PATH.part" | shasum -a 256 -c - >/dev/null; then
    rm -f "$MODEL_PATH.part"
    echo "The downloaded model is not the expected file. Please try again." >&2
    exit 1
  fi
  mv "$MODEL_PATH.part" "$MODEL_PATH"
else
  echo "Model already present at $MODEL_PATH"
fi

echo "==> Setting up the Python virtual environment"
cd "$(dirname "$0")"
PYTHON=""
for candidate in python3 python3.14 python3.13 python3.12 python3.11; do
  if "$candidate" -c 'import sys; sys.exit(not (3, 11) <= sys.version_info[:2] <= (3, 14))' 2>/dev/null; then
    PYTHON="$candidate"
    break
  fi
done
if [ -z "$PYTHON" ]; then
  echo "Dictify needs Python 3.11 to 3.14. Install it with: brew install python@3.13" >&2
  exit 1
fi
"$PYTHON" -m venv .venv
./.venv/bin/pip install -r requirements.txt

echo "==> Building Dictify.app"
./scripts/build_app.sh

echo "==> Installing Dictify.app to /Applications"
launchctl bootout "gui/$(id -u)/local.dictify" 2>/dev/null || true
pkill -f '^/Applications/Dictify.app/Contents/MacOS/Dictify' || true
# Version 1.0 leaves its speech server running when it is stopped like this.
pkill -f 'whisper-server .*--host 127.0.0.1 --port 8090$' || true
rm -rf /Applications/Dictify.app
mv dist/Dictify.app /Applications/Dictify.app  # moved, so no second copy keeps the permissions

LAUNCH_AGENT_PATH="$HOME/Library/LaunchAgents/local.dictify.plist"

install_launch_agent() {
  echo "==> Installing launch-at-login"
  LOG_DIR="$HOME/Library/Logs"
  mkdir -p "$LOG_DIR"
  sed -e "s|__LOG_DIR__|$LOG_DIR|" \
    local.dictify.plist.template > "$LAUNCH_AGENT_PATH"
  launchctl bootout "gui/$(id -u)/local.dictify" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$LAUNCH_AGENT_PATH"
}

if [ -f "$LAUNCH_AGENT_PATH" ]; then
  # Already installed from a previous run of this script - refresh it (new
  # code) rather than asking again.
  install_launch_agent
else
  read -rp "Launch Dictify automatically at login? [y/N] " REPLY
  if [[ "$REPLY" =~ ^[Yy]$ ]]; then
    install_launch_agent
  else
    echo "==> Launching Dictify once so you can try it (re-run install.sh later if you want launch-at-login)"
    open /Applications/Dictify.app
  fi
fi

echo "==> Done. Dictify is installed - press ⌃⌥⌘D to start dictating once macOS finishes prompting for permissions."
