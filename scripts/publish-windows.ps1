param(
    [string]$Version = "1.0.0",
    [string]$Runtime = "win-x64",
    [string]$OutputDir = "",
    [string]$PrebuiltHelper = ""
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
if (Test-Path (Join-Path $RepoRoot "THIRD-PARTY-NOTICES.txt")) {
    Copy-Item (Join-Path $RepoRoot "THIRD-PARTY-NOTICES.txt") (Join-Path $PkgStage "THIRD-PARTY-NOTICES.txt") -Force
    Copy-Item (Join-Path $RepoRoot "THIRD-PARTY-NOTICES.txt") (Join-Path $StageDir "THIRD-PARTY-NOTICES.txt") -Force
}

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

$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText((Join-Path $StageDir ".packwrx-version"), $CleanVersion, $utf8NoBom)

# Stamp release version into the staged copy only (leave git working tree clean)
$Pep440Version = $CleanVersion
if ($CleanVersion -match '^(\d+\.\d+\.\d+)-(\d+)(?:-(alpha|a|beta|b|rc)\.?(\d+))?$') {
    $Pep440Version = "$($Matches[1]).$($Matches[2])"
    if ($Matches[3]) {
        $pre = switch ($Matches[3].ToLowerInvariant()) {
            "alpha" { "a" }
            "beta" { "b" }
            default { $Matches[3].ToLowerInvariant() }
        }
        $Pep440Version += "$pre$($Matches[4])"
    }
}
$StagedPyproject = Join-Path $PkgStage "pyproject.toml"
$pyprojectRaw = [System.IO.File]::ReadAllText($StagedPyproject)
$pyprojectStamped = [System.Text.RegularExpressions.Regex]::Replace($pyprojectRaw, '(?m)^version\s*=\s*"[^"]+"', "version = `"$Pep440Version`"")
[System.IO.File]::WriteAllText($StagedPyproject, $pyprojectStamped, $utf8NoBom)
$StagedInit = Join-Path $PkgStage "src\packwrx\__init__.py"
if (Test-Path $StagedInit) {
    $initRaw = [System.IO.File]::ReadAllText($StagedInit)
    $initStamped = [System.Text.RegularExpressions.Regex]::Replace($initRaw, '(?m)^__version__\s*=\s*"[^"]+"', "__version__ = `"$CleanVersion`"")
    [System.IO.File]::WriteAllText($StagedInit, $initStamped, $utf8NoBom)
}

$CmdWrapper = @'
@echo off
setlocal enabledelayedexpansion
for %%I in ("%~dp0..") do set "PACKWRX_HOME=%%~fI"

if defined PACKWRX_PYTHON (
  if exist "%PACKWRX_PYTHON%" (
    "%PACKWRX_PYTHON%" -m packwrx %*
    exit /b !ERRORLEVEL!
  )
)

set "VENV_DIR=%PACKWRX_HOME%\.venv"
type nul > "%PACKWRX_HOME%\.write-test" 2>nul
if errorlevel 1 (
  set "VENV_DIR=%LOCALAPPDATA%\PackWrx\venv"
) else (
  del /q "%PACKWRX_HOME%\.write-test" >nul 2>nul
)
set "VENV_PY=%VENV_DIR%\Scripts\python.exe"
set "NEEDS_VENV=0"
if not exist "%VENV_PY%" set "NEEDS_VENV=1"
if exist "%PACKWRX_HOME%\.packwrx-version" (
  fc /b "%PACKWRX_HOME%\.packwrx-version" "%VENV_DIR%\.packwrx-version" >nul 2>nul
  if errorlevel 1 set "NEEDS_VENV=1"
)

if "!NEEDS_VENV!"=="1" (
  where py >nul 2>nul
  if !ERRORLEVEL! EQU 0 (
    py -3 -m venv "%VENV_DIR%"
  ) else (
    python -m venv "%VENV_DIR%"
  )
  if !ERRORLEVEL! NEQ 0 (
    echo ERROR: Python 3.11+ is required to initialize PackWrx on first run. 1>&2
    exit /b 1
  )
  "%VENV_PY%" -m pip install --upgrade pip
  if !ERRORLEVEL! NEQ 0 exit /b !ERRORLEVEL!
  "%VENV_PY%" -m pip install --upgrade --force-reinstall "%PACKWRX_HOME%\package"
  if !ERRORLEVEL! NEQ 0 exit /b !ERRORLEVEL!
  if exist "%PACKWRX_HOME%\.packwrx-version" (
    copy /y "%PACKWRX_HOME%\.packwrx-version" "%VENV_DIR%\.packwrx-version" >nul
  )
)

"%VENV_PY%" -m packwrx %*
exit /b !ERRORLEVEL!
'@
[System.IO.File]::WriteAllText((Join-Path $BinStage "packwrx.cmd"), ($CmdWrapper -replace "`r?`n", "`r`n"), $utf8NoBom)

$PackWrxManifest = Join-Path $RepoRoot "installer\packwrx.packwrx.json"
$PayloadFileName = "PackWrx-$CleanVersion-$Runtime.7z"
$PayloadPath = Join-Path $OutputDir $PayloadFileName
$OfflineFileName = "PackWrx-Setup-$CleanVersion-$Runtime.exe"
$OfflineExe = Join-Path $OutputDir $OfflineFileName
$OnlineFileName = "PackWrx-Online-Setup-$CleanVersion-$Runtime.exe"
$OnlineExe = Join-Path $OutputDir $OnlineFileName

function Invoke-PackWrxCli {
    param([string[]]$CliArgs)
    $localVenvPy = Join-Path $RepoRoot ".venv\Scripts\python.exe"
    $packwrxExe = Get-Command packwrx -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source
    if (-not [string]::IsNullOrWhiteSpace($env:PACKWRX_PYTHON) -and (Test-Path $env:PACKWRX_PYTHON)) {
        & $env:PACKWRX_PYTHON -m packwrx @CliArgs
    } elseif (Test-Path $localVenvPy) {
        & $localVenvPy -m packwrx @CliArgs
    } elseif ($packwrxExe) {
        & $packwrxExe @CliArgs
    } else {
        & python -m packwrx @CliArgs
    }
    if ($LASTEXITCODE -ne 0) { throw "PackWrx command ($($CliArgs[0])) failed with exit code $LASTEXITCODE" }
}

if (Test-Path $PayloadPath) { Remove-Item $PayloadPath -Force }
Write-Host "Creating internal .7z release payload ($PayloadFileName)..." -ForegroundColor Cyan
Invoke-PackWrxCli @("archive", $StageDir, $PayloadPath, "--format", "7z")
if (-not (Test-Path $PayloadPath)) { throw "Expected payload archive not found at $PayloadPath" }

$helperArgs = @()
if (-not [string]::IsNullOrWhiteSpace($PrebuiltHelper)) {
    $helperArgs = @("--prebuilt-helper", $PrebuiltHelper)
}

Write-Host "Building PackWrx modern Windows Offline Installer ($OfflineFileName)..." -ForegroundColor Cyan
Invoke-PackWrxCli (@("build", $PackWrxManifest, "--version", $CleanVersion, "--archive", $PayloadPath, "--output-dir", $OutputDir, "--output-name", $OfflineFileName, "--platform", "windows") + $helperArgs)
if (-not (Test-Path $OfflineExe)) { throw "Expected offline installer not found at $OfflineExe" }

Write-Host "Building PackWrx modern Windows Online Installer ($OnlineFileName)..." -ForegroundColor Cyan
Invoke-PackWrxCli (@("build", $PackWrxManifest, "--version", $CleanVersion, "--online", "--output-dir", $OutputDir, "--output-name", $OnlineFileName, "--platform", "windows") + $helperArgs)
if (-not (Test-Path $OnlineExe)) { throw "Expected online installer not found at $OnlineExe" }

$SumsLines = Get-ChildItem -Path $OutputDir -File |
    Where-Object { $_.Name -in $OfflineFileName, $OnlineFileName, $PayloadFileName } |
    Sort-Object Name |
    ForEach-Object {
        $h = (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        "$h  $($_.Name)"
    }
[System.IO.File]::WriteAllText((Join-Path $OutputDir "SHA256SUMS-windows.txt"), (($SumsLines -join "`n") + "`n"), $utf8NoBom)

Write-Host "PackWrx Windows installers & payload ready in: $OutputDir" -ForegroundColor Green
Get-ChildItem -Path $OutputDir -File | Select-Object Name, Length
