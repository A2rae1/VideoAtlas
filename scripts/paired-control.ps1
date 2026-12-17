$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
if (Get-NetTCPConnection -State Listen -LocalPort 18196 -ErrorAction SilentlyContinue) { throw 'Evaluation port busy' }
$dir = Join-Path $root '.local/paired-control'
New-Item -ItemType Directory -Path $dir -Force | Out-Null
$env:ATLAS_PORT = '18196'
$env:ATLAS_BIND = '127.0.0.1'
$env:ATLAS_DATA = $dir
$env:ATLAS_DB_URL = 'jdbc:h2:file:' + (Join-Path $dir 'db').Replace('\','/') + ';MODE=MySQL;DATABASE_TO_LOWER=TRUE'
$env:ATLAS_STORAGE = 'local'
$env:ATLAS_QUEUE = 'local'
$env:ATLAS_REDIS_ENABLED = 'false'
$env:SPRING_CONFIG_IMPORT = 'file:./.env[.properties]'
$jar = Join-Path $root 'control/target/videoatlas-control-0.1.0.jar'
$proc = Start-Process -FilePath (Get-Command java).Source -ArgumentList @('-Xms64m','-Xmx384m','-jar', "`"$jar`"") -WorkingDirectory $root -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $dir 'server.log') -RedirectStandardError (Join-Path $dir 'server.err.log')
$proc.Id
