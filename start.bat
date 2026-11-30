@echo off
rem ============================================================================
rem  Zhifou local dev launcher (Windows wrapper).
rem
rem  Usage:
rem      Double-click this file, or run:  start.bat [options]
rem      Options are passed through to start.py (try: start.bat --check-only).
rem
rem  This file stays pure ASCII on purpose: cmd.exe reads .bat in the OEM code
rem  page (GBK on Chinese Windows), so non-ASCII text here shows up as garbage.
rem  All Chinese output comes from start.py, which forces UTF-8.
rem ============================================================================
chcp 65001 >nul
setlocal
cd /d "%~dp0"

rem --- Prefer the pinned Python 3.12 used by this project (see deploy/README) --
set "PY="
set "ZF_PY=C:\Users\Administrator\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
if exist "%ZF_PY%" set PY="%ZF_PY%"

rem --- Fallback: any python on PATH. start.py itself re-picks the right one ---
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY (
  where py >nul 2>nul && set "PY=py -3"
)
if not defined PY (
  echo.
  echo [FAIL] Python not found.
  echo   1. Install Python 3.12: https://www.python.org/downloads/
  echo   2. Or set ZF_PYTHON to the full path of python.exe
  echo.
  pause
  exit /b 3
)

%PY% "%~dp0start.py" %*
set "RC=%ERRORLEVEL%"

if not "%RC%"=="0" (
  echo.
  echo [FAIL] start.py exited with code %RC%. See the message above.
  echo        Tip: run  start.bat --check-only  to inspect the environment only.
  echo.
  pause
)
exit /b %RC%
