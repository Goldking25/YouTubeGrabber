@echo off
rem ============================================================
rem  YouTubeGrabber launcher
rem
rem  Usage:
rem    start.bat                        (defaults: %USERPROFILE%\Downloads\ytgrab, port 8099)
rem    start.bat "D:\Videos"            (custom download folder)
rem    start.bat "D:\Videos" 8100       (custom folder + port)
rem
rem  First run: if Python dependencies are missing, a local .venv
rem  is created and requirements.txt is installed automatically.
rem
rem  Optional tuning (uncomment before launch):
rem    set "YTDL_ITEM_SLEEP=20"              (slower: 20s between playlist items)
rem    set "YTDL_COOKIES_FROM_BROWSER=edge"  (use your logged-in YouTube session)
rem ============================================================
setlocal enableextensions
title YouTubeGrabber
cd /d "%~dp0"

if not "%~1"=="" set "YTDL_OUT=%~1"
if not "%~2"=="" set "YTDL_PORT=%~2"
if not defined YTDL_OUT  set "YTDL_OUT=%USERPROFILE%\Downloads\ytgrab"
if not defined YTDL_PORT set "YTDL_PORT=8099"

rem ---- find a Python interpreter (local venv first) ----
set "PY="
if exist ".venv\Scripts\python.exe" set PY=".venv\Scripts\python.exe"
if defined PY goto :check_deps
where py >nul 2>&1 && set "PY=py -3"
if defined PY goto :check_deps
where python >nul 2>&1 && set "PY=python"
if not defined PY goto :no_python

:check_deps
%PY% -c "import fastapi, uvicorn, yt_dlp" >nul 2>&1
if not errorlevel 1 goto :deps_ok

echo [setup] Python dependencies missing - installing (first run only)...
if exist ".venv\Scripts\python.exe" goto :install
%PY% -m venv .venv
if errorlevel 1 goto :fail
set PY=".venv\Scripts\python.exe"
:install
%PY% -m pip install --upgrade pip
%PY% -m pip install -r requirements.txt
if errorlevel 1 goto :fail

:deps_ok
where ffmpeg >nul 2>&1 || echo [warn] ffmpeg not found on PATH - MP4 merging and MP3 conversion will fail.
where deno   >nul 2>&1 || echo [warn] deno not found on PATH - YouTube downloads may stall (yt-dlp needs a JS runtime).

echo.
echo   YouTubeGrabber  -^>  http://localhost:%YTDL_PORT%
echo   Download folder: %YTDL_OUT%
echo   Starting server... (close this window or press Ctrl+C to stop)
echo.

if defined YTDL_NO_BROWSER goto :launch
start "" /b powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 2; Start-Process 'http://localhost:%YTDL_PORT%'"

:launch
%PY% ytdl_api.py --out "%YTDL_OUT%" --port %YTDL_PORT%
set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" (
    echo Server exited with code %RC%.
    pause
)
exit /b %RC%

:no_python
echo [ERROR] Python 3 was not found.
echo         Install it from https://www.python.org/downloads/ and tick
echo         "Add python.exe to PATH", then run this file again.
pause
exit /b 1

:fail
echo.
echo [ERROR] Setup failed. Check the messages above, then try again.
pause
exit /b 1
