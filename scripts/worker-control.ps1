param([ValidateSet('start','stop','restart')][string]$Action='restart',[ValidateSet('routed','all')][string]$SkillContext='routed')
$ErrorActionPreference='Stop'
$root=Split-Path -Parent $PSScriptRoot
$registry=Join-Path $root '.local/processes.json'
$entries=@(Get-Content -LiteralPath $registry -Raw | ConvertFrom-Json)
$worker=@($entries|Where-Object role -eq 'worker')
if($Action-ne'start'){
    foreach($entry in $worker){
        $process=Get-CimInstance Win32_Process -Filter "ProcessId=$($entry.id)"
        if(-not$process){continue}
        $actual=Get-Process -Id $entry.id
        $recorded=if($entry.started-is[DateTime]){$entry.started.ToUniversalTime()}else{[DateTimeOffset]::Parse($entry.started).UtcDateTime}
        if([Math]::Abs(($actual.StartTime.ToUniversalTime()-$recorded).TotalSeconds)-gt2 -or -not$process.CommandLine.Contains('videoatlas.api:app')){throw 'Worker process identity changed; preserved'}
        foreach($child in @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$($entry.id)")){
            if($child.CommandLine -and $child.CommandLine.Contains('videoatlas.api:app')){Stop-Process -Id $child.ProcessId -Force -ErrorAction SilentlyContinue}
        }
        Stop-Process -Id $entry.id -Force -ErrorAction SilentlyContinue
    }
    $entries=@($entries|Where-Object role -ne 'worker')
    ConvertTo-Json -InputObject @($entries) | Set-Content -LiteralPath $registry -Encoding utf8
}
if($Action-ne'stop'){
    if(@($entries|Where-Object role -eq 'worker').Count){throw 'A worker is already registered'}
    foreach($line in [IO.File]::ReadAllLines((Join-Path $root '.env'))){if($line-match'^([A-Z][A-Z0-9_]*)=(.*)$'){[Environment]::SetEnvironmentVariable($Matches[1],$Matches[2],'Process')}}
    $env:PYTHONPATH=Join-Path $root 'worker/src'
    $env:SKILL_CONTEXT_POLICY=$SkillContext
    $env:PYTHONUTF8='1';$env:HF_HUB_DISABLE_IMPLICIT_TOKEN='1';$env:OMP_NUM_THREADS='2'
    $python=Join-Path $root 'worker/.venv/Scripts/python.exe'
    $workerPort=if($env:ATLAS_WORKER_PORT){[int]$env:ATLAS_WORKER_PORT}else{8097}
    $agent=Start-Process -FilePath $python -ArgumentList @('-m','uvicorn','videoatlas.api:app','--host','127.0.0.1','--port',"$workerPort",'--log-level','warning') -WorkingDirectory $root -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $root '.local/worker.log') -RedirectStandardError (Join-Path $root '.local/worker.err.log')
    $entries+=@{id=$agent.Id;role='worker';marker='videoatlas.api:app';started=$agent.StartTime.ToUniversalTime().ToString('O')}
    ConvertTo-Json -InputObject @($entries) | Set-Content -LiteralPath $registry -Encoding utf8
}
Write-Output "VideoAtlas worker action completed: $Action"
