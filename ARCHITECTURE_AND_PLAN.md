# Ariana VozLab (`ariana-vozlab`) — Arquitectura y Plan de Implementación

## 1. Principio rector: convivencia sin ruptura

El objetivo central es incorporar **`ARIANA_VOZLAB`** como un proveedor de Audio/Voz configurable en EVA, **preservando al 100% la lógica actual de OpenAI Realtime**:

- Si un agente en EVA tiene **Proveedor LLM (Audio / Llamadas)** = `OPENAI` → `ariana-voice` y `ariana-asterisk` siguen conectando a `wss://api.openai.com/v1/realtime` exactamente como hoy.
- Si un agente en EVA tiene **Proveedor LLM (Audio / Llamadas)** = `ARIANA_VOZLAB` → `ariana-voice` y `ariana-asterisk` conectan al WebSocket de `ariana-vozlab` (`wss://<host>:<HOST_PORT>/ws/realtime`), manteniendo intactos:
  - WebRTC con Meta (`ariana-voice`) y SIP/RTP con PBX (`ariana-asterisk`).
  - Grabaciones MP3, preescucha, mensajes de espera y campañas.
  - Transferencia a asesor humano (`human-bridge` y `transfer_to_human`).
  - Contabilidad de uso/tokens y ejecución de tools en EVA (`/api/voice-agent/tools/...`).

---

## 2. Arquitectura técnica recomendada

```mermaid
flowchart LR
    Meta["Meta WhatsApp (WebRTC)"] --> Voice["ariana-voice (Node.js :3001 / SSL :328)"]
    PBX["Asterisk / Trunk (SIP/RTP)"] --> Ast["ariana-asterisk (Node.js :3002 / SSL :366)"]

    Voice -->|"Provider = OPENAI"| OAI_RT["OpenAI Realtime WS"]
    Ast -->|"Provider = OPENAI"| OAI_RT

    Voice -->|"Provider = ARIANA_VOZLAB (WS PCM)"| VL["ariana-vozlab (Python FastAPI + Pipecat :3003 / SSL :249)"]
    Ast -->|"Provider = ARIANA_VOZLAB (WS PCM)"| VL
    Demo["Navegador Web / Panel Demo"] -->|"WS Audio"| VL

    VL -->|"STT (Cloud o Local $0)"| STT["Deepgram Nova-3 / Faster-Whisper Local ($0)"]
    VL -->|"LLM Text Streaming"| LLM["OpenAI gpt-4o-mini / DeepSeek (clave desde EVA o /admin)"]
    VL -->|"TTS (Cloud o Local $0)"| TTS["ElevenLabs / Cartesia / Piper TTS Local ($0)"]
    VL -->|"Tool calls HTTP"| EVA_Tools["EVA /api/voice-agent/tools/*"]
    Voice -->|"Eventos / Uso"| EVA_Events["EVA /api/voice-calls/events"]
    Ast -->|"Eventos / Uso"| EVA_Events
```

### Modos operativos disponibles (escalable sin romper el diseño)
El mismo pipeline WebSocket soporta 3 modos configurables desde `/admin` según tu prioridad de **velocidad vs. costo**:

| Modo | STT (Voz→Texto) | LLM (Cerebro) | TTS (Texto→Voz) | Latencia estimada (14 vCPU sin GPU) | Costo de voz aprox. |
|---|---|---|---|---|---|
| **100% Local Sin Costo de Voz ($0)** | **Faster-Whisper** (`base` / `small` `int8` en CPU) | **EVA LLM** (`deepseek-chat` / `gpt-4o-mini`) | **Piper TTS** (`es_MX-claude-high` en CPU) | ~1.0 – 1.6 s | **$0 en voz** (solo tokens texto) |
| **Híbrido Ultra Económico** | **Deepgram Nova-3** (streaming en vivo) | **EVA LLM** (`deepseek-chat` / `gpt-4o-mini`) | **Piper TTS** (`$0` en CPU) | ~0.8 – 1.1 s | ~$0.0043/min (solo STT) |
| **Cloud Baja Latencia** | **Deepgram Nova-3** | **EVA LLM** (`gpt-4o-mini` / `deepseek-chat`) | **ElevenLabs Flash v2.5** / **Cartesia** | ~0.75 – 1.05 s | ~$0.02 – $0.035/min |

> **Nota de claves LLM sin duplicar:** Cuando la llamada entra desde **EVA**, `CallVoiceProfileService` envía automáticamente dentro de `session.update.text_llm` el proveedor, modelo, `base_url` y `api_key` del agente (por HTTPS + Bearer token). En `/admin` solo necesitas cargar clave de LLM si vas a usar el **Simulador Voz (Mic)** sin pasar por EVA.

### Por qué este diseño es rápido (adiós a los 3–4 segundos de espera)
El antiguo modo por turnos (`CallSession`) demoraba porque esperaba el silencio completo, subía un WAV entero al STT, esperaba el texto entero del LLM y convertía un MP3 entero con `ffmpeg`. **`ariana-vozlab` elimina conversiones MP3/WAV bloqueantes mediante PCM directo:**

| Etapa | Tecnología configurable | Presupuesto de latencia |
|---|---|---|
| Detección fin de turno (VAD) | **Silero VAD** (ONNX local en CPU) + corte rápido al interrumpir (*barge-in*) | ~250–350 ms |
| Voz a Texto (STT) | **Deepgram Nova-3** (streaming) o **Faster-Whisper Local (`int8`)** ($0) | ~150–250 ms (Cloud) / ~350–700 ms (CPU local) |
| Razonamiento (LLM) | **Streaming de tokens** (`gpt-4o-mini`, `deepseek-chat`, etc.) enviando por frases | ~250–450 ms al primer corte de frase |
| Texto a Voz (TTS) | **Piper TTS Local ($0)** o **ElevenLabs Flash v2.5 / Cartesia** (PCM directo sin `ffmpeg`) | ~100–250 ms al primer chunk PCM |

> **Regla de infraestructura:** Alojar `ariana-vozlab` en la **misma región que EVA (`us-east` / EE.UU. Este)** para mantener <15 ms de latencia de red hacia OpenAI/Deepgram/ElevenLabs y hacia EVA.

---

## 3. Protocolo WebSocket compatible con los gateways actuales

Tanto `ariana-voice` como `ariana-asterisk` ya implementan en `RealtimeCallSession` el manejo de eventos estilo Realtime:
- Entrada al proveedor: `session.update`, `input_audio_buffer.append` (PCM16 24kHz base64), `conversation.item.create` (`function_call_output`), `response.create`, `response.cancel`.
- Salida hacia el gateway: `session.updated`, `input_audio_buffer.speech_started`, `response.created`, `response.output_audio.delta` (PCM16 24kHz base64), `response.output_audio.done`, `response.done`, `response.function_call_arguments.done`, `conversation.item.input_audio_transcription.completed`, `response.output_audio_transcript.done`, `error`.

### Estrategia clave:
Si `ariana-vozlab` expone `WS /v1/realtime` (o `/ws/realtime`) respetando ese **mismo contrato de eventos**, entonces:
1. En `ariana-voice` y `ariana-asterisk`, `connectRealtime()` solo necesita **enrutar dinámicamente** URL + headers según `payload.realtime.provider` / `payload.realtime.endpoint_url` / `payload.realtime.api_token`.
2. **No se reescribe** WebRTC Meta, Asterisk media bridge, `AudioOutput`, `SpeechInterruptionGate`, grabación de llamadas ni `human-bridge` (`transfer_to_human`).
3. En `session.update`, EVA/gateway envía además metadata extendida para VozLab:
   - `model` (perfil de VozLab seleccionado en `audio_modelo`, ej. `vozlab-fast-es`).
   - `voice` y `speed` (seleccionados en `/centro-calls` o `/campania-calls`).
   - `text_llm`: `{ "provider": "...", "model": "..." }` (para usar el LLM de texto económico/preciso configurado en el agente, o el override de VozLab).
   - `tenant`, `call_id`, `session_id`, `agent_id`.

---

## 4. Diseño del repositorio `ariana-vozlab`

### 4.1 Estructura sugerida
```text
ariana-vozlab/
├── docker-compose.yml            # Servicio API/WS Python (puerto interno 3003, volumen ./data y ./logs)
├── docker-compose.ssl.yml        # Nginx SSL proxy con HOST_PORT configurable (ej. 249)
├── Dockerfile                    # Python 3.12-slim + dependencias fijas + preload Silero VAD
├── requirements.txt              # Versiones pinadas exactas para instalacion reproducible
├── .env.example                  # Solo puerto, DATA_DIR, SSL y credenciales iniciales bootstrap
├── .gitignore
├── docker/
│   └── nginx/
│       └── default.conf.template # Proxy HTTP + Upgrade WebSocket + SSL certs
├── nginx/
│   └── certs/                    # fullchain.pem / privkey.pem (mismo esquema que ariana-asterisk)
└── app/
    ├── main.py                   # FastAPI entrypoint (API + WS + /admin)
    ├── config.py                 # Lectura minima de .env + acceso al store cifrado en ./data
    ├── auth/
    │   └── admin_auth.py         # Login /admin (bootstrap desde .env + cambio de clave persistido en ./data)
    ├── storage/
    │   ├── config_store.py       # Config operativa cifrada AES-256-GCM en ./data/config.enc.json
    │   └── request_store.py      # SQLite en ./data para peticiones, latencias y auditoria de llamadas
    ├── api/
    │   ├── health.py             # GET /api/health
    │   ├── voices.py             # GET /api/voices (catálogo real de voces/modelos para EVA)
    │   ├── preview.py            # POST /api/tts/preview (preescucha desde /centro-calls)
    │   └── admin_api.py          # CRUD de configuracion, API Keys, perfiles, logs, metricas y demos
    ├── realtime_ws/
    │   ├── server.py             # WS /ws/realtime (gateways) y WS /ws/web-call (landing / demos)
    │   └── protocol.py           # Serialización/deserialización eventos Realtime
    └── pipeline/
        ├── runner.py             # Orquestador Pipecat por llamada (VAD + STT + LLM + TTS + Barge-in)
        ├── stt_deepgram.py       # Streaming STT (Deepgram Nova-3)
        ├── llm_router.py         # Streaming OpenAI / DeepSeek con tool calling
        └── tts_router.py         # Streaming ElevenLabs Flash v2.5 / Cartesia / OpenAI TTS + velocidad/voz
```

### 4.2 Panel web (`/admin`) con Login y configuración cifrada (estilo `ariana-asterisk`)
- **`.env` mínimo:** igual que en `ariana-asterisk`, el `.env` solo lleva `PORT`, `HOST_PORT`, `COMPOSE_FILE`, `DATA_DIR`, `CONFIG_MASTER_KEY` y las credenciales iniciales (`ADMIN_BOOTSTRAP_USER` / `ADMIN_BOOTSTRAP_PASSWORD`).
- **Configuración desde `/admin` cifrada en `./data/config.enc.json` (AES-256-GCM):**
  - Token Bearer (`VOZLAB_API_TOKEN`) para autenticar a EVA, `ariana-voice` y `ariana-asterisk`.
  - Claves y opciones por defecto de **STT** (Deepgram), **LLM** (OpenAI / DeepSeek) y **TTS** (ElevenLabs / Cartesia / OpenAI).
  - Perfiles de voz/modelo y parámetros de latencia (`VAD_THRESHOLD`, `VAD_MIN_SILENCE_MS`, `BARGE_IN_ENABLED`).
  - Cambio de contraseña admin dentro del propio panel `/admin`.
- **Autenticación máquina-a-máquina (EVA / Gateways):** Header `Authorization: Bearer <VOZLAB_API_TOKEN>` (configurado en `/admin`).
- **Vistas del panel `/admin`:**
  1. **En vivo / Sesiones activas:** llamadas corriendo por tenant/demo, modelo STT/LLM/TTS, voz y velocidad activa.
  2. **Historial de peticiones y turnos:** cada llamada con desglose de latencia (`VAD ms`, `STT ms`, `LLM TTFT ms`, `TTS TTFB ms`, `Total ms`), transcripción usuario/bot, tools ejecutadas (`check_availability`, `create_appointment`, etc.), errores HTTP/WS y consumo estimado en USD/tokens.
  3. **Configuración e Integración:** formulario completo de API Keys, test de conexión a proveedores, generación/copia de token para EVA.
  4. **Simulador Demo Web:** probar un agente/voz directo desde micrófono sin gastar llamada de Meta/PBX.

### 4.3 Receta Docker + Nginx SSL (compatible con `ariana-asterisk`)
- **Un solo comando tras clonar y copiar `.env`:**
  ```bash
  docker compose -f docker-compose.yml -f docker-compose.ssl.yml up -d --build
  ```
- **`HOST_PORT` configurable en `.env`** (por defecto `249`) y **`PORT`** interno (`3003`).
- **`docker/nginx/default.conf.template`** con `proxy_http_version 1.1`, `Upgrade $http_upgrade`, `Connection "upgrade"` y `proxy_read_timeout 3600s` para WebSockets largos de llamadas.
- **Versiones fijadas (lockfile)** y descarga en build de los pesos de Silero VAD para que el contenedor arranque sin bajar modelos en caliente.

---

## 5. Cambios exactos requeridos en EVA, `ariana-voice` y `ariana-asterisk`

### 5.1 En EVA (`eva`)
1. **Tabla `integracions`:**
   - Registrar nueva integración con código `ARIANA_VOZLAB` (URL pública SSL de `ariana-vozlab` y `token` Bearer).
2. **`/llm-models` (`is_audio = true`):**
   - Registrar los modelos/perfiles de VozLab bajo la integración `ARIANA_VOZLAB` (ej. `vozlab-es-rapido`, `vozlab-eleven-flash`, `vozlab-cartesia`), con su descripción de costo estimado.
3. **`AiAgentConfigurationService` y `/agentes`:**
   - Permitir seleccionar `ARIANA_VOZLAB` en **Proveedor LLM (Audio / Llamadas)** y ver sus modelos de `llm_models` (`is_audio = true`).
   - *(Opcional útil)* Permitir indicar si VozLab usará el **LLM Principal** del agente (`gpt-4o-mini` / `deepseek-chat`) o un modelo de texto específico.
4. **`CallVoiceProfileService` y `AiAgentVoiceRuntimePayloadFactory`:**
   - Incluir en `realtime` del payload enviado a los gateways:
     - `provider`: `'OPENAI'` o `'ARIANA_VOZLAB'`
     - `endpoint_url`: URL WS derivada de la integración `ARIANA_VOZLAB` (cuando aplique)
     - `api_token`: token de esa integración
     - `text_llm`: `{ provider, model }` del agente (`AiAgentLlmRuntimeResolver::forAgent($agent)`)
5. **Catálogo de voces y `/centro-calls`:**
   - Cuando el agente asignado al canal usa `ARIANA_VOZLAB`, mostrar en **Voz Realtime** las voces compatibles de VozLab (consultadas dinámicamente desde `GET /api/voices` con caché, o catálogo configurado) y mantener el slider de **Velocidad IA** (`0.25x` – `1.50x`).
   - En **Preescucha TTS** (`CallVoicePreviewController`), si el proveedor es `ARIANA_VOZLAB`, enrutar el preview a `POST /api/tts/preview` de `ariana-vozlab` para que el cliente escuche la voz exacta de VozLab antes de guardar.
6. **Registro de costos/uso (`VoiceCallEventController`):**
   - Aceptar evento/reporte de uso desglosado (`stt_seconds`, `llm_prompt_tokens`, `llm_completion_tokens`, `tts_characters`, `estimated_cost_usd`) si VozLab lo envía al finalizar la llamada.

### 5.2 En `ariana-voice` y `ariana-asterisk`
1. En `RealtimeCallSession::connectRealtime()`:
   - Leer `this.realtime.provider`, `this.realtime.endpoint_url`, `this.realtime.api_token`.
   - Si `provider === 'ARIANA_VOZLAB'` (o viene `endpoint_url` de VozLab): conectar WebSocket a `endpoint_url` con el `api_token` de la integración.
   - Si no: comportamiento actual hacia `wss://api.openai.com/v1/realtime` con `env.openaiApiKey`.
2. Reenviar en `session.update` los campos `text_llm`, `voice`, `speed`, `language`, `tenant`, `agent_id`, `call_id`.

---

## 6. Plan de implementación paso a paso

- [x] **Fase 1 — Base Docker + Auth + Panel (`ariana-vozlab`):** *(Completada; migrada a Windows RTX `DESKTOP-74SUS70 :249` y retirado el contenedor temporal de `ubuntuserver`)*
  - Dockerfile Python 3.12 con versiones pinadas, `docker-compose.yml` + `docker-compose.ssl.yml` con `HOST_PORT=249` y Nginx WebSocket SSL (`sigcenter.ddns.net:249`).
  - Login admin, dashboard de sesiones/logs con SQLite local, `/api/health`, `/api/voices`.
- [x] **Fase 2 — Motor Streaming + Protocolo `/ws/realtime` + Modo Local `$0` (`ariana-vozlab`):** *(Completada y en `origin/main`)*
  - Servidor WebSocket compatible con eventos Realtime (`session.update`, `input_audio_buffer.append`, `response.output_audio.delta`, `response.cancel`, `function_call_arguments.done`).
  - **Modo Cloud**: Deepgram Nova-3 STT streaming + ElevenLabs Flash v2.5 / Cartesia / OpenAI TTS + Silero VAD + *barge-in*.
  - **Modo Local `$0` voz**: `Faster-Whisper int8` + `Piper TTS` (`es_MX-claude-high`, `es_AR-daniela-high`, `es_MX-ald-medium`, `es_ES-davefx-medium`) en CPU.
  - **LLM Texto**: OpenAI / DeepSeek streaming con reenvío automático de `api_key` + `base_url` desde EVA.
  - Consola de prueba por micrófono en `/admin` (**Simulador Voz (Mic)**).
- [x] **Fase 3 — Conexión con EVA y Gateways (`ariana-voice` y `ariana-asterisk`):** *(Completada, subida a `origin/main` y desplegada)*
  - [x] Enrutamiento condicional por `provider` en `RealtimeCallSession` de ambos gateways (`ariana-voice/src/modules/calls/realtime-call-session.js` commit `f5b9ca3` y `ariana-asterisk/src/modules/ari/ari-ai-session.service.js` commit `a76fdd5`), dejando OpenAI Realtime 100% intacto.
  - [x] Selector `ARIANA_VOZLAB` en `/agentes`, migraciones en `integracions` + `llm_models` (`000002`–`000004`), voces dinámicas Piper + preescucha en `/centro-calls` y persistencia real de voces Piper (`eva` commit `a1dda24b1`).
  - [x] Normalización automática de `base_url` (`/v1`) hacia OpenAI/DeepSeek, filtro anti-Markdown para TTS (`clean_text_for_tts`) y regla de respuestas breves de voz (`ariana-vozlab` commits `f5248c8` y `c92a706`).
- [~] **Fase 4 — Pruebas de flujo completo de Agenda + Métricas reales:** *(Primera llamada real WhatsApp WebRTC conectada a GPU RTX; afinando precisión y latencia)*
  - [x] Simulador Web (`/admin` -> `Simulador Voz (Mic)`) validado desde LAN y celular sobre `https://sigcenter.ddns.net:249` (RTX 5070 Ti `stt_ms=187-202ms`, `tts_ms=140-500ms`).
  - [x] Integración `ARIANA_VOZLAB` creada vía migración en todas las bases de EVA y probada en 1 llamada real WhatsApp WebRTC (`stt_ms=265-296ms`, `tts_ms=172-484ms`).
  - [ ] Completar descarga inicial de `large-v3-turbo` (~1.6 GB) en `DESKTOP-74SUS70` y validar segunda llamada real con filtro anti-asteriscos (`c92a706`) + voz Piper seleccionada en `/centro-calls` (`a1dda24b1`).
  - [ ] Cambiar LLM Principal del agente de prueba en EVA de `gpt-4o-mini` a `gpt-4.1` / `gpt-4o` / `deepseek-chat` y probar agenda completa por WhatsApp WebRTC y Troncal PBX (`ariana-asterisk`).
  - [ ] Configurar arranque persistente en segundo plano de Windows (`DESKTOP-74SUS70`) para no depender de la consola SSH abierta.
- [ ] **Fase 5 — Reporte de costos en EVA + Hardening multi-tenant:** *(En progreso)*
  - [x] `POST /api/realtime/client-sessions` + soporte de tokens efímeros `vl_sess_...` en `/ws/web-call` para **Ari Copilot Realtime** (sin exponer `vl_live_...` ni API keys al navegador).
  - [x] `ConversationHistory` atómica (`app/pipeline/conversation.py`) para no partir pares `assistant(tool_calls) + tool` ni dejar batches incompletos tras interrupciones, caché de `voice_id` en Cartesia y pool HTTP keep-alive para `AsyncOpenAI`.
  - [ ] Enviar reporte de consumo desde VozLab hacia `VoiceCallEventController` en EVA.
  - [ ] Límites de concurrencia, timeouts de inactividad, alertas en el panel y automatización de renovación SSL compartida.

---

## 7. Handoff / Estado actual para continuar desde casa

Si cambias de computadora, revisa este documento y `eva/docs/telephony/ARIANA_VOZLAB_INTEGRACION.md` para retomar exactamente aquí:

### 7.1 Estado de los 4 repositorios (todos limpios y en `origin/main`)
1. **`ariana-vozlab`** (`https://github.com/johntellojohn/ariana-vozlab.git`, rama `main`, commit **`c92a706`**):
   - Incluye Fase 1 + Fase 2 + Modo Local `$0` + CUDA GPU `float16` + Piper streaming + Ollama local + arranque nativo SSL `:249` en Windows + normalización `/v1` + filtro anti-Markdown TTS (`clean_text_for_tts`) + regla de voz breve (`15 passed` en pytest).
   - **Servidor activo:** Windows `DESKTOP-74SUS70` (`192.168.100.33`, **RTX 5070 Ti 16 GB VRAM**) en `C:\servicios\ariana-vozlab` (puerto TCP `249` vía Fortinet → `https://sigcenter.ddns.net:249`).
   - **Copia antigua en `ubuntuserver`:** contenedores Docker de `/opt/ariana-vozlab` ya detenidos y eliminados.
2. **`eva`** (rama `main`, commit **`a1dda24b1`**):
   - Fase 3 + migraciones `000002`, `000003`, `000004` + persistencia de voces Piper en `/centro-calls` y `/campania-calls` (`39 passed, 232 assertions`).
3. **`ariana-voice`** (rama `main`, commit **`f5b9ca3`**):
   - Desplegado y reconstruido en `ubuntuserver` (`/opt/ariana-voice`).
4. **`ariana-asterisk`** (rama `main`, commit **`a76fdd5`**):
   - Desplegado y reconstruido en `ubuntuserver` (`/opt/ariana-asterisk`).

### 7.2 Checklist rápido para retomar desde casa
1. **Conectar por SSH/escritorio a la PC RTX (`192.168.100.33`):** confirmar en `C:\servicios\ariana-vozlab` que `large-v3-turbo` terminó de descargar (`[vozlab:warmup] Faster-Whisper 'large-v3-turbo' cargado en RAM`) o volver temporalmente a `small` en `https://sigcenter.ddns.net:249/admin`.
2. **Dejar `ariana-vozlab` persistente en segundo plano** (Task Scheduler / servicio Windows) para que no se detenga al cerrar SSH.
3. **En EVA (`https://arianaoficial.sigcrm.pro`):**
   - En `/centro-calls`, seleccionar la voz de Piper deseada (`Sofia MX` / `David ES`) y confirmar que se mantiene al recargar.
   - En `/agentes` (agente de prueba), subir el **LLM Principal (Razonamiento)** de `gpt-4o-mini` a un modelo más preciso (`gpt-4.1` / `gpt-4o` / `deepseek-chat`).
4. **Probar llamada real WhatsApp WebRTC + Troncal PBX** y verificar en `https://sigcenter.ddns.net:249/admin` (`Peticiones & Trafico`) los tiempos `stt_ms`, `llm_ms`, `tts_ms` y `total_ms` sin asteriscos.
