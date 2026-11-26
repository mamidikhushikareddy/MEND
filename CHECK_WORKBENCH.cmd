@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
 echo Run START_WORKBENCH.cmd first.
 pause
 exit /b 1
)
".venv\Scripts\python.exe" launch_workbench.py --check
pause
