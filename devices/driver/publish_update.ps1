#requires -Version 7.0
[CmdletBinding()]
param(
    [string]$Apk = (Join-Path $PSScriptRoot "app\build\outputs\apk\debug\app-debug.apk"),
    [string]$Notes = "",
    [switch]$Publish
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest
$OutputEncoding = [Text.UTF8Encoding]::new($false)

function ConvertTo-DriverUbuntuPath([string]$Path) {
    foreach ($prefix in @("\\wsl.localhost\Ubuntu\", "\\wsl$\Ubuntu\")) {
        if ($Path.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
            return "/" + $Path.Substring($prefix.Length).Replace("\", "/")
        }
    }
    if ($Path -match '^([A-Za-z]):\\') {
        return "/mnt/" + $Matches[1].ToLowerInvariant() + $Path.Substring(2).Replace("\", "/")
    }
    throw "请使用 Ubuntu 项目内的文件或本机磁盘上的 APK。"
}

$source = (Resolve-Path -LiteralPath $Apk).ProviderPath
$helper = Join-Path $PSScriptRoot "release_update.py"
$wslHelper = ConvertTo-DriverUbuntuPath $helper
$wslSource = ConvertTo-DriverUbuntuPath $source
$text = [Convert]::ToBase64String($OutputEncoding.GetBytes($Notes))
if (-not $text) { $text = "-" }
$manifest = & wsl.exe -d Ubuntu --exec /usr/bin/python3 -I -B $wslHelper verify $wslSource $text
if ($LASTEXITCODE -ne 0) { throw "未通过本地安装包校验，未上传。" }
$info = $manifest | ConvertFrom-Json
Write-Host "博益派送 $($info.versionName)（$($info.versionCode)）签名和安装包校验通过，SHA-256 $($info.sha256)"
if (-not $Publish) {
    Write-Host "仅完成本地校验。确认发布时请加 -Publish。"
    return
}

$server = "boyce@100.107.181.3"
$folder = "/home/boyce/.boyi-driver-updates"
$ssh = Join-Path $env:WINDIR "System32\OpenSSH\ssh.exe"
$scp = Join-Path $env:WINDIR "System32\OpenSSH\scp.exe"
$options = @(
    "-i", "C:\Users\DENG\.ssh\codex_ecs_ed25519",
    "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes",
    "-o", "HostKeyAlias=123.57.106.70", "-o", "ConnectTimeout=10",
    "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3"
)
$id = [guid]::NewGuid().ToString("N")
$guard = 'test "$(id -un)" = boyce && test "$(systemctl show agent.service -p WorkingDirectory --value)" = /home/boyce/agent'
$ready = & $ssh @options -T $server "$guard && umask 077 && test ! -L $folder && install -m 700 -d $folder && echo ready"
if ($LASTEXITCODE -ne 0 -or $ready -cne "ready") { throw "服务器身份、服务目录或更新目录检查失败，未上传。" }
& $scp @options -q $source "$($server):$folder/.$id.part"
if ($LASTEXITCODE -ne 0) { throw "上传未完成，未切换版本。" }

$json = [Convert]::ToBase64String($OutputEncoding.GetBytes($manifest))
$receipt = Get-Content -Raw -Encoding utf8 -LiteralPath $helper |
    & $ssh @options -T $server "$guard && /home/boyce/agent/.venv/bin/python -I -B - activate $id $json"
if ($LASTEXITCODE -ne 0 -or $receipt -cnotin @("published $($info.versionCode) $($info.sha256)", "unchanged $($info.versionCode) $($info.sha256)")) {
    throw "未收到匹配的发布回执，请核对服务器 current.json 后再操作。"
}
Write-Host "司机更新已生效，服务器清单与安装包回读通过。$receipt"
