#requires -Version 7.0
# Install in the current user's profile, without touching Windows printer defaults.
[CmdletBinding()]
param([Parameter(Mandatory)][ipaddress]$AgentAddress)
$ErrorActionPreference = 'Stop'
$peer = $AgentAddress.IPAddressToString
if ($peer -notmatch '^100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.\d+\.\d+$') {
    throw '需要 Agent 的 Tailscale IPv4 地址'
}
$root = Join-Path $env:LOCALAPPDATA 'BoyiDriverPrint'
$repo = (Get-Item -LiteralPath $PSScriptRoot).Parent.Parent.Parent.FullName
$files = @('devices\driver\native_print\__init__.py', 'devices\driver\native_print\renderer.py',
           'devices\driver\native_print\station.py', 'shared\driver_print_wire.py')
$requirements = Join-Path $PSScriptRoot 'requirements.txt'
$deps = (Get-FileHash -LiteralPath $requirements -Algorithm SHA256).Hash
$hashes = foreach ($file in $files) {
    (Get-FileHash -LiteralPath (Join-Path $repo $file) -Algorithm SHA256).Hash
}
$key = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData(
    [Text.Encoding]::UTF8.GetBytes(($hashes -join '') + $deps + $peer))).Substring(0,16)
$source = Join-Path $root "versions\$key"
$venv = Join-Path $root ('python-' + $deps.Substring(0,12))
$python = Join-Path $venv 'Scripts\python.exe'
$pythonw = Join-Path $venv 'Scripts\pythonw.exe'
$linkPath = Join-Path ([Environment]::GetFolderPath('Startup')) 'BoyiDriverPrint.lnk'
$launchArgs = "-E -s -B -m devices.driver.native_print.station --agent $peer"
$shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($linkPath)
if (Test-Path -LiteralPath $linkPath) {
    if (-not $shortcut.TargetPath.StartsWith("$root\", [StringComparison]::OrdinalIgnoreCase)) {
        throw '登录启动项同名，请先检查'
    }
}
function Get-BoyiPrintListener {
    Get-NetTCPConnection -State Listen -LocalPort 18134 -ErrorAction SilentlyContinue
}
$existing = @(Get-BoyiPrintListener)
if ($existing.Count) {
    # A venv launcher may start the system interpreter as its child on Windows.
    $owner = Get-CimInstance Win32_Process -Filter "ProcessId = $($existing[0].OwningProcess)" -Property ParentProcessId,ExecutablePath
    $launcher = Get-Process -Id $owner.ParentProcessId -ErrorAction SilentlyContinue
    if ($existing.Count -eq 1 -and $shortcut.TargetPath -eq $pythonw -and $shortcut.WorkingDirectory -eq $source -and
        $shortcut.Arguments -eq $launchArgs -and
        ($owner.ExecutablePath -eq $pythonw -or $launcher.Path -eq $pythonw)) {
        Write-Output "打印程序已在运行，版本 $key"
        return
    }
    throw '18134 端口已占用。请先核对进程，升级时等打印结束并退出旧程序。'
}
if (-not (Test-Path -LiteralPath "$env:WINDIR\Fonts\simhei.ttf")) { throw '请先安装 Windows 黑体' }
if (-not (Test-Path -LiteralPath "$env:ProgramFiles\Tailscale\tailscale.exe")) { throw '请先安装 Tailscale' }
if (-not (Test-Path -LiteralPath $python)) {
    & py.exe -3.12 -I -m venv $venv
    if ($LASTEXITCODE) { throw '无法创建 Python 3.12 环境' }
}
& $python -I -m pip install --disable-pip-version-check --no-input --only-binary=:all: -r $requirements *> $null
if ($LASTEXITCODE) { throw '无法安装签收联打印依赖' }
foreach ($file in $files) {
    $dest = Join-Path $source $file
    [void][IO.Directory]::CreateDirectory((Split-Path -Parent $dest))
    Copy-Item -LiteralPath (Join-Path $repo $file) -Destination $dest
    if ((Get-FileHash -LiteralPath $dest).Hash -ne $hashes[$files.IndexOf($file)]) { throw '安装文件校验失败' }
}
Push-Location -LiteralPath $source
try {
    & $python -E -s -B -c 'import win32print; from devices.driver.native_print.station import Spooler, station_ip; station_ip(); assert Spooler(win32print).names()'
    if ($LASTEXITCODE) { throw '请检查 Tailscale 和 GP-1334D 300 dpi 打印队列' }
} finally { Pop-Location }
$shortcut.TargetPath = $pythonw
$shortcut.Arguments = $launchArgs
$shortcut.WorkingDirectory = $source
$shortcut.Description = '博益派送签收联打印'
$shortcut.Save()
Start-Process -FilePath $pythonw -ArgumentList $launchArgs -WorkingDirectory $source -WindowStyle Hidden
for ($i = 0; $i -lt 15; $i++) {
    Start-Sleep -Seconds 1
    if (Get-BoyiPrintListener) {
        Write-Output "已启动签收联打印程序，版本 $key，当前用户登录时自动启动"
        return
    }
}
throw '未检测到门店打印监听，请检查启动程序和 Tailscale'
