"""Encrypted operational configuration store (AES-256-GCM in DATA_DIR/config.enc.json)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
from copy import deepcopy
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.config import Settings

SECRET_PATHS: tuple[tuple[str, ...], ...] = (
    ("integration", "vozlab_api_token"),
    ("stt", "api_key"),
    ("llm", "openai_api_key"),
    ("llm", "deepseek_api_key"),
    ("tts", "elevenlabs_api_key"),
    ("tts", "cartesia_api_key"),
    ("tts", "azure_api_key"),
)


def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    """Hash a password using PBKDF2-HMAC-SHA256."""
    used_salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        used_salt.encode("utf-8"),
        150_000,
    )
    return base64.b64encode(digest).decode("ascii"), used_salt


def verify_password(password: str, expected_hash: str, salt: str) -> bool:
    """Verify a plaintext password against a stored PBKDF2 hash."""
    if not expected_hash or not salt:
        return False
    actual_hash, _ = hash_password(password, salt=salt)
    return hmac.compare_digest(actual_hash, expected_hash)


def mask_secret(value: str) -> str:
    """Return a masked display representation of a secret value."""
    clean = (value or "").strip()
    if not clean:
        return ""
    if len(clean) <= 8:
        return "*" * len(clean)
    return f"{clean[:4]}...{clean[-4:]}"


class EncryptedConfigStore:
    """Thread-safe AES-256-GCM encrypted JSON store matching the ariana-asterisk pattern."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._lock = threading.RLock()
        self._data_dir: Path = settings.data_dir
        self._data_dir.mkdir(parents=True, exist_ok=True)
        self._config_path = self._data_dir / "config.enc.json"
        self._key_path = self._data_dir / ".master.key"
        self._master_key = self._load_or_create_master_key()
        self._config: dict[str, Any] = self._load_or_bootstrap()

    @property
    def master_key_bytes(self) -> bytes:
        return self._master_key

    def _load_or_create_master_key(self) -> bytes:
        raw_env_key = (self._settings.config_master_key or "").strip()
        if raw_env_key:
            return hashlib.sha256(raw_env_key.encode("utf-8")).digest()

        if self._key_path.exists():
            stored = self._key_path.read_text(encoding="utf-8").strip()
            if stored:
                return hashlib.sha256(stored.encode("utf-8")).digest()

        generated = secrets.token_urlsafe(48)
        self._key_path.write_text(generated, encoding="utf-8")
        try:
            os.chmod(self._key_path, 0o600)
        except OSError:
            pass
        return hashlib.sha256(generated.encode("utf-8")).digest()

    def _default_config(self) -> dict[str, Any]:
        password_hash, salt = hash_password(self._settings.admin_bootstrap_password)
        return {
            "admin": {
                "username": self._settings.admin_bootstrap_user.strip() or "admin",
                "password_hash": password_hash,
                "password_salt": salt,
                "must_change_password": False,
            },
            "integration": {
                "vozlab_api_token": f"vl_{secrets.token_urlsafe(32)}",
                "eva_base_url": "",
                "allowed_cors_origins": "*",
            },
            "stt": {
                "provider": "deepgram",
                "model": "nova-3",
                "language": "es-419",
                "api_key": "",
            },
            "llm": {
                "provider": "openai",
                "model": "gpt-4o-mini",
                "openai_api_key": "",
                "deepseek_api_key": "",
                "ollama_base_url": "http://127.0.0.1:11434/v1",
            },
            "tts": {
                "provider": "elevenlabs",
                "model": "eleven_flash_v2_5",
                "default_voice": "es_female_warm",
                "elevenlabs_api_key": "",
                "cartesia_api_key": "",
                "azure_api_key": "",
                "azure_region": "eastus",
            },
            "latency": {
                "vad_threshold": 0.50,
                "vad_min_silence_ms": 300,
                "barge_in_enabled": True,
                "sample_rate": 24000,
            },
        }

    def _encrypt(self, payload: dict[str, Any]) -> str:
        nonce = os.urandom(12)
        plaintext = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        ciphertext = AESGCM(self._master_key).encrypt(nonce, plaintext, None)
        envelope = {
            "v": 1,
            "alg": "AES-256-GCM",
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "data": base64.b64encode(ciphertext).decode("ascii"),
        }
        return json.dumps(envelope, indent=2)

    def _decrypt(self, raw: str) -> dict[str, Any]:
        envelope = json.loads(raw)
        nonce = base64.b64decode(envelope["nonce"])
        ciphertext = base64.b64decode(envelope["data"])
        plaintext = AESGCM(self._master_key).decrypt(nonce, ciphertext, None)
        return json.loads(plaintext.decode("utf-8"))

    def _persist_locked(self) -> None:
        tmp_path = self._config_path.with_suffix(".enc.json.tmp")
        tmp_path.write_text(self._encrypt(self._config), encoding="utf-8")
        os.replace(tmp_path, self._config_path)

    def _merge_defaults(self, loaded: dict[str, Any], defaults: dict[str, Any]) -> dict[str, Any]:
        merged = deepcopy(defaults)
        for section, values in loaded.items():
            if isinstance(values, dict) and isinstance(merged.get(section), dict):
                merged[section].update(values)
            else:
                merged[section] = values
        return merged

    def _load_or_bootstrap(self) -> dict[str, Any]:
        defaults = self._default_config()
        if not self._config_path.exists():
            self._config = defaults
            self._persist_locked()
            return deepcopy(defaults)

        raw = self._config_path.read_text(encoding="utf-8")
        loaded = self._decrypt(raw)
        merged = self._merge_defaults(loaded, defaults)
        return merged

    def get_all(self) -> dict[str, Any]:
        with self._lock:
            return deepcopy(self._config)

    def get_bearer_token(self) -> str:
        with self._lock:
            return str(self._config.get("integration", {}).get("vozlab_api_token", "")).strip()

    def get_public_safe_config(self) -> dict[str, Any]:
        """Return config suitable for /admin UI with secret fields masked + boolean indicators."""
        with self._lock:
            snap = deepcopy(self._config)
            snap.pop("admin", None)
            admin_info = self._config.get("admin", {})
            snap["admin_username"] = admin_info.get("username", "admin")

            for section, field in SECRET_PATHS:
                value = str(snap.get(section, {}).get(field, "") or "")
                snap[section][f"{field}_configured"] = bool(value.strip())
                snap[section][f"{field}_masked"] = mask_secret(value)
                # Keep vozlab_api_token readable so admin can copy it into EVA integracions.
                if not (section == "integration" and field == "vozlab_api_token"):
                    snap[section][field] = ""

            return snap

    def verify_admin_login(self, username: str, password: str) -> bool:
        with self._lock:
            admin = self._config.get("admin", {})
            expected_user = str(admin.get("username", "")).strip()
            if not hmac.compare_digest(username.strip(), expected_user):
                return False
            return verify_password(
                password,
                str(admin.get("password_hash", "")),
                str(admin.get("password_salt", "")),
            )

    def update_admin_credentials(self, new_username: str | None, new_password: str) -> None:
        with self._lock:
            admin = self._config.setdefault("admin", {})
            if new_username and new_username.strip():
                admin["username"] = new_username.strip()
            password_hash, salt = hash_password(new_password)
            admin["password_hash"] = password_hash
            admin["password_salt"] = salt
            admin["must_change_password"] = False
            self._persist_locked()

    def update_operational_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        """Update operational sections while preserving existing secrets if blank/unchanged."""
        with self._lock:
            allowed_sections = ("integration", "stt", "llm", "tts", "latency")
            for section in allowed_sections:
                incoming = updates.get(section)
                if not isinstance(incoming, dict):
                    continue
                target = self._config.setdefault(section, {})
                for key, value in incoming.items():
                    if (section, key) in SECRET_PATHS and (value is None or str(value).strip() == ""):
                        continue
                    if key in target or section in allowed_sections:
                        target[key] = value
            self._persist_locked()
            return self.get_public_safe_config()

    def regenerate_bearer_token(self) -> str:
        with self._lock:
            new_token = f"vl_{secrets.token_urlsafe(32)}"
            self._config.setdefault("integration", {})["vozlab_api_token"] = new_token
            self._persist_locked()
            return new_token
