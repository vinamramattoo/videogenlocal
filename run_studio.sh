#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

# Find Python >= 3.11
PYTHON_BIN=""
for candidate in python3.12 python3.11 python3; do
  if command -v "$candidate" >/dev/null 2>&1; then
    if "$candidate" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" 2>/dev/null; then
      PYTHON_BIN="$(command -v "$candidate")"
      break
    fi
  fi
done

if [ -z "$PYTHON_BIN" ]; then
  echo "Error: Python 3.11 or newer is required."
  echo "Install Python 3.11+ (e.g., via python.org, brew, pyenv, or apt) and re-run."
  exit 1
fi

if ! command -v ffmpeg >/dev/null 2>&1 || ! command -v ffprobe >/dev/null 2>&1; then
  echo "Warning: ffmpeg/ffprobe not found on PATH. Video processing and mic conversion need ffmpeg."
fi

VENV_DIR="$ROOT_DIR/.venv"
if [ ! -d "$VENV_DIR" ]; then
  echo "Creating virtual environment in $VENV_DIR using $PYTHON_BIN..."
  "$PYTHON_BIN" -m venv "$VENV_DIR"
fi

VENV_PY="$VENV_DIR/bin/python"
DEPS_MARKER="$VENV_DIR/.deps_installed"

if [ ! -f "$DEPS_MARKER" ]; then
  echo "Installing dependencies..."
  "$VENV_PY" -m pip install --upgrade pip -q
  "$VENV_PY" -m pip install -q python-dotenv requests
  if [ -f "$ROOT_DIR/engine/requirements.txt" ]; then
    "$VENV_PY" -m pip install -q -r "$ROOT_DIR/engine/requirements.txt"
  fi
  if [ -f "$ROOT_DIR/engine/pyproject.toml" ]; then
    "$VENV_PY" -m pip install -q --no-deps -e "$ROOT_DIR/engine"
  fi
  touch "$DEPS_MARKER"
fi

echo "Launching VideoGen Studio..."
exec "$VENV_PY" -m streamlit run "$ROOT_DIR/studio_app.py"
