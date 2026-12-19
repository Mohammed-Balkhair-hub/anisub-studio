<#
Build AniSub-Studio-Windows.exe (a single self-contained executable) with PyInstaller.

    powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1

Requirements: Python 3.11+ with `pip install -r requirements-dev.txt`.
#>
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

$python = if ($env:PYTHON) { $env:PYTHON } else { "python" }
$exe = "dist\AniSub-Studio-Windows.exe"

Write-Host "==> Building AniSub-Studio-Windows.exe"
foreach ($path in @("build", $exe)) {
    if (Test-Path $path) { Remove-Item -Recurse -Force $path }
}

& $python -m PyInstaller --noconfirm --clean anisub.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }
if (-not (Test-Path $exe)) { throw "Expected $exe was not produced" }

$sizeMb = [math]::Round((Get-Item $exe).Length / 1MB, 1)
Write-Host "==> Done: $exe ($sizeMb MB)"
