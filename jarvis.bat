@echo off
REM Launch JARVIS from anywhere. Add this folder to PATH to run `jarvis` in CMD.
cd /d "%~dp0"
call .venv\Scripts\python.exe run.py %*
