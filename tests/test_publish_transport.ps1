# Offline transport checks: no server access and no real SSH keys.
$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest
$repo = Split-Path -Parent $PSScriptRoot
$publisher = Join-Path $repo "agent/deploy/publish_to_ecs.ps1"
$fixture = Join-Path $repo (".task_tmp/publish-transport-" + [Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $fixture -Force | Out-Null
$fixtureKey = Join-Path $fixture "fixture-key.txt"
Set-Content -LiteralPath $fixtureKey -Value "Non-secret test fixture; not a private key." -Encoding Ascii
$global:PublishTestSshCalls = [Collections.Generic.List[object]]::new()
$global:PublishTestSshExit = 0
$global:PublishTestKeygenExit = 0

function Assert-That([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}
function global:ssh-keygen {
    if (($args.Count -ne 2) -or ($args[0] -ne "-F") -or ($args[1] -ne "123.57.106.70")) {
        throw "Host-key lookup must use the previously verified server identity."
    }
    $global:LASTEXITCODE = $global:PublishTestKeygenExit
}
function global:ssh {
    $global:PublishTestSshCalls.Add(@($args))
    $global:LASTEXITCODE = $global:PublishTestSshExit
    if ($args[-1].Contains("manage versions")) { "slot_infrastructure=absent action=maintenance_required" }
}
function global:git { throw "Connection check must not run Git." }
function global:scp { throw "Connection check must not upload files." }
function global:wsl.exe {
    if ($args.Count -eq 9 -and ($args[0..2] -join " ") -ceq "-d Ubuntu --cd" -and
            ($args[4..8] -join " ") -ceq "--exec /usr/bin/git --no-replace-objects rev-parse HEAD") {
        $global:LASTEXITCODE = 0
        return ("a" * 40)
    }
    throw "Connection check must not construct a release."
}

try {
    $tokens = $null
    $parseErrors = $null
    $ast = [Management.Automation.Language.Parser]::ParseFile($publisher, [ref]$tokens, [ref]$parseErrors)
    Assert-That ($parseErrors.Count -eq 0) "Publisher must parse in Windows PowerShell."

    # Bind the real switches and run only operation selection, stopping before
    # the V4 controls can load an SSH client, inspect Git or contact either host.
    $selection = $ast.EndBlock.Statements | Where-Object {
        $_ -is [Management.Automation.Language.AssignmentStatementAst] -and $_.Left.Extent.Text -eq '$operations'
    } | Select-Object -First 1
    $gate = $ast.EndBlock.Statements | Where-Object {
        $_ -is [Management.Automation.Language.IfStatementAst] -and
        $_.Clauses[0].Item1.Extent.Text -eq '$UseV4Builder -or $TestV4Transport'
    } | Select-Object -First 1
    Assert-That ($null -ne $selection -and $null -ne $gate -and
        $selection.Extent.StartOffset -lt $gate.Extent.StartOffset) "Transport must be selected before builder setup."
    $start = $selection.Extent.StartOffset
    $decide = [scriptblock]::Create($ast.ParamBlock.Extent.Text + [Environment]::NewLine +
        $ast.Extent.Text.Substring($start, $gate.Extent.StartOffset - $start) +
        'if ($TestV4Transport) { $operation } elseif ($UseV4Builder) { "v4-$releaseMode" } else { "direct" }')
    Assert-That ((& $decide) -eq "v4-normal") "A publish without switches must use V4."
    foreach ($strategy in @("auto", "bluegreen")) {
        foreach ($target in @("auto", "all", "agent", "console", "shared")) {
            foreach ($mode in @("normal", "emergency")) {
                $case = @{ Strategy=$strategy; Target=$target }
                if ($mode -eq "emergency") { $case.EmergencyUserAuthorizedScheduledWindowOverride = $true }
                $label = "$strategy/$target/$mode"
                Assert-That ((& $decide @case) -eq "v4-$mode") "Missing V4 default for $label."
                Assert-That ((& $decide @case -UseV4Builder) -eq "v4-$mode") "Explicit builder failed for $label."
                Assert-That ((& $decide @case -UseV4Builder:$false) -eq "direct") "Explicit direct upload failed for $label."
            }
        }
    }
    foreach ($case in @(
        @{ CheckOnly=$true }, @{ CheckConnection=$true }, @{ Rollback=$true }, @{ ResolveHandover=$true },
        @{ PrepareSlots=$true }, @{ Strategy="maintenance"; MaintenanceWindowConfirmed=$true }
    )) {
        Assert-That ((& $decide @case) -eq "direct") "Unexpected default builder for $($case.Keys -join ',')."
    }
    Assert-That ((& $decide -PrepareSlots -UseV4Builder) -eq "v4-normal") "Preparation must allow explicit V4."
    Assert-That ((& $decide -TestV4Transport) -eq "transport-trial") "Trial must remain separate from publishing."

    # Run just the trial and upload branches against local spies. A successful
    # trial must return before publishing, and a failed builder must not retry SCP.
    $trial = $ast.Find({
        param($node)
        $node -is [Management.Automation.Language.IfStatementAst] -and
        $node.Clauses[0].Item1.Extent.Text -eq '$TestV4Transport' -and $node.Extent.Text.Contains("Invoke-V4Transport")
    }, $true)
    $upload = $ast.Find({
        param($node)
        $node -is [Management.Automation.Language.IfStatementAst] -and
        $node.Clauses[0].Item1.Extent.Text -eq '$UseV4Builder' -and $node.Extent.Text.Contains("Invoke-V4Transport")
    }, $true)
    Assert-That ($null -ne $trial -and $null -ne $upload) "Missing V4 trial or upload branch."
    & {
        $calls = [Collections.Generic.List[string]]::new()
        function Start-ReleasePhase {}
        function Invoke-V4Transport($Bundle, $File, $Stage, [switch]$Trial) {
            if ($Trial) {
                Assert-That (-not $PSBoundParameters.ContainsKey("Stage")) "Trial must not stage a release."
                $calls.Add("trial")
            } else {
                Assert-That (-not $PSBoundParameters.ContainsKey("Trial") -and $Stage -ceq $remoteStage) "Wrong V4 stage."
                $calls.Add("builder")
            }
            if ($unavailable) { throw "fixture builder unavailable" }
            return $response
        }
        function scp { $calls.Add("scp"); $global:LASTEXITCODE = 0 }
        $archivePath = "payload.tar.gz"
        $remoteStage = "/fixture/releases/test-stage"
        $remoteSpec = "fixture"
        $bundle = @{ bytes=1; sha256=("a" * 64) }
        $scpArgs = @()
        $unavailable = $false
        $response = "0123456789abcdef" * 4
        $runTrial = [scriptblock]::Create($trial.Extent.Text + [Environment]::NewLine + '$calls.Add("continued")')
        $runUpload = [scriptblock]::Create($upload.Extent.Text + [Environment]::NewLine + '$deliveryHash')
        $TestV4Transport = $true
        & $runTrial
        Assert-That (($calls -join ",") -eq "trial") "Trial must call V4 once and return before publishing."

        $TestV4Transport = $false
        $UseV4Builder = $true
        foreach ($releaseMode in @("normal", "emergency")) {
            $calls.Clear()
            $deliveryHash = $bundle.sha256
            $result = & $runUpload
            Assert-That (($calls -join ",") -eq "builder" -and $result -is [string] -and
                $result -ceq $response) "Expected only the builder's delivery digest for $releaseMode."
        }

        foreach ($invalid in @(@{ value=@("diagnostic", $response) }, @{ value=$response.ToUpperInvariant() },
                @{ value="short" }, @{ value=$null })) {
            $response = $invalid.value
            foreach ($TestV4Transport in @($true, $false)) {
                $calls.Clear()
                $failed = $false
                $expected = if ($TestV4Transport) { "trial" } else { "builder" }
                try { if ($TestV4Transport) { & $runTrial } else { $null = & $runUpload } }
                catch { $failed = $_.Exception.Message -eq "Invalid V4 delivery digest." }
                Assert-That ($failed -and ($calls -join ",") -eq $expected) "Invalid $expected digest must abort without SCP."
            }
        }
        $calls.Clear()
        $unavailable = $true
        $failed = $false
        try { $null = & $runUpload }
        catch { $failed = $_.Exception.Message -eq "fixture builder unavailable" }
        Assert-That ($failed -and ($calls -join ",") -eq "builder") "Builder failure must abort without SCP."
    }

    # Exercise the real Git wrapper for both preflight and allowlist enumeration.
    & {
        foreach ($name in @("Invoke-Git", "Convert-ToWslUbuntuPath", "Assert-CleanPublishedCommit",
                            "Get-ReleaseMembers", "Test-BlockedPublishPath", "Test-AllowedRelativePath")) {
            $definition = $ast.Find({
                param($node)
                $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name
            }, $true)
            . ([scriptblock]::Create($definition.Extent.Text))
        }
        $RepoRoot = "\\wsl.localhost\Ubuntu\fixture"
        function wsl.exe {
            $prefix = "-d Ubuntu --cd /fixture --exec /usr/bin/git --no-replace-objects"
            Assert-That (($args[0..6] -join " ") -ceq $prefix) "Git must ignore replacement objects."
            $global:LASTEXITCODE = 0
            $Arguments = $args[7..($args.Count - 1)]
            switch ($Arguments[0]) {
                "ls-tree" {
                    $listing = "ls-tree -r --name-only $commit -- agent console shared"
                    Assert-That (($Arguments -join " ") -ceq $listing) "Wrong release revision or scopes."
                    return @("agent/main.py", "console/app.py", "shared/api.py")
                }
                "status" {
                    Assert-That (($Arguments -join " ") -ceq "status --porcelain --untracked-files=all") "Incomplete clean check."
                    if ($fixtureDirty) { return "M  agent/main.py" }
                    return
                }
                "fetch" { return }
                "branch" { return $fixtureBranch }
                "rev-list" {
                    Assert-That ($Arguments[-1] -ceq "${fixtureUpstream}...HEAD") "Wrong comparison branch."
                    return $fixtureCounts
                }
                "rev-parse" { if ($Arguments[-1] -eq "@{u}") { return $fixtureUpstream }; return "b" * 40 }
                default { throw "Unexpected Git operation." }
            }
        }
        $AgentFiles = @("main.py")
        $ConsoleFiles = @("app.py")
        $AgentDirs = $ConsoleDirs = $BlockedDirNames = $BlockedFileNames = $BlockedExtensions = @()
        $commit = "b" * 40
        $members = Get-ReleaseMembers $commit
        Assert-That ($members.agent[0] -ceq "main.py" -and $members.console[0] -ceq "app.py" -and
            $members.shared[0] -ceq "api.py") "The pinned release listing must reach every manifest."
        $UseV4Builder = $true
        $fixtureDirty = $true
        $blocked = $false
        try { $null = Assert-CleanPublishedCommit } catch { $blocked = $_.Exception.Message.Contains("Git worktree is not clean.") }
        Assert-That $blocked "Preflight must reject staged changes against the original commit."
        $fixtureDirty = $false
        foreach ($fixtureBranch in @("main", "mcp")) {
            $fixtureUpstream = "origin/$fixtureBranch"
            $fixtureCounts = "0 0"
            Assert-That ((Assert-CleanPublishedCommit) -ceq ("b" * 40)) "Expected V4 to allow a synchronized $fixtureBranch."
            foreach ($fixtureCounts in @("1 0", "0 1", "1 1")) {
                $blocked = $false
                try { $null = Assert-CleanPublishedCommit }
                catch { $blocked = $_.Exception.Message.Contains("HEAD does not exactly match") }
                Assert-That $blocked "V4 accepted an unsynchronized $fixtureBranch."
            }
        }
        $fixtureCounts = "0 0"
        foreach ($pair in @(
            @("topic", "origin/main"), @("main", "origin/topic"), @("topic", "origin/topic"),
            @("main", "origin/mcp"), @("mcp", "origin/main"), @("mcp", "fork/mcp"),
            @("MCP", "origin/MCP"), @("mcp", "origin/MCP")
        )) {
            $fixtureBranch, $fixtureUpstream = $pair
            $blocked = $false
            try { $null = Assert-CleanPublishedCommit } catch { $blocked = $_.Exception.Message.Contains("origin/main") }
            Assert-That $blocked "Unexpected V4 source allowed: $fixtureBranch tracking $fixtureUpstream."
            $UseV4Builder = $false
            Assert-That ((Assert-CleanPublishedCommit) -ceq ("b" * 40)) "Unexpected change to direct publish requirements."
            $UseV4Builder = $true
        }
    }

    # Exercise the actual dual-slot snapshot parser and auto check without a network,
    # a working tree, archive creation or the local release-state cache.
    & {
        foreach ($name in @("Get-LiveRelease", "Resolve-Targets", "Get-ReleaseFingerprints", "Get-ComparisonFingerprints")) {
            $definition = $ast.Find({
                param($node)
                $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name
            }, $true)
            . ([scriptblock]::Create($definition.Extent.Text))
        }
        $registryFile = $manager = $ArchiveHelper = $RepoRoot = "fixture"
        $revision = "a" * 40
        $before = [pscustomobject]@{"agent/main.py"="x"; "console/app.py"="y"; "shared/api.py"="z"}
        $hash = Get-ReleaseFingerprints $before
        $slots = @{agent=@{sha="b" * 40}; console=@{sha="c" * 40}}
        $raw = [Text.Encoding]::UTF8.GetBytes(($slots | ConvertTo-Json -Compress))
        $sha = [Security.Cryptography.SHA256]::Create()
        try { $digest = (($sha.ComputeHash($raw) | ForEach-Object { $_.ToString("x2") }) -join "") }
        finally { $sha.Dispose() }
        function Invoke-Remote($CommandText) {
            Assert-That ($CommandText.Contains("versions") -and $CommandText.Contains("base64")) "Single verified snapshot required."
            "$digest $($hash.agent) $($hash.console) $($hash.shared)"
            [Convert]::ToBase64String($raw)
        }
        function Get-ReleaseMembers($Commit) { Assert-That ($Commit -eq $revision) "Wrong HEAD."; @{agent=@("main.py")} }
        function Convert-ToWslUbuntuPath($PathValue) { return "/fixture" }
        function wsl.exe {
            Assert-That (($args[-5] -eq "compare") -and ($args[-3] -ceq $revision) -and
                ($args[-2] -ceq $slots.agent.sha) -and ($args[-1] -ceq $slots.console.sha)) "Comparison must use both live SHAs."
            $json = $input | ConvertFrom-Json
            Assert-That ($null -ne $json.PSObject.Properties[$expectedKind]) "Wrong comparison source."
            $global:LASTEXITCODE = 0
            $result = @{files=$comparedFiles; dependency_diff=@()}
            if ($expectedKind -eq "members") { $result.dependency_diff = $preview }
            $result | ConvertTo-Json -Compress
        }
        $preview = @("agent", "console", "combined") | ForEach-Object {
            "slot_dependency_diff=preview from=current to=candidate scope=$_ lock=same added=0 removed=0 version_changed=0"
        }
        $reported = [Collections.Generic.List[string]]::new()
        function Write-Host([string]$Text) { $reported.Add($Text) }
        $live = Get-LiveRelease
        $target = "auto"
        $comparedFiles = $before.PSObject.Copy()
        $expectedKind = "members"
        $checked = Get-ComparisonFingerprints $live $revision
        Assert-That (@(Resolve-Targets $live.hashes $checked).Count -eq 0) "Manuals alone cannot select a service."
        Assert-That (($reported -join "|") -ceq ($preview -join "|")) "Unchanged checks must display the lock preview."
        $reported.Clear()
        $comparedFiles.'console/app.py' = "search"
        foreach ($expectedKind in @("members", "files")) {
            $files = if ($expectedKind -eq "files") { $before }
            $checked = Get-ComparisonFingerprints $live $revision $files
            $selected = @(Resolve-Targets $live.hashes $checked)
            Assert-That ($selected.Count -eq 1 -and $selected[0] -eq "console") "Check and publish must select the same service."
        }
        Assert-That ($reported.Count -eq 3) "Only the read-only check prints the preview."
        $reported.Clear()
        $expectedKind = "members"
        $comparedFiles | Add-Member -MemberType NoteProperty -Name "console/requirements.lock" -Value "new"
        $checked = Get-ComparisonFingerprints $live $revision
        Assert-That ((Resolve-Targets $live.hashes $checked) -ceq "shared") "Lock changes must still select shared."
        $target = "agent"
        $blocked = $false
        try { $null = Resolve-Targets $live.hashes $checked } catch { $blocked = $_.Exception.Message.Contains("shared") }
        Assert-That $blocked "A lock change must still block an explicit single-service release."
        $reported.Clear()
        $preview[2] += " unexpected-text"
        $blocked = $false
        try { $null = Get-ComparisonFingerprints $live $revision } catch { $blocked = $_.Exception.Message.Contains("dependency comparison") }
        Assert-That ($blocked -and $reported.Count -eq 0) "Invalid reports must not leak partial output."
        $raw[0] = 0
        $blocked = $false
        try { $null = Get-LiveRelease } catch { $blocked = $_.Exception.Message.Contains("registry changed") }
        Assert-That $blocked "A registry change during scope detection must abort."
    }

    foreach ($set in @("ConsoleFiles", "ConsoleDirs", "AgentFiles", "AgentDirs")) {
        $definition = $ast.Find({
            param($node)
            $node -is [Management.Automation.Language.AssignmentStatementAst] -and $node.Left.Extent.Text -eq ('$' + $set)
        }, $true)
        Assert-That ($null -ne $definition) "Release allowlist missing: $set"
        $names = @($definition.Right.FindAll({
            param($node)
            $node -is [Management.Automation.Language.StringConstantExpressionAst]
        }, $true) | ForEach-Object { $_.Value })
        $required = switch ($set) {
            "AgentFiles" { "release_composition.py"; "release_channels.py"; "waybill_order_composition.py" }
            "ConsoleFiles" { "__init__.py"; "permission_registry.py"; "navigation.py"; "line_import.py" }
            "ConsoleDirs" { "services"; "routes"; "static"; "templates" }
            "AgentDirs" { "migrations"; "scripts"; "plugin_core_adapters"; "agent"; "feishu" }
        }
        foreach ($entry in $required) {
            Assert-That ($names -contains $entry) "Missing release dependency in ${set}: $entry"
        }
    }

    & $publisher -CheckConnection -SshKeyPath $fixtureKey
    Assert-That ($global:PublishTestSshCalls.Count -eq 1) "Preflight must use exactly one SSH connection."
    $arguments = $global:PublishTestSshCalls[0]
    Assert-That ($arguments[-2] -eq "boyce@100.107.181.3") "Default connection must target A over Tailscale."
    foreach ($option in @("HostKeyAlias=123.57.106.70", "IdentitiesOnly=yes", "BatchMode=yes", "StrictHostKeyChecking=yes", "ConnectTimeout=10")) {
        Assert-That ($arguments -contains $option) "Missing required SSH option: $option"
    }
    Assert-That ($arguments -contains $fixtureKey) "The selected key must be passed to the SSH client."
    Assert-That ($arguments[-1].Contains('test "$(id -un)" = boyce')) "Preflight must check the remote user."
    Assert-That ($arguments[-1].Contains('/home/boyce/agent')) "Preflight must check Agent's working directory."
    Assert-That ($arguments[-1].Contains('/home/boyce/console')) "Preflight must check Console's working directory."
    Assert-That ($arguments[-1] -notmatch 'mkdir|restart|remote_release') "Connection check must remain read-only."

    $global:PublishTestSshCalls.Clear()
    & $publisher -CheckOnly -SshKeyPath $fixtureKey -Target console -EmergencyUserAuthorizedScheduledWindowOverride
    Assert-That ($global:PublishTestSshCalls.Count -eq 2) "Check-only must verify identity and inspect without staging."
    $probe = $global:PublishTestSshCalls[1][-1]
    Assert-That ($probe -match 'manage check --scope console --emergency 1') "Read-only scope and mode missing."
    Assert-That ($probe -notmatch 'mkdir|restart|publish.sh|remote_release| rollback| resolve') "Read-only check requested a mutation."
    Assert-That ($probe -notmatch 'scripts.release_history') "Console-only checks must not run the Agent audit."
    $global:PublishTestSshCalls.Clear()
    & $publisher -CheckOnly -SshKeyPath $fixtureKey -Target auto
    $probe = $global:PublishTestSshCalls[1][-1]
    if ($repo.StartsWith("\\wsl.localhost\Ubuntu\") -or $repo.StartsWith("\\wsl$\Ubuntu\")) {
        Assert-That ($probe -match "scripts.release_history --prepared-sha 'a{40}' --breakdown") "Missing pinned activity check."
        Assert-That ($probe -match 'release_activity=blocked') "Missing blocker handling."
    }
    Assert-That ($probe -match 'release_activity=unverified') "Missing inconclusive audit handling."
    Assert-That ($probe -notmatch 'mkdir|restart|publish.sh|remote_release| rollback| resolve') "Activity check requested a mutation."
    foreach ($invalid in @(
        @{ Strategy="maintenance" },
        @{ Strategy="bluegreen"; MaintenanceWindowConfirmed=$true },
        @{ Rollback=$true; CheckOnly=$true },
        @{ ResolveHandover=$true; EmergencyUserAuthorizedScheduledWindowOverride=$true },
        @{ SkipRestart=$true },
        @{ SkipHealthCheck=$true }
    )) {
        $global:PublishTestSshCalls.Clear()
        $blocked = $false
        try { & $publisher @invalid -SshKeyPath $fixtureKey } catch { $blocked = $true }
        Assert-That ($blocked -and $global:PublishTestSshCalls.Count -eq 0) "Unsafe combination reached SSH."
    }

    # Execute the real SCP option initializer without entering deployment.
    $SshKeyPath = $fixtureKey
    $SshHostKeyAlias = "123.57.106.70"
    $scpAssignment = $ast.Find({
        param($node)
        ($node -is [Management.Automation.Language.AssignmentStatementAst]) -and
        ($node.Left.Extent.Text -eq '$scpArgs')
    }, $true)
    $scpOptions = @(& ([scriptblock]::Create($scpAssignment.Right.Extent.Text)))
    $sshOptions = $arguments[0..($arguments.Count - 3)]
    Assert-That (($scpOptions -join "`n") -ceq ($sshOptions -join "`n")) "SCP must use the same key and host verification as SSH."

    $global:PublishTestSshCalls.Clear()
    $global:PublishTestKeygenExit = 1
    $failed = $false
    try { & $publisher -CheckConnection -SshKeyPath $fixtureKey }
    catch { $failed = $_.Exception.Message.Contains("not present in known_hosts") }
    Assert-That $failed "Unknown host identity must stop the check."
    Assert-That ($global:PublishTestSshCalls.Count -eq 0) "Unknown host must not be contacted or auto-accepted."

    $global:PublishTestKeygenExit = 0
    $global:PublishTestSshExit = 255
    $failed = $false
    try { & $publisher -CheckConnection -SshKeyPath $fixtureKey }
    catch { $failed = $_.Exception.Message.Contains("Remote command failed") }
    Assert-That $failed "An unreachable Tailscale server must fail the check."
    Assert-That ($global:PublishTestSshCalls.Count -eq 1) "SSH failure must not retry over the public address."
    Write-Host "PASS: V4 transport selection, Tailscale destination, SSH/SCP identity, read-only preflight and failure handling."
}
finally {
    Remove-Item -LiteralPath $fixtureKey -Force
    Remove-Item -LiteralPath $fixture -Force
}
# Expected failure mocks must not leak their native exit code into the CI wrapper.
# Reaching here means every assertion and cleanup succeeded; exceptions still fail.
$global:LASTEXITCODE = 0
