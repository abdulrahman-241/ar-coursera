@echo off
chcp 65001 >nul
REM ═══════════════════════════════════════════════════════════════
REM  coursera-dl — Windows Installer
REM ═══════════════════════════════════════════════════════════════
setlocal enabledelayedexpansion

echo.
echo   ╔══════════════════════════════════════════╗
echo   ║   coursera-dl — Installer for Windows    ║
echo   ╚══════════════════════════════════════════╝
echo.

set "SCRIPT_DIR=%~dp0"
set "VENV_DIR=%SCRIPT_DIR%.venv"

REM ── 1. Check Python 3.10+ ──────────────────────────────────────

set "PYTHON="

for %%P in (python python3 py) do (
    if not defined PYTHON (
        %%~P -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
        if !errorlevel! equ 0 (
            set "PYTHON=%%~P"
        )
    )
)

if not defined PYTHON (
    echo   ERROR: Python 3.10+ is required but not found.
    echo.
    echo   Download Python from: https://www.python.org/downloads/
    echo   IMPORTANT: Check "Add Python to PATH" during installation!
    echo.
    pause
    exit /b 1
)

for /f "tokens=*" %%i in ('!PYTHON! --version 2^>^&1') do set "PY_FULL_VER=%%i"
echo   [OK] Found Python: !PY_FULL_VER!

REM ── 2. Create virtual environment ──────────────────────────────

if not exist "%VENV_DIR%\Scripts\python.exe" (
    echo   --^> Creating virtual environment...
    !PYTHON! -m venv "%VENV_DIR%"
    if !errorlevel! neq 0 (
        echo   ERROR: Failed to create virtual environment.
        echo   Try: !PYTHON! -m pip install virtualenv
        pause
        exit /b 1
    )
)
echo   [OK] Virtual environment ready

REM ── 3. Install Python dependencies ─────────────────────────────

echo   --^> Installing Python dependencies...
"%VENV_DIR%\Scripts\python.exe" -m pip install --upgrade pip --quiet
"%VENV_DIR%\Scripts\python.exe" -m pip install requests rich yt-dlp --quiet
if !errorlevel! neq 0 (
    echo   ERROR: Failed to install dependencies. Check your internet connection.
    pause
    exit /b 1
)
echo   [OK] Dependencies installed (requests, rich, yt-dlp)

REM ── 4. Create portable launcher batch file ─────────────────────

(
echo @echo off
echo chcp 65001 ^>nul
echo setlocal
echo set "PYTHONUTF8=1"
echo set "SCRIPT_DIR=%%~dp0"
echo if exist "%%SCRIPT_DIR%%.venv\Scripts\python.exe" ^(
echo     "%%SCRIPT_DIR%%.venv\Scripts\python.exe" "%%SCRIPT_DIR%%coursera-dl.py" %%*
echo ^) else ^(
echo     python "%%SCRIPT_DIR%%coursera-dl.py" %%*
echo ^)
) > "%SCRIPT_DIR%coursera-dl.bat"

echo   [OK] Created launcher: coursera-dl.bat

REM ── 5. Done ────────────────────────────────────────────────────

echo.
echo   ════════════════════════════════════════════════════════════
echo     Installation complete!
echo   ════════════════════════════════════════════════════════════
echo.
echo   Usage:
echo     coursera-dl.bat                                (interactive mode)
echo     coursera-dl.bat --cauth "YOUR_CAUTH" --list    (CLI mode)
echo     coursera-dl.bat --cookies cookies.txt --all    (CLI mode)
echo.
echo   How to get your CAUTH cookie:
echo     1. Log into https://www.coursera.org in your browser
echo     2. Press F12 -^> Application -^> Cookies -^> coursera.org
echo     3. Copy the value of the 'CAUTH' cookie
echo.

pause
