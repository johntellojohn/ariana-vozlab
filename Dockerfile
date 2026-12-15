FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    SILERO_VAD_MODEL_PATH=/app/models/silero_vad.onnx \
    VOZLAB_MODELS_DIR=/app/models

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --upgrade pip && pip install -r requirements.txt

RUN mkdir -p /app/models/piper /app/models/whisper \
    && (curl -fsSL "https://github.com/snakers4/silero-vad/raw/master/src/silero_vad/data/silero_vad.onnx" -o /app/models/silero_vad.onnx || true) \
    && (python -m piper_tts.download_voices --download-dir /app/models/piper es_MX-claude-high es_MX-ald-medium || true) \
    && (python -c "from faster_whisper import WhisperModel; WhisperModel('base', device='cpu', compute_type='int8', download_root='/app/models/whisper'); WhisperModel('small', device='cpu', compute_type='int8', download_root='/app/models/whisper')" || true)

COPY . .

RUN mkdir -p /app/data /app/logs /app/tmp

ENV PORT=3003
EXPOSE 3003

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-3003} --workers ${WORKERS:-1}"]
