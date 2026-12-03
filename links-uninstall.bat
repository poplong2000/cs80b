@echo off
cd /d "%~dp0"
net session >nul 2>&1
if %errorlevel% neq 0 (
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
py\python.exe cs80_links.py --uninstall-task
echo.
echo 已卸载链路协同守护。
pause
