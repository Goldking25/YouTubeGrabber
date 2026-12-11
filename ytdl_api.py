"""
YouTubeGrabber - friendly YouTube downloader (audio + video) with a local web UI.

Features:
  - Video (MP4 best quality) or Audio (MP3) downloads
  - Per-download output folder selection
  - Pause / Resume downloads (yt-dlp continues .part files)
  - Crash recovery: job state persisted to jobs.json; interrupted jobs can be
    resumed after unexpected termination
  - Live progress (percent, speed, ETA)

Usage:
    py ytdl_api.py --out "C:\\Users\\manig\\Downloads\\ytgrab" [--port 8099]

Only use for content you have the right to download. Not for piracy.
"""

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse

app = FastAPI(title="YouTubeGrabber")

STATE_FILE = Path(os.environ.get("YTDL_STATE", str(Path(__file__).with_name("jobs.json"))))
DEFAULT_OUT = Path.home() / "Downloads" / "ytgrab"
OUTPUT_DIR = DEFAULT_OUT

MAX_CONCURRENT = 1  # how many downloads run at once; the rest wait in queue

# YouTube throttles/429s clients that download too fast. Wait this many seconds
# after a download ends before starting the next queued one, sleep between
# items inside a playlist (yt-dlp --sleep-interval) and between network
# requests during extraction (yt-dlp --sleep-requests).
JOB_DELAY = 20
ITEM_SLEEP = 10
REQUEST_SLEEP = 1
RATE_LIMIT_WAIT = 30 * 60  # pause the whole queue this long after a 429
COOKIES_FROM_BROWSER = ""  # e.g. "chrome", "edge", "firefox:default-release"
COOKIES_FILE = ""          # path to a Netscape cookies.txt
COOLDOWN_UNTIL = 0.0
DISPATCH_TIMER: threading.Timer | None = None

RATE_LIMIT_HINTS = ("rate-limited", "not a bot", "http error 429", "too many requests")

JOBS: dict[str, dict] = {}
PROCS: dict[str, subprocess.Popen] = {}
LOCK = threading.Lock()

# Windows-only flag to hide child console windows; None elsewhere (Linux/macOS)
PROC_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

PCT_RE = re.compile(r"(\d+(?:\.\d+)?)%")


def save_jobs():
    with LOCK:
        STATE_FILE.write_text(json.dumps(JOBS, indent=1), encoding="utf-8")


def load_jobs():
    if not STATE_FILE.exists():
        return
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return
    for jid, j in data.items():
        if j.get("status") in ("downloading", "merging"):
            j["status"] = "interrupted"
        j["percent"] = j.get("percent", 0)
        JOBS[jid] = j


def build_cmd(url: str, mode: str, outdir: Path, limit: int = 0) -> list[str]:
    cmd = [sys.executable, "-m", "yt_dlp", "--newline", "--progress",
           "-o", str(outdir / "%(title)s.%(ext)s"), "--windows-filenames",
           "--trim-filenames", "180", "--no-restrict-filenames"]
    if ITEM_SLEEP > 0:
        # sleep between playlist items to avoid YouTube rate limiting (HTTP 429)
        cmd += ["--sleep-interval", str(ITEM_SLEEP)]
    if REQUEST_SLEEP > 0:
        # also pace metadata/API requests during extraction
        cmd += ["--sleep-requests", str(REQUEST_SLEEP)]
    if COOKIES_FROM_BROWSER:
        cmd += ["--cookies-from-browser", COOKIES_FROM_BROWSER]
    if COOKIES_FILE:
        cmd += ["--cookies", COOKIES_FILE]
    if mode == "audio":
        cmd += ["-x", "--audio-format", "mp3", "--audio-quality", "192"]
    else:
        cmd += ["-f", "bestvideo*+bestaudio/best", "--merge-output-format", "mp4"]
    if limit and limit > 0:
        cmd += ["--playlist-items", f"1:{int(limit)}"]
    cmd += [url]
    return cmd


def is_rate_limited(msg: str) -> bool:
    m = (msg or "").lower()
    return any(hint in m for hint in RATE_LIMIT_HINTS)


def monitor(job_id: str, proc: subprocess.Popen, outdir: Path):
    j = JOBS[job_id]
    merging = False
    last_error = ""
    rate_limited = False
    for raw in proc.stdout:
        line = raw.decode("utf-8", "replace").strip()
        if line.startswith("ERROR") or line.startswith("WARNING"):
            if line.startswith("ERROR"):
                last_error = line
        m = PCT_RE.search(line)
        if m and ("download" in line.lower() or "%" in line):
            with LOCK:
                j["percent"] = float(m.group(1))
                sp = re.search(r"at\s+([\d.]+[KMG]?i?B/s)", line)
                if sp:
                    j["speed"] = sp.group(1)
                et = re.search(r"ETA\s+([\d:]+)", line)
                if et:
                    j["eta"] = et.group(1)
                # after a merger line, new progress = next playlist item started
                if merging and j["status"] == "merging":
                    j["status"] = "downloading"
                    merging = False
        it = re.search(r"Downloading item (\d+) of (\d+)", line)
        if it:
            with LOCK:
                j["item"] = f"{int(it.group(1))}/{int(it.group(2))}"
        if line.startswith("[download] Destination:") or line.startswith("[ExtractAudio] Destination:"):
            with LOCK:
                t = Path(line.split("Destination:", 1)[1].strip().strip('"')).stem
                j["title"] = re.sub(r"\.f\d+$", "", t)
        if line.startswith("[Merger]") or line.startswith("[ExtractAudio]"):
            merging = True
            with LOCK:
                if j["status"] == "downloading":
                    j["status"] = "merging"
    proc.wait()
    with LOCK:
        if j["status"] == "cancelled":
            pass  # stop() owns the status now
        elif j["status"] == "stopping":
            j["status"] = "paused"
        elif proc.returncode == 0:
            j["status"] = "done"
            j["percent"] = 100
        else:
            j["status"] = "error"
            j["error"] = last_error or f"yt-dlp exited with code {proc.returncode}"
            rate_limited = is_rate_limited(j["error"])
    PROCS.pop(job_id, None)
    save_jobs()
    cooldown(RATE_LIMIT_WAIT if rate_limited and RATE_LIMIT_WAIT > 0 else None)
    dispatch()  # start the next queued job, if any


def running_count() -> int:
    return sum(1 for p in PROCS.values() if p.poll() is None)


def cooldown(seconds: int | None = None):
    """Arm the pause that keeps consecutive downloads under YouTube's rate limit.

    Defaults to JOB_DELAY; pass a larger value after a detected 429/bot check."""
    global COOLDOWN_UNTIL
    wait = JOB_DELAY if seconds is None else seconds
    if wait > 0:
        COOLDOWN_UNTIL = time.time() + wait


def dispatch():
    """Move queued jobs into 'downloading' while slots are free (FIFO)."""
    global DISPATCH_TIMER
    with LOCK:
        # any previously scheduled attempt is superseded by this one
        if DISPATCH_TIMER is not None:
            DISPATCH_TIMER.cancel()
            DISPATCH_TIMER = None
        wait = COOLDOWN_UNTIL - time.time()
        if wait > 0:
            # still cooling down after the last download -> retry when it ends
            DISPATCH_TIMER = threading.Timer(wait, dispatch)
            DISPATCH_TIMER.daemon = True
            DISPATCH_TIMER.start()
            return
        while True:
            if running_count() >= MAX_CONCURRENT:
                return
            nxt = None
            for j in sorted(JOBS.values(), key=lambda x: x.get("started", "")):
                if j["status"] == "queued":
                    nxt = j
                    break
            if not nxt:
                return
            # launch INSIDE the lock to guarantee the 1-at-a-time limit
            _start_proc(nxt)


def _start_proc(j: dict):
    """Register and spawn the yt-dlp process for job j. Caller must hold LOCK."""
    job_id = j["id"]
    outdir = Path(j["outdir"])
    outdir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        build_cmd(j["url"], j["mode"], outdir, int(j.get("limit") or 0)),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        creationflags=PROC_FLAGS,
    )
    PROCS[job_id] = proc
    j.update(status="downloading", error=None)
    threading.Thread(target=monitor, args=(job_id, proc, outdir), daemon=True).start()


def launch(job_id: str):
    with LOCK:
        j = JOBS[job_id]
        _start_proc(j)
    save_jobs()


def safe_outdir(raw: str | None) -> Path:
    if raw and raw.strip():
        p = Path(raw.strip()).expanduser().resolve()
        if not p.is_absolute():
            raise HTTPException(400, f"folder must be an absolute path, got: {p}")
        if not p.is_dir():
            raise HTTPException(400, f"folder does not exist: {p}")
        return p
    return OUTPUT_DIR


def job_key(url: str, mode: str) -> str:
    """Normalizes a YouTube URL so re-submits of the same video/playlist match.
    Key = mode | videoId | playlistId"""
    video = re.search(r"[?&]v=([\w-]{6,})", url) or re.search(r"youtu\.be/([\w-]{6,})", url)
    playlist = re.search(r"[?&]list=([\w-]+)", url)
    return f"{mode}|{video.group(1) if video else url.strip().rstrip('/')}|{playlist.group(1) if playlist else ''}"


def find_existing(key: str):
    """Returns (job, kind): same key already active or already downloaded."""
    for j in JOBS.values():
        if j.get("key") != key:
            continue
        if j["status"] in ("downloading", "merging", "stopping", "queued"):
            return j, "active"
        if j["status"] == "done":
            return j, "done"
        # paused / interrupted / error -> safe to start again
    return None, None


# ---------------- API ----------------

@app.get("/", response_class=HTMLResponse)
def index():
    return HTMLResponse(Path(__file__).with_name("ui.html").read_text(encoding="utf-8"))


@app.post("/api/start")
def start(url: str, mode: str = "video", out_dir: str = "", limit: int = 0):
    if mode not in ("audio", "video"):
        raise HTTPException(400, "mode must be audio or video")
    if not url.strip():
        raise HTTPException(400, "url required")
    outdir = safe_outdir(out_dir)
    key = job_key(url, mode)
    existing, kind = find_existing(key)
    if kind == "active":
        raise HTTPException(409, f"This URL is already downloading right now (job {existing['id']}). Resume it or wait.")
    job_id = uuid.uuid4().hex[:8]
    with LOCK:
        JOBS[job_id] = {
            "id": job_id, "url": url.strip(), "mode": mode, "key": key, "outdir": str(outdir),
            "limit": max(0, int(limit or 0)),
            "status": "queued", "percent": 0, "speed": "?", "eta": "?", "error": None,
            "title": url[:60],
            "started": datetime.datetime.now().isoformat(timespec="seconds"),
        }
    dispatch()
    save_jobs()
    return {"id": job_id}


@app.post("/api/resume/{job_id}")
def resume(job_id: str):
    j = JOBS.get(job_id)
    if not j:
        raise HTTPException(404, "unknown job")
    if PROCS.get(job_id):
        raise HTTPException(400, "job already running")
    with LOCK:
        if running_count() >= MAX_CONCURRENT:
            j["status"] = "queued"
            save_jobs()
            return {"ok": True, "queued": True}
        _start_proc(j)
    save_jobs()
    return {"ok": True}


@app.post("/api/pause/{job_id}")
def pause(job_id: str):
    j = JOBS.get(job_id)
    if not j:
        raise HTTPException(404, "unknown job")
    proc = PROCS.get(job_id)
    if not proc:
        raise HTTPException(400, "job not running")
    with LOCK:
        j["status"] = "stopping"
    proc.terminate()  # .part file remains -> resume continues from it
    return {"ok": True}


@app.post("/api/stop/{job_id}")
def stop(job_id: str, delete: bool = True):
    """Cancel the download. Optionally delete partial files (.part/.ytdl)."""
    j = JOBS.get(job_id)
    if not j:
        raise HTTPException(404, "unknown job")
    outdir = Path(j["outdir"])
    proc = PROCS.get(job_id)
    with LOCK:
        # set BEFORE kill so the monitor thread won't overwrite it with "paused"
        j["status"] = "cancelled"
    if proc:
        proc.kill()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        cooldown()
    deleted = 0
    if delete and outdir.is_dir():
        for p in list(outdir.glob("*.part")) + list(outdir.glob("*.ytdl")) + list(outdir.glob("*.tmp")):
            try:
                p.unlink()
                deleted += 1
            except OSError:
                pass
    save_jobs()
    dispatch()
    return {"ok": True, "deleted_partials": deleted}


@app.post("/api/remove/{job_id}")
def remove(job_id: str):
    """Remove a job from the list entirely (only if not running)."""
    j = JOBS.get(job_id)
    if not j:
        raise HTTPException(404, "unknown job")
    if PROCS.get(job_id) and PROCS[job_id].poll() is None:
        raise HTTPException(400, "job is running — stop it first, then remove")
    with LOCK:
        JOBS.pop(job_id, None)
        PROCS.pop(job_id, None)
    save_jobs()
    return {"ok": True}


@app.get("/api/status")
def status():
    with LOCK:
        out = {}
        for jid, j in sorted(JOBS.items(), key=lambda kv: kv[1].get("started", ""), reverse=True):
            out[jid] = {k: j.get(k) for k in
                        ("status", "title", "url", "mode", "outdir", "percent", "speed", "eta", "error", "started", "item")}
        return out


def main():
    global OUTPUT_DIR, JOB_DELAY, ITEM_SLEEP, REQUEST_SLEEP, RATE_LIMIT_WAIT
    global COOKIES_FROM_BROWSER, COOKIES_FILE
    parser = argparse.ArgumentParser(description="YouTubeGrabber web UI")
    parser.add_argument("--out", default=str(OUTPUT_DIR), help="default download folder")
    parser.add_argument("--port", type=int, default=8099)
    parser.add_argument("--delay", type=int, default=os.environ.get("YTDL_DELAY", "20"),
                        help="seconds to wait between queued downloads (default 20, 0 = off)")
    parser.add_argument("--item-sleep", type=int, default=os.environ.get("YTDL_ITEM_SLEEP", "10"),
                        help="seconds to wait between playlist items (default 10, 0 = off)")
    parser.add_argument("--request-sleep", type=int, default=os.environ.get("YTDL_REQUEST_SLEEP", "1"),
                        help="seconds between yt-dlp network requests (default 1, 0 = off)")
    parser.add_argument("--rate-limit-wait", type=int, default=os.environ.get("YTDL_RATE_LIMIT_WAIT", "1800"),
                        help="seconds to pause the queue after a rate-limit error (default 1800)")
    parser.add_argument("--cookies-from-browser", default=os.environ.get("YTDL_COOKIES_FROM_BROWSER", ""),
                        help="read cookies from a browser, e.g. edge or chrome or firefox:PROFILE")
    parser.add_argument("--cookies", default=os.environ.get("YTDL_COOKIES", ""),
                        help="path to a Netscape cookies.txt file")
    args = parser.parse_args()
    OUTPUT_DIR = Path(args.out).expanduser().resolve()
    JOB_DELAY = max(0, args.delay)
    ITEM_SLEEP = max(0, args.item_sleep)
    REQUEST_SLEEP = max(0, args.request_sleep)
    RATE_LIMIT_WAIT = max(0, args.rate_limit_wait)
    COOKIES_FROM_BROWSER = args.cookies_from_browser.strip()
    COOKIES_FILE = args.cookies.strip()
    load_jobs()
    dispatch()  # resume any queued jobs from a previous session
    print(f"\n  YouTubeGrabber  ->  default folder: {OUTPUT_DIR}")
    print(f"  Rate limit pause: {JOB_DELAY}s between jobs, {ITEM_SLEEP}s between playlist items, "
          f"{REQUEST_SLEEP}s between requests")
    if COOKIES_FROM_BROWSER:
        print(f"  Cookies: browser '{COOKIES_FROM_BROWSER}'")
    elif COOKIES_FILE:
        print(f"  Cookies: {COOKIES_FILE}")
    else:
        print("  Cookies: none (add --cookies-from-browser edge if YouTube asks you to sign in)")
    print(f"  Open http://localhost:{args.port} in your browser\n")
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
