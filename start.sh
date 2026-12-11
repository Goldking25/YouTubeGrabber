#!/usr/bin/env bash
# ============================================================
#  YouTubeGrabber launcher for Linux
#
#  Usage:
#    ./start.sh                     (defaults: ~/Downloads/ytgrab, port 8099)
#    ./start.sh /srv/videos         (custom download folder)
#    ./start.sh /srv/videos 8100    (custom folder + port)
#    ./start.sh --setup             (create .venv + install deps, then exit)
#
#  First run: if the Python dependencies are missing, a local .venv
#  is created and requirements.txt is installed automatically.
#
#  Optional environment variables:
#    YTDL_OUT, YTDL_PORT            same as the positional arguments
#    YTDL_NO_BROWSER=1              don't try to open a browser (headless)
#    YTDL_DELAY, YTDL_ITEM_SLEEP,
#    YTDL_REQUEST_SLEEP,
#    YTDL_RATE_LIMIT_WAIT           rate-limit tuning (seconds)
#    YTDL_COOKIES_FROM_BROWSER=firefox
#    YTDL_COOKIES=/path/cookies.txt
#
#  The server listens on 127.0.0.1 only. From another machine, tunnel it:
#    ssh -L 8099:localhost:8099 user@linux-box
# ============================================================
set -eu

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
cd "$SCRIPT_DIR"

usage() {
    sed -n '2,25p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

SETUP_ONLY=0
if [ "${1:-}" = "--setup" ]; then
    SETUP_ONLY=1
    shift
elif [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
    usage
    exit 0
fi

OUT="${1:-${YTDL_OUT:-$HOME/Downloads/ytgrab}}"
PORT="${2:-${YTDL_PORT:-8099}}"

case "$PORT" in
    ''|*[!0-9]*)
        echo "[ERROR] Port must be a number, got: $PORT" >&2
        exit 2
        ;;
esac

# ---- find a Python 3.10+ interpreter ----
PY=""
for candidate in python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 \
        && "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
        PY="$candidate"
        break
    fi
done
if [ -z "$PY" ]; then
    echo "[ERROR] Python 3.10+ was not found." >&2
    echo "        Debian/Ubuntu:  sudo apt install python3 python3-venv" >&2
    echo "        Fedora:         sudo dnf install python3" >&2
    echo "        Arch:           sudo pacman -S python" >&2
    exit 1
fi

# ---- create the local virtualenv on first run ----
VPY="$SCRIPT_DIR/.venv/bin/python"
if [ ! -x "$VPY" ]; then
    echo "[setup] Creating local virtualenv (.venv)..."
    if ! "$PY" -m venv .venv; then
        echo "[ERROR] Could not create a virtualenv." >&2
        echo "        On Debian/Ubuntu install it with: sudo apt install python3-venv" >&2
        exit 1
    fi
fi

# ---- install/refresh dependencies if anything is missing ----
if ! "$VPY" -c 'import fastapi, uvicorn, yt_dlp' >/dev/null 2>&1; then
    echo "[setup] Python dependencies missing - installing (first run only)..."
    "$VPY" -m pip install --upgrade pip
    "$VPY" -m pip install -r requirements.txt
fi

if [ "$SETUP_ONLY" -eq 1 ]; then
    echo "[setup] Environment ready: $VPY"
    exit 0
fi

# ---- runtime tool warnings ----
command -v ffmpeg >/dev/null 2>&1 \
    || echo "[warn] ffmpeg not found on PATH - MP4 merging and MP3 conversion will fail." >&2
command -v deno >/dev/null 2>&1 \
    || echo "[warn] deno not found on PATH - YouTube downloads may stall (yt-dlp needs a JS runtime)." >&2

echo
echo "  YouTubeGrabber  ->  http://localhost:$PORT"
echo "  Download folder: $OUT"
echo "  Starting server... (Ctrl+C to stop)"
echo

# ---- open the UI if we are on a graphical session ----
if [ -z "${YTDL_NO_BROWSER:-}" ] \
    && { [ -n "${DISPLAY:-}" ] || [ -n "${WAYLAND_DISPLAY:-}" ]; } \
    && command -v xdg-open >/dev/null 2>&1; then
    ( sleep 2; xdg-open "http://localhost:$PORT" >/dev/null 2>&1 || true ) &
fi

exec "$VPY" ytdl_api.py --out "$OUT" --port "$PORT"
