@echo off
cd /d "%~dp0"
py -m uvicorn aegis.api:app --host 127.0.0.1 --port 8000
pause
