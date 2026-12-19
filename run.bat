@echo off
REM Starts JARVIS without leaving a terminal window open. Make a desktop shortcut to this file.
cd /d "%~dp0"
start "" ".venv\Scripts\pythonw.exe" run.py
