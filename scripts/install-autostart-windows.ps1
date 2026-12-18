param(
    [string]$TaskName = "ArianaVozLabServer"
)

$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $PSScriptRoot
$Py = Join-Path $RootDir ".venv\Scripts\python.exe"
$LogDir = Join-Path $RootDir "logs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

if (-not (Test-Path $Py)) {
    throw "No existe .venv. Ejecuta primero .\scripts\setup-windows.ps1"
}

Write-Host "Registrando tarea programada persistente '$TaskName' en Windows..." -ForegroundColor Cyan

$RunnerBat = Join-Path $RootDir "scripts\run-background.cmd"
@"
@echo off
cd /d "$RootDir"
"$Py" -m app.run_server >> "$LogDir\server.log" 2>&1
"@ | Set-Content -Path $RunnerBat -Encoding ASCII

$CurrentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
if (-not $CurrentUser) {
    $CurrentUser = (& whoami).Trim()
}
Write-Host "Usuario Windows detectado: $CurrentUser" -ForegroundColor DarkGray

Write-Host "Deteniendo instancias previas de Ariana VozLab..." -ForegroundColor DarkGray
try { Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue } catch {}
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like "*app.run_server*" -and $_.CommandLine -like "*ariana-vozlab*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 1

$Action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$RunnerBat`"" -WorkingDirectory $RootDir
$Trigger = New-ScheduledTaskTrigger -AtStartup
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit (New-TimeSpan -Days 3650)
$Principal = New-ScheduledTaskPrincipal -UserId $CurrentUser -LogonType S4U -RunLevel Highest

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Principal $Principal -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName
Write-Host "OK: '$TaskName' registrada e iniciada en segundo plano (logs en $LogDir\server.log)." -ForegroundColor Green

Start-Sleep -Seconds 4
$Listening = netstat -ano | Select-String ":249\s"
if ($Listening) {
    Write-Host "VERIFICADO: Puerto 249 escuchando correctamente." -ForegroundColor Green
} else {
    Write-Warning "El puerto 249 aun no aparece en netstat (puede estar cargando modelos). Revisa: Get-Content $LogDir\server.log -Tail 30"
}
