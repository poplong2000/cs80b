@echo off
cd /d "%~dp0"
start "" /min py\pythonw.exe cs80_links.py --daemon
