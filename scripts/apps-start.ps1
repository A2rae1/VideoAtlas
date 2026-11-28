param([switch]$SkipBuild,[switch]$SkipModels,[switch]$Local,[switch]$ControlOnly)
$ErrorActionPreference='Stop'
$root=Split-Path -Parent $PSScriptRoot
$python=Join-Path $root 'worker/.venv/Scripts/python.exe'
if(-not(Test-Path -LiteralPath $python)){& uv sync --project (Join-Path $root 'worker');if($LASTEXITCODE-ne0){throw 'Python environment setup failed'}}
& $python (Join-Path $PSScriptRoot 'init.py')
if($LASTEXITCODE-ne0){throw 'Project initialization failed'}
# Consume only this application's user-authorized configuration; never display it.
foreach($line in [IO.File]::ReadAllLines((Join-Path $root '.env'))){if($line-match'^([A-Z][A-Z0-9_]*)=(.*)$'){[Environment]::SetEnvironmentVariable($Matches[1],$Matches[2],'Process')}}
$controlPort=if($env:ATLAS_PORT){[int]$env:ATLAS_PORT}else{8096}
$workerPort=if($env:ATLAS_WORKER_PORT){[int]$env:ATLAS_WORKER_PORT}else{8097}
$controlUrl="http://127.0.0.1:$controlPort";$workerUrl="http://127.0.0.1:$workerPort"
$env:ATLAS_CONTROL_URL=$controlUrl;$env:ATLAS_WORKER=$workerUrl
$ports=if($ControlOnly){@($controlPort)}else{@($controlPort,$workerPort)}
$occupied=@(Get-NetTCPConnection -State Listen -LocalPort $ports -ErrorAction SilentlyContinue)
if($occupied.Count){throw '应用端口已被使用。请先使用 apps-stop.ps1 停止现有 VideoAtlas；不会停止未知进程。'}
if(-not$SkipBuild){
    & npm --prefix (Join-Path $root 'web') ci;if($LASTEXITCODE-ne0){throw 'Web dependencies failed'}
    & npm --prefix (Join-Path $root 'web') run build;if($LASTEXITCODE-ne0){throw 'Web build failed'}
    & mvn -B -ntp -f (Join-Path $root 'control/pom.xml') package -DskipTests;if($LASTEXITCODE-ne0){throw 'Control build failed'}
}
if(-not$SkipModels){& $python (Join-Path $PSScriptRoot 'prepare_models.py');if($LASTEXITCODE-ne0){throw 'Local models are not ready'}}
if($Local){
    $dbPath=(Join-Path $root '.local/dev-db/atlas').Replace('\','/')
    $env:ATLAS_DB_URL="jdbc:h2:file:$dbPath;MODE=MySQL;DATABASE_TO_LOWER=TRUE"
    $env:ATLAS_DB_USER='sa';$env:ATLAS_DB_PASSWORD='';$env:ATLAS_STORAGE='local';$env:ATLAS_QUEUE='local';$env:ATLAS_REDIS_ENABLED='false'
    $env:ATLAS_LOCAL_OBJECT_ROOT=Join-Path $root '.local/control/objects'
}else{
    & docker info --format '{{.ServerVersion}}' *> $null
    if($LASTEXITCODE-ne0){& docker desktop start --timeout 45;if($LASTEXITCODE-ne0){throw 'Docker is not available'}}
    & docker compose --env-file (Join-Path $root '.env') -f (Join-Path $root 'infra/compose.yml') up -d
    if($LASTEXITCODE-ne0){throw 'VideoAtlas middleware startup failed'}
    $deadline=(Get-Date).AddSeconds(120)
    do{$health=(& docker inspect videoatlas-mysql-1 --format '{{.State.Health.Status}}');if($health.Trim()-eq'healthy'){break};Start-Sleep -Milliseconds 700}while((Get-Date)-lt$deadline)
    if($health.Trim()-ne'healthy'){throw 'VideoAtlas database is not healthy'}
}
$private=Join-Path $root '.local';$processFile=Join-Path $private 'processes.json'
if(Test-Path -LiteralPath $processFile){
    $registered=Get-Content -LiteralPath $processFile -Raw | ConvertFrom-Json
    foreach($entry in $registered){if(Get-Process -Id $entry.id -ErrorAction SilentlyContinue){throw 'A registered VideoAtlas process is still present; stop it first'}}
}
$jar=Join-Path $root 'control/target/videoatlas-control-0.1.0.jar'
$runtime=Join-Path $private 'runtime/control.jar'
New-Item -ItemType Directory -Path (Split-Path -Parent $runtime) -Force | Out-Null
Copy-Item -LiteralPath $jar -Destination $runtime -Force
$control=Start-Process -FilePath (Get-Command java).Source -ArgumentList @('-Xms64m','-Xmx384m','-jar',"`"$runtime`"") -WorkingDirectory $root -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $private 'control.log') -RedirectStandardError (Join-Path $private 'control.err.log')
$env:PYTHONPATH=Join-Path $root 'worker/src'
$env:PYTHONUTF8='1';$env:HF_HUB_DISABLE_IMPLICIT_TOKEN='1';$env:OMP_NUM_THREADS='2'
$registered=@(@{id=$control.Id;role='control';marker=$runtime;started=$control.StartTime.ToUniversalTime().ToString('O')})
if(-not$ControlOnly){
    $agent=Start-Process -FilePath $python -ArgumentList @('-m','uvicorn','videoatlas.api:app','--host','127.0.0.1','--port',"$workerPort",'--log-level','warning') -WorkingDirectory $root -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $private 'worker.log') -RedirectStandardError (Join-Path $private 'worker.err.log')
    $registered+=@{id=$agent.Id;role='worker';marker='videoatlas.api:app';started=$agent.StartTime.ToUniversalTime().ToString('O')}
}
ConvertTo-Json -InputObject $registered|Set-Content -LiteralPath $processFile -Encoding utf8
$ready=$false;$deadline=(Get-Date).AddSeconds(90)
do{try{$health=Invoke-RestMethod "$controlUrl/actuator/health" -TimeoutSec 2;$ready=$health.status-eq'UP';if(-not$ControlOnly){$workerHealth=Invoke-RestMethod "$workerUrl/health" -TimeoutSec 2;$ready=$ready-and$workerHealth.worker_alive}}catch{$ready=$false};if(-not$ready){Start-Sleep -Milliseconds 700}}while(-not$ready-and(Get-Date)-lt$deadline)
if(-not$ready){throw 'VideoAtlas did not become healthy; inspect this project .local logs'}
Write-Output "VideoAtlas ready: $controlUrl"
