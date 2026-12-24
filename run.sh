#!/usr/bin/env bash
# Run Cleared locally at http://127.0.0.1:8000
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

VENV=".venv"
STAMP="$VENV/.requirements.installed"

supported() {
  "$1" -c 'import sys; sys.exit(not ((3, 11) <= sys.version_info[:2] <= (3, 14)))' >/dev/null 2>&1
}

if [ -e "$VENV" ]; then
  if ! supported "$VENV/bin/python"; then
    echo "error: $VENV is broken or not Python 3.11-3.14; remove it and rerun." >&2
    exit 1
  fi
else
  PYTHON_BIN=""
  for candidate in ${PYTHON:+"$PYTHON"} python3.14 python3.13 python3.12 python3.11 python3; do
    if supported "$candidate"; then
      PYTHON_BIN="$candidate"
      break
    fi
  done
  if [ -z "$PYTHON_BIN" ]; then
    echo "error: Python 3.11-3.14 is required (set PYTHON=/path/to/python)." >&2
    exit 1
  fi
  "$PYTHON_BIN" -m venv "$VENV"
fi

if ! cmp -s requirements.txt "$STAMP"; then
  "$VENV/bin/python" -m pip install --disable-pip-version-check -r requirements.txt
  cp requirements.txt "$STAMP"
fi

exec "$VENV/bin/python" -m uvicorn app.main:app --host 127.0.0.1 --port 8000
