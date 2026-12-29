# Windows PowerShell 5.1, started by the local Codex MCP client over stdio.
# Only the single credential provisioned for this dedicated workstation is used.
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][ValidatePattern('^/home/[a-z0-9_-]+/[a-zA-Z0-9_./-]+$')][string]$Repository,
    [Parameter(Mandatory=$true)][ValidatePattern('^/home/[a-z0-9_-]+/[a-zA-Z0-9_./-]+/bin/python$')][string]$Interpreter
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try {
    if ($Repository.Contains('..') -or $Interpreter.Contains('..')) { throw 'Invalid path' }
    $vault = [Windows.Security.Credentials.PasswordVault,Windows.Security.Credentials,ContentType=WindowsRuntime]::new()
    $scoped = $vault.Retrieve('Boyi.OrderDraft.v1', 'codex-draft')
    $scoped.RetrievePassword()
    if ($scoped.Password -cnotmatch '^[A-Za-z0-9._~-]{43,256}$') { throw 'Invalid credential' }
    $start = [System.Diagnostics.ProcessStartInfo]::new()
    $start.FileName = [System.IO.Path]::Combine($env:SystemRoot, 'System32', 'wsl.exe')
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.WorkingDirectory = $env:USERPROFILE
    $start.Arguments = "-d Ubuntu --cd $Repository/agent --exec $Interpreter -sBE -m scripts.boyi_mcp_draft_client"
    $start.EnvironmentVariables['WSLENV'] = 'BOYI_MCP_WORKSTATION_KEY/u'
    $start.EnvironmentVariables['BOYI_MCP_WORKSTATION_KEY'] = $scoped.Password
    $process = [System.Diagnostics.Process]::Start($start)
    $start.EnvironmentVariables.Remove('BOYI_MCP_WORKSTATION_KEY')
    $scoped = $null
    $process.WaitForExit()
    exit $process.ExitCode
} catch {
    [Console]::Error.WriteLine('Boyi draft connection is unavailable. Check this workstation and its private authorization.')
    exit 1
}
