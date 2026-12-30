[CmdletBinding()]
param(
    [ValidateSet("auto", "all", "agent", "console", "shared")]
    [string]$Target = "auto",
    [string]$RemoteHost = "100.107.181.3",
    [string]$SshKeyPath = "C:\Users\DENG\.ssh\codex_ecs_ed25519",
    [ValidatePattern("^[0-9a-f]{40}$")]
    [string]$RecoverReleaseHoldSha,
    [ValidateSet("auto", "bluegreen", "maintenance")]
    [string]$Strategy = "auto",
    [switch]$CheckOnly,
    [switch]$UseV4Builder,
    [switch]$TestV4Transport,
    [switch]$Rollback,
    [switch]$ResolveHandover,
    [switch]$PrepareSlots,
    [switch]$MaintenanceWindowConfirmed,
    [switch]$CheckConnection,
    [switch]$SkipRestart,
    [switch]$SkipHealthCheck,
    [switch]$EmergencyUserAuthorizedScheduledWindowOverride
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$RemoteUser = "boyce"
# Reuse the verified server identity; this is not a public-network destination.
$SshHostKeyAlias = "123.57.106.70"
$RemoteDeployRoot = "/home/boyce/.boyi-deploy"
$ScriptDir = Split-Path -Parent $PSCommandPath
$AgentRoot = Split-Path -Parent $ScriptDir
$RepoRoot = Split-Path -Parent $AgentRoot
$StateDir = Join-Path $ScriptDir "state"
$StateFile = Join-Path $StateDir "publish_state.json"
$TaskTempRoot = Join-Path $RepoRoot ".task_tmp"
$ArchiveHelper = Join-Path $ScriptDir "release_archive.py"
$remoteSpec = "${RemoteUser}@${RemoteHost}"
$sshArgs = @(
    "-i", $SshKeyPath,
    "-o", "IdentitiesOnly=yes",
    "-o", "BatchMode=yes",
    "-o", "StrictHostKeyChecking=yes",
    "-o", "HostKeyAlias=$SshHostKeyAlias",
    "-o", "ConnectTimeout=10"
)
$scpArgs = @(
    "-i", $SshKeyPath,
    "-o", "IdentitiesOnly=yes",
    "-o", "BatchMode=yes",
    "-o", "StrictHostKeyChecking=yes",
    "-o", "HostKeyAlias=$SshHostKeyAlias",
    "-o", "ConnectTimeout=10"
)

$AgentFiles = @(
    "AGENTS.md", "CLAUDE.md", "README.md", "main.py", "requirements.txt", "requirements.lock",
    "agent.service", "business_composition.py", "harness_composition.py", "customer_service_ai_composition.py", "receipt_share_composition.py", "wechat_bot_composition.py", "voice_composition.py",
    "database_composition.py", "plugin_composition.py", "channel_composition.py", "waybill_order_composition.py", "scheduler_composition.py",
    "release_composition.py", "release_channels.py", "start_agent.sh", "stop_agent.sh",
    "dev_local_tunnel.sh"
)
$AgentDirs = @(
    "agent", "deploy", "docs", "feishu", "service_v2_plugins", "knowledge", "prompts", "tms_docs",
    "tools", "plugin_core_adapters", "migrations", "scripts"
)
$ConsoleFiles = @(
    "__init__.py", "AGENTS.md", "CLAUDE.md", "README.md", "app.py", "app_support.py", "check_syntax.py", "config.py",
    "console.service", "receipt-share.service", "receipt_share_server.py", "database.py", "known_issues.md",
    "line_camera.py", "line_import.py", "line_scan.py", "line_waybills.py",
    "line_haul_contacts.py", "navigation.py", "permission_registry.py", "ocr_providers.py", "preprocessing.py", "requirements.txt",
    "requirements.lock", "runtime_config.py", "start_backend.sh", "stop_backend.sh", "task_queue.py",
    "template_store.py"
)
$ConsoleDirs = @("config", "routes", "services", "static", "templates")
$BlockedDirNames = @(
    ".git", ".venv", "venv", "__pycache__", ".pytest_cache", "logs", "runtime",
    "state", "sessions", "cache", "temp", "tmp", "uploads", "downloads", "output",
    "outputs", "reports", "metadata", "data"
)
$BlockedFileNames = @(
    ".env", "config.json", "cookies.json", "credentials.json", "feishu_ws.lock",
    "pending_actions.json", "session_meta.json", "storage_state.json"
)
$BlockedExtensions = @(
    ".log", ".pyc", ".xlsx", ".xls", ".xlsm", ".csv", ".tsv", ".pdf", ".parquet",
    ".feather", ".pkl", ".pickle", ".db", ".sqlite", ".sqlite3", ".tif",
    ".tiff", ".bmp", ".zip", ".7z", ".rar", ".tar", ".gz"
)

function Assert-Command([string]$Name) {
    if (-not (Get-Command $Name -ErrorAction SilentlyContinue)) {
        throw "Missing required command: $Name"
    }
}

function Assert-PathExists([string]$PathValue) {
    if (-not (Test-Path -LiteralPath $PathValue)) {
        throw "Path not found: $PathValue"
    }
}

function Invoke-Git([string[]]$Arguments) {
    $root = Convert-ToWslUbuntuPath $RepoRoot
    # Match release_archive.py for preflight, revision selection and manifest enumeration.
    $output = & wsl.exe -d Ubuntu --cd $root --exec /usr/bin/git --no-replace-objects @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "WSL Git command failed: $($Arguments[0])"
    }
    return @($output)
}

function Add-ReleaseTiming([string]$Phase, [long]$Milliseconds, [long]$Bytes = -1) {
    $item = [ordered]@{ target=$publishTarget; phase=$Phase; elapsed_ms=$Milliseconds }
    if ($Bytes -ge 0) { $item["bytes"] = $Bytes }
    $timings.Add($item)
    Write-Host "release_timing phase=$Phase elapsed_ms=$Milliseconds"
}

function Get-UploadMbps($Records) {
    [long]$bytes = 0
    [long]$elapsed = 0
    foreach ($item in $Records) {
        if ($item.phase -eq "upload" -and $item.Contains("bytes")) {
            $bytes += $item.bytes
            $elapsed += $item.elapsed_ms
        }
    }
    if ($elapsed -gt 0) { return [Math]::Round($bytes * 8.0 / $elapsed / 1000, 2) }
}

function Start-ReleasePhase([string]$Phase, [long]$PreviousBytes = -1) {
    if ($script:activePhase) {
        Add-ReleaseTiming $script:activePhase ($watch.ElapsedMilliseconds - $script:phaseStart) $PreviousBytes
    }
    $script:activePhase = $Phase
    $script:phaseStart = $watch.ElapsedMilliseconds
}

function Invoke-Remote([string]$CommandText) {
    $sshExecutable = if ($UseV4Builder -or $TestV4Transport) { "$env:WINDIR\System32\OpenSSH\ssh.exe" } else { "ssh" }
    & $sshExecutable @sshArgs $remoteSpec $CommandText | ForEach-Object {
        if ($_ -cmatch '^release_timing phase=([a-z_:]+) elapsed_ms=([0-9]+)$') {
            Add-ReleaseTiming $Matches[1] ([long]$Matches[2])
        } elseif ($_ -cmatch '^slot_registry=([0-9a-f]{64})$') {
            $script:observedRegistry = $Matches[1]
        } elseif ($_ -cmatch '^slot_minimum_mib=([0-9]+)$') {
            $script:minimumMib = [long]$Matches[1]
        } elseif ($_ -cmatch '^slot_memory ((?:(?:agent|console)_[ab]_(?:rss_hwm|pss_max)_kib)|start_mib|end_mib|swap_max_kib|samples|sampling_error)=([0-9]+)$') {
            $slotMemory[$Matches[1]] = [long]$Matches[2]
        } elseif ($_ -cmatch '^slot_scope=(agent|console|shared)$') {
            $script:observedScope = $Matches[1]
        } elseif ($_ -cmatch '^slot_transaction=(complete|aborted)$') {
            $script:slotTransaction = $Matches[1]
            Write-Output $_
        } elseif ($_ -cmatch '^slot_failure service=(agent|console) action=(inspect|freeze|thaw|release|reacquire|promote|activate) reason=([a-z_]{1,48}) counts=(unknown|[a-z_]{1,48}:[0-9]{1,10}(?:,[a-z_]{1,48}:[0-9]{1,10}){0,47})$') {
            $script:slotFailure = [ordered]@{ service=$Matches[1]; action=$Matches[2]; reason=$Matches[3]; counts=$Matches[4] }
            Write-Output $_
        } elseif ($_ -ceq 'slot_independent=unverified') {
            $script:slotIndependent = "unverified"
            Write-Output $_
        } elseif ($_ -ceq 'slot_memory_acceptance=failed') {
            $script:slotMemoryAcceptance = "failed"
            Write-Output $_
        } else {
            Write-Output $_
        }
    }
    if ($LASTEXITCODE -ne 0) {
        throw "Remote command failed"
    }
}

function Invoke-SlotReadOnlyCheck([string]$CommandText) {
    # An older installed manager can return slot_check=ok without proving SQLite.
    $coverageReported = $false
    try {
        Invoke-Remote $CommandText | ForEach-Object {
            if ($_ -cmatch '^slot_sqlite=(verified|not_checked) ') { $coverageReported = $true }
            Write-Output $_
        }
    } finally {
        if (-not $coverageReported) {
            Write-Host "slot_sqlite=unverified unchecked=current,candidate,rollback,gateways"
        }
    }
}

function Get-ConfirmedSlotOutcome() {
    # Older managers also report a transaction and registry, but omit scope and memory acceptance.
    if (-not $observedRegistry) { throw "Missing confirmed slot registry." }
    if ($operation -eq "resolve" -and $slotTransaction -eq "aborted") {
        Write-Warning "Handover aborted. The original version was restored." -WarningAction Continue
        return "restored"
    }
    if ($slotTransaction -ne "complete") { throw "Slot transaction not confirmed complete." }
    if ($slotIndependent -eq "unverified") {
        Write-Warning "Slot switch ALREADY COMPLETED. DO NOT RETRY. Check receipt service and channel receivers. Cleanup deferred." -WarningAction Continue
    }
    if ($slotMemoryAcceptance -eq "failed") {
        Write-Warning "Slot switch ALREADY COMPLETED. DO NOT RETRY. Memory acceptance failed. Check available memory and sampling." -WarningAction Continue
        return "completed-memory-warning"
    }
    if ($slotIndependent -eq "unverified") { return "completed-independent-warning" }
    return "success"
}

function Assert-CleanPublishedCommit() {
    $status = @(Invoke-Git @("status", "--porcelain", "--untracked-files=all"))
    if ($status.Count -gt 0) {
        throw "Git worktree is not clean. Commit and push the release before publishing."
    }

    $branch = [string](Invoke-Git @("branch", "--show-current") | Select-Object -First 1)
    if ([string]::IsNullOrWhiteSpace($branch)) {
        throw "Detached HEAD cannot be published."
    }
    Invoke-Git @("fetch", "--quiet", "origin", $branch) | Out-Null

    $upstream = [string](Invoke-Git @("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}") | Select-Object -First 1)
    if ($UseV4Builder -and ($branch -cnotin @("main", "mcp") -or $upstream -cne "origin/$branch")) {
        throw "V4 publishing requires main tracking origin/main or mcp tracking origin/mcp."
    }
    $countLine = [string](Invoke-Git @("rev-list", "--left-right", "--count", "${upstream}...HEAD") | Select-Object -First 1)
    $counts = $countLine -split "\s+"
    if ($counts.Count -lt 2 -or $counts[0] -ne "0" -or $counts[1] -ne "0") {
        throw "HEAD does not exactly match its remote upstream: $upstream"
    }

    return [string](Invoke-Git @("rev-parse", "HEAD") | Select-Object -First 1)
}

function Assert-SshHostKey() {
    & ssh-keygen -F $SshHostKeyAlias *> $null
    if ($LASTEXITCODE -ne 0) {
        throw "SSH host identity $SshHostKeyAlias for $RemoteHost is not present in known_hosts. Verify the server identity before publishing."
    }
}

function Test-LocalTcpListener([int]$Port) {
    $client = [System.Net.Sockets.TcpClient]::new()
    try {
        $pending = $client.BeginConnect("127.0.0.1", $Port, $null, $null)
        if (-not $pending.AsyncWaitHandle.WaitOne(400)) {
            return $false
        }
        $client.EndConnect($pending)
        return $true
    }
    catch {
        return $false
    }
    finally {
        $client.Dispose()
    }
}

function Test-AllowedRelativePath(
    [string]$RelativePath,
    [string[]]$AllowedFiles,
    [string[]]$AllowedDirs
) {
    $normalized = $RelativePath.Replace("\", "/").TrimStart("/")
    if ($AllowedFiles -contains $normalized) {
        return $true
    }
    foreach ($directory in $AllowedDirs) {
        if ($normalized.StartsWith("$directory/", [StringComparison]::Ordinal)) {
            return $true
        }
    }
    return $false
}

function Convert-ToWslUbuntuPath([string]$PathValue) {
    $normalized = $PathValue.Replace("/", "\")
    foreach ($prefix in @("\\wsl.localhost\Ubuntu\", "\\wsl$\Ubuntu\")) {
        if ($normalized.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
            return "/" + $normalized.Substring($prefix.Length).Replace("\", "/")
        }
    }
    throw "Release scope paths must remain inside the configured Ubuntu workspace."
}

function Test-BlockedPublishPath([string]$RepoRelativePath) {
    $normalized = $RepoRelativePath.Replace("\", "/")
    $parts = @($normalized -split "/" | Where-Object { $_ })
    foreach ($part in $parts) {
        if ($BlockedDirNames -contains $part.ToLowerInvariant()) {
            return $true
        }
    }

    $name = [IO.Path]::GetFileName($normalized)
    $lowerName = $name.ToLowerInvariant()
    if ($BlockedFileNames -contains $lowerName) {
        return $true
    }
    if ($lowerName -like "credentials*" -or $lowerName -like "secrets*") {
        return $true
    }
    if ($lowerName -like ".env.*") {
        return $true
    }

    $extension = [IO.Path]::GetExtension($lowerName)
    if ($BlockedExtensions -contains $extension) {
        return $true
    }
    if ($extension -in @(".png", ".jpg", ".jpeg", ".webp")) {
        return -not $normalized.StartsWith("console/static/", [StringComparison]::Ordinal)
    }
    return $false
}

function Write-Utf8NoBomLines([string]$PathValue, [string[]]$Lines) {
    $encoding = [Text.UTF8Encoding]::new($false)
    $content = if ($Lines.Count -gt 0) {
        [string]::Join("`n", $Lines) + "`n"
    }
    else {
        ""
    }
    [IO.File]::WriteAllText($PathValue, $content, $encoding)

    $bytes = [IO.File]::ReadAllBytes($PathValue)
    if ($bytes -contains [byte]13) {
        throw "Generated publish manifest contains a CR byte: $PathValue"
    }
}

function Get-ReleaseMembers([string]$Commit) {
    $manifestEntries = @{
        agent = [Collections.Generic.List[string]]::new()
        console = [Collections.Generic.List[string]]::new()
        shared = [Collections.Generic.List[string]]::new()
    }
    $trackedFiles = @(Invoke-Git @("ls-tree", "-r", "--name-only", $Commit, "--", "agent", "console", "shared"))
    foreach ($repoPathRaw in $trackedFiles) {
        if ($repoPathRaw.StartsWith('"')) { throw "Quoted release paths are unsupported." }
        if (Test-BlockedPublishPath $repoPathRaw) { continue }
        $repoPath = ([string]$repoPathRaw).Replace("\", "/")
        if ($repoPath.StartsWith("agent/", [StringComparison]::Ordinal)) {
            $relative = $repoPath.Substring(6)
            if (Test-AllowedRelativePath $relative $AgentFiles $AgentDirs) {
                $manifestEntries["agent"].Add($relative)
            }
        }
        elseif ($repoPath.StartsWith("console/", [StringComparison]::Ordinal)) {
            $relative = $repoPath.Substring(8)
            if (Test-AllowedRelativePath $relative $ConsoleFiles $ConsoleDirs) {
                $manifestEntries["console"].Add($relative)
            }
        }
        elseif ($repoPath.StartsWith("shared/", [StringComparison]::Ordinal)) {
            $relative = $repoPath.Substring(7)
            $manifestEntries["shared"].Add($relative)
        }
    }

    foreach ($scope in @("agent", "console", "shared")) {
        $entries = @($manifestEntries[$scope] | Sort-Object -Unique)
        if ($entries.Count -eq 0) {
            throw "Publish whitelist produced an empty scope: $scope"
        }
        $manifestEntries[$scope] = $entries
    }
    return $manifestEntries
}

function Build-Payload([string]$PayloadRoot) {
    Assert-PathExists $ArchiveHelper
    $manifestEntries = Get-ReleaseMembers $releaseSha
    New-Item -ItemType Directory -Path (Join-Path $PayloadRoot "_manifests") -Force | Out-Null
    foreach ($scope in @("agent", "console", "shared")) {
        Write-Utf8NoBomLines (Join-Path $PayloadRoot "_manifests/$scope.txt") $manifestEntries[$scope]
    }

    $linuxHelper = Convert-ToWslUbuntuPath $ArchiveHelper
    $linuxRoot = Convert-ToWslUbuntuPath $RepoRoot
    $linuxWork = Convert-ToWslUbuntuPath $TaskTempDir
    $output = & wsl.exe -d Ubuntu --exec /usr/bin/python3 -B $linuxHelper build $linuxRoot $linuxWork $releaseSha
    if ($LASTEXITCODE -ne 0) { throw "Release archive build failed." }
    $bundle = $output | ConvertFrom-Json
    if ($bundle.sha256 -cnotmatch '^[0-9a-f]{64}$' -or $bundle.count -lt 6) {
        throw "Invalid release archive metadata."
    }
    return $bundle
}

function Get-ReleaseFingerprints($Files) {
    $sharedEntries = [Collections.Generic.List[string]]::new()
    $agentEntries = [Collections.Generic.List[string]]::new()
    $consoleEntries = [Collections.Generic.List[string]]::new()
    $sharedAgentPaths = @(
        "agent/migrations/",
        "agent/deploy/slots/runtime_policy.json",
        "agent/deploy/slots/runtime_identity.py",
        "agent/deploy/slots/runtime_build.py",
        "agent/deploy/slots/sqlite_runtime.py",
        "agent/deploy/slots/receipt_runtime.py",
        "agent/deploy/slots/launch.py",
        "agent/deploy/slots/host.py",
        "agent/deploy/slots/cli.py",
        "agent/deploy/slots/coordinator.py",
        "agent/deploy/slots/independent.py",
        "agent/deploy/slots/release_references.py",
        "agent/deploy/slots/provision.py",
        "agent/deploy/slots/publish.sh",
        "agent/deploy/slots/gateway_bundle.py",
        "agent/deploy/remote_release.sh",
        "agent/requirements.txt",
        "agent/requirements.lock",
        "agent/scripts/run_migrations.py",
        "agent/scripts/business_module_migration_contract.py",
        "agent/scripts/migration_055_domain_databases.py",
        "agent/scripts/migration_row_export.py",
        "agent/scripts/migration_connection.py",
        "agent/scripts/scheduled_write_window.py",
        "agent/scripts/repair_yunda_send_waybills_sheet.py",
        "agent/scripts/verify_locked_environment.py"
    )
    $sharedConsolePaths = @("console/requirements.txt", "console/requirements.lock")

    foreach ($file in $Files.PSObject.Properties) {
        $relative = $file.Name
        $entry = "$relative=$($file.Value)"
        if ($relative.StartsWith("shared/", [StringComparison]::Ordinal) -or
            ($sharedAgentPaths | Where-Object {
                $relative -ceq $_ -or ($_.EndsWith("/") -and $relative.StartsWith($_, [StringComparison]::Ordinal))
            }) -or
            ($sharedConsolePaths -ccontains $relative)) {
            $sharedEntries.Add($entry)
        }
        elseif ($relative.StartsWith("agent/", [StringComparison]::Ordinal)) {
            $agentEntries.Add($entry)
        }
        elseif ($relative.StartsWith("console/", [StringComparison]::Ordinal)) {
            $consoleEntries.Add($entry)
        }
    }

    $result = @{}
    foreach ($scope in @("agent", "console", "shared")) {
        $entries = @(switch ($scope) {
            "agent" { $agentEntries }
            "console" { $consoleEntries }
            "shared" { $sharedEntries }
        })
        if ($entries.Count -eq 0) {
            throw "Release fingerprint scope is empty: $scope"
        }
        $joined = [string]::Join("`n", @($entries | Sort-Object))
        $bytes = [Text.Encoding]::UTF8.GetBytes($joined)
        $sha = [Security.Cryptography.SHA256]::Create()
        try {
            $result[$scope] = (($sha.ComputeHash($bytes) | ForEach-Object { $_.ToString("x2") }) -join "")
        }
        finally {
            $sha.Dispose()
        }
    }
    return $result
}

function Get-LiveRelease([string]$IfAbsent = "echo unavailable") {
    # Old managers already verify both trees and return the registry digest. Bind the
    # two git revisions to that same snapshot without changing the versions protocol.
    $lines = @(Invoke-Remote "if test -f '$registryFile'; then $manager versions && base64 -w0 '$registryFile'; else $IfAbsent; fi")
    if ($lines.Count -gt 0 -and $lines[0].StartsWith("slot_infrastructure=absent ")) {
        foreach ($line in $lines) { Write-Host $line }
        return
    }
    if ($lines.Count -ne 2 -or $lines[0] -cnotmatch '^([0-9a-f]{64}) ([0-9a-f]{64}) ([0-9a-f]{64}) ([0-9a-f]{64})$') {
        throw "Blue-green slots unavailable. Run -CheckOnly and schedule initial installation. No downtime fallback."
    }
    $snapshot = @{
        registry=$Matches[1]
        hashes=@{agentHash=$Matches[2]; consoleHash=$Matches[3]; sharedHash=$Matches[4]}
    }
    $raw = [Convert]::FromBase64String($lines[1])
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $digest = (($sha.ComputeHash($raw) | ForEach-Object { $_.ToString("x2") }) -join "") }
    finally { $sha.Dispose() }
    if ($digest -cne $snapshot.registry) { throw "Slot registry changed during scope inspection." }
    $slots = [Text.Encoding]::UTF8.GetString($raw) | ConvertFrom-Json
    foreach ($service in @("agent", "console")) {
        $revision = $slots.$service.sha
        if ($revision -isnot [string] -or $revision -cnotmatch '^[0-9a-f]{40}$') { throw "Invalid active release SHA." }
        $snapshot[$service] = $revision
    }
    return $snapshot
}

function Get-ComparisonFingerprints([hashtable]$Live, [string]$Commit, $Files = $null) {
    # A check reads the same allowlist from git without building or staging a bundle.
    $candidate = if ($null -eq $Files) { @{members=(Get-ReleaseMembers $Commit)} } else { @{files=$Files} }
    $linuxHelper = Convert-ToWslUbuntuPath $ArchiveHelper
    $linuxRoot = Convert-ToWslUbuntuPath $RepoRoot
    $output = $candidate | ConvertTo-Json -Compress -Depth 5 |
        & wsl.exe -d Ubuntu --exec /usr/bin/python3 -I -B $linuxHelper compare $linuxRoot $Commit $Live.agent $Live.console
    if ($LASTEXITCODE -ne 0) { throw "Cannot verify the scope from the active and candidate Git commits." }
    $comparison = $output | ConvertFrom-Json
    $hashes = Get-ReleaseFingerprints $comparison.files
    if ($null -eq $Files) {
        $rows = @($comparison.dependency_diff)
        $scopes = @("agent", "console", "combined")
        if ($rows.Count -ne $scopes.Count) { throw "Incomplete dependency comparison." }
        for ($i = 0; $i -lt $scopes.Count; $i++) {
            $pattern = "\Aslot_dependency_diff=preview from=current to=candidate scope=$($scopes[$i]) " +
                "lock=(same|changed) added=[0-9]+ removed=[0-9]+ version_changed=[0-9]+\z"
            if ($rows[$i] -isnot [string] -or $rows[$i] -cnotmatch $pattern) { throw "Invalid dependency comparison." }
        }
        foreach ($line in $rows) { Write-Host $line }
    }
    return $hashes
}

function Load-State() {
    if (-not (Test-Path -LiteralPath $StateFile)) {
        return @{}
    }
    $raw = Get-Content -Raw -Encoding utf8 -LiteralPath $StateFile
    if ([string]::IsNullOrWhiteSpace($raw)) {
        return @{}
    }
    $parsed = $raw | ConvertFrom-Json
    $state = @{}
    foreach ($property in $parsed.PSObject.Properties) {
        $state[$property.Name] = $property.Value
    }
    return $state
}

function Save-State([hashtable]$State) {
    New-Item -ItemType Directory -Path $StateDir -Force | Out-Null
    $json = $State | ConvertTo-Json -Depth 4
    [IO.File]::WriteAllText($StateFile, $json, [Text.UTF8Encoding]::new($false))
}

function Resolve-Targets([hashtable]$State, [hashtable]$Fingerprints) {
    $sharedChanged = $State["sharedHash"] -ne $Fingerprints["shared"]
    switch ($Target) {
        "all" { return @("shared") }
        "shared" { return @("shared") }
        "agent" {
            if ($sharedChanged) {
                throw "Explicit Agent-only release conflicts with changed shared/dependency/migration scope. Publish -Target shared."
            }
            return @("agent")
        }
        "console" {
            if ($sharedChanged) {
                throw "Explicit Console-only release conflicts with changed shared/dependency/migration scope. Publish -Target shared."
            }
            return @("console")
        }
        "auto" {
            if ($sharedChanged) {
                return @("shared")
            }
            $resolved = [Collections.Generic.List[string]]::new()
            foreach ($name in @("agent", "console")) {
                if ($State["${name}Hash"] -ne $Fingerprints[$name]) {
                    $resolved.Add($name)
                }
            }
            return @($resolved)
        }
    }
}

function Get-TailscaleRoute {
    if ($RemoteHost -cne "100.107.181.3" -or -not (Get-Command "tailscale.exe" -ErrorAction SilentlyContinue)) {
        return "unknown"
    }
    try {
        $lines = @(& tailscale.exe ping --c=2 --timeout=2s $RemoteHost 2>$null)
        if ($lines -match 'via (?!DERP|peer-relay)[^ ]+:\d+') { return "direct" }
        if ($lines -match 'via (DERP|peer-relay)') { return "relay" }
    } catch { return "unknown" }
    return "unknown"
}

$operations = @(@($TestV4Transport, $CheckConnection, $CheckOnly, $Rollback, $ResolveHandover, $PrepareSlots) | Where-Object { $_ })
if ($operations.Count -gt 1) { throw "Select only one release operation." }
$maintenance = $Strategy -eq "maintenance"
if ($maintenance -ne [bool]$MaintenanceWindowConfirmed -or ($maintenance -and $operations.Count)) {
    throw "Planned downtime requires both -Strategy maintenance and -MaintenanceWindowConfirmed."
}
if ($SkipRestart -or $SkipHealthCheck -or ($RecoverReleaseHoldSha -and -not $maintenance)) {
    throw "Release checks cannot be skipped. Legacy hold recovery requires a maintenance window."
}
if (($Rollback -or $ResolveHandover -or $PrepareSlots) -and ($Target -notin @("auto", "shared", "all"))) {
    throw "This operation determines its own complete scope."
}
if ($EmergencyUserAuthorizedScheduledWindowOverride -and ($TestV4Transport -or $ResolveHandover -or $PrepareSlots -or $CheckConnection)) {
    throw "A scheduling override is not applicable to this operation."
}
$operation = if ($TestV4Transport) { "transport-trial" } elseif ($Rollback) { "rollback" } elseif ($ResolveHandover) { "resolve" } elseif ($PrepareSlots) { "prepare" } else { "publish" }
$releaseMode = if ($EmergencyUserAuthorizedScheduledWindowOverride) { "emergency" } else { "normal" }
$emergencyValue = if ($EmergencyUserAuthorizedScheduledWindowOverride) { "1" } else { "0" }

# Only a regular blue-green publish selects the builder implicitly. The
# scheduling override changes the time window, never the transport.
if (-not $PSBoundParameters.ContainsKey("UseV4Builder") -and -not $maintenance -and $operations.Count -eq 0) {
    $UseV4Builder = $true
}
if ($UseV4Builder -or $TestV4Transport) {
    if ($CheckOnly -or $CheckConnection -or $Rollback -or $ResolveHandover -or $Strategy -eq "maintenance") {
        throw "V4 transport is only for isolated trials, preparation and blue-green publishing."
    }
    if ($PSVersionTable.PSVersion.Major -lt 7) { throw "V4 requires PowerShell 7." }
    if ($RemoteHost -cne "100.107.181.3" -or $SshKeyPath -cne "C:\Users\DENG\.ssh\codex_ecs_ed25519") {
        throw "V4 requires the pinned ECS address and identity."
    }
    $controlChanges = @(Invoke-Git @("status", "--porcelain", "--untracked-files=all", "--",
        "agent/deploy/publish_to_ecs.ps1", "agent/deploy/v4", "agent/deploy/release_archive.py",
        "agent/scripts/release_scope.py"))
    if ($controlChanges.Count) { throw "Commit V4 control files before using either server." }
    . (Join-Path $ScriptDir 'v4/transport.ps1')
}

$observedRegistry = ""
$minimumMib = $null
$slotMemory = [ordered]@{}
$observedScope = ""
$slotTransaction = ""
$slotMemoryAcceptance = ""
$slotIndependent = ""
$slotFailure = $null
$targetsToPublish = @()
$completedTargets = [Collections.Generic.List[string]]::new()
$transferDetails = [ordered]@{}
$route = "unknown"
$watch = [Diagnostics.Stopwatch]::StartNew()
$timings = [Collections.Generic.List[object]]::new()
$activePhase = ""
$publishTarget = $Target
$releaseSha = ""
$TaskTempDir = ""
$remoteStage = ""
$remoteStageCreated = $false
$bundle = $null
$outcome = "failed"
try {
    Start-ReleasePhase "connection"
    Assert-Command "ssh"
    Assert-Command "ssh-keygen"
    Assert-PathExists $RepoRoot
    Assert-PathExists $SshKeyPath
    Assert-SshHostKey
    Write-Host "Checking ECS connection over Tailscale: $remoteSpec"
    Invoke-Remote 'test "$(id -un)" = boyce && test "$(systemctl show agent.service -p WorkingDirectory --value)" = /home/boyce/agent && test "$(systemctl show console.service -p WorkingDirectory --value)" = /home/boyce/console'
    if ($CheckConnection) {
        Write-Host "ECS connection, host identity, user and service directories verified. No release performed."
        return
    }
    $manager = "/home/boyce/agent/.venv/bin/python -I -B $RemoteDeployRoot/v3/launch.py manage"
    $registryFile = "$RemoteDeployRoot/v3/current.json"
    if ($CheckOnly) {
        $scope = if ($Target -in @("auto", "all")) { "shared" } else { $Target }
        $revision = $null
        $legacyCheck = 'echo slot_infrastructure=absent action=maintenance_required business_state=unverified; echo slot_sqlite=not_checked unchecked=current,candidate,rollback,gateways; grep ^MemAvailable: /proc/meminfo'
        if ($scope -ne "console" -and ($RepoRoot.StartsWith("\\wsl.localhost\Ubuntu\", [StringComparison]::OrdinalIgnoreCase) -or
                $RepoRoot.StartsWith("\\wsl$\Ubuntu\", [StringComparison]::OrdinalIgnoreCase))) {
            $revision = [string](Invoke-Git @("rev-parse", "HEAD") | Select-Object -First 1)
            if ($revision -cnotmatch '^[0-9a-f]{40}$') { throw "Invalid Git commit." }
            $offline = "/home/boyce/releases/$revision"
            # Never select the newest directory or invoke an installed Agent from a different revision.
            $legacyCheck += "; if test -f '$offline/release.json' && grep -q -- '--prepared-sha' '$offline/agent/scripts/release_history.py'; then " +
                "cd '$offline' || exit 2; PYTHONPATH='$offline/agent:$offline' PYTHONNOUSERSITE=1 " +
                "MIGRATION_ENV_FILE=/home/boyce/agent/.env /home/boyce/agent/.venv/bin/python -B " +
                "-m scripts.release_history --prepared-sha '$revision' --breakdown; " +
                'case $? in 0) echo release_activity=clear;; 1) echo release_activity=blocked;; *) exit 2;; esac; ' +
                'else echo release_activity=unverified reason=matching_revision_not_prepared; fi'
        } elseif ($scope -ne "console") {
            $legacyCheck += "; echo release_activity=unverified reason=revision_unavailable"
        }
        if ($Target -eq "auto" -and $revision) {
            $live = Get-LiveRelease $legacyCheck
            if ($null -eq $live) { return }
            $compared = Get-ComparisonFingerprints $live $revision
            $selected = @(Resolve-Targets $live.hashes $compared)
            if ($selected.Count -eq 0) {
                Write-Host "slot_check=unchanged sha=$revision"
                Write-Host "slot_sqlite=not_checked unchecked=current,candidate,rollback,gateways"
                return
            }
            $scope = if ($selected.Count -gt 1) { "shared" } else { $selected[0] }
            Write-Host "slot_check_scope=$scope sha=$revision"
            Invoke-SlotReadOnlyCheck "echo '$($live.registry)  $registryFile' | sha256sum --check --status && $manager check --scope $scope --emergency $emergencyValue"
        } else {
            Invoke-SlotReadOnlyCheck "if test -f '$registryFile'; then $manager check --scope $scope --emergency $emergencyValue; else $legacyCheck; fi"
        }
        return
    }
    if (-not $ResolveHandover -and (Test-LocalTcpListener 9000)) {
        throw "A local Agent is listening on 127.0.0.1:9000. Stop it before publishing."
    }
    if ($Rollback -or $ResolveHandover) {
        Start-ReleasePhase "remote_total"
        Invoke-Remote "$manager $operation --emergency $emergencyValue"
        $confirmedOutcome = Get-ConfirmedSlotOutcome
        if ($observedScope) {
            $targetsToPublish = @($observedScope)
            if ($slotTransaction -eq "complete") { $completedTargets.Add($observedScope) }
        }
        # Recovery confirms a registry, not the local commit or its file hashes.
        Save-State @{ slotRegistry = $observedRegistry }
        $outcome = $confirmedOutcome
        return
    }
    if (-not $TestV4Transport -and -not $maintenance -and -not $PrepareSlots) {
        $live = Get-LiveRelease
        $expectedRegistry = $live.registry
    } elseif (-not $TestV4Transport) {
        Invoke-Remote "test ! -e '$registryFile' && test ! -L '$registryFile'"
    }
    Start-ReleasePhase "git_preflight"
    Assert-Command "wsl.exe"
    Assert-Command "scp"
    if ($TestV4Transport) {
        Invoke-Git @("fetch", "--quiet", "origin", "main") | Out-Null
        $releaseSha = [string](Invoke-Git @("rev-parse", "HEAD") | Select-Object -First 1)
        if ($releaseSha -cne [string](Invoke-Git @("rev-parse", "origin/main") | Select-Object -First 1)) {
            throw "Transport trial requires HEAD equal to origin/main."
        }
    } else {
        $releaseSha = Assert-CleanPublishedCommit
    }
    if ($releaseSha -cnotmatch '^[0-9a-f]{40}$') { throw "Invalid Git commit." }
    Start-ReleasePhase "build"
    $releaseId = "release-$($releaseSha.Substring(0, 12))-$(Get-Date -Format 'yyyyMMddHHmmss')"
    $remoteStageBaseTime = Get-Date
    $remoteStageSequence = 0
    $TaskTempDir = Join-Path $TaskTempRoot "$releaseId-$([Guid]::NewGuid().ToString('N'))"
    $archivePath = Join-Path $TaskTempDir "payload.tar.gz"
    $bundle = Build-Payload (Join-Path $TaskTempDir "tree")
    if ($TestV4Transport) {
        Start-ReleasePhase "transport_trial"
        $trialHash = Invoke-V4Transport -Bundle $bundle -File $archivePath -Trial
        if ($trialHash -isnot [string] -or $trialHash -cnotmatch '\A[a-f0-9]{64}\z') { throw "Invalid V4 delivery digest." }
        $outcome = "transport-verified"
        return
    }
    $fingerprints = Get-ReleaseFingerprints $bundle.files
    $compared = $fingerprints
    if ($maintenance -or $PrepareSlots) {
        $state = Load-State
    } else {
        $state = $live.hashes
        if ($Target -eq "auto") {
            $compared = Get-ComparisonFingerprints $live $releaseSha $bundle.files
        }
    }
    $targetsToPublish = @(Resolve-Targets $state $compared)
    if ($PrepareSlots -or (-not $maintenance -and $targetsToPublish.Count -gt 1)) {
        $targetsToPublish = @("shared")
    }
    if ($targetsToPublish.Count -eq 0) {
        $outcome = "unchanged"
        Write-Host "No changed source scope detected. Nothing to publish."
        return
    }
    $unpacker = [Convert]::ToBase64String([IO.File]::ReadAllBytes($ArchiveHelper))
    Start-ReleasePhase "prepare_remote"
    $skipRestartValue = if ($SkipRestart) { "1" } else { "0" }
    $skipHealthValue = if ($SkipHealthCheck) { "1" } else { "0" }
    $confirmedOutcome = "success"
    foreach ($publishTarget in $targetsToPublish) {
        # Successful releases deliberately retain their recovery bundle. Give
        # each independently published service its own remote stage, while a
        # shared release remains one coordinated invocation and one stage.
        $remoteStageTimestamp = $remoteStageBaseTime.AddSeconds($remoteStageSequence).ToString("yyyyMMddHHmmss")
        $remoteStageSequence += 1
        $remoteStageReleaseId = "release-$($releaseSha.Substring(0, 12))-$remoteStageTimestamp"
        $remoteStage = "${RemoteDeployRoot}/${remoteStageReleaseId}"
        if ($remoteStageSequence -gt 1) { Start-ReleasePhase "prepare_remote" }
        Invoke-Remote "test `"`$(id -un)`" = boyce && test -d /home/boyce && mkdir -p '$RemoteDeployRoot' && umask 077 && mkdir -m 700 -- '$remoteStage'"
        $remoteStageCreated = $true
        Start-ReleasePhase "transport_probe"
        $route = Get-TailscaleRoute
        $deliveryHash = "$($bundle.sha256)"
        $uploadBytes = -1
        if ($UseV4Builder) {
            Write-Host "release_transport=v4 builder=boyi-b mode=$releaseMode"
            Start-ReleasePhase "assisted_upload"
            $deliveryHash = Invoke-V4Transport -Bundle $bundle -File $archivePath -Stage $remoteStage
            if ($deliveryHash -isnot [string] -or $deliveryHash -cnotmatch '\A[a-f0-9]{64}\z') { throw "Invalid V4 delivery digest." }
        } else {
            Write-Host "release_transport=scp mode=$releaseMode"
            Start-ReleasePhase "upload"
            & scp @scpArgs $archivePath "${remoteSpec}:$remoteStage/payload.tar.gz"
            if ($LASTEXITCODE -ne 0) {
                throw "Failed to upload staged $publishTarget release"
            }
            $uploadBytes = $bundle.bytes
        }
        Start-ReleasePhase "verify_unpack" $uploadBytes
        $runtime = if ($publishTarget -eq "console") { "console" } else { "agent" }
        Invoke-Remote "set -o pipefail && printf %s '$unpacker' | base64 -d | /home/boyce/$runtime/.venv/bin/python -I -B - unpack '$remoteStage' '$deliveryHash'"
        Start-ReleasePhase "remote_total"
        $remoteReleaseCommand = "bash '$remoteStage/agent/deploy/remote_release.sh' '$remoteStage' '$releaseSha' '$publishTarget' '$skipRestartValue' '$skipHealthValue'"
        if ($maintenance) {
            $remoteReleaseCommand = "BOYI_MAINTENANCE_WINDOW=confirmed $remoteReleaseCommand"
        } else {
            $expected = if ($PrepareSlots) { "absent" } else { $expectedRegistry }
            $scopeDigests = $fingerprints["agent"] + "," + $fingerprints["console"] + "," + $fingerprints["shared"]
            $remoteReleaseCommand = "BOYI_SCOPE_FINGERPRINTS=$scopeDigests BOYI_EXPECTED_REGISTRY=$expected BOYI_SLOT_OPERATION=$operation bash '$remoteStage/agent/deploy/slots/publish.sh' '$remoteStage' '$releaseSha' '$publishTarget' '0' '0'"
        }
        if ($EmergencyUserAuthorizedScheduledWindowOverride) {
            Write-Warning "Emergency scheduled-window override requested: emergency_user_authorized=true"
            $remoteReleaseCommand += " '--emergency-scheduled-window-override=emergency_user_authorized'"
        }
        if (-not [string]::IsNullOrWhiteSpace($RecoverReleaseHoldSha)) {
            if (-not $EmergencyUserAuthorizedScheduledWindowOverride) {
                $remoteReleaseCommand += " ''"
            }
            $remoteReleaseCommand += " '--recover-held-release=$RecoverReleaseHoldSha'"
        }
        Invoke-Remote $remoteReleaseCommand
        $remoteStageCreated = $false
        if ($PrepareSlots) { $outcome = "prepared"; return }
        if (-not $maintenance) {
            $confirmedOutcome = Get-ConfirmedSlotOutcome
            $state["slotRegistry"] = $observedRegistry
        } else { $state.Remove("slotRegistry") }
        $completedTargets.Add($publishTarget)
        Start-ReleasePhase "record_state"

        $publishedFingerprintScopes = if ($publishTarget -eq "shared") {
            @("agent", "console", "shared")
        }
        else {
            @($publishTarget)
        }
        foreach ($name in $publishedFingerprintScopes) {
            $state["${name}Hash"] = $fingerprints[$name]
        }
        $state["lastPublishedAt"] = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
        $state["lastPublishedTarget"] = $publishTarget
        $state["lastReleaseSha"] = $releaseSha
        Save-State $state
        if ($confirmedOutcome -eq "success") {
            Write-Host "Publish completed: $publishTarget @ $releaseSha"
        }
        Start-ReleasePhase ""
    }
    $outcome = $confirmedOutcome
}
finally {
    if (-not $CheckConnection -and -not $CheckOnly) {
        if ($TestV4Transport) { $releaseMode = "trial" }
        Start-ReleasePhase ""
        $report = [ordered]@{
            at=[DateTimeOffset]::Now.ToString("o"); sha=$releaseSha; target=$Target
            mode=$releaseMode; strategy=$Strategy; operation=$operation; tailscale=$route
            effective_strategy=$(if ($TestV4Transport) { "transport" } elseif ($maintenance) { "maintenance" } else { "bluegreen" })
            selected_targets=@($targetsToPublish); completed_targets=$completedTargets.ToArray()
            outcome=$outcome; total_ms=$watch.ElapsedMilliseconds; timings=$timings.ToArray()
        }
        if ($slotTransaction) { $report["slot_transaction"] = $slotTransaction }
        if ($slotFailure) { $report["slot_failure"] = $slotFailure }
        if ($slotMemoryAcceptance) { $report["slot_memory_acceptance"] = $slotMemoryAcceptance }
        if ($slotIndependent) { $report["slot_independent"] = $slotIndependent }
        if ($null -ne $minimumMib) { $report["minimum_available_mib"] = $minimumMib }
        if ($slotMemory.Count) { $report["slot_memory"] = $slotMemory }
        if ($transferDetails.Count) { $report["builder"] = $transferDetails }
        if ($null -ne $bundle) {
            $report["files"] = $bundle.count
            $report["archive_bytes"] = $bundle.bytes
            $mbps = Get-UploadMbps $timings
            if ($null -ne $mbps) { $report["upload_mbps"] = $mbps }
        }
        Write-Host "release_summary status=$outcome total_ms=$($report.total_ms)"
        try {
            New-Item -ItemType Directory -Path $StateDir -Force | Out-Null
            $history = Join-Path $StateDir "publish_timings.jsonl"
            $line = ($report | ConvertTo-Json -Compress -Depth 5) + [Environment]::NewLine
            [IO.File]::AppendAllText($history, $line, [Text.UTF8Encoding]::new($false))
            $modeHistory = Join-Path $StateDir "publish_timings_$releaseMode.jsonl"
            [IO.File]::AppendAllText($modeHistory, $line, [Text.UTF8Encoding]::new($false))
        } catch {
            Write-Warning "Could not append release timing history."
        }
    }
    if (
        $remoteStageCreated -and
        $remoteStage.StartsWith("/home/boyce/.boyi-deploy/release-")
    ) {
        # Successful stages are retained as recovery bundles; failed releases
        # normally clean up after a complete rollback. If SSH or rollback fails,
        # this stage may contain the only recovery material.
        Write-Warning "Remote release failed; verify whether recovery material remains at: $remoteStage"
    }
    if ($TaskTempDir -and (Test-Path -LiteralPath $TaskTempDir)) {
        $resolvedTemp = (Resolve-Path -LiteralPath $TaskTempDir).ProviderPath
        $resolvedRoot = (Resolve-Path -LiteralPath $TaskTempRoot).ProviderPath
        if ($resolvedTemp.StartsWith($resolvedRoot, [StringComparison]::OrdinalIgnoreCase)) {
            Remove-Item -LiteralPath $resolvedTemp -Recurse -Force
        }
    }
}
