@echo off
rem CS80 portable display: install logon autostart and start watching now.
cd /d "%~dp0"
set PY=%~dp0py\pythonw.exe
if not exist "%PY%" set PY=pythonw
"%PY%" "%~dp0auto_extend.py" --install
start "" /min "%PY%" "%~dp0auto_extend.py" --daemon
echo.
echo CS80 portable display + audio channel is running. Plug in CS80 and wait a few seconds.
echo For sound: run install-audio-driver.bat once, then select "CABLE Input" as output device.
echo Status: "%PY%" "%~dp0auto_extend.py" --status
echo Stop  : "%PY%" "%~dp0auto_extend.py" --quit
echo.
pause
