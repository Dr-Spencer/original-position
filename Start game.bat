@echo off
cd /d "%~dp0"
start "" http://localhost:8000/host
python server.py
pause
