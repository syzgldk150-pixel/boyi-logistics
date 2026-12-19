# Invoked by the existing Windows publisher. Only pinned OpenSSH controls either host.
function Invoke-V4Transport {
    param(
        [Parameter(Mandatory)]$Bundle,
        [Parameter(Mandatory)][string]$File,
        [string]$Stage,
        [switch]$Trial
    )
    if ($PSVersionTable.PSVersion.Major -lt 7) { throw "V4 requires PowerShell 7." }
    $utf8 = [Text.UTF8Encoding]::new($false)
    $ssh = "$env:WINDIR\System32\OpenSSH\ssh.exe"
    $scp = "$env:WINDIR\System32\OpenSSH\scp.exe"
    $bHost = (& $ssh -G boyi-b 2>$null | Where-Object { $_ -match '^hostname [a-zA-Z0-9.-]+$' }) -replace '^hostname ', ''
    if ($LASTEXITCODE -ne 0 -or !$bHost -or $bHost -eq 'boyi-b') { throw "Missing pinned builder alias." }
    if ($RemoteHost -cne '100.107.181.3' -or $RemoteUser -cne 'boyce') { throw "V4 requires the designated ECS." }
    $peers = (& tailscale.exe status --json | ConvertFrom-Json -AsHashtable).Peer.Values
    $nodes = @($peers | Where-Object { $_.HostName -ceq 'boyi-b' -and $_.Online })
    if ($nodes.Count -ne 1) { throw "Expected one online builder." }
    $bIP = [string]$nodes[0].TailscaleIPs[0]
    if ($bIP -notmatch '^100\.(?:6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.\d{1,3}\.\d{1,3}$') { throw "Invalid tailnet IP." }
    $bArgs = @("-o", "HostName=$bIP", "-o", "HostKeyAlias=$bHost", "-o", "IdentitiesOnly=yes",
        "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10")
    $base = @{
        job = [guid]::NewGuid().ToString('N')
        ips = @{a=$RemoteHost;b=$bIP}
        source = $Bundle.sha256
        tar = $Bundle.tar_sha256
        count = $Bundle.count
    }
    if ($base.tar -cnotmatch '^[a-f0-9]{64}$' -or $base.source -cnotmatch '^[a-f0-9]{64}$') { throw "Missing WSL hashes." }
    $helpers = Join-Path $ScriptDir 'v4'
    $transport = [IO.File]::ReadAllText((Join-Path $helpers 'transport.py'), $utf8)
    $archive64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($ArchiveHelper))
    $worker = [IO.File]::ReadAllText((Join-Path $helpers 'builder.py'), $utf8) + @"

import types, base64
archive = types.ModuleType('release_archive')
exec(compile(base64.b64decode('$archive64'), 'release_archive.py', 'exec'), vars(archive))
isolated_build(archive, sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.stdout.buffer, int(sys.argv[4]))
"@

    function Start-V4Remote([string]$Op, [hashtable]$Extra = @{}) {
        $cfg = $base + $Extra + @{op=$Op}
        $cfg64 = [Convert]::ToBase64String($utf8.GetBytes(($cfg | ConvertTo-Json -Compress -Depth 5)))
        $info = [Diagnostics.ProcessStartInfo]::new($ssh)
        $info.UseShellExecute = $false
        $info.CreateNoWindow = $true
        $info.RedirectStandardInput = $true
        $info.RedirectStandardOutput = $true
        $info.StandardInputEncoding = $utf8
        $conn = @('-T','-o','PasswordAuthentication=no','-o','ServerAliveInterval=8','-o','ServerAliveCountMax=2')
        if ($Op -in @('trial','receive','check_a')) {
            $conn += @($sshArgs) + @($remoteSpec, "/home/boyce/agent/.venv/bin/python -I -B - $cfg64")
        } else {
            $conn += $bArgs + @('boyi-b', "/usr/bin/python3 -I -B - $cfg64")
        }
        foreach ($a in $conn) { $info.ArgumentList.Add($a) }
        $child = [Diagnostics.Process]::Start($info)
        try {
            $child.StandardInput.Write($transport)
            $child.StandardInput.Close()
        } catch {
            $child.Dispose()
            throw
        }
        return $child
    }

    function Read-V4Remote($Child, [int]$Seconds = 55, [switch]$Ready) {
        $line = $Child.StandardOutput.ReadLineAsync()
        if (!$line.Wait($Seconds * 1000) -or !$line.Result) { throw "V4 remote did not confirm the operation." }
        $response = $line.Result | ConvertFrom-Json -AsHashtable
        if ($response.ContainsKey('failure')) { throw "V4 remote check failed ($($response.failure))." }
        if (!$Ready -and (!$Child.WaitForExit(5000) -or $Child.ExitCode -ne 0)) { throw "V4 remote exited abnormally." }
        return $response
    }

    function Invoke-V4Remote([string]$Op, [hashtable]$Extra = @{}) {
        $child = Start-V4Remote $Op $Extra
        try { return (Read-V4Remote $child 165) }
        finally { $child.Dispose() }
    }

    $ready = $false
    $receiver = $null
    try {
        $a = Invoke-V4Remote 'check_a'
        $b = Invoke-V4Remote 'prepare'
        $ready = $true
        if (($a.bound_ms + $b.bound_ms) -ge 1000) { throw "Combined clock uncertainty >= 1s." }
        Write-Host "v4_clock_ok a_ms=$($a.bound_ms) b_ms=$($b.bound_ms)"
        $watchB = [Diagnostics.Stopwatch]::StartNew()
        $inputFile = $File
        $inputKind = "full"
        if ($b.hashes.Count -gt 0) {
            $work = Split-Path -Parent $File
            $index = Join-Path $work "cache-index.json"
            $patch = Join-Path $work "delta.gz"
            [IO.File]::WriteAllText($index, (ConvertTo-Json -InputObject $b.hashes -Compress), $utf8)
            $packer = Convert-ToWslUbuntuPath (Join-Path $helpers 'builder.py')
            $w = Convert-ToWslUbuntuPath $work
            & wsl.exe -d Ubuntu --exec /usr/bin/python3 -I -B $packer delta "$w/payload.tar.gz" "$w/cache-index.json" "$w/delta.gz"
            if ($LASTEXITCODE -ne 0) { throw "V4 delta build failed." }
            $patchBytes = (Get-Item -LiteralPath $patch).Length
            $transferDetails["delta_bytes"] = $patchBytes
            if ($patchBytes -lt $Bundle.bytes) {
                $inputFile = $patch
                $base.source = (Get-FileHash -LiteralPath $patch -Algorithm SHA256).Hash.ToLowerInvariant()
                $base.delta = $true
                $inputKind = "delta"
            }
            Add-ReleaseTiming "builder_delta" $watchB.ElapsedMilliseconds $patchBytes
        }
        $transferDetails["input_kind"] = $inputKind
        $inputBytes = (Get-Item -LiteralPath $inputFile).Length
        Write-Host "v4_input bytes=$inputBytes cache_hits_possible=$($b.hashes.Count)"
        $uploadWatch = [Diagnostics.Stopwatch]::StartNew()
        & $scp @bArgs -o PasswordAuthentication=no $inputFile "boyi-b:/var/cache/boyi-release-v4/$($base.job)/source.gz"
        if ($LASTEXITCODE -ne 0) { throw "V4 builder input transfer failed." }
        $transferDetails["input_bytes"] = $inputBytes
        Add-ReleaseTiming "builder_upload" $uploadWatch.ElapsedMilliseconds $inputBytes
        Add-ReleaseTiming "builder_input" $watchB.ElapsedMilliseconds $inputBytes
        $watchB.Restart()
        $built = Invoke-V4Remote 'build' @{worker=$worker}
        if ($built.sha -cnotmatch '^[a-f0-9]{64}$' -or $built.size -le 0 -or $built.size -gt 67108864) { throw "Invalid build." }
        $transferDetails["output_bytes"] = $built.size
        Add-ReleaseTiming "builder_check" $watchB.ElapsedMilliseconds $built.size
        $argsB = @{sha=$built.sha;size=$built.size}
        if ($Trial) { $receiver = Start-V4Remote 'trial' $argsB }
        else { $receiver = Start-V4Remote 'receive' ($argsB + @{stage=$Stage}) }
        $r = Read-V4Remote $receiver -Ready
        if ($r.ready -lt 32768 -or $r.ready -gt 65535) { throw "Invalid receiver." }
        $sent = Invoke-V4Remote 'send' ($argsB + @{port=$r.ready})
        $done = Read-V4Remote $receiver
        if (!$sent.sent -or $done.verified -cne $base.tar) { throw "Missing V4 integrity confirmation." }
        Add-ReleaseTiming "builder_receive" $done.receive_ms $built.size
        Add-ReleaseTiming "builder_verify" $done.verify_ms $built.size
        Add-ReleaseTiming "builder_to_ecs" $done.transfer_ms $built.size
        Write-Host "v4_verified bytes=$($built.size) tar_sha256=$($done.verified) trial=$([bool]$Trial)"
        return $built.sha
    } finally {
        if ($null -ne $receiver) { $receiver.Dispose() }
        if ($ready) { $null = Invoke-V4Remote 'clean' }
    }
}
