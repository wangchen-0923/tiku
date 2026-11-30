@echo off
rem ============================================================
rem  One-click HTTPS tunnel for phone testing (card capture).
rem  Double-click this file, keep the window open.
rem  The script prints the https URL and runs 3 self-checks.
rem  Ctrl+C stops the tunnel.
rem ============================================================
setlocal
cd /d "%~dp0.."

set "PYEXE=C:\Users\Administrator\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
if exist "%PYEXE%" goto run

where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] python not found. Edit PYEXE in this file.
  pause
  exit /b 1
)
set "PYEXE=python"

:run
"%PYEXE%" scripts\start_tunnel.py %*

rem keep the window open so the URL stays readable after exit
echo.
pause
