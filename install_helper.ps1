# CS80 扩展屏 首次安装（由 1-首次安装.bat 以管理员身份调用）
# 全部使用脚本自身所在目录，换电脑/换盘符都能用。
param([string]$Root = '')
if (-not $Root) { $Root = Split-Path -Parent $MyInvocation.MyCommand.Path }
$Root = $Root.TrimEnd('\')
$log = Join-Path $Root 'install.log'
Start-Transcript -Path $log -Force | Out-Null

$id = [Security.Principal.WindowsIdentity]::GetCurrent()
$pr = New-Object Security.Principal.WindowsPrincipal($id)
$isAdmin = $pr.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
Write-Host ("管理员权限: " + $isAdmin)
Write-Host ("包目录: " + $Root)
if (-not $isAdmin) { Write-Host '需要管理员权限，请通过 1-首次安装.bat 启动'; Stop-Transcript | Out-Null; exit 1 }

$drv = Join-Path $Root 'drivers\usbmmidd_v2'

Write-Host ''
Write-Host '=== 步骤 1/5：停用官方 QDisplay 服务（它会独占设备数据口）==='
$svc = Get-Service -Name QDisplayDevice -ErrorAction SilentlyContinue
if ($svc) {
    if ($svc.Status -eq 'Running') { net stop QDisplayDevice }
    sc.exe config QDisplayDevice start= demand | Out-Null
    Write-Host '已停用并改为手动启动'
} else {
    Write-Host '本机没有官方 QDisplay 服务，跳过（新电脑正常现象）'
}

Write-Host ''
Write-Host '=== 步骤 2/5：安装虚拟显示器驱动 ==='
if (-not (Test-Path (Join-Path $drv 'deviceinstaller64.exe'))) {
    Write-Host ('找不到驱动: ' + $drv); Stop-Transcript | Out-Null; exit 1
}
Set-Location $drv
& "$drv\deviceinstaller64.exe" install usbmmidd.inf usbmmidd
Write-Host '驱动安装命令已执行'

Write-Host ''
Write-Host '=== 步骤 3/5：登记 CS80 原生分辨率 800x1280 ==='
$key = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\WUDF\Services\usbmmIdd\Parameters\Monitors'
if (-not (Test-Path $key)) { New-Item -Path $key -Force | Out-Null }
Set-Item -Path $key -Value '800,1280'
Set-ItemProperty -Path $key -Name '0' -Value '800,1280'
Set-ItemProperty -Path $key -Name '1' -Value '1280,800'
Set-ItemProperty -Path $key -Name '2' -Value '1024,768'
Set-ItemProperty -Path $key -Name '3' -Value '1920,1080'
Write-Host '已写入 800x1280 等模式'

Write-Host ''
Write-Host '=== 步骤 4/5：启用虚拟显示器 ==='
& "$drv\deviceinstaller64.exe" enableidd 1
Start-Sleep -Seconds 3

Write-Host ''
Write-Host '=== 步骤 5/5：生成推帧程序 ==='
$csc = 'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$src = Join-Path $Root 'cs80_ext.cs'
$exe = Join-Path $Root 'cs80_ext.exe'
if (Test-Path $exe) {
    Write-Host '包内已带编译好的 cs80_ext.exe，直接使用'
} elseif (Test-Path $csc) {
    & $csc -nologo -optimize+ -platform:x64 "-out:$exe" -r:System.Drawing.dll -r:System.Windows.Forms.dll $src
    if (Test-Path $exe) { Write-Host '已用系统自带编译器生成 cs80_ext.exe' }
    else { Write-Host '编译失败，请检查 .NET Framework 4.x 是否完整' }
} else {
    Write-Host '找不到系统 C# 编译器，且包内无 exe。请启用 .NET Framework 4.x 后重试'
}

Write-Host ''
Write-Host '=== 当前显示器 ==='
Add-Type -AssemblyName System.Windows.Forms
$found = $false
foreach ($s in [System.Windows.Forms.Screen]::AllScreens) {
    Write-Host ('  ' + $s.DeviceName + '  ' + $s.Bounds.Width + 'x' + $s.Bounds.Height + '  位置(' + $s.Bounds.X + ',' + $s.Bounds.Y + ')  主屏=' + $s.Primary)
    if ($s.Bounds.Width -eq 800 -and $s.Bounds.Height -eq 1280) { $found = $true }
}
Write-Host ''
if ($found) { Write-Host '安装成功：已出现 800x1280 虚拟显示器。现在可以运行 2-启动扩展屏.bat' }
else { Write-Host '未检测到 800x1280 显示器。请看上面日志，或重启后再运行本脚本一次。' }
Write-Host ('详细日志: ' + $log)
Stop-Transcript | Out-Null
Read-Host '按回车关闭'
