@echo off
rem CS80 portable display: one-time driver setup (needs admin).
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process powershell -Verb RunAs -ArgumentList @('-NoProfile','-ExecutionPolicy','Bypass','-File','%~dp0install_helper.ps1','-Root','%~dp0') -Wait"
echo.
pause
