# Run in a new PowerShell 7 process. No installation on the host.
[CmdletBinding()]
param([Parameter(Mandatory)][string]$Destination,[Parameter(Mandatory)][string]$OriginalVoice)
$ErrorActionPreference = 'Stop'
$lab = [IO.Path]::GetFullPath($Destination)
$voice = [IO.Path]::GetFullPath($OriginalVoice)
if ((Test-Path -LiteralPath $lab) -or $lab -notmatch '^[A-Za-z]:\\[A-Za-z0-9-]+$') { throw 'Choose a new, short root directory' }
$volume = Get-Volume -DriveLetter $lab[0]
if ($volume.FileSystem -ne 'NTFS' -or $volume.SizeRemaining -lt 35GB) {throw 'Use NTFS with 35 GiB or more free'}
if ((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory -lt 3MB) {throw 'Not enough free memory to build'}
if (!(Test-Path -LiteralPath "$voice\SHA256SUMS.txt")) {throw 'An intact Boyi Voice release is required'}
$dl = Join-Path $lab 'build'
$vm = Join-Path $lab 'vm'
$py = Join-Path $voice 'runtime\python\python.exe'
$null = New-Item -ItemType Directory -Path $lab
$owner=[Security.Principal.WindowsIdentity]::GetCurrent().User
$acl=Get-Acl -LiteralPath $lab
$acl.SetAccessRuleProtection($true,$false)
foreach($sid in @($owner,[Security.Principal.SecurityIdentifier]'S-1-5-18',[Security.Principal.SecurityIdentifier]'S-1-5-32-544')){
    $rule=[Security.AccessControl.FileSystemAccessRule]::new($sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow')
    $acl.AddAccessRule($rule)
}
Set-Acl -LiteralPath $lab -AclObject $acl
foreach($path in @($lab)) {
 $applied=Get-Acl -LiteralPath $path
 $others=@($applied.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]) | Where-Object { $_.IdentityReference.Value -notin @($owner.Value,'S-1-5-18','S-1-5-32-544') })
 if($others.Count){throw 'Unexpected ACL'}
}
Write-Output 'Folder access verified'
$null = New-Item -ItemType Directory -Path $dl,$vm
$env:TEMP=$env:TMP=$env:HOME=$dl
function Assert-BoyiNative {
    if ($LASTEXITCODE -ne 0) {throw "Native process failed ($LASTEXITCODE)"}
}
function Get-BoyiArtifact([string]$Name, [string]$Uri, [string]$Digest) {
    $dest = Join-Path $dl $Name
    curl.exe --fail --silent --show-error --location --proto '=https' --proto-redir '=https' --connect-timeout 10 --max-time 900 --retry 2 -o $dest $Uri
    Assert-BoyiNative
    $algorithm = if ($Digest.Length -eq 128) { 'SHA512' } else { 'SHA256' }
    if ((Get-FileHash -LiteralPath $dest -Algorithm $algorithm).Hash -ne $Digest) {throw "Checksum mismatch for $Name"}
}

Get-BoyiArtifact '7zip.deb' 'https://archive.ubuntu.com/ubuntu/pool/universe/7/7zip/7zip_23.01+dfsg-11_amd64.deb' '0f79450d81e64326a862a8645ae1613890e486115101e51e41ca07d929388d87'
Get-BoyiArtifact 'qemu.exe' 'https://qemu.weilnetz.de/w64/qemu-w64-setup-20261218.exe' 'ce9e978ccf715a9cb987c7097ce7e99eb60567af771672eb215895943e89e3e0fa86dafa21394cd4dcfcb9b3f796515c43daa3dd1bef8983917bcc0466a6d2c8'
Get-BoyiArtifact 'alpine.qcow2' 'https://dl-cdn.alpinelinux.org/alpine/v3.22/releases/cloud/nocloud_alpine-3.22.4-x86_64-bios-cloudinit-r0.qcow2' 'd0ddf1faae4d44aee3ad6621f166bd414c2f99b6974fb455408612d59cbb31a5390ca259800ac0c6b60505493880ed6de8beb986f6d0883b26c8e84ce75a266c'
Get-BoyiArtifact 'pycdlib.zip' 'https://files.pythonhosted.org/packages/0c/dd/95557c0e3bad0e8ba10c0f17d9deffb139b106eda528a744e544799cbbfb/pycdlib-1.14.0-py2.py3-none-any.whl' 'a905827335f0066af3fd416c5cf9b1f29dffaf4d0914b714555213d1809f38d4'
wsl.exe -d Ubuntu --cd $dl -- dpkg-deb -x 7zip.deb extract
Assert-BoyiNative
wsl.exe -d Ubuntu --cd $dl -- env "TMPDIR=/mnt/$($lab.Substring(0,1).ToLowerInvariant())/$($lab.Substring(3))/build" ./extract/usr/lib/7zip/7z x -y -o../vm/qemu qemu.exe qemu-system-x86_64.exe qemu-img.exe '*.dll' 'share/*' 'COPYING*' 'LICENSE*' '-xr!share/doc' '-xr!share/man' '-xr!share/locale'
Assert-BoyiNative
& $py -B -X utf8 "$PSScriptRoot\image.py" "$dl\image"
Assert-BoyiNative
& $py -B -X utf8 "$PSScriptRoot\seed.py" $lab
Assert-BoyiNative
& $py -B -X utf8 "$PSScriptRoot\provision.py" $lab
Assert-BoyiNative
& $py -B -X utf8 "$PSScriptRoot\voice_copy.py" $voice "$lab\voice"
Assert-BoyiNative
Copy-Item "$PSScriptRoot\..\pc\workstation\*.py" -Destination "$lab\voice\engine\workstation" -Force
Copy-Item -LiteralPath "$PSScriptRoot\labcontrol.py" -Destination "$lab\voice\engine\labcontrol.py"
Copy-Item -LiteralPath "$PSScriptRoot\GUIDE.txt" -Destination "$lab\使用说明.txt"
& "$env:SystemRoot\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /utf8output /target:winexe /platform:x64 /optimize+ /codepage:65001 /r:System.Windows.Forms.dll /r:System.Drawing.dll "/out:$lab\博益AI客服.exe" "$PSScriptRoot\Launcher.cs"
Assert-BoyiNative
& "$lab\voice\runtime\python\python.exe" -B -X utf8 -u "$PSScriptRoot\verify_guest.py" $lab
Assert-BoyiNative
$test = Start-Process -FilePath "$lab\博益AI客服.exe" -ArgumentList '--verify' -PassThru -Wait -WindowStyle Hidden
if ($test.ExitCode) {throw 'Launcher check failed'}
Write-Output 'Diagnostic boot and launcher verified. Remove build and vm\seed.iso after verification. Full integration needs a separate authorized test.'
