param([Parameter(Mandatory=$true)][string]$TextFile,[Parameter(Mandatory=$true)][string]$OutputFile)
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Speech
$speaker=New-Object System.Speech.Synthesis.SpeechSynthesizer
try{
    $voice=$speaker.GetInstalledVoices() | Where-Object {$_.VoiceInfo.Culture.Name-eq'zh-CN'} | Select-Object -First 1
    if($voice){$speaker.SelectVoice($voice.VoiceInfo.Name)}
    $speaker.Rate=0
    $speaker.SetOutputToWaveFile($OutputFile)
    $speaker.Speak([IO.File]::ReadAllText($TextFile,[Text.Encoding]::UTF8))
}finally{$speaker.Dispose()}
