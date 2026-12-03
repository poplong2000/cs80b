@echo off
cd /d "%~dp0"
py\python.exe cs80_links.py --set mode=wifi
py\python.exe cs80_links.py --once
pause
