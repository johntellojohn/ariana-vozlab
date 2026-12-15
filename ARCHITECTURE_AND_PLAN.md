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

- [x] **Fase 1 — Base Docker + Auth + Panel (`ariana-vozlab`):** *(Completada y desplegada en `ubuntuserver` `:249`)*
  - Dockerfile Python 3.12 con versiones pinadas, `docker-compose.yml` + `docker-compose.ssl.yml` con `HOST_PORT=249` y Nginx WebSocket SSL (`sigcenter.ddns.net:249`).
  - Login admin, dashboard de sesiones/logs con SQLite local, `/api/health`, `/api/voices`.
- [x] **Fase 2 — Motor Streaming + Protocolo `/ws/realtime` + Modo Local `$0` (`ariana-vozlab`):** *(Completada y en `origin/main`)*
  - Servidor WebSocket compatible con eventos Realtime (`session.update`, `input_audio_buffer.append`, `response.output_audio.delta`, `response.cancel`, `function_call_arguments.done`).
  - **Modo Cloud**: Deepgram Nova-3 STT streaming + ElevenLabs Flash v2.5 / Cartesia / OpenAI TTS + Silero VAD + *barge-in*.
  - **Modo Local `$0` voz**: `Faster-Whisper int8` + `Piper TTS` (`es_MX-claude-high`, `es_AR-daniela-high`, `es_MX-ald-medium`, `es_ES-davefx-medium`) en CPU.
  - **LLM Texto**: OpenAI / DeepSeek streaming con reenvío automático de `api_key` + `base_url` desde EVA.
  - Consola de prueba por micrófono en `/admin` (**Simulador Voz (Mic)**).
- [~] **Fase 3 — Conexión con EVA y Gateways (`ariana-voice` y `ariana-asterisk`):** *(Código implementado y probado en local; pendiente de commit/push/despliegue)*
  - [x] Enrutamiento condicional por `provider` en `RealtimeCallSession` de ambos gateways (`ariana-voice/src/modules/calls/realtime-call-session.js` y `ariana-asterisk/src/modules/ari/ari-ai-session.service.js`), dejando OpenAI Realtime 100% intacto.
  - [x] Selector `ARIANA_VOZLAB` en `/agentes`, presets (`vozlab-es-rapido`, `vozlab-local-gratis`, etc.), voces y preview en `/centro-calls`, reenvío de `text_llm.api_key` en `CallVoiceProfileService` y propagación en campañas/troncales en `eva`.
  - [ ] Subir a rama/PR en `ariana-voice`, `ariana-asterisk` y `eva` y desplegar en servidor.
- [ ] **Fase 4 — Pruebas de flujo completo de Agenda + Métricas reales:** *(Siguiente paso al terminar build)*
  - Probar primero el **Simulador Voz (Mic)** en `https://sigcenter.ddns.net:249/admin` (Modo Local `$0` vs Cloud).
  - Crear integración `ARIANA_VOZLAB` en EVA y asignarla **a 1 solo agente de prueba**.
  - Pruebas reales por WhatsApp WebRTC y Troncal PBX agendando citas médicas (`check_availability`, `consultar_paciente_identificacion`, `create_customer`, `create_appointment`, `transfer_to_human`) midiendo latencia y consumo.
- [ ] **Fase 5 — Reporte de costos en EVA + Hardening multi-tenant:** *(Pendiente)*
  - Enviar reporte de consumo desde VozLab hacia `VoiceCallEventController` en EVA.
  - Límites de concurrencia, timeouts de inactividad, alertas en el panel y automatización de renovación SSL compartida.

---

## 7. Handoff / Estado actual para continuar desde otra máquina

Si cambias de computadora, abre este documento para saber exactamente dónde estás:

### 7.1 Estado de los 4 repositorios
1. **`ariana-vozlab`** (`https://github.com/johntellojohn/ariana-vozlab.git`, rama `main`):
   - **Todo lo de Fase 1 + Fase 2 + Modo Local `$0` + CUDA GPU automático + Piper streaming + Ollama local + arranque nativo SSL `:249` en Windows ya está subido a GitHub**.
   - **Despliegue objetivo (único servidor todo-en-uno):** Windows `DESKTOP-74SUS70` con **RTX 5070 Ti (16 GB VRAM)** en `C:\servicios\ariana-vozlab` (puerto `249` con HTTPS/WSS nativo vía `scripts/setup-windows.ps1` y `scripts/start-windows.ps1`, eliminando la copia CPU de `ubuntuserver`).
2. **`eva`** (cambios de Fase 3 **solo en la máquina original, sin commit/push todavía**):
   - Archivos modificados: `AiAgentLlmRuntimeResolver.php`, `AiAgentConfigurationService.php`, `AgentesComponent.php`, `InteractsWithAgentCatalogAndCore.php`, `configuracion.blade.php`, `CallVoiceProfileService.php`, `AiAgentVoiceRuntimePayloadFactory.php`, `TrunkCallAiSessionService.php`, `AiAgentVoiceToolService.php`, `CampaniaCallOutboundService.php`, `CentroCallsComponent.php`, `centro-calls-component.blade.php`, `CallVoicePreviewController.php`, `AiAgentVoiceCallSessionServiceTest.php`.
3. **`ariana-voice`** (cambio de Fase 3 **solo en la máquina original, sin commit/push todavía**):
   - Archivo modificado: `src/modules/calls/realtime-call-session.js`.
4. **`ariana-asterisk`** (cambio de Fase 3 **solo en la máquina original, sin commit/push todavía**):
   - Archivo modificado: `src/modules/ari/ari-ai-session.service.js`.

> **Importante antes de cambiar de PC:** si quieres continuar Fase 3 desde otra máquina, sube primero los cambios locales de `eva`, `ariana-voice` y `ariana-asterisk` a una rama nueva (ej. `git checkout -b feat/ariana-vozlab`) para no depender de una sola computadora.

### 7.2 Checklist rápido para retomar justo aquí
1. **En `ubuntuserver` (`/opt/ariana-vozlab`)**: confirmar que `docker compose up -d --build` terminó y ambos contenedores (`ariana-vozlab-gateway` y `ariana-vozlab-ssl`) están `Up (healthy)`.
2. **En `https://sigcenter.ddns.net:249/admin`**: probar **Simulador Voz (Mic)** en Modo Local `$0` (`Faster-Whisper` `base`/`small` + `Piper` `es_MX-claude-high`) y revisar tiempos en **Peticiones & Tráfico**.
3. **Despliegue de Fase 3 (orden seguro)**:
   - Primero desplegar `ariana-voice` y `ariana-asterisk` (compatible 100% con llamadas OpenAI actuales).
   - Luego desplegar `eva`, crear la integración `ARIANA_VOZLAB` (URL `https://sigcenter.ddns.net:249` + Token Bearer de `/admin`) y activar en **1 solo agente de prueba**.
