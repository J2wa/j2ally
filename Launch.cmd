@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
    echo Run Setup.cmd first.
    pause
    exit /b 1
)
start "ACES Ally" ".venv\Scripts\pythonw.exe" "%~dp0main.py"
