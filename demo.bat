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
".venv\Scripts\python.exe" -c "import dhbridge, websockets, pytest" >nul 2>&1
if errorlevel 1 (
    echo [dhbridge] Installing the bridge package and dev dependencies...
    ".venv\Scripts\python.exe" -m pip install -e ".[dev]"
    if errorlevel 1 goto :fail
)
".venv\Scripts\python.exe" -m dhbridge demo
if errorlevel 1 goto :fail
exit /b 0
:fail
echo.
echo [dhbridge] Setup or demo failed. See the message above and README.md.
pause
exit /b 1
