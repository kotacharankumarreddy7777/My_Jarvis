@echo off
REM One-time setup: creates the virtual environment and installs everything.
cd /d "%~dp0"
where python >nul 2>nul || (echo Python 3.12 was not found. Install it from python.org and tick "Add to PATH". & pause & exit /b 1)
if not exist .venv python -m venv .venv
call .venv\Scripts\python.exe -m pip install --upgrade pip
call .venv\Scripts\python.exe -m pip install -r requirements.txt
if not exist .env copy .env.example .env >nul
echo.
echo Setup finished. Now open .env in Notepad and paste your API keys, then run:  .venv\Scripts\python.exe run.py --check
pause
