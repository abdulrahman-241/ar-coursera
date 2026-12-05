@echo off
chcp 65001 >nul
setlocal
set "PYTHONUTF8=1"
set "SCRIPT_DIR=%~dp0"
if exist "%SCRIPT_DIR%.venv\Scripts\python.exe" (
    "%SCRIPT_DIR%.venv\Scripts\python.exe" "%SCRIPT_DIR%coursera-dl.py" %*
) else (
    python "%SCRIPT_DIR%coursera-dl.py" %*
)
