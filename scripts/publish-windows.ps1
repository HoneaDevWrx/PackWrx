param(
    [string]$Version = "1.0.0",
    [string]$Runtime = "win-x64",
    [string]$OutputDir = "",
    [string]$AzureMetadataPath = ""
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $ScriptDir
$CleanVersion = $Version.Trim().TrimStart('v', 'V')
if ([string]::IsNullOrWhiteSpace($OutputDir)) {
    $OutputDir = Join-Path $RepoRoot "artifacts"
}
New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null

$StageDir = Join-Path $OutputDir "stage-$Runtime"
if (Test-Path $StageDir) {
    Remove-Item -Path $StageDir -Recurse -Force
}
$PkgStage = Join-Path $StageDir "package"
$BinStage = Join-Path $StageDir "bin"
New-Item -ItemType Directory -Force -Path $PkgStage, $BinStage | Out-Null

Write-Host "Staging PackWrx distributable source package ($CleanVersion, $Runtime)..." -ForegroundColor Cyan
Copy-Item (Join-Path $RepoRoot "pyproject.toml") (Join-Path $PkgStage "pyproject.toml") -Force
Copy-Item (Join-Path $RepoRoot "LICENSE") (Join-Path $PkgStage "LICENSE") -Force
Copy-Item (Join-Path $RepoRoot "README.md") (Join-Path $PkgStage "README.md") -Force
Copy-Item (Join-Path $RepoRoot "LICENSE") (Join-Path $StageDir "LICENSE") -Force

foreach ($folder in @("src", "docs", "examples", "assets")) {
    $srcFolder = Join-Path $RepoRoot $folder
    if (Test-Path $srcFolder) {
        $dstFolder = Join-Path $PkgStage $folder
        Copy-Item $srcFolder $dstFolder -Recurse -Force
    }
}

# Remove any transient caches or build artifacts inside staged copy
Get-ChildItem -Path $PkgStage -Recurse -Directory -Force |
    Where-Object { $_.Name -in '__pycache__', '.pytest_cache', '.venv', 'build', 'dist', 'artifacts' -or $_.Name -like '*.egg-info' } |
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

$CmdWrapper = @'
@echo off
setlocal enabledelayedexpansion
for %%I in ("%~dp0..") do set "PACKWRX_HOME=%%~fI"
set "VENV_PY=%PACKWRX_HOME%\.venv\Scripts\python.exe"

if defined PACKWRX_PYTHON (
  if exist "%PACKWRX_PYTHON%" (
    "%PACKWRX_PYTHON%" -m packwrx %*
    exit /b !ERRORLEVEL!
  )
)

if not exist "%VENV_PY%" (
  where py >nul 2>nul
  if !ERRORLEVEL! EQU 0 (
    py -3 -m venv "%PACKWRX_HOME%\.venv"
  ) else (
    python -m venv "%PACKWRX_HOME%\.venv"
  )
  if !ERRORLEVEL! NEQ 0 (
    echo ERROR: Python 3.11+ is required to initialize PackWrx on first run. 1>&2
    exit /b 1
  )
  "%VENV_PY%" -m pip install --upgrade pip
  if !ERRORLEVEL! NEQ 0 exit /b !ERRORLEVEL!
  "%VENV_PY%" -m pip install "%PACKWRX_HOME%\package"
  if !ERRORLEVEL! NEQ 0 exit /b !ERRORLEVEL!
)

"%VENV_PY%" -m packwrx %*
exit /b !ERRORLEVEL!
'@
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText((Join-Path $BinStage "packwrx.cmd"), ($CmdWrapper -replace "`r?`n", "`r`n"), $utf8NoBom)

$PackWrxManifest = Join-Path $RepoRoot "installer\packwrx.packwrx.json"
$SetupFileName = "PackWrx-Setup-$CleanVersion-$Runtime.exe"
$SetupExe = Join-Path $OutputDir $SetupFileName
$PortableZip = Join-Path $OutputDir "PackWrx-$CleanVersion-$Runtime-portable.zip"

if (Test-Path $PortableZip) { Remove-Item $PortableZip -Force }
Compress-Archive -Path (Join-Path $StageDir "*") -DestinationPath $PortableZip -CompressionLevel Optimal
Write-Host "Created Windows Portable Zip: $PortableZip" -ForegroundColor Green

$localVenvPy = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$packwrxExe = Get-Command packwrx -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source

Write-Host "Building PackWrx modern Windows self-installer ($SetupFileName)..." -ForegroundColor Cyan
if (-not [string]::IsNullOrWhiteSpace($env:PACKWRX_PYTHON) -and (Test-Path $env:PACKWRX_PYTHON)) {
    & $env:PACKWRX_PYTHON -m packwrx build $PackWrxManifest --version $CleanVersion --source-dir $StageDir --output-dir $OutputDir --output-name $SetupFileName --platform windows
} elseif (Test-Path $localVenvPy) {
    & $localVenvPy -m packwrx build $PackWrxManifest --version $CleanVersion --source-dir $StageDir --output-dir $OutputDir --output-name $SetupFileName --platform windows
} elseif ($packwrxExe) {
    & $packwrxExe build $PackWrxManifest --version $CleanVersion --source-dir $StageDir --output-dir $OutputDir --output-name $SetupFileName --platform windows
} else {
    & python -m packwrx build $PackWrxManifest --version $CleanVersion --source-dir $StageDir --output-dir $OutputDir --output-name $SetupFileName --platform windows
}
if ($LASTEXITCODE -ne 0) { throw "PackWrx self-installer build failed with exit code $LASTEXITCODE" }

if (-not (Test-Path $SetupExe)) {
    throw "Expected installer not found at $SetupExe"
}

Get-ChildItem -Path $OutputDir -File |
    Where-Object { $_.Name -in $SetupFileName, (Split-Path $PortableZip -Leaf) } |
    Sort-Object Name |
    ForEach-Object {
        $h = (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        "$h  $($_.Name)"
    } | Set-Content -Path (Join-Path $OutputDir "SHA256SUMS-windows.txt") -Encoding UTF8

Write-Host "PackWrx Windows distributables ready in: $OutputDir" -ForegroundColor Green
Get-ChildItem -Path $OutputDir -File | Select-Object Name, Length
