@echo off
cd /d "%~dp0"
py setup_and_bench.py --profile standard --launch
pause
