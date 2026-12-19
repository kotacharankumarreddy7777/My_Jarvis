@echo off
REM Optional: build a standalone JARVIS.exe (one-folder). Untested on my side; read README "Build an .exe".
cd /d "%~dp0"
call .venv\Scripts\python.exe -m pip install pyinstaller
call .venv\Scripts\python.exe -m PyInstaller --noconfirm --windowed --name JARVIS --collect-all edge_tts --collect-all pygame run.py
echo Built: dist\JARVIS\JARVIS.exe   (copy your .env next to JARVIS.exe)
pause
