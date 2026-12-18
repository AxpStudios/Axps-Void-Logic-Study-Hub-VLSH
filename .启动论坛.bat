@echo off
REM ============================================================
REM  VLSH launcher
REM
REM  Only job: find a Python interpreter, then hand off to launch.py.
REM  Keep this file pure ASCII -- Chinese characters in a .bat can
REM  turn into mojibake, or make cmd choke on quoted echo text.
REM ============================================================
chcp 65001 >nul
title VLSH - port 8921
cd /d "%~dp0"

set "PY="

REM 1. Explicit override from the environment (optional)
if defined DSH_PYTHON if exist "%DSH_PYTHON%" (
    set "PY=%DSH_PYTHON%"
)

REM 2. A virtual environment shipped next to this script
if not defined PY if exist "%~dp0.venv\Scripts\python.exe" (
    set "PY=%~dp0.venv\Scripts\python.exe"
)

REM 3. Whatever is on PATH
if not defined PY (
    where python.exe >nul 2>nul && set "PY=python.exe"
)

REM 4. The Windows py launcher
if not defined PY (
    where py.exe >nul 2>nul && set "PY=py.exe"
)

if not defined PY (
    echo.
    echo  [ERROR] Python not found.
    echo          Install Python 3.9 or newer and make sure it is on PATH.
    echo          https://www.python.org/downloads/
    echo.
    pause
    exit /b 1
)

echo.
echo  Using Python: %PY%
REM Hand off to .start.py so the system / Python / file / port self-check
REM runs first. Calling launch.py directly skipped that (it lives in .start.py).
"%PY%" "%~dp0.start.py"

echo.
pause
