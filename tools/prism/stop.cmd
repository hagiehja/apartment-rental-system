@echo off
setlocal
cd /d "%~dp0"
python -X utf8 -m prism stop
if errorlevel 1 pause
