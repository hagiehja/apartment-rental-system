@echo off
setlocal
cd /d "%~dp0"
python -X utf8 -m prism serve --open
if errorlevel 1 pause
