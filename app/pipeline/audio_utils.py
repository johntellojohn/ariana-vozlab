"""Fast numpy PCM16 audio helpers and sentence chunker for streaming TTS."""

from __future__ import annotations

import io
import re
import wave
import numpy as np


_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?\n:;])\s+")
_MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)\]\((?:https?://|mailto:|tel:)[^)]+\)")
_RAW_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_THINK_TAG_RE = re.compile(r"<(?:think|tool_call|function_call)>[\s\S]*?</(?:think|tool_call|function_call)>", re.IGNORECASE)
_SOURCE_MAPPING_RE = re.compile(r"(?:sourceMapping|toolbench)\s*:\s*\{[^{}]*\}\s*,?\s*", re.IGNORECASE)
_INLINE_TOOL_JSON_RE = re.compile(r'\{\s*"(?:toolbench|name|arguments|function|call_id)[^}]*\}\s*,?\s*', re.IGNORECASE)
_HEADING_PREFIX_RE = re.compile(r"^\s*#{1,6}\s+", re.MULTILINE)
_BULLET_PREFIX_RE = re.compile(r"^\s*[-•*+]\s+", re.MULTILINE)
_TRAILING_DASH_RE = re.compile(r"\s+-\s*$", re.MULTILINE)
_EMPHASIS_UNDERSCORE_RE = re.compile(r"(?<!\w)_([^_]+)_(?!\w)")


def clean_text_for_tts(text: str) -> str:
    """Strip Markdown, URLs, and leaked LLM tool artifacts so TTS reads natural spoken prose."""
    cleaned = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not cleaned.strip():
        return ""

    cleaned = _THINK_TAG_RE.sub(" ", cleaned)
    cleaned = _SOURCE_MAPPING_RE.sub(" ", cleaned)
    cleaned = _INLINE_TOOL_JSON_RE.sub(" ", cleaned)
    cleaned = _MARKDOWN_LINK_RE.sub(r"\1", cleaned)
    cleaned = _RAW_URL_RE.sub("", cleaned)
    cleaned = _HEADING_PREFIX_RE.sub("", cleaned)
    cleaned = _BULLET_PREFIX_RE.sub("", cleaned)
    cleaned = _TRAILING_DASH_RE.sub("", cleaned)
    cleaned = cleaned.replace("**", "").replace("__", "").replace("~~", "").replace("`", "")
    cleaned = cleaned.replace("*", "")
    cleaned = _EMPHASIS_UNDERSCORE_RE.sub(r"\1", cleaned)

    lines = [line.strip() for line in cleaned.splitlines()]
    lines = [line for line in lines if line and not re.fullmatch(r"[-_=*~.:\s]+", line)]
    if not lines:
        return ""

    joined_parts: list[str] = []
    for idx, line in enumerate(lines):
        if idx == 0:
            joined_parts.append(line)
            continue
        prev = joined_parts[-1]
        if prev[-1] in ".!?;:,":
            joined_parts.append(line)
        else:
            joined_parts[-1] = f"{prev},"
            joined_parts.append(line)

    return re.sub(r"\s{2,}", " ", " ".join(joined_parts)).strip()


def resample_pcm16(pcm_bytes: bytes, src_rate: int, dst_rate: int) -> bytes:
    """Resample mono 16-bit little-endian PCM using fast linear interpolation."""
    if not pcm_bytes or src_rate <= 0 or dst_rate <= 0 or src_rate == dst_rate:
        return pcm_bytes

    even_len = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if even_len <= 0:
        return b""

    samples = np.frombuffer(pcm_bytes[:even_len], dtype=np.int16).astype(np.float32)
    src_count = samples.shape[0]
    if src_count == 0:
        return b""

    dst_count = max(1, int(round(src_count * (dst_rate / src_rate))))
    src_positions = np.arange(src_count, dtype=np.float32)
    dst_positions = np.linspace(0.0, float(src_count - 1), num=dst_count, dtype=np.float32)
    resampled = np.interp(dst_positions, src_positions, samples)
    clipped = np.clip(np.rint(resampled), -32768.0, 32767.0).astype(np.int16)
    return clipped.tobytes()


def pcm16_rms(pcm_bytes: bytes) -> float:
    """Compute normalized RMS amplitude in range [0.0, 1.0]."""
    even_len = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if even_len <= 0:
        return 0.0
    samples = np.frombuffer(pcm_bytes[:even_len], dtype=np.int16).astype(np.float32) / 32768.0
    if samples.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(samples * samples)))


def pcm16_to_wav(pcm_bytes: bytes, sample_rate: int = 16000) -> bytes:
    """Wrap mono PCM16 bytes in a standard RIFF WAV container."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(pcm_bytes)
    return buf.getvalue()


class SentenceStreamBuffer:
    """Buffers streaming LLM text tokens and flushes natural phrases to TTS."""

    def __init__(self, min_chars: int = 18, max_chars: int = 140) -> None:
        self._min_chars = max(8, min_chars)
        self._max_chars = max(self._min_chars + 10, max_chars)
        self._buffer = ""

    def push(self, token: str) -> list[str]:
        if not token:
            return []
        self._buffer += token
        flushed: list[str] = []

        while True:
            stripped = self._buffer.lstrip()
            if len(stripped) < self._min_chars:
                break

            parts = _SENTENCE_SPLIT_RE.split(stripped, maxsplit=1)
            if len(parts) == 2 and len(parts[0].strip()) >= self._min_chars:
                flushed.append(parts[0].strip())
                self._buffer = parts[1]
                continue

            if len(stripped) >= self._max_chars:
                comma_idx = stripped.rfind(", ", self._min_chars, self._max_chars)
                split_idx = comma_idx + 1 if comma_idx != -1 else stripped.rfind(" ", self._min_chars, self._max_chars)
                if split_idx > 0:
                    flushed.append(stripped[:split_idx].strip())
                    self._buffer = stripped[split_idx:].lstrip()
                    continue

            break

        return flushed

    def flush(self) -> str:
        remaining = self._buffer.strip()
        self._buffer = ""
        return remaining
