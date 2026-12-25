@echo off
:: Rushes GUI launcher — opens the footage/output folder picker.
:: Uses the project's Python 3.13 venv; does not affect other projects.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Project venv not found. Run: py -3.13 -m venv .venv
    echo Then: .venv\Scripts\python.exe -m pip install moviepy
    pause
    exit /b 1
)
".venv\Scripts\python.exe" run_gui.py
