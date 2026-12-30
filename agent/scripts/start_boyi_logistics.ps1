# Windows PowerShell 5.1. Both directions carry UTF-8 MCP frames, never shell command text.
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][ValidatePattern('^/home/[a-z0-9_-]+/[a-zA-Z0-9_./-]+$')][string]$Repository,
    [Parameter(Mandatory=$true)][ValidatePattern('^/home/[a-z0-9_-]+/[a-zA-Z0-9_./-]+/bin/python$')][string]$Interpreter,
    [switch]$UseInstalledMenu,
    [switch]$EnablePrivateReads
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$exitCode = 1
$child = $null
$start = $null
$entry = $null
try {
    if ($Repository.Contains('..') -or $Interpreter.Contains('..') -or
        $Repository.Contains('//') -or $Interpreter.Contains('//') -or
        ($Repository.Split('/')[2] -cne $Interpreter.Split('/')[2])) { throw 'Invalid path' }
    $start = [System.Diagnostics.ProcessStartInfo]::new()
    $start.FileName = [System.IO.Path]::Combine($env:SystemRoot, 'System32', 'wsl.exe')
    $start.WorkingDirectory = $env:USERPROFILE
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardInput = $true
    $start.RedirectStandardOutput = $true
    $isolation = if ($EnablePrivateReads) { '' } else { '-u BOYI_MCP_WORKSTATION_KEY ' }
    $menuOption = if ($UseInstalledMenu) { ' --installed-menu' } else { '' }
    $start.Arguments = "-d Ubuntu --cd $Repository --exec /usr/bin/env ${isolation}PYTHONPATH=$Repository/agent:$Repository PYTHON_DOTENV_DISABLED=1 $Interpreter -sB -m scripts.boyi_mcp_unified$menuOption"
    $start.EnvironmentVariables.Remove('BOYI_MCP_WORKSTATION_KEY')
    $start.EnvironmentVariables['WSLENV'] = ''
    if ($EnablePrivateReads) {
        $vault = [Windows.Security.Credentials.PasswordVault, Windows.Security.Credentials, ContentType=WindowsRuntime]::new()
        $entry = $vault.Retrieve('Boyi.PrivateRead.v1', 'codex-private-read')
        $entry.RetrievePassword()
        if ($entry.Password -cnotmatch '^[A-Za-z0-9._~-]{43,256}$') { throw 'Unavailable' }
        $start.EnvironmentVariables['BOYI_MCP_WORKSTATION_KEY'] = $entry.Password
        $start.EnvironmentVariables['WSLENV'] = 'BOYI_MCP_WORKSTATION_KEY/u'
    }
    $child = [System.Diagnostics.Process]::Start($start)
    $start.EnvironmentVariables.Remove('BOYI_MCP_WORKSTATION_KEY')
    $entry = $null
    $toClient = $child.StandardOutput.BaseStream.CopyToAsync([Console]::OpenStandardOutput())
    $stdinStream = [Console]::OpenStandardInput()
    $buffer = [byte[]]::new(8192)
    while (!$child.HasExited) {
        $length = $stdinStream.Read($buffer, 0, $buffer.Length)
        if ($length -eq 0) { break }
        $child.StandardInput.BaseStream.Write($buffer, 0, $length)
        $child.StandardInput.BaseStream.Flush()
    }
    $child.StandardInput.Close()
    $null = $toClient.GetAwaiter().GetResult()
    $child.WaitForExit()
    $exitCode = $child.ExitCode
} catch {
    [Console]::Error.WriteLine('Boyi MCP could not start. Check the approved installation and the private-read binding.')
} finally {
    if ($null -ne $start) { $start.EnvironmentVariables.Remove('BOYI_MCP_WORKSTATION_KEY') }
    $entry = $null
    if ($null -ne $child) {
        try { $child.StandardInput.Close() } catch {}
        $child.Dispose()
    }
}
exit $exitCode
