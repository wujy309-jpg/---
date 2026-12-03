@echo off
rem One-click start on Windows. Needs only Python 3.9+ on PATH.
rem macOS / Linux: ./start.sh
setlocal
cd /d "%~dp0"
if "%PORT%"=="" set PORT=8430
if "%JB_DAY%"=="" set JB_DAY=2026-12-13
echo.
echo   JieBan v2  /  demo date %JB_DAY%
echo   entry:    http://127.0.0.1:%PORT%/
echo   console:  http://127.0.0.1:%PORT%/console/?t=console   (reset when needed)
echo   close this window to stop the server.
echo.
python server\app.py
if errorlevel 1 (
  echo.
  echo Failed to start. Check: python --version
  pause
)
