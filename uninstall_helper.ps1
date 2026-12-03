param([string]$Root = '')
if (-not $Root) { $Root = Split-Path -Parent $MyInvocation.MyCommand.Path }
$Root = $Root.TrimEnd('\')
$drv = Join-Path $Root 'drivers\usbmmidd_v2'

if (-not (Test-Path (Join-Path $drv 'deviceinstaller64.exe'))) {
    Write-Host ('找不到驱动目录: ' + $drv)
    Read-Host '按回车关闭'; exit 1
}
Set-Location $drv

Write-Host '=== 停用虚拟显示器 ==='
& "$drv\deviceinstaller64.exe" enableidd 0
Start-Sleep -Seconds 2
Write-Host '=== 停止驱动设备 ==='
& "$drv\deviceinstaller64.exe" stop usbmmidd
Write-Host '=== 移除驱动 ==='
& "$drv\deviceinstaller64.exe" remove usbmmidd

Write-Host '=== 恢复官方 QDisplay 服务 ==='
$svc = Get-Service -Name QDisplayDevice -ErrorAction SilentlyContinue
if ($svc) {
    sc.exe config QDisplayDevice start= auto | Out-Null
    net start QDisplayDevice
} else { Write-Host '本机没有官方服务，跳过' }

Write-Host '=== 当前显示器 ==='
Add-Type -AssemblyName System.Windows.Forms
foreach ($s in [System.Windows.Forms.Screen]::AllScreens) {
    Write-Host ('  ' + $s.DeviceName + '  ' + $s.Bounds.Width + 'x' + $s.Bounds.Height + '  主屏=' + $s.Primary)
}
Read-Host '按回车关闭'
