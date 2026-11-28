param([int]$Device=0)
$ErrorActionPreference='Stop'
if($env:OS-ne'Windows_NT'){throw 'DirectML runtime requires Windows'}
$root=Split-Path -Parent $PSScriptRoot
$python=Join-Path $root 'worker/.venv/Scripts/python.exe'
$runtime=Join-Path $root '.local/ocr-runtime'
if(-not(Test-Path -LiteralPath $python)){throw 'Prepare the worker environment first'}
if(-not(Test-Path -LiteralPath (Join-Path $runtime 'onnxruntime/__init__.py'))){
    if((Test-Path -LiteralPath $runtime)-and@(Get-ChildItem -LiteralPath $runtime -Force).Count){throw 'The OCR runtime directory is not empty; inspect it before installation'}
    & uv pip install --python $python --target $runtime --no-deps 'onnxruntime-directml==1.24.4'
    if($LASTEXITCODE-ne0){throw 'OCR runtime installation failed'}
}
$oldPath=$env:PYTHONPATH
try{
    $env:PYTHONPATH="$runtime;$(Join-Path $root 'worker/src')"
    # EOF closes the private worker after the provider/model readiness check.
    '' | & $python -c 'import sys;from videoatlas.ocr_process import main;import io;sys.stdin=io.TextIOWrapper(io.BytesIO());main()' --device $Device
    if($LASTEXITCODE-ne0){throw 'OCR provider/model check failed; prepare local RapidOCR models and verify the DirectX adapter'}
}finally{$env:PYTHONPATH=$oldPath}
Write-Output 'OCR runtime ready. Configure OCR_DEVICE=dml, OCR_DML_RUNTIME=.local/ocr-runtime and OCR_DML_DEVICE with the verified adapter index.'
