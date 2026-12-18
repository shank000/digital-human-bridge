@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
if not exist ".venv\Scripts\python.exe" (
    echo [dhbridge] Creating local virtual environment...
    where py >nul 2>nul
    if not errorlevel 1 (
        py -3 -m venv .venv
    ) else (
        python -m venv .venv
    )
    if errorlevel 1 goto :fail
)
".venv\Scripts\python.exe" -c "import dhbridge, websockets" >nul 2>&1
if errorlevel 1 (
    echo [dhbridge] Installing the bridge package...
    ".venv\Scripts\python.exe" -m pip install -e .
    if errorlevel 1 goto :fail
)
if not exist "dhbridge.toml" copy /Y "config.example.toml" "dhbridge.toml" >nul
echo [dhbridge] Checking the brain and the UE body...
".venv\Scripts\python.exe" -m dhbridge doctor
if errorlevel 1 goto :fail
echo [dhbridge] Starting live bridge. Press Ctrl+C to stop. Use stop_bridge.bat before quitting.
".venv\Scripts\python.exe" -m dhbridge run
if errorlevel 1 goto :fail
exit /b 0
:fail
echo.
echo [dhbridge] Bridge did not start. Check README.md and docs\ue-setup.md.
pause
exit /b 1
