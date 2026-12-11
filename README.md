# YouTubeGrabber

Friendly local web app to download YouTube videos & playlists as **MP4 (best quality)** or **MP3**, built on [yt-dlp](https://github.com/yt-dlp/yt-dlp) + FastAPI.

> ⚠️ For personal offline use with content you have the right to download (own uploads, Creative Commons, etc.). Not for piracy or DRM-protected platforms (Netflix etc. are not and cannot be supported).

## Features

- 🎬 Video (MP4) / 🎵 Audio (MP3) modes
- 📁 Per-download output folder (absolute path) or `--out` default
- 🕰 Download queue (1 concurrent, FIFO auto-advance, "Start now" to jump the line)
- ⏸/▶ Pause & Resume (continues `.part` files)
- 🛑 Stop & delete partial files
- 🗑 Remove finished/stopped jobs from the list
- 🚫 Duplicate detection (URL normalized by video/playlist ID)
- 💥 Crash recovery — job state persisted to `jobs.json`, interrupted jobs resumable
- 📊 Live progress: percent, speed, ETA, `[song 12/46]` playlist counter
- 🚿 Playlist limit (e.g. 20) to tame 400+-song radio mixes
- 🧯 Rate-limit protection — 20s between jobs, 10s between playlist items, 1s between requests, auto 30-min backoff on HTTP 429
- 📑 Tabs: All / Downloading / Queued / Completed with live counts
- 🐧 Linux one-click launcher
- 🐳 Dockerfile + compose for containerized runs

## Quick start (bare Python 3.12+)

Double-click **`start.bat`** (or run it from a terminal). It finds Python, sets up a
local `.venv` on first run if needed, installs the requirements, warns about missing
`ffmpeg`/`deno`, then opens the UI in your browser.

```powershell
start.bat                          # default: %USERPROFILE%\Downloads\ytgrab, port 8099
start.bat "D:\Videos"              # custom download folder
start.bat "D:\Videos" 8100         # custom folder + port
```

Manual equivalent:

```powershell
py -m pip install -r requirements.txt   # plus ffmpeg + deno on PATH
py ytdl_api.py --out "C:\some\folder" --port 8099
```

Open **http://localhost:8099**

Daemon requirements: **ffmpeg** (merging/MP3), **deno** (JS runtime yt-dlp needs for YouTube).

## Quick start (Linux)

```bash
chmod +x start.sh                    # once, after cloning
./start.sh                           # defaults: ~/Downloads/ytgrab, port 8099
./start.sh /srv/videos               # custom download folder
./start.sh /srv/videos 8100          # custom folder + port
./start.sh --setup                   # only create .venv + install deps
```

It finds `python3`, creates a local `.venv` on first run, installs the
requirements, warns about missing `ffmpeg`/`deno`, opens the UI in your browser
(graphical sessions only) and starts the server. On a headless box set
`YTDL_NO_BROWSER=1` (e.g. `YTDL_NO_BROWSER=1 ./start.sh`).

The server listens on `127.0.0.1` only, so to use the UI from another machine:

```bash
ssh -L 8099:localhost:8099 user@linux-box   # then open http://localhost:8099
```

### Rate-limit safety

YouTube rate limits (HTTP 429) kick in when downloads run back-to-back. The app
waits **20s between queued downloads**, **10s between playlist items**, and **1s
between network requests** by default. Tune or disable them with `--delay`,
`--item-sleep`, `--request-sleep` (seconds, `0` = off):

```powershell
py ytdl_api.py --delay 60 --item-sleep 20    # extra cautious
py ytdl_api.py --delay 0 --item-sleep 0      # no pauses
```

The same values can be set for Docker via `YTDL_DELAY`, `YTDL_ITEM_SLEEP`, `YTDL_REQUEST_SLEEP`.

### "Rate-limited" / "Sign in to confirm you're not a bot"

- **Restart the server after changing settings** — a server that was already running
  keeps the old code and flags. Close the `start.bat` window and double-click it again.
- **Wait it out.** "The current session has been rate-limited by YouTube for up to an
  hour" is enforced server-side. The queue now pauses itself for 30 minutes after
  detecting a rate-limit error (`--rate-limit-wait`, 0 = off) instead of failing every
  queued job. Use ▶ Resume to retry a job once the block expires.
- **Use your browser session** for "confirm you're not a bot":

  ```powershell
  py ytdl_api.py --cookies-from-browser edge     # or: chrome, firefox
  py ytdl_api.py --cookies "C:\path\cookies.txt" # exported Netscape cookies
  ```

  Close the browser first if yt-dlp cannot read its cookie database.
- **Avoid pushing 1000+ items.** Auto-generated radio mixes (`list=RD...`) can contain
  1500+ tracks; downloading one end-to-end is the fastest way to get throttled. Set the
  UI's playlist limit (e.g. 50) or use `--item-sleep 20` or more.
- **Keep yt-dlp current:** `py -m pip install -U yt-dlp` (YouTube changes its
  anti-bot checks often).

## Quick start (Docker)

```powershell
docker compose up -d --build
```

Files land in the host folder mounted at `/downloads` (see `docker-compose.yml`).

## API

| Endpoint | Purpose |
|---|---|
| `POST /api/start?url=&mode=video|audio&out_dir=&limit=` | start (409 if duplicate active) |
| `POST /api/pause/{id}` / `POST /api/resume/{id}` | pause / resume |
| `POST /api/stop/{id}?delete=true` | cancel + delete partials |
| `POST /api/remove/{id}` | remove non-running job from list |
| `GET /api/status` | all jobs |

## Project layout

```
ytdl_api.py        FastAPI server + queue + subprocess manager
ui.html            single-page UI (dark theme)
start.bat          Windows one-click launcher (deps bootstrap + browser)
start.sh           Linux one-click launcher (deps bootstrap + browser)
Dockerfile         python:3.12-slim + ffmpeg + deno
docker-compose.yml mount + restart policy
jobs.json          (runtime) persisted job state
```
