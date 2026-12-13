@echo off
setlocal
cd /d "%~dp0"
set "PYTHON=py"
if exist ".venv\Scripts\python.exe" set "PYTHON=.venv\Scripts\python.exe"
"%PYTHON%" -m uvicorn aegis.api:app --host 127.0.0.1 --port 8000 --no-proxy-headers
pause
