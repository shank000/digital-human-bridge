@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
if not exist ".venv\Scripts\python.exe" (
    echo [dhbridge] No local virtual environment found. Nothing to stop.
    exit /b 1
)
".venv\Scripts\python.exe" -m dhbridge stop
if errorlevel 1 pause
