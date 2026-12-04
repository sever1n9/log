@echo off
REM Startet die Web-App (Windows). Beim ersten Mal wird eine venv angelegt.
cd /d "%~dp0"
where ffmpeg >nul 2>nul || (echo ffmpeg fehlt - installieren mit: winget install Gyan.FFmpeg & exit /b 1)
if not exist .venv (python -m venv .venv)
.venv\Scripts\python -m pip install -q --disable-pip-version-check -r requirements.txt
.venv\Scripts\python -m slog3grade serve %*
