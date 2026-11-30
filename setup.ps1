param([string]$Python, [switch]$SkipOfflineModels)

$ErrorActionPreference = 'Stop'
$venv = Join-Path $PSScriptRoot '.venv'
$venvPython = Join-Path $venv 'Scripts\python.exe'
if (-not (Test-Path -LiteralPath $venvPython)) {
    if (-not $Python) {
        $bundled = Join-Path $env:USERPROFILE '.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe'
        if (Test-Path -LiteralPath $bundled) {
            $Python = $bundled
        } else {
            $Python = (Get-Command python).Source
        }
    }
    & $Python -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the virtual environment.' }
}

& $venvPython -m pip install -r (Join-Path $PSScriptRoot 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'Could not install the dependencies.' }

if (-not $SkipOfflineModels) {
    & $venvPython (Join-Path $PSScriptRoot 'prepare_models.py')
    if ($LASTEXITCODE -ne 0) { throw 'Could not prepare the offline models.' }
}
