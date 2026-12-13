@echo off
rem Start (or restart) the karaoke server from any folder; "karaoke stop" only stops it.
rem The work is in app\cli.py, the same as scripts/karaoke on macOS and Linux.
setlocal
set "REPO=%~dp0.."
if not exist "%REPO%\.venv\Scripts\python.exe" (
  echo karaoke: "%REPO%\.venv\Scripts\python.exe" not found. Run install.ps1 again. 1>&2
  exit /b 1
)
cd /d "%REPO%"
"%REPO%\.venv\Scripts\python.exe" -m app.cli %*
exit /b %ERRORLEVEL%
