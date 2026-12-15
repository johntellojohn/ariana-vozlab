FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    SILERO_VAD_MODEL_PATH=/app/models/silero_vad.onnx

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --upgrade pip && pip install -r requirements.txt

RUN mkdir -p /app/models \
    && (curl -fsSL "https://github.com/snakers4/silero-vad/raw/master/src/silero_vad/data/silero_vad.onnx" -o /app/models/silero_vad.onnx || true)

COPY . .

RUN mkdir -p /app/data /app/logs /app/tmp

ENV PORT=3003
EXPOSE 3003

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-3003} --workers ${WORKERS:-1}"]
