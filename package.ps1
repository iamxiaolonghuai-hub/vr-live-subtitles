param([string]$OutputDirectory)

$ErrorActionPreference = 'Stop'

$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    & (Join-Path $PSScriptRoot 'setup.ps1')
}

& $python -m pip install --disable-pip-version-check PyInstaller==6.22.3
if ($LASTEXITCODE -ne 0) { throw 'Could not install PyInstaller.' }

& $python (Join-Path $PSScriptRoot 'prepare_models.py')
if ($LASTEXITCODE -ne 0) { throw 'Could not prepare the bundled models.' }

$buildRoot = Join-Path $PSScriptRoot 'build'
$staging = Join-Path $buildRoot 'exe-staging'
$dist = if ($OutputDirectory) { [System.IO.Path]::GetFullPath($OutputDirectory) } else { Join-Path $PSScriptRoot 'dist' }
New-Item -ItemType Directory -Path $buildRoot -Force | Out-Null

$packOptions = @(
    '--onefile'
    '--windowed'
    '--noupx'
    '--noconfirm'
    '--name', 'VRLiveSubtitles'
    '--distpath', $staging
    '--workpath', $buildRoot
    '--specpath', $buildRoot
    '--add-data', "$(Join-Path $PSScriptRoot 'style.qss'):."
    '--add-data', "$(Join-Path $PSScriptRoot '.models\whisper-small'):.models/whisper-small"
    '--add-data', "$(Join-Path $PSScriptRoot '.models\translate-en_zh-1_9'):.models/translate-en_zh-1_9"
    '--add-data', "$(Join-Path $PSScriptRoot '.models\translate-ja_en-1_1'):.models/translate-ja_en-1_1"
    '--collect-data', 'faster_whisper'
    '--collect-binaries', 'ctranslate2'
    '--add-binary', "$(Join-Path $PSScriptRoot '.venv\Lib\site-packages\openvr\libopenvr_api_64.dll'):openvr"
)

$tlsPolicy = & $python -c "from pathlib import Path; import ssl; print(Path(ssl.__file__).with_name('codex-rejected-cas.pem'))"
if ($LASTEXITCODE -ne 0) { throw 'Could not locate the Python TLS runtime files.' }
if (Test-Path -LiteralPath $tlsPolicy -PathType Leaf) {
    # The bundled Python SSLContext loads this trust policy beside its module.
    $packOptions += @('--add-data', "${tlsPolicy}:.")
}
$packOptions += (Join-Path $PSScriptRoot 'app.py')

& $python -m PyInstaller @packOptions
if ($LASTEXITCODE -ne 0) { throw 'Could not build VRLiveSubtitles.exe.' }

$executable = Join-Path $dist 'VRLiveSubtitles.exe'
New-Item -ItemType Directory -Path $dist -Force | Out-Null
Move-Item -LiteralPath (Join-Path $staging 'VRLiveSubtitles.exe') -Destination $executable -Force
Get-Item -LiteralPath $executable
