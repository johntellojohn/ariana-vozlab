# Ariana VozLab (`ariana-vozlab`)

Microservicio dedicado de **voz conversacional en streaming de baja latencia** en Python (`FastAPI` + `Pipecat`) para el ecosistema **EVA**, diseñado para conectarse por WebSocket desde `ariana-voice` (WhatsApp WebRTC) y `ariana-asterisk` (Troncales PBX) como una integración seleccionable adicional sin alterar ni romper el flujo actual de OpenAI Realtime.

## Documentación principal
- Consulta [ARCHITECTURE_AND_PLAN.md](./ARCHITECTURE_AND_PLAN.md) para ver:
  - Arquitectura completa y diagrama de flujo.
  - Estrategia de baja latencia (<1s) sin bloqueos tipo WAV/MP3.
  - Contrato con `ariana-voice`, `ariana-asterisk` y `eva`.
  - Diseño del panel web con login para monitorear peticiones, latencias y demos.
  - Receta Docker + Nginx SSL configurable (mismo patrón de `ariana-asterisk`).
  - Plan de implementación por fases y definiciones previas antes de iniciar el desarrollo.

## Puertos configurados por defecto
- **API / WebSocket / Panel interno:** `3003` (`PORT`)
- **Nginx SSL externo (configurable vía `.env`):** `249` (`HOST_PORT`)
  - `ariana-voice` usa `3001` / SSL `328`
  - `ariana-asterisk` usa `3002` / SSL `366`

## Arranque rápido en servidor Linux con Docker
```bash
git clone https://github.com/johntellojohn/ariana-vozlab.git
cd ariana-vozlab
cp .env.example .env
# Edita .env con ADMIN_BOOTSTRAP_USER y ADMIN_BOOTSTRAP_PASSWORD
# (Opcional SSL) copia fullchain.pem + key.pem a ./nginx/certs/ y descomenta COMPOSE_FILE y API_HOST_PORT en .env
docker compose up -d --build
```

## Arranque nativo en servidor Windows con GPU NVIDIA (sin Docker / sin Hyper-V)
Ideal cuando corre en Windows junto a VirtualBox o con una GPU RTX:
```powershell
git clone https://github.com/johntellojohn/ariana-vozlab.git C:\servicios\ariana-vozlab
cd C:\servicios\ariana-vozlab
.\scripts\setup-windows.ps1
# Edita .env con ADMIN_BOOTSTRAP_PASSWORD
# Copia fullchain.pem y key.pem a .\nginx\certs\
.\scripts\start-windows.ps1
```
El lanzador `app.run_server` detecta automáticamente `./nginx/certs/fullchain.pem` y `./nginx/certs/key.pem` para servir HTTPS + WebSocket SSL (`wss://`) directamente en el puerto configurado (`249`), y `Faster-Whisper` detecta automáticamente la GPU NVIDIA vía `CUDA` (`float16`).

Luego ingresa a `https://TU_DOMINIO:249/admin` (o `http://TU_IP:249/admin` sin SSL) para configurar token Bearer, claves STT/LLM/TTS y ver tráfico en vivo.
