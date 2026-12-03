@echo off
chcp 65001 >nul
title 安装 CS80 虚拟声卡（VB-CABLE）
net session >nul 2>&1
if %errorlevel% neq 0 (
  echo 需要管理员权限，正在提权...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
echo 正在静默安装 VB-CABLE 虚拟声卡...
"%~dp0drivers\vb-cable\VBCABLE_Setup_x64.exe" -i -h
echo.
echo 安装程序已返回。请检查 Windows 声音设置里是否出现：
echo   输出：CABLE Input (VB-Audio Virtual Cable)
echo   输入：CABLE Output (VB-Audio Virtual Cable)
echo 若没有，请重启电脑后再运行本脚本。
echo.
pause
