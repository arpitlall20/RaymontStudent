#!/usr/bin/env bash
# Mac / Linux: first run creates a virtual environment and installs dependencies.
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  python3 -m venv .venv && ./.venv/bin/pip install -q -r requirements.txt
fi
./.venv/bin/python app.py
