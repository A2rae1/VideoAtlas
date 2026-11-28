param([switch]$MySql,[switch]$Integration)
$ErrorActionPreference='Stop'
$root=Split-Path -Parent $PSScriptRoot
$logs=Join-Path $root '.local/verification'
New-Item -ItemType Directory -Path $logs -Force | Out-Null
function Check-Exit($label){if($LASTEXITCODE-ne0){throw "$label failed; see this project's .local/verification logs"}}
& npm --prefix (Join-Path $root 'web') ci > (Join-Path $logs 'npm.log') 2>&1;Check-Exit 'Web setup'
& npm --prefix (Join-Path $root 'web') test > (Join-Path $logs 'web-tests.log') 2>&1;Check-Exit 'Web tests'
& npm --prefix (Join-Path $root 'web') run build > (Join-Path $logs 'web-build.log') 2>&1;Check-Exit 'Web build'
$python=Join-Path $root 'worker/.venv/Scripts/python.exe'
& (Join-Path $root 'worker/.venv/Scripts/ruff.exe') check (Join-Path $root 'worker/src') (Join-Path $root 'worker/tests') (Join-Path $root 'scripts') > (Join-Path $logs 'python-lint.log') 2>&1;Check-Exit 'Python static checks'
& $python -m pytest (Join-Path $root 'worker/tests') -q > (Join-Path $logs 'python-tests.log') 2>&1;Check-Exit 'Python tests'
if($MySql){
    foreach($line in [IO.File]::ReadAllLines((Join-Path $root '.env'))){if($line-match'^([A-Z][A-Z0-9_]*)=(.*)$'){[Environment]::SetEnvironmentVariable($Matches[1],$Matches[2],'Process')}}
    # This separate test schema contains only disposable contract-test data.
    & docker exec videoatlas-mysql-1 sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot -e "CREATE DATABASE IF NOT EXISTS videoatlas_test CHARACTER SET utf8mb4; GRANT ALL ON videoatlas_test.* TO videoatlas;"' > (Join-Path $logs 'mysql-test-setup.log') 2>&1
    Check-Exit 'MySQL test schema'
    $env:ATLAS_MYSQL_TEST='true'
}
try {
    & mvn -B -ntp -f (Join-Path $root 'control/pom.xml') test > (Join-Path $logs 'java-tests.log') 2>&1;Check-Exit 'Java tests'
} finally {Remove-Item Env:ATLAS_MYSQL_TEST -ErrorAction SilentlyContinue}
if($Integration){
    $env:PYTHONUTF8='1'
    & $python (Join-Path $PSScriptRoot 'integration.py') > (Join-Path $logs 'integration.log') 2>&1;Check-Exit 'Running product integration'
}
Write-Output 'VideoAtlas verification passed; results are in .local/verification.'
