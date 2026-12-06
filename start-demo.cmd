@echo off
rem One-click demo start (Windows).
rem Seeds demo data first, then starts the server with DEMO_MODE=1.
rem Demo accounts: zhang / lixiulian / xiaozhou   password: jieban2026
rem NOTE: keep this file ASCII-only. Chinese in .cmd breaks under the GBK console;
rem the UTF-8 switch below only fixes what Python prints, not what cmd itself echoes.
rem Usage: start-demo.cmd [port]   (default: first free port in 8430-8449)
setlocal
cd /d "%~dp0"

rem Python writes UTF-8. Without this the seed/start messages arrive as mojibake.
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

set PORT=8430
if not "%1"=="" set PORT=%1
if not "%1"=="" goto :port_ready

rem An old server window may still hold the port. Take the next free one instead of
rem failing; there may be more than one stale listener around.
for /l %%P in (8430,1,8449) do (
  netstat -ano | findstr /r /c:":%%P .*LISTENING" >nul 2>&1
  if errorlevel 1 (
    set PORT=%%P
    goto :port_ready
  )
)
echo.
echo   Ports 8430-8449 are all in use. Close the old server window, then run again.
pause
exit /b 1

:port_ready
set DEMO_MODE=1

echo.
echo   Demo mode:  http://127.0.0.1:%PORT%/
echo   Accounts:   zhang / lixiulian / xiaozhou   password: jieban2026
echo.

python scripts\seed_demo.py
if errorlevel 1 (
  echo.
  echo Failed to seed demo data. Check: python --version
  pause
  exit /b 1
)

python server\app.py
if errorlevel 1 (
  echo.
  echo Server did not start. Port %PORT% might be taken too.
  echo Check: netstat -ano ^| findstr :%PORT%
  pause
)
