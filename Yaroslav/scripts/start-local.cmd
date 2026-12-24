@echo off
cd /d "%~dp0.."
start "" "%~dp0..\.venv\Scripts\pythonw.exe" -m app.serve
echo VASYA started in background at http://127.0.0.1:8000
