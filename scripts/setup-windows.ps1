param(
    [switch]$SkipCuda,
    [int]$Port = 249
)

$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $PSScriptRoot
Set-Location $RootDir

Write-Host "=== Setup nativo Windows para Ariana VozLab ===" -ForegroundColor Cyan

function Resolve-RealPython {
    $candidates = @(
        "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
        "C:\Program Files\Python312\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe",
        "C:\Program Files\Python313\python.exe"
    )
    foreach ($c in $candidates) {
        if ($c -and (Test-Path $c)) {
            return $c
        }
    }
    $pyLauncher = Get-Command "py" -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        try {
            $resolved = & $pyLauncher.Source -3.12 -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $resolved -and (Test-Path $resolved.Trim())) {
                return $resolved.Trim()
            }
        } catch {}
    }
    $cmd = Get-Command "python" -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -notlike "*WindowsApps*") {
        return $cmd.Source
    }
    throw "No se encontro Python 3.12 real (se detecto el alias de Microsoft Store). Instala Python 3.12 o pasa su ruta."
}

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    $SystemPython = Resolve-RealPython
    Write-Host "[1/6] Creando entorno virtual .venv aislado con $SystemPython..."
    & $SystemPython -m venv .venv
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path ".venv\Scripts\python.exe")) {
        throw "Fallo la creacion de .venv con $SystemPython."
    }
} else {
    Write-Host "[1/6] Entorno .venv ya existe."
}

$Py = Join-Path $RootDir ".venv\Scripts\python.exe"

Write-Host "[2/6] Actualizando pip e instalando requirements.txt..."
& $Py -m pip install --upgrade pip
& $Py -m pip install -r requirements.txt

if (-not $SkipCuda) {
    Write-Host "[3/6] Instalando librerias CUDA para Faster-Whisper en GPU NVIDIA..."
    & $Py -m pip install -r requirements-cuda.txt
} else {
    Write-Host "[3/6] Omitiendo librerias CUDA (-SkipCuda)."
}

Write-Host "[4/6] Preparando carpetas models/, data/, logs/ y nginx/certs/..."
New-Item -ItemType Directory -Force -Path ".\models\piper", ".\models\whisper", ".\data", ".\logs", ".\nginx\certs" | Out-Null

$VadPath = ".\models\silero_vad.onnx"
if (-not (Test-Path $VadPath)) {
    Write-Host "Descargando Silero VAD ONNX..."
    try {
        Invoke-WebRequest -Uri "https://github.com/snakers4/silero-vad/raw/master/src/silero_vad/data/silero_vad.onnx" -OutFile $VadPath -UseBasicParsing
    } catch {
        Write-Warning "No se pudo descargar silero_vad.onnx (se usara fallback RMS si falta): $_"
    }
}

Write-Host "[5/6] Configurando .env..."
if (-not (Test-Path ".env")) {
    $envContent = Get-Content ".env.example" -Raw
    $envContent = $envContent -replace "PORT=3003", "PORT=$Port"
    $envContent = $envContent -replace "HOST_PORT=249", "HOST_PORT=$Port"
    $envContent = $envContent -replace "DATA_DIR=/app/data", "DATA_DIR=./data`r`nVOZLAB_MODELS_DIR=./models`r`nSILERO_VAD_MODEL_PATH=./models/silero_vad.onnx"
    [System.IO.File]::WriteAllText((Join-Path $RootDir ".env"), $envContent, (New-Object System.Text.UTF8Encoding($false)))
    Write-Host "Archivo .env creado con PORT=$Port. Edita ADMIN_BOOTSTRAP_PASSWORD en .env antes de iniciar." -ForegroundColor Yellow
} else {
    Write-Host "Archivo .env ya existe (se conserva)."
}

Write-Host "[6/6] Verificando deteccion de GPU CUDA en ctranslate2..."
& $Py -c "from app.pipeline.stt_router import resolve_whisper_device_and_compute; print('STT device/compute:', resolve_whisper_device_and_compute())"

Write-Host ""
Write-Host "Listo! Siguientes pasos:" -ForegroundColor Green
Write-Host "  1. Edita .env (cambia ADMIN_BOOTSTRAP_PASSWORD)."
Write-Host "  2. Copia fullchain.pem y key.pem a C:\servicios\ariana-vozlab\nginx\certs\"
Write-Host "  3. Ejecuta: .\scripts\start-windows.ps1"
