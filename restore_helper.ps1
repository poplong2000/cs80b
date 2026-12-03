param([string]$Root = '')
if (-not $Root) { $Root = Split-Path -Parent $MyInvocation.MyCommand.Path }
$Root = $Root.TrimEnd('\')
$drv = Join-Path $Root 'drivers\usbmmidd_v2'

Write-Host '=== 停用虚拟显示器 ==='
if (Test-Path (Join-Path $drv 'deviceinstaller64.exe')) {
    Set-Location $drv
    & "$drv\deviceinstaller64.exe" enableidd 0
} else {
    Write-Host ('找不到驱动目录: ' + $drv)
}

Write-Host '=== 恢复官方 QDisplay 服务 ==='
$svc = Get-Service -Name QDisplayDevice -ErrorAction SilentlyContinue
if ($svc) {
    sc.exe config QDisplayDevice start= auto | Out-Null
    net start QDisplayDevice
} else {
    Write-Host '本机没有官方 QDisplay 服务，跳过'
}

Write-Host '=== 当前显示器 ==='
Add-Type -AssemblyName System.Windows.Forms
foreach ($s in [System.Windows.Forms.Screen]::AllScreens) {
    Write-Host ('  ' + $s.DeviceName + '  ' + $s.Bounds.Width + 'x' + $s.Bounds.Height + '  主屏=' + $s.Primary)
}
Write-Host ''
Write-Host '如需彻底卸载虚拟屏驱动，运行 4-彻底卸载.bat'
Read-Host '按回车关闭'
