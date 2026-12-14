# Run under Windows PowerShell 7. Confine downloads and SDK state to an empty build workspace.
param([Parameter(Mandatory)][string]$Workspace)
$ErrorActionPreference = 'Stop'
$work = [IO.Path]::GetFullPath($Workspace)
if (Test-Path -LiteralPath $work) { throw 'Choose a new workspace directory' }
$stage = Join-Path $work 'build'
$root = Join-Path $work 'Boyi-Voice'
$python = Join-Path $root 'runtime\python'
$vendor = Join-Path $root 'engine\vendor'
foreach ($path in $stage,$root,$python,$vendor,"$stage\tmp","$stage\src","$root\models","$root\engine\workstation"){
    New-Item -ItemType Directory -Path $path -Force | Out-Null
}
$env:TMP=$env:TEMP="$stage\tmp"
$env:APPDATA="$stage\appdata"
$env:LOCALAPPDATA="$stage\local"
$env:NUGET_PACKAGES="$stage\nuget"
$env:DOTNET_CLI_HOME="$stage\cli"
$env:DOTNET_CLI_TELEMETRY_OPTOUT='1'
$env:DOTNET_CLI_WORKLOAD_UPDATE_NOTIFY_DISABLE='true'
$env:DOTNET_NOLOGO='1'
$env:PYTHONNOUSERSITE='1'
$env:PYTHONDONTWRITEBYTECODE='1'
$env:PYTHONUTF8='1'
function Assert-VoiceExit {
    if($LASTEXITCODE -ne 0){ throw "Build command failed ($LASTEXITCODE)" }
}
$lock=Get-Content -LiteralPath "$PSScriptRoot\portable.lock.json" -Raw | ConvertFrom-Json
foreach($row in $lock){
    if($row.file -match '(^[\\/]|:|\.\.)' -or $row.url -notlike 'https://*'){throw 'Invalid source'}
    $dest=if ($row.file.Contains('/')) { Join-Path "$root\models" $row.file } else { Join-Path $stage $row.file }
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dest) | Out-Null
    & curl.exe --fail --location --proto '=https' --proto-redir '=https' --retry 2 --connect-timeout 12 --max-time 1800 --silent --show-error -o $dest $row.url
    Assert-VoiceExit
    $algo=if($row.sha512){'SHA512'}else{'SHA256'}
    if((Get-FileHash -LiteralPath $dest -Algorithm $algo).Hash -ne $row.$algo){throw "Invalid digest $($row.file)"}
}
[IO.Compression.ZipFile]::ExtractToDirectory("$stage\py.zip",$python)
[IO.Compression.ZipFile]::ExtractToDirectory("$stage\sdk.zip","$stage\dotnet")
[IO.Compression.ZipFile]::ExtractToDirectory("$stage\pip.zip","$stage\pip")
foreach($name in 'matcha','cosy'){[IO.Compression.ZipFile]::ExtractToDirectory("$stage\$name.zip","$stage\src")}
$py="$python\python.exe"
if ((Get-AuthenticodeSignature -LiteralPath $py).Status -ne 'Valid'){throw 'Invalid interpreter signature'}
@('python311.zip','.','Lib/site-packages','../../engine','../../engine/vendor') | Set-Content -Encoding Ascii "$python\python311._pth"
$wheels=Get-ChildItem -LiteralPath $stage -Filter '*.whl' -File
& $py -B -c 'import sys,runpy;sys.path.insert(0,sys.argv.pop(1));runpy.run_module("pip",run_name="__main__")' "$stage\pip" --isolated install --disable-pip-version-check --no-deps --no-index --no-cache-dir --no-compile --no-warn-script-location --target "$python\Lib\site-packages" @($wheels.FullName)
Assert-VoiceExit
if(Test-Path "$python\Lib\site-packages\bin"){Move-Item -LiteralPath "$python\Lib\site-packages\bin" -Destination "$stage\scripts"}
foreach($file in Get-ChildItem -LiteralPath $stage -Filter '*.tar.gz'){
    & $py -B -c 'import tarfile,sys; tarfile.open(sys.argv[1]).extractall(sys.argv[2],filter="data")' $file.FullName "$stage\src"
    Assert-VoiceExit
}
& $py -B "$PSScriptRoot\prepare_sources.py" "$stage\src" $root
Assert-VoiceExit
Copy-Item "$PSScriptRoot\desktop" "$stage\desktop" -Recurse
Copy-Item "$PSScriptRoot\hfp_trial.py" "$root\engine"
Copy-Item "$PSScriptRoot\workstation\*.py" "$root\engine\workstation"
Copy-Item "$PSScriptRoot\portable.lock.json" $root
Copy-Item "$PSScriptRoot\PORTABLE.txt" "$root\使用说明.txt"
& "$stage\dotnet\dotnet.exe" publish "$stage\desktop\BoyiVoice.csproj" -o "$root\app" -c Release --self-contained true -p:NuGetAudit=false --disable-build-servers
Assert-VoiceExit
foreach($module in 'microsoft.netcore.app.runtime.win-x64','microsoft.windowsdesktop.app.runtime.win-x64'){
    foreach($file in Get-ChildItem "$stage\nuget\$module\8.0.34" -File | Where-Object {$_.Name -like 'LICENSE*' -or $_.Name -like 'THIRD*'}){
        Copy-Item -LiteralPath $file.FullName -Destination "$root\licenses\$module-$($file.Name)"
    }
}
& $py -B "$PSScriptRoot\make_launcher.py" $root
Assert-VoiceExit
& $py -B -c 'from workstation.__main__ import isolate;import runpy,sys;isolate();runpy.run_path(sys.argv[1],run_name="__main__")' "$PSScriptRoot\cache_prompts.py"
Assert-VoiceExit
& $py -B "$PSScriptRoot\verify_workstation.py"
Assert-VoiceExit
& $py -B "$PSScriptRoot\pack_portable.py" $root "$work\Boyi-Voice-Portable-V1.0.zip"
Assert-VoiceExit
