param([ValidateSet('start','stop')][string]$Action='start')
$ErrorActionPreference='Stop'
$root=Split-Path -Parent $PSScriptRoot
$registry=Join-Path $root '.local/processes.json'
$entries=if(Test-Path -LiteralPath $registry){@(Get-Content -LiteralPath $registry -Raw|ConvertFrom-Json)}else{@()}
$collectors=@($entries|Where-Object role -eq 'metrics')
if($Action-eq'stop'){
    foreach($entry in $collectors){
        $process=Get-CimInstance Win32_Process -Filter "ProcessId=$($entry.id)"
        if(-not$process){continue}
        $actual=Get-Process -Id $entry.id
        $recorded=if($entry.started-is[DateTime]){$entry.started.ToUniversalTime()}else{[DateTimeOffset]::Parse($entry.started).UtcDateTime}
        if([Math]::Abs(($actual.StartTime.ToUniversalTime()-$recorded).TotalSeconds)-gt2 -or $process.CommandLine.IndexOf($entry.marker,[StringComparison]::OrdinalIgnoreCase)-lt0){throw 'Metrics process identity changed; preserved'}
        foreach($child in @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$($entry.id)")){
            if($child.CommandLine-and$child.CommandLine.IndexOf($entry.marker,[StringComparison]::OrdinalIgnoreCase)-ge0){Stop-Process -Id $child.ProcessId -Force -ErrorAction SilentlyContinue}
        }
        Stop-Process -Id $entry.id -Force -ErrorAction SilentlyContinue
    }
    $entries=@($entries|Where-Object role -ne 'metrics')
    if(Test-Path -LiteralPath $registry){ConvertTo-Json -InputObject @($entries)|Set-Content -LiteralPath $registry -Encoding utf8}
    & docker compose --env-file (Join-Path $root '.env') -f (Join-Path $root 'infra/compose.yml') --profile observability stop grafana prometheus pushgateway
    if($LASTEXITCODE-ne0){throw 'Observability shutdown failed'}
}else{
    if(-not$entries.Count){throw 'Start the main application first'}
    foreach($entry in $collectors){if(Get-Process -Id $entry.id -ErrorAction SilentlyContinue){throw 'A metrics collector is already registered'}}
    & docker compose --env-file (Join-Path $root '.env') -f (Join-Path $root 'infra/compose.yml') --profile observability up -d grafana prometheus pushgateway
    if($LASTEXITCODE-ne0){throw 'Observability startup failed'}
    $script=Join-Path $root 'scripts/push_metrics.py'
    $env:PYTHONUTF8='1'
    $process=Start-Process -FilePath (Join-Path $root 'worker/.venv/Scripts/python.exe') -ArgumentList @("`"$script`"") -WorkingDirectory $root -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $root '.local/metrics-push.log') -RedirectStandardError (Join-Path $root '.local/metrics-push.err.log')
    $entries=@($entries|Where-Object role -ne 'metrics')
    $entries+=@{id=$process.Id;role='metrics';marker=$script;started=$process.StartTime.ToUniversalTime().ToString('O')}
    ConvertTo-Json -InputObject @($entries)|Set-Content -LiteralPath $registry -Encoding utf8
    Write-Output 'VideoAtlas dashboards: http://127.0.0.1:19300/d/videoatlas'
}
