@echo off
cd /d "%~dp0"
net session >nul 2>&1
if %errorlevel% neq 0 (
  echo 正在请求管理员权限...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
py\python.exe cs80_links.py --install-task
echo.
echo 完成。守护已以最高权限在后台运行，登录时自动启动。
pause
