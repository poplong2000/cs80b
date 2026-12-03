@echo off
rem CS80 portable display: stop streaming and the watcher.
cd /d "%~dp0"
set PY=%~dp0py\pythonw.exe
if not exist "%PY%" set PY=pythonw
"%PY%" "%~dp0auto_extend.py" --quit
echo Stopped. CS80 falls back to the waiting page in about 5 seconds.
pause
