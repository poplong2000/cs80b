@echo off
cd /d "%~dp0"
py\python.exe cs80_links.py --set mode=sim
py\python.exe cs80_links.py --once
pause
