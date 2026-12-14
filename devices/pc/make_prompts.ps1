param([Parameter(Mandatory)][string]$OutputDirectory)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Speech
$dest = [System.IO.Directory]::CreateDirectory($OutputDirectory).FullName
$message = [System.IO.File]::ReadAllText((Join-Path $PSScriptRoot "test_message.txt"), [Text.Encoding]::UTF8).Trim()
$sp = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    $voice = $sp.GetInstalledVoices() |
        Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.Name -eq 'zh-CN' } |
        Select-Object -First 1
    if (-not $voice) { throw "Install a local Mandarin voice (zh-CN) first." }
    $sp.SelectVoice($voice.VoiceInfo.Name)
    foreach ($hz in @(8000, 16000)) {
        $fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(
            $hz,
            [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
            [System.Speech.AudioFormat.AudioChannel]::Mono
        )
        $output = [System.IO.Path]::Combine($dest, "test-message-$hz.wav")
        if (Test-Path -LiteralPath $output) { throw "Choose an empty output directory." }
        $sp.SetOutputToWaveFile($output, $fmt)
        $sp.Speak($message)
        $sp.SetOutputToNull()
    }
} finally {
    $sp.Dispose()
}
