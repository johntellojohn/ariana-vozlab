$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $PSScriptRoot
Set-Location $RootDir

$Py = Join-Path $RootDir ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) {
    throw "No existe .venv. Ejecuta primero: .\scripts\setup-windows.ps1"
}

& $Py -m app.run_server
