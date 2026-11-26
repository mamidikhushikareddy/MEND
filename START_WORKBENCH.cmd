@echo off
setlocal
cd /d "%~dp0"
if not exist ".cache\tmp" mkdir ".cache\tmp"
set "PIP_CACHE_DIR=%CD%\.cache\pip"
set "TEMP=%CD%\.cache\tmp"
set "TMP=%TEMP%"
if not exist ".venv\Scripts\python.exe" (
    python -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)"
    if errorlevel 1 goto missingpython
    python -m venv .venv
    if errorlevel 1 goto failed
)
".venv\Scripts\python.exe" -c "import bfc,duckdb,typer,pytest" >nul 2>nul
if errorlevel 1 (
    ".venv\Scripts\python.exe" -m pip install -e ".[dev]" -c constraints-tested.txt --disable-pip-version-check
    if errorlevel 1 goto failed
)
".venv\Scripts\python.exe" launch_workbench.py --check
if errorlevel 1 goto failed
".venv\Scripts\python.exe" launch_workbench.py --demo --open --port 0
if errorlevel 1 goto failed
exit /b 0
:missingpython
echo Python 3.10 or later is required. Install Python, reopen this window, then run this script again.
pause
exit /b 1
:failed
echo Setup or launch failed. Copy the error above for troubleshooting.
pause
exit /b 1
