# Parse local publisher code only. No publisher entry point, key, Git, SSH, or system service.
$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest
$deploy = Join-Path (Split-Path -Parent $PSScriptRoot) 'agent/deploy'
function Parse-ReleaseCode([string]$Name) {
    $tokens = $null
    $errors = $null
    $tree = [Management.Automation.Language.Parser]::ParseFile((Join-Path $deploy $Name), [ref]$tokens, [ref]$errors)
    if ($errors.Count -ne 0) { throw "Malformed PowerShell: $Name" }
    return $tree
}
$tree = Parse-ReleaseCode 'publish_to_ecs.ps1'
$null = Parse-ReleaseCode 'v4/transport.ps1'
foreach ($name in @('Add-ReleaseTiming', 'Start-ReleasePhase', 'Resolve-Targets', 'Get-UploadMbps', 'Get-ConfirmedSlotOutcome')) {
    $node = $tree.Find({ param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $name }, $true)
    . ([scriptblock]::Create($node.Extent.Text))
}
$target = 'auto'
$state = @{ agentHash='a'; consoleHash='b'; sharedHash='c' }
$selected = @(Resolve-Targets $state @{agent='a'; console='x'; shared='c'})
if ($selected.Count -ne 1 -or $selected[0] -ne 'console') { throw 'Incorrect automatic release scope.' }
$target = 'console'
$blocked = $false
try { $null = Resolve-Targets $state @{agent='a'; console='x'; shared='y'} } catch { $blocked = $true }
if (!$blocked) { throw 'A shared change must still block a single-service release.' }

# Exercise only the output parser's script block, feeding synthetic lines.
$publishTarget = $selected[0]
$timings = [Collections.Generic.List[object]]::new()
$slotMemory = [ordered]@{}
$observedScope = ""
$minimumMib = $null
$fn = $tree.Find({ param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Invoke-Remote' }, $true)
$callback = $fn.Find({ param($n) $n -is [Management.Automation.Language.ScriptBlockExpressionAst] }, $true)
$inputRows = @('slot_memory samples=21', 'slot_memory console_a_pss_max_kib=12345',
    'slot_memory swap_max_kib=53', 'slot_minimum_mib=456', 'slot_scope=console',
    'slot_failure service=agent action=freeze reason=slot_busy counts=driver_job:1,scheduler_jobs:1',
    'release_timing phase=slot_route elapsed_ms=80')
$inputRows | ForEach-Object -Process ($callback.ScriptBlock.GetScriptBlock())
if ($slotFailure.service -ne 'agent' -or $slotFailure.action -ne 'freeze' -or $slotFailure.reason -ne 'slot_busy' -or
    $slotFailure.counts -ne 'driver_job:1,scheduler_jobs:1') { throw 'Missing slot refusal diagnostics.' }
Add-ReleaseTiming 'builder_upload' 15 2000
if ($minimumMib -ne 456 -or $observedScope -ne 'console' -or $slotMemory.Count -ne 3 -or
    $slotMemory['console_a_pss_max_kib'] -ne 12345 -or $slotMemory['samples'] -ne 21 -or
    $timings.Count -ne 2 -or $timings[0].elapsed_ms -ne 80 -or $timings[1].bytes -ne 2000) {
    throw 'Numeric fields lost during status parsing.'
}
$watch = [Diagnostics.Stopwatch]::StartNew()
$activePhase = ""
$phaseStart = 0
Start-ReleasePhase 'upload'
Start-ReleasePhase 'verify_unpack' 1234
Start-ReleasePhase 'upload'
Start-ReleasePhase ''
if ($timings[2].bytes -ne 1234 -or $timings[4].Contains('bytes')) {
    throw 'Only successful upload timings may claim a delivered byte count.'
}
$uploads = @(
    @{ phase='upload'; elapsed_ms=80; bytes=100000 },
    @{ phase='upload'; elapsed_ms=20; bytes=50000 },
    @{ phase='upload'; elapsed_ms=50 },
    @{ phase='verify_unpack'; elapsed_ms=300 }
)
if ((Get-UploadMbps $uploads) -ne 12 -or $null -ne (Get-UploadMbps @($uploads[2]))) {
    throw 'Upload rate must use all completed transfers and ignore incomplete attempts.'
}
$releaseSha = 'a' * 40
$Target = 'auto'
$releaseMode = 'emergency'
$Strategy = 'auto'
$operation = 'publish'
$route = 'direct'
$TestV4Transport = $false
$maintenance = $false
$targetsToPublish = $selected
$completedTargets = [Collections.Generic.List[string]]::new()
$completedTargets.Add('console')
$outcome = 'success'
$watch = [Diagnostics.Stopwatch]::StartNew()
$report = $tree.Find({ param($n) $n -is [Management.Automation.Language.AssignmentStatementAst] -and
                      $n.Left.Extent.Text -eq '$report' }, $true)
$fields = & ([scriptblock]::Create($report.Right.Extent.Text))
$json = $fields | ConvertTo-Json -Depth 5 -Compress | ConvertFrom-Json
if ($json.effective_strategy -ne 'bluegreen' -or $json.mode -ne 'emergency' -or
    $json.target -ne 'auto' -or $json.selected_targets[0] -ne 'console' -or
    $json.completed_targets[0] -ne 'console' -or $json.timings[1].bytes -ne 2000) {
    throw 'Timing report lost the actual target, mode or compressed bytes.'
}

# Run the post-SSH statements only, with state persistence replaced by an in-memory capture.
function Save-State([hashtable]$State) { $script:savedState = $State }
function Get-OfflineStatements($Statements) {
    foreach ($statement in $Statements) {
        $commands = $statement.FindAll({ param($n) $n -is [Management.Automation.Language.CommandAst] }, $true)
        foreach ($command in $commands) {
            if ($command.GetCommandName() -notin @('Get-Date', 'Get-ConfirmedSlotOutcome', 'Save-State', 'Write-Host', 'Start-ReleasePhase')) {
                throw "Unexpected command in offline fixture: $command"
            }
        }
    }
    return [scriptblock]::Create(($Statements | ForEach-Object { $_.Extent.Text }) -join [Environment]::NewLine)
}
$publishCall = $tree.Find({ param($n) $n.Extent.Text -eq 'Invoke-Remote $remoteReleaseCommand' -and
    $n -is [Management.Automation.Language.PipelineAst] }, $true)
$recoveryCall = $tree.Find({ param($n) $n.Extent.Text -eq 'Invoke-Remote "$manager $operation --emergency $emergencyValue"' -and
    $n -is [Management.Automation.Language.PipelineAst] }, $true)
$publishTail = @($publishCall.Parent.Statements | Where-Object { $_.Extent.StartOffset -gt $publishCall.Extent.EndOffset })
$publishTail += $publishCall.Parent.Parent.Parent.Statements[-1]
$publishFixture = Get-OfflineStatements $publishTail
$recoveryFixture = Get-OfflineStatements @($recoveryCall.Parent.Statements | Where-Object { $_.Extent.StartOffset -gt $recoveryCall.Extent.EndOffset })
$reportFixture = Get-OfflineStatements @($report.Parent.Statements | Where-Object {
    $_ -eq $report -or $_.Extent.Text -match '^if \(\$slot(Transaction|MemoryAcceptance|Failure)\)'
})
$PrepareSlots = $false
$registry = 'c' * 64
$fingerprints = @{console='x'}
foreach ($case in @(
    @{ action='publish'; phase='complete'; expected='success'; legacy=$true },
    @{ action='publish'; phase='complete'; expected='completed-memory-warning'; warning=$true },
    @{ action='rollback'; phase='complete'; expected='success' },
    @{ action='rollback'; phase='complete'; expected='completed-memory-warning'; warning=$true },
    @{ action='resolve'; phase='complete'; expected='success' },
    @{ action='resolve'; phase='aborted'; expected='restored' },
    @{ action='resolve'; phase='aborted'; expected='restored'; legacy=$true },
    @{ action='publish'; phase='aborted'; expected='failed' },
    @{ action='rollback'; phase='complete'; expected='failed'; missingRegistry=$true; warning=$true },
    @{ action='resolve'; phase=''; expected='failed' }
)) {
    $operation = $case.action
    $slotTransaction = $slotMemoryAcceptance = $observedScope = $observedRegistry = ""
    $slotFailure = if ($case.expected -eq "failed") { @{service="agent"; action="freeze"; reason="slot_busy"; counts="driver_job:1"} } else { $null }
    $savedState = $null
    $state = @{}
    $outcome = 'failed'
    $confirmedOutcome = 'success'
    $targetsToPublish = @()
    $completedTargets.Clear()
    $fixture = $recoveryFixture
    if ($operation -eq 'publish') {
        $fixture = $publishFixture
        $targetsToPublish = @('console')
    }
    $rows = @()
    if ($case['warning']) { $rows += 'slot_memory_acceptance=failed' }
    if (!$case['legacy']) { $rows += 'slot_scope=console' }
    if ($case.phase) { $rows += "slot_transaction=$($case.phase)" }
    if (!$case['missingRegistry']) { $rows += "slot_registry=$registry" }
    $null = $rows | ForEach-Object -Process ($callback.ScriptBlock.GetScriptBlock())
    $rejected = $false
    try { $messages = (. $fixture 3>&1 6>&1) -join ' ' } catch {
        if ($_.Exception.Message -notin @('Missing confirmed slot registry.', 'Slot transaction not confirmed complete.')) { throw }
        $rejected = $true
    }
    . $reportFixture
    $json = $report | ConvertTo-Json -Depth 5 -Compress | ConvertFrom-Json
    if ($slotFailure -and $json.slot_failure.reason -ne "slot_busy") { throw "Refusal was lost in release report." }
    if ($json.outcome -ne $case.expected -or $rejected -ne ($case.expected -eq 'failed')) { throw "Wrong $operation outcome: $($json.outcome)" }
    if ($case.phase -and $json.slot_transaction -ne $case.phase) { throw "Missing $operation transaction marker." }
    if ($rejected) {
        if ($null -ne $savedState -or $json.completed_targets.Count) { throw 'Unconfirmed version recorded.' }
        continue
    }
    if ($savedState.slotRegistry -ne $registry) { throw "Lost $operation registry." }
    if ($operation -eq 'publish' -and ($savedState.lastReleaseSha -ne $releaseSha -or $savedState.consoleHash -ne 'x')) {
        throw 'Confirmed publication lost its actual commit or hashes.'
    }
    if ($operation -ne 'publish' -and $savedState.Count -ne 1) { throw 'Recovery inherited local commit data.' }
    if ($case.expected -eq 'restored') {
        if ($json.completed_targets.Count -or $messages -notmatch 'restored') { throw 'Restoration counted as a publication.' }
    } elseif ($json.completed_targets[0] -ne 'console') { throw "Completed $operation target missing." }
    if ($case['warning']) {
        if ($json.slot_memory_acceptance -ne 'failed' -or $messages -notmatch 'ALREADY COMPLETED.*DO NOT RETRY.*memory' -or
            $messages -match 'Publish completed:') { throw "Unsafe $operation warning." }
    } elseif ($operation -eq 'publish' -and $messages -notmatch 'Publish completed:') { throw 'Normal completion missing.' }
}
Write-Output 'PASS: publisher parse, scope, transfer, report, confirmed switches, memory warnings, rollback and recovery.'
