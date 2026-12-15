"""Voice Activity Detection using Silero ONNX when available with fast RMS fallback."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np

from app.pipeline.audio_utils import pcm16_rms

try:
    import onnxruntime as ort
except ImportError:  # pragma: no cover
    ort = None  # type: ignore[assignment]


@dataclass
class VadResult:
    speech_started: bool = False
    speech_ended: bool = False
    is_speaking: bool = False
    speech_audio: bytes = b""
    probability: float = 0.0


class SileroOrRmsVad:
    """Processes 16kHz mono PCM16 audio and emits speech start/end transitions."""

    SILERO_FRAME_SAMPLES = 512  # 32ms @ 16kHz
    SILERO_FRAME_BYTES = SILERO_FRAME_SAMPLES * 2

    def __init__(
        self,
        *,
        threshold: float = 0.5,
        min_silence_ms: int = 300,
        rms_fallback_threshold: float = 0.015,
    ) -> None:
        self.threshold = max(0.1, min(0.95, float(threshold)))
        self.min_silence_ms = max(120, int(min_silence_ms))
        self.rms_fallback_threshold = max(0.004, float(rms_fallback_threshold))
        self._pending = bytearray()
        self._speech_buffer = bytearray()
        self._in_speech = False
        self._voiced_frames = 0
        self._silence_ms = 0.0
        self._speech_ms = 0.0
        self._ort_session: Optional[object] = None
        self._ort_state = np.zeros((2, 1, 128), dtype=np.float32)
        self._ort_context = np.zeros((1, 64), dtype=np.float32)
        self._ort_sr = np.array(16000, dtype=np.int64)
        self._pre_roll: list[bytes] = []
        self._load_silero_if_present()

    def _load_silero_if_present(self) -> None:
        if ort is None:
            return
        candidates = [
            os.environ.get("SILERO_VAD_MODEL_PATH", "").strip(),
            "./models/silero_vad.onnx",
            "/app/models/silero_vad.onnx",
        ]
        model_path = next((p for p in candidates if p and Path(p).is_file()), "")
        if not model_path:
            return
        try:
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 1
            opts.inter_op_num_threads = 1
            self._ort_session = ort.InferenceSession(model_path, sess_options=opts, providers=["CPUExecutionProvider"])
        except Exception:
            self._ort_session = None

    @property
    def engine_name(self) -> str:
        return "silero_onnx" if self._ort_session is not None else "rms_energy"

    def reset(self) -> None:
        self._pending.clear()
        self._speech_buffer.clear()
        self._pre_roll.clear()
        self._in_speech = False
        self._voiced_frames = 0
        self._silence_ms = 0.0
        self._speech_ms = 0.0
        self._ort_state = np.zeros((2, 1, 128), dtype=np.float32)
        self._ort_context = np.zeros((1, 64), dtype=np.float32)

    def _frame_probability(self, frame_bytes: bytes) -> float:
        if self._ort_session is not None:
            audio = np.frombuffer(frame_bytes, dtype=np.int16).astype(np.float32) / 32768.0
            chunk = audio.reshape(1, -1)
            # Silero VAD v5 expects 64 trailing context samples prepended to each 512-sample chunk.
            model_input = np.concatenate([self._ort_context, chunk], axis=1)
            ort_inputs = {
                "input": model_input,
                "state": self._ort_state,
                "sr": self._ort_sr,
            }
            out, new_state = self._ort_session.run(None, ort_inputs)  # type: ignore[attr-defined]
            self._ort_context = model_input[:, -64:]
            self._ort_state = new_state
            return float(np.squeeze(out))

        rms = pcm16_rms(frame_bytes)
        # Scale RMS smoothly around threshold so 0.015 RMS maps near ~0.55.
        return min(1.0, rms / max(self.rms_fallback_threshold * 1.8, 1e-5))

    def process_pcm16_16k(self, pcm_bytes: bytes) -> VadResult:
        """Ingest 16kHz PCM16 bytes and report speech start/end transitions."""
        result = VadResult(is_speaking=self._in_speech)
        if not pcm_bytes:
            return result

        self._pending.extend(pcm_bytes)
        frame_ms = (self.SILERO_FRAME_SAMPLES / 16000.0) * 1000.0

        while len(self._pending) >= self.SILERO_FRAME_BYTES:
            frame = bytes(self._pending[: self.SILERO_FRAME_BYTES])
            del self._pending[: self.SILERO_FRAME_BYTES]

            prob = self._frame_probability(frame)
            result.probability = max(result.probability, prob)
            voiced = prob >= self.threshold

            if voiced:
                self._voiced_frames += 1
                self._silence_ms = 0.0
                if not self._in_speech:
                    self._pre_roll.append(frame)
                    if len(self._pre_roll) > 10:
                        self._pre_roll.pop(0)
                    # Require 3 consecutive voiced frames (~96ms) before committing speech_started / barge-in.
                    if self._voiced_frames >= 3:
                        self._in_speech = True
                        self._speech_ms = self._voiced_frames * frame_ms
                        self._speech_buffer.clear()
                        for prev_frame in self._pre_roll:
                            self._speech_buffer.extend(prev_frame)
                        self._pre_roll.clear()
                        result.speech_started = True
                else:
                    self._speech_ms += frame_ms
                    self._speech_buffer.extend(frame)
            elif self._in_speech:
                self._voiced_frames = 0
                self._speech_buffer.extend(frame)
                self._silence_ms += frame_ms
                if self._silence_ms >= self.min_silence_ms:
                    if self._speech_ms >= 224.0:
                        result.speech_ended = True
                        result.speech_audio = bytes(self._speech_buffer)
                    self._in_speech = False
                    self._silence_ms = 0.0
                    self._speech_ms = 0.0
                    self._speech_buffer.clear()
            else:
                self._voiced_frames = 0
                self._pre_roll.append(frame)
                if len(self._pre_roll) > 10:
                    self._pre_roll.pop(0)

        result.is_speaking = self._in_speech
        return result
