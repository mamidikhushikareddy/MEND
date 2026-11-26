@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Run START_WORKBENCH.cmd once to install the project, then close the server with Ctrl+C.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m pytest -q
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m ruff check .
if errorlevel 1 goto failed
".venv\Scripts\python.exe" validation\run_acceptance.py
if errorlevel 1 goto failed
echo Validation completed. See reports\repair_acceptance.json.
pause
exit /b 0
:failed
echo Validation failed. Copy the error above.
pause
exit /b 1
