@echo off
cd /d "%~dp0"
echo CS80 SIM 卡上网：正在激活 ECM 数据承载...
py\python.exe cs80_lte.py --up
pause
