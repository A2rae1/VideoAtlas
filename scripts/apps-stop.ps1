param([switch]$NativeOnly)
$ErrorActionPreference='Stop'
$root=Split-Path -Parent $PSScriptRoot
$registry=Join-Path $root '.local/processes.json'
if(Test-Path -LiteralPath $registry){
    foreach($entry in (Get-Content -LiteralPath $registry -Raw | ConvertFrom-Json)){
        $process=Get-CimInstance Win32_Process -Filter "ProcessId=$($entry.id)"
        if(-not$process){continue}
        $actual=Get-Process -Id $entry.id
        $recorded=if($entry.started -is [DateTime]){$entry.started.ToUniversalTime()}else{[DateTimeOffset]::Parse($entry.started).UtcDateTime}
        $sameTime=[Math]::Abs(($actual.StartTime.ToUniversalTime()-$recorded).TotalSeconds)-lt2
        if(-not$sameTime -or $process.CommandLine.IndexOf($entry.marker,[StringComparison]::OrdinalIgnoreCase)-lt0){throw 'Registered PID no longer belongs to VideoAtlas; preserved'}
        # Windows virtualenv launchers spawn a second Python process. Stop only
        # verified descendants carrying this application's command marker.
        $children=@(Get-CimInstance Win32_Process -Filter "ParentProcessId=$($entry.id)")
        foreach($child in $children){
            if($child.CommandLine -and $child.CommandLine.IndexOf($entry.marker,[StringComparison]::OrdinalIgnoreCase)-ge0){
                Stop-Process -Id $child.ProcessId -Force -ErrorAction SilentlyContinue
            }
        }
        Stop-Process -Id $entry.id -Force -ErrorAction SilentlyContinue
    }
    Remove-Item -LiteralPath $registry -Force
}
if(-not$NativeOnly){
    & docker compose --env-file (Join-Path $root '.env') -f (Join-Path $root 'infra/compose.yml') -f (Join-Path $root 'infra/compose.apps.yml') --profile observability --profile search stop
    if($LASTEXITCODE-ne0){throw 'VideoAtlas middleware stop failed'}
}
Write-Output 'VideoAtlas stopped; data retained.'

