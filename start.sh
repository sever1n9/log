#!/usr/bin/env bash
# Startet die Web-App (macOS / Linux). Beim ersten Mal wird eine venv angelegt.
set -euo pipefail
cd "$(dirname "$0")"
command -v ffmpeg >/dev/null || { echo "ffmpeg fehlt – macOS: brew install ffmpeg | Linux: sudo apt install ffmpeg"; exit 1; }
PY=$(command -v python3 || command -v python)
[ -d .venv ] || "$PY" -m venv .venv
.venv/bin/python -m pip install -q --disable-pip-version-check -r requirements.txt
exec .venv/bin/python -m slog3grade serve "$@"
