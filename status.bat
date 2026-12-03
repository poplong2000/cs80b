@echo off
cd /d "%~dp0"
set PY=%~dp0py\pythonw.exe
if not exist "%PY%" set PY=pythonw
"%PY%" "%~dp0auto_extend.py" --status
pause
