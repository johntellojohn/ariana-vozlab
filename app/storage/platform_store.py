"""Commercial platform store: multi-tenant API Keys, versioned voice pricing, usage logs & billing ledger."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any

KEY_PREFIX_LABEL = "vl_live_"

SEED_VOICE_PROFILES: list[dict[str, Any]] = [
    {
        "id": "vozlab-kokoro-gratis",
        "display_name": "VozLab Kokoro Local",
        "tier_label": "Nivel 1 — Local $0 (ONNX)",
        "description": "STT Faster-Whisper GPU + TTS Kokoro-82M ONNX 100% locales. Ideal para demos y alto volumen sin costo de terceros.",
        "tts_provider": "kokoro",
        "default_voice": "ef_dora",
        "speed_min": 0.5,
        "speed_max": 1.5,
        "call_price_per_min": 0.0150,
        "stt_price_per_min": 0.0040,
        "tts_price_per_1k_chars": 0.0020,
        "sort_order": 1,
    },
    {
        "id": "vozlab-local-gratis",
        "display_name": "VozLab Piper Local",
        "tier_label": "Nivel 1 — Local CPU ($0)",
        "description": "STT Faster-Whisper GPU + TTS Piper en CPU. Ultra liviano y costo marginal $0.",
        "tts_provider": "piper",
        "default_voice": "es_MX-claude-high",
        "speed_min": 0.5,
        "speed_max": 1.5,
        "call_price_per_min": 0.0100,
        "stt_price_per_min": 0.0040,
        "tts_price_per_1k_chars": 0.0015,
        "sort_order": 2,
    },
    {
        "id": "vozlab-openai-tts",
        "display_name": "VozLab OpenAI Natural",
        "tier_label": "Nivel 2 — Producción Económica",
        "description": "STT local ($0) + OpenAI gpt-4o-mini-tts streaming. Gran naturalidad y baja latencia (~350ms).",
        "tts_provider": "openai",
        "default_voice": "coral",
        "speed_min": 0.5,
        "speed_max": 1.5,
        "call_price_per_min": 0.0350,
        "stt_price_per_min": 0.0040,
        "tts_price_per_1k_chars": 0.0250,
        "sort_order": 3,
    },
    {
        "id": "vozlab-azure-latam",
        "display_name": "VozLab Azure LATAM / EC",
        "tier_label": "Nivel 2 — Oficial Ecuador / LATAM",
        "description": "STT local ($0) + voces neuronales oficiales de Ecuador, Colombia, México y España.",
        "tts_provider": "azure",
        "default_voice": "es-EC-AndreaNeural",
        "speed_min": 0.5,
        "speed_max": 1.5,
        "call_price_per_min": 0.0350,
        "stt_price_per_min": 0.0040,
        "tts_price_per_1k_chars": 0.0250,
        "sort_order": 4,
    },
    {
        "id": "vozlab-es-rapido",
        "display_name": "VozLab ES Rápido (Default)",
        "tier_label": "Nivel 2 — Perfil Flexible",
        "description": "Usa el proveedor TTS configurado por defecto en /app -> Configuración del Servidor.",
        "tts_provider": "default",
        "default_voice": "es_female_warm",
        "speed_min": 0.5,
        "speed_max": 1.5,
        "call_price_per_min": 0.0300,
        "stt_price_per_min": 0.0040,
        "tts_price_per_1k_chars": 0.0200,
        "sort_order": 5,
    },
    {
        "id": "vozlab-cartesia",
        "display_name": "VozLab Cartesia Sonic",
        "tier_label": "Nivel 3 — Premium Ultra-Rápido",
        "description": "Síntesis Cartesia Sonic de ultrabaja latencia (~180ms) con calidad humana.",
        "tts_provider": "cartesia",
        "default_voice": "cartesia_es_female",
        "speed_min": 0.5,
        "speed_max": 1.5,
        "call_price_per_min": 0.0550,
        "stt_price_per_min": 0.0040,
        "tts_price_per_1k_chars": 0.0450,
        "sort_order": 6,
    },
    {
        "id": "vozlab-eleven-flash",
        "display_name": "VozLab ElevenLabs Flash",
        "tier_label": "Nivel 3 — Premium Humano",
        "description": "Voz hiperrealista ElevenLabs Flash v2.5 en streaming con control de velocidad.",
        "tts_provider": "elevenlabs",
        "default_voice": "es_female_warm",
        "speed_min": 0.7,
        "speed_max": 1.2,
        "call_price_per_min": 0.0650,
        "stt_price_per_min": 0.0040,
        "tts_price_per_1k_chars": 0.0550,
        "sort_order": 7,
    },
]


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.strip().encode("utf-8")).hexdigest()


def generate_api_key() -> tuple[str, str, str]:
    """Return (plaintext_key, display_prefix, sha256_hash)."""
    secret_part = secrets.token_urlsafe(30).replace("-", "").replace("_", "")[:36]
    raw = f"{KEY_PREFIX_LABEL}{secret_part}"
    prefix = f"{raw[:16]}...{raw[-4:]}"
    return raw, prefix, hash_api_key(raw)


def _dec(val: Any) -> Decimal:
    try:
        return Decimal(str(val if val is not None else 0))
    except Exception:
        return Decimal("0")


def _usd(val: Decimal) -> float:
    return float(val.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP))


class VoicePlatformStore:
    """Thread-safe SQLite store for Ariana VozLab Platform keys, profiles, immutable prices & billing."""

    def __init__(self, data_dir: Path) -> None:
        data_dir.mkdir(parents=True, exist_ok=True)
        self._db_path = data_dir / "vozlab.db"
        self._lock = threading.RLock()
        self._init_schema()
        self._seed_profiles()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS voice_profiles (
                    id TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    tier_label TEXT DEFAULT '',
                    description TEXT DEFAULT '',
                    tts_provider TEXT NOT NULL,
                    default_voice TEXT DEFAULT '',
                    speed_min REAL DEFAULT 0.5,
                    speed_max REAL DEFAULT 1.5,
                    is_active INTEGER DEFAULT 1,
                    sort_order INTEGER DEFAULT 10,
                    current_call_price_per_min REAL DEFAULT 0.0,
                    current_stt_price_per_min REAL DEFAULT 0.0,
                    current_tts_price_per_1k_chars REAL DEFAULT 0.0,
                    current_price_version INTEGER DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS voice_price_versions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    profile_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    call_price_per_min REAL NOT NULL,
                    stt_price_per_min REAL NOT NULL,
                    tts_price_per_1k_chars REAL NOT NULL,
                    notes TEXT DEFAULT '',
                    created_by TEXT DEFAULT 'system',
                    effective_from TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_vpv_profile ON voice_price_versions(profile_id, version DESC);

                CREATE TABLE IF NOT EXISTS voice_api_keys (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    key_prefix TEXT NOT NULL,
                    key_hash TEXT NOT NULL UNIQUE,
                    billing_mode TEXT NOT NULL DEFAULT 'postpaid',
                    status TEXT NOT NULL DEFAULT 'active',
                    allowed_profiles_json TEXT NOT NULL DEFAULT '["*"]',
                    allow_realtime INTEGER NOT NULL DEFAULT 1,
                    allow_stt INTEGER NOT NULL DEFAULT 1,
                    allow_tts INTEGER NOT NULL DEFAULT 1,
                    credit_balance_usd REAL NOT NULL DEFAULT 0.0,
                    spending_limit_usd REAL DEFAULT NULL,
                    minutes_limit REAL DEFAULT NULL,
                    total_calls INTEGER NOT NULL DEFAULT 0,
                    total_call_seconds REAL NOT NULL DEFAULT 0.0,
                    total_stt_seconds REAL NOT NULL DEFAULT 0.0,
                    total_tts_chars INTEGER NOT NULL DEFAULT 0,
                    total_requests INTEGER NOT NULL DEFAULT 0,
                    total_cost_usd REAL NOT NULL DEFAULT 0.0,
                    last_used_at TEXT DEFAULT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_vak_hash ON voice_api_keys(key_hash);

                CREATE TABLE IF NOT EXISTS voice_usage_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    api_key_id INTEGER DEFAULT NULL,
                    api_key_name TEXT DEFAULT '',
                    event_type TEXT NOT NULL,
                    profile_id TEXT DEFAULT '',
                    tts_provider TEXT DEFAULT '',
                    voice TEXT DEFAULT '',
                    llm_model TEXT DEFAULT '',
                    tenant TEXT DEFAULT '',
                    agent_id TEXT DEFAULT '',
                    call_id TEXT DEFAULT '',
                    duration_seconds REAL DEFAULT 0.0,
                    tts_chars INTEGER DEFAULT 0,
                    stt_ms INTEGER DEFAULT 0,
                    llm_ms INTEGER DEFAULT 0,
                    tts_ms INTEGER DEFAULT 0,
                    total_ms INTEGER DEFAULT 0,
                    price_version_id INTEGER DEFAULT NULL,
                    unit_price_usd REAL DEFAULT 0.0,
                    cost_usd REAL DEFAULT 0.0,
                    status TEXT NOT NULL DEFAULT 'ok',
                    summary TEXT DEFAULT '',
                    error TEXT DEFAULT '',
                    client_ip TEXT DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_vul_created ON voice_usage_logs(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_vul_key ON voice_usage_logs(api_key_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS voice_ledger_entries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    api_key_id INTEGER NOT NULL,
                    entry_type TEXT NOT NULL,
                    amount_usd REAL NOT NULL,
                    notes TEXT DEFAULT '',
                    created_by TEXT DEFAULT 'admin',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_vle_key ON voice_ledger_entries(api_key_id, created_at DESC);
                """
            )
            conn.commit()

    def _seed_profiles(self) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock, self._connect() as conn:
            for item in SEED_VOICE_PROFILES:
                exists = conn.execute("SELECT id FROM voice_profiles WHERE id = ?", (item["id"],)).fetchone()
                if exists:
                    continue
                conn.execute(
                    """
                    INSERT INTO voice_profiles (
                        id, display_name, tier_label, description, tts_provider, default_voice,
                        speed_min, speed_max, is_active, sort_order,
                        current_call_price_per_min, current_stt_price_per_min,
                        current_tts_price_per_1k_chars, current_price_version,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        item["id"],
                        item["display_name"],
                        item["tier_label"],
                        item["description"],
                        item["tts_provider"],
                        item["default_voice"],
                        item["speed_min"],
                        item["speed_max"],
                        item["sort_order"],
                        item["call_price_per_min"],
                        item["stt_price_per_min"],
                        item["tts_price_per_1k_chars"],
                        now_iso,
                        now_iso,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO voice_price_versions (
                        profile_id, version, call_price_per_min, stt_price_per_min,
                        tts_price_per_1k_chars, notes, created_by, effective_from
                    ) VALUES (?, 1, ?, ?, ?, 'Tarifa inicial v1', 'system', ?)
                    """,
                    (
                        item["id"],
                        item["call_price_per_min"],
                        item["stt_price_per_min"],
                        item["tts_price_per_1k_chars"],
                        now_iso,
                    ),
                )
            conn.commit()

    # ---------------------- Voice Profiles & Versioned Pricing ----------------------

    def list_profiles(self, *, only_active: bool = False) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            sql = "SELECT * FROM voice_profiles"
            if only_active:
                sql += " WHERE is_active = 1"
            sql += " ORDER BY sort_order ASC, id ASC"
            return [dict(r) for r in conn.execute(sql).fetchall()]

    def get_profile(self, profile_id: str) -> dict[str, Any] | None:
        clean = (profile_id or "").strip().lower()
        if not clean:
            return None
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM voice_profiles WHERE id = ?", (clean,)).fetchone()
            return dict(row) if row else None

    def update_profile_meta(self, profile_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {"display_name", "tier_label", "description", "default_voice", "is_active", "sort_order"}
        clean_updates = {k: v for k, v in updates.items() if k in allowed and v is not None}
        if not clean_updates:
            return self.get_profile(profile_id)
        if "is_active" in clean_updates:
            clean_updates["is_active"] = 1 if bool(clean_updates["is_active"]) else 0
        clean_updates["updated_at"] = datetime.now(timezone.utc).isoformat()
        sets = ", ".join(f"{k} = ?" for k in clean_updates.keys())
        params = list(clean_updates.values()) + [profile_id]
        with self._lock, self._connect() as conn:
            conn.execute(f"UPDATE voice_profiles SET {sets} WHERE id = ?", params)
            conn.commit()
        return self.get_profile(profile_id)

    def update_profile_pricing(
        self,
        profile_id: str,
        *,
        call_price_per_min: float,
        stt_price_per_min: float,
        tts_price_per_1k_chars: float,
        notes: str = "",
        created_by: str = "admin",
    ) -> dict[str, Any] | None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM voice_profiles WHERE id = ?", (profile_id,)).fetchone()
            if not row:
                return None
            next_ver = int(row["current_price_version"] or 1) + 1
            conn.execute(
                """
                INSERT INTO voice_price_versions (
                    profile_id, version, call_price_per_min, stt_price_per_min,
                    tts_price_per_1k_chars, notes, created_by, effective_from
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    profile_id,
                    next_ver,
                    max(0.0, float(call_price_per_min)),
                    max(0.0, float(stt_price_per_min)),
                    max(0.0, float(tts_price_per_1k_chars)),
                    notes.strip() or f"Actualización de tarifa v{next_ver}",
                    created_by,
                    now_iso,
                ),
            )
            conn.execute(
                """
                UPDATE voice_profiles
                SET current_call_price_per_min = ?,
                    current_stt_price_per_min = ?,
                    current_tts_price_per_1k_chars = ?,
                    current_price_version = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    max(0.0, float(call_price_per_min)),
                    max(0.0, float(stt_price_per_min)),
                    max(0.0, float(tts_price_per_1k_chars)),
                    next_ver,
                    now_iso,
                    profile_id,
                ),
            )
            conn.commit()
        return self.get_profile(profile_id)

    def list_price_history(self, profile_id: str) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM voice_price_versions WHERE profile_id = ? ORDER BY version DESC",
                (profile_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def _active_price_version_row(self, conn: sqlite3.Connection, profile_id: str) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT * FROM voice_price_versions WHERE profile_id = ? ORDER BY version DESC LIMIT 1",
            (profile_id,),
        ).fetchone()
        if row:
            return dict(row)
        fallback = conn.execute(
            "SELECT * FROM voice_price_versions WHERE profile_id = 'vozlab-es-rapido' ORDER BY version DESC LIMIT 1"
        ).fetchone()
        return dict(fallback) if fallback else None

    # ---------------------- API Keys Management ----------------------

    def _format_key(self, row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        d = dict(row)
        try:
            d["allowed_profiles"] = json.loads(d.get("allowed_profiles_json") or '["*"]')
        except Exception:
            d["allowed_profiles"] = ["*"]
        d.pop("key_hash", None)
        d["allow_realtime"] = bool(d.get("allow_realtime", 1))
        d["allow_stt"] = bool(d.get("allow_stt", 1))
        d["allow_tts"] = bool(d.get("allow_tts", 1))
        d["total_minutes"] = round((float(d.get("total_call_seconds") or 0) + float(d.get("total_stt_seconds") or 0)) / 60.0, 2)
        return d

    def create_api_key(
        self,
        *,
        name: str,
        description: str = "",
        billing_mode: str = "postpaid",
        allowed_profiles: list[str] | None = None,
        allow_realtime: bool = True,
        allow_stt: bool = True,
        allow_tts: bool = True,
        credit_balance_usd: float = 0.0,
        spending_limit_usd: float | None = None,
        minutes_limit: float | None = None,
        created_by: str = "admin",
    ) -> dict[str, Any]:
        raw_key, prefix, hashed = generate_api_key()
        now_iso = datetime.now(timezone.utc).isoformat()
        mode = billing_mode if billing_mode in ("postpaid", "prepaid", "demo") else "postpaid"
        profiles = [p.strip() for p in (allowed_profiles or ["*"]) if p and p.strip()] or ["*"]
        initial_credit = max(0.0, float(credit_balance_usd or 0.0))

        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO voice_api_keys (
                    name, description, key_prefix, key_hash, billing_mode, status,
                    allowed_profiles_json, allow_realtime, allow_stt, allow_tts,
                    credit_balance_usd, spending_limit_usd, minutes_limit,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    name.strip(),
                    description.strip(),
                    prefix,
                    hashed,
                    mode,
                    json.dumps(profiles),
                    1 if allow_realtime else 0,
                    1 if allow_stt else 0,
                    1 if allow_tts else 0,
                    initial_credit,
                    float(spending_limit_usd) if spending_limit_usd is not None else None,
                    float(minutes_limit) if minutes_limit is not None else None,
                    now_iso,
                    now_iso,
                ),
            )
            key_id = int(cur.lastrowid or 0)
            if initial_credit > 0:
                conn.execute(
                    """
                    INSERT INTO voice_ledger_entries (api_key_id, entry_type, amount_usd, notes, created_by, created_at)
                    VALUES (?, 'credit_topup', ?, 'Saldo inicial al crear API Key', ?, ?)
                    """,
                    (key_id, initial_credit, created_by, now_iso),
                )
            conn.commit()
            row = conn.execute("SELECT * FROM voice_api_keys WHERE id = ?", (key_id,)).fetchone()
        out = self._format_key(row)
        out["plaintext_key"] = raw_key
        return out

    def list_api_keys(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM voice_api_keys ORDER BY id DESC").fetchall()
            return [self._format_key(r) for r in rows]

    def get_api_key_by_id(self, key_id: int) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM voice_api_keys WHERE id = ?", (key_id,)).fetchone()
            return self._format_key(row) if row else None

    def find_api_key_by_token(self, raw_token: str) -> dict[str, Any] | None:
        clean = (raw_token or "").strip()
        if not clean:
            return None
        hashed = hash_api_key(clean)
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM voice_api_keys WHERE key_hash = ?", (hashed,)).fetchone()
            return self._format_key(row) if row else None

    def update_api_key(self, key_id: int, updates: dict[str, Any]) -> dict[str, Any] | None:
        allowed_fields: dict[str, Any] = {}
        if "name" in updates and updates["name"] is not None:
            allowed_fields["name"] = str(updates["name"]).strip()
        if "description" in updates and updates["description"] is not None:
            allowed_fields["description"] = str(updates["description"]).strip()
        if "status" in updates and updates["status"] in ("active", "paused", "revoked"):
            allowed_fields["status"] = updates["status"]
        if "billing_mode" in updates and updates["billing_mode"] in ("postpaid", "prepaid", "demo"):
            allowed_fields["billing_mode"] = updates["billing_mode"]
        if "allowed_profiles" in updates and isinstance(updates["allowed_profiles"], list):
            clean_p = [str(p).strip() for p in updates["allowed_profiles"] if str(p).strip()] or ["*"]
            allowed_fields["allowed_profiles_json"] = json.dumps(clean_p)
        for flag in ("allow_realtime", "allow_stt", "allow_tts"):
            if flag in updates and updates[flag] is not None:
                allowed_fields[flag] = 1 if bool(updates[flag]) else 0
        if "spending_limit_usd" in updates:
            val = updates["spending_limit_usd"]
            allowed_fields["spending_limit_usd"] = None if val in (None, "") else max(0.0, float(val))
        if "minutes_limit" in updates:
            val = updates["minutes_limit"]
            allowed_fields["minutes_limit"] = None if val in (None, "") else max(0.0, float(val))

        if not allowed_fields:
            return self.get_api_key_by_id(key_id)

        allowed_fields["updated_at"] = datetime.now(timezone.utc).isoformat()
        sets = ", ".join(f"{k} = ?" for k in allowed_fields.keys())
        params = list(allowed_fields.values()) + [key_id]
        with self._lock, self._connect() as conn:
            conn.execute(f"UPDATE voice_api_keys SET {sets} WHERE id = ?", params)
            conn.commit()
        return self.get_api_key_by_id(key_id)

    def add_ledger_entry(
        self,
        *,
        api_key_id: int,
        entry_type: str,
        amount_usd: float,
        notes: str = "",
        created_by: str = "admin",
    ) -> dict[str, Any] | None:
        if entry_type not in ("credit_topup", "payment", "adjustment"):
            raise ValueError("entry_type invalido")
        now_iso = datetime.now(timezone.utc).isoformat()
        amt = float(amount_usd)
        with self._lock, self._connect() as conn:
            key = conn.execute("SELECT * FROM voice_api_keys WHERE id = ?", (api_key_id,)).fetchone()
            if not key:
                return None
            conn.execute(
                """
                INSERT INTO voice_ledger_entries (api_key_id, entry_type, amount_usd, notes, created_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (api_key_id, entry_type, amt, notes.strip(), created_by, now_iso),
            )
            if entry_type == "credit_topup":
                new_bal = max(0.0, float(key["credit_balance_usd"] or 0.0) + amt)
                conn.execute(
                    "UPDATE voice_api_keys SET credit_balance_usd = ?, updated_at = ? WHERE id = ?",
                    (new_bal, now_iso, api_key_id),
                )
            elif entry_type == "adjustment":
                new_bal = float(key["credit_balance_usd"] or 0.0) + amt
                conn.execute(
                    "UPDATE voice_api_keys SET credit_balance_usd = ?, updated_at = ? WHERE id = ?",
                    (new_bal, now_iso, api_key_id),
                )
            conn.commit()
        return self.get_api_key_by_id(api_key_id)

    def check_key_allowance(
        self,
        key: dict[str, Any],
        *,
        capability: str = "realtime",
        profile_id: str | None = None,
    ) -> tuple[bool, str]:
        """Validate status, capability permission, allowed profile, and credit/demo quotas."""
        if key.get("status") != "active":
            return False, f"Tu API Key esta '{key.get('status')}'. Activala en Ariana VozLab Platform."

        if capability == "realtime" and not key.get("allow_realtime", True):
            return False, "Esta API Key no tiene permiso para llamadas Realtime (/ws/realtime)."
        if capability == "stt" and not key.get("allow_stt", True):
            return False, "Esta API Key no tiene permiso para transcripcion de audios (/v1/audio/transcriptions)."
        if capability == "tts" and not key.get("allow_tts", True):
            return False, "Esta API Key no tiene permiso para sintesis TTS (/api/tts/preview o /v1/audio/speech)."

        if profile_id:
            clean_profile = profile_id.strip().lower()
            allowed = [str(p).strip().lower() for p in (key.get("allowed_profiles") or ["*"])]
            if "*" not in allowed and clean_profile and clean_profile not in allowed:
                return False, f"Esta API Key no tiene permiso para usar el perfil de voz '{profile_id}'."

        mode = str(key.get("billing_mode") or "postpaid")
        total_cost = float(key.get("total_cost_usd") or 0.0)
        credit_bal = float(key.get("credit_balance_usd") or 0.0)
        spend_limit = key.get("spending_limit_usd")
        min_limit = key.get("minutes_limit")
        total_minutes = float(key.get("total_minutes") or 0.0)

        if mode == "prepaid" and credit_bal <= 0.0:
            return False, "Saldo de creditos agotado en esta API Key pre-pago. Recarga creditos en Ariana VozLab."
        if spend_limit is not None and total_cost >= float(spend_limit):
            return False, f"Limite de consumo USD (${float(spend_limit):.4f}) alcanzado para esta API Key."
        if min_limit is not None and total_minutes >= float(min_limit):
            return False, f"Limite de minutos ({float(min_limit):.1f} min) alcanzado para esta API Key."

        return True, ""

    # ---------------------- Usage Recording & Charging ----------------------

    def record_usage(
        self,
        *,
        event_type: str,
        status: str = "ok",
        api_key_id: int | None = None,
        api_key_name: str = "",
        profile_id: str = "vozlab-es-rapido",
        tts_provider: str = "",
        voice: str = "",
        llm_model: str = "",
        tenant: str = "",
        agent_id: str = "",
        call_id: str = "",
        duration_seconds: float = 0.0,
        tts_chars: int = 0,
        stt_ms: int = 0,
        llm_ms: int = 0,
        tts_ms: int = 0,
        total_ms: int = 0,
        summary: str = "",
        error: str = "",
        client_ip: str = "",
        billable: bool = True,
    ) -> dict[str, Any]:
        now_iso = datetime.now(timezone.utc).isoformat()
        req_id = uuid.uuid4().hex[:16]
        dur_s = max(0.0, float(duration_seconds or 0.0))
        chars = max(0, int(tts_chars or 0))
        clean_profile = (profile_id or "vozlab-es-rapido").strip().lower()

        with self._lock, self._connect() as conn:
            price_row = self._active_price_version_row(conn, clean_profile)
            price_ver_id = int(price_row["id"]) if price_row else None
            unit_price = 0.0
            cost_usd = 0.0

            if billable and status == "ok" and price_row:
                if event_type == "realtime_call" and dur_s > 0:
                    unit_price = float(price_row["call_price_per_min"] or 0.0)
                    cost_usd = _usd((_dec(dur_s) / Decimal("60")) * _dec(unit_price))
                elif event_type == "audio_transcription" and dur_s > 0:
                    unit_price = float(price_row["stt_price_per_min"] or 0.0)
                    cost_usd = _usd((_dec(dur_s) / Decimal("60")) * _dec(unit_price))
                elif event_type in ("tts_preview", "tts_speech") and chars > 0:
                    unit_price = float(price_row["tts_price_per_1k_chars"] or 0.0)
                    cost_usd = _usd((_dec(chars) / Decimal("1000")) * _dec(unit_price))

            cur = conn.execute(
                """
                INSERT INTO voice_usage_logs (
                    created_at, request_id, api_key_id, api_key_name, event_type,
                    profile_id, tts_provider, voice, llm_model, tenant, agent_id, call_id,
                    duration_seconds, tts_chars, stt_ms, llm_ms, tts_ms, total_ms,
                    price_version_id, unit_price_usd, cost_usd, status, summary, error, client_ip
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now_iso,
                    req_id,
                    api_key_id,
                    api_key_name,
                    event_type,
                    clean_profile,
                    tts_provider,
                    voice,
                    llm_model,
                    tenant,
                    str(agent_id or ""),
                    call_id,
                    round(dur_s, 3),
                    chars,
                    int(stt_ms),
                    int(llm_ms),
                    int(tts_ms),
                    int(total_ms),
                    price_ver_id,
                    unit_price,
                    cost_usd,
                    status,
                    summary[:500],
                    error[:500],
                    client_ip,
                ),
            )

            if api_key_id is not None:
                add_calls = 1 if (event_type == "realtime_call" and status == "ok") else 0
                add_call_s = dur_s if (event_type == "realtime_call" and status == "ok") else 0.0
                add_stt_s = dur_s if (event_type == "audio_transcription" and status == "ok") else 0.0
                add_chars = chars if status == "ok" else 0
                add_reqs = 1 if event_type != "voice_turn" else 0

                key_row = conn.execute("SELECT billing_mode, credit_balance_usd FROM voice_api_keys WHERE id = ?", (api_key_id,)).fetchone()
                new_credit = float(key_row["credit_balance_usd"] or 0.0) if key_row else 0.0
                if key_row and key_row["billing_mode"] == "prepaid" and cost_usd > 0:
                    new_credit = max(0.0, _usd(_dec(new_credit) - _dec(cost_usd)))

                conn.execute(
                    """
                    UPDATE voice_api_keys
                    SET total_calls = total_calls + ?,
                        total_call_seconds = total_call_seconds + ?,
                        total_stt_seconds = total_stt_seconds + ?,
                        total_tts_chars = total_tts_chars + ?,
                        total_requests = total_requests + ?,
                        total_cost_usd = total_cost_usd + ?,
                        credit_balance_usd = ?,
                        last_used_at = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        add_calls,
                        add_call_s,
                        add_stt_s,
                        add_chars,
                        add_reqs,
                        cost_usd,
                        new_credit,
                        now_iso,
                        now_iso,
                        api_key_id,
                    ),
                )

            conn.commit()
            return {
                "id": int(cur.lastrowid or 0),
                "request_id": req_id,
                "cost_usd": cost_usd,
                "unit_price_usd": unit_price,
                "price_version_id": price_ver_id,
            }

    # ---------------------- Dashboard, Logs & Billing Statements ----------------------

    def dashboard_metrics(self, *, days: int = 7) -> dict[str, Any]:
        days_clamped = max(1, min(90, int(days)))
        since_iso = (datetime.now(timezone.utc) - timedelta(days=days_clamped)).isoformat()

        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_events,
                    SUM(CASE WHEN event_type IN ('realtime_call', 'audio_transcription', 'tts_preview', 'tts_speech') THEN 1 ELSE 0 END) AS total_requests,
                    SUM(CASE WHEN event_type = 'realtime_call' THEN 1 ELSE 0 END) AS total_calls,
                    SUM(CASE WHEN event_type = 'audio_transcription' THEN 1 ELSE 0 END) AS total_transcriptions,
                    SUM(CASE WHEN event_type IN ('realtime_call', 'audio_transcription') THEN duration_seconds ELSE 0 END) AS total_seconds,
                    SUM(tts_chars) AS total_tts_chars,
                    SUM(cost_usd) AS period_spend_usd,
                    SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END) AS error_count,
                    ROUND(AVG(CASE WHEN stt_ms > 0 THEN stt_ms END), 0) AS avg_stt_ms,
                    ROUND(AVG(CASE WHEN llm_ms > 0 THEN llm_ms END), 0) AS avg_llm_ms,
                    ROUND(AVG(CASE WHEN tts_ms > 0 THEN tts_ms END), 0) AS avg_tts_ms,
                    ROUND(AVG(CASE WHEN event_type = 'voice_turn' AND total_ms > 0 THEN total_ms END), 0) AS avg_turn_ms
                FROM voice_usage_logs
                WHERE created_at >= ?
                """,
                (since_iso,),
            ).fetchone()

            daily = conn.execute(
                """
                SELECT
                    SUBSTR(created_at, 1, 10) AS day,
                    SUM(CASE WHEN event_type IN ('realtime_call', 'audio_transcription') THEN duration_seconds ELSE 0 END) / 60.0 AS minutes,
                    COUNT(*) AS events,
                    SUM(cost_usd) AS spend_usd
                FROM voice_usage_logs
                WHERE created_at >= ?
                GROUP BY SUBSTR(created_at, 1, 10)
                ORDER BY day ASC
                """,
                (since_iso,),
            ).fetchall()

            keys = [self._format_key(r) for r in conn.execute("SELECT * FROM voice_api_keys").fetchall()]
            payments_by_key = {
                int(r["api_key_id"]): float(r["paid"] or 0.0)
                for r in conn.execute(
                    "SELECT api_key_id, SUM(amount_usd) AS paid FROM voice_ledger_entries WHERE entry_type = 'payment' GROUP BY api_key_id"
                ).fetchall()
            }

            postpaid_due = 0.0
            prepaid_balance = 0.0
            active_keys = 0
            for k in keys:
                if k["status"] == "active":
                    active_keys += 1
                if k["billing_mode"] == "postpaid":
                    paid = payments_by_key.get(k["id"], 0.0)
                    postpaid_due += max(0.0, float(k["total_cost_usd"] or 0.0) - paid)
                elif k["billing_mode"] == "prepaid":
                    prepaid_balance += max(0.0, float(k["credit_balance_usd"] or 0.0))

            return {
                "days": days_clamped,
                "total_events": int(row["total_events"] or 0),
                "total_requests": int(row["total_requests"] or 0),
                "total_calls": int(row["total_calls"] or 0),
                "total_transcriptions": int(row["total_transcriptions"] or 0),
                "total_minutes": round(float(row["total_seconds"] or 0.0) / 60.0, 2),
                "total_tts_chars": int(row["total_tts_chars"] or 0),
                "period_spend_usd": round(float(row["period_spend_usd"] or 0.0), 4),
                "error_count": int(row["error_count"] or 0),
                "avg_stt_ms": int(row["avg_stt_ms"] or 0),
                "avg_llm_ms": int(row["avg_llm_ms"] or 0),
                "avg_tts_ms": int(row["avg_tts_ms"] or 0),
                "avg_turn_ms": int(row["avg_turn_ms"] or 0),
                "postpaid_amount_due_usd": round(postpaid_due, 4),
                "prepaid_credit_balance_usd": round(prepaid_balance, 4),
                "active_keys": active_keys,
                "total_keys": len(keys),
                "series": [dict(r) for r in daily],
            }

    def list_usage_logs(
        self,
        *,
        limit: int = 120,
        api_key_id: int | None = None,
        agent_id: str = "",
        profile_id: str = "",
        event_type: str = "",
        status: str = "",
        tenant: str = "",
        date_from: str = "",
        date_to: str = "",
    ) -> list[dict[str, Any]]:
        safe_limit = max(1, min(500, int(limit)))
        clauses: list[str] = []
        params: list[Any] = []
        if api_key_id is not None:
            clauses.append("api_key_id = ?")
            params.append(int(api_key_id))
        if agent_id.strip():
            clauses.append("agent_id = ?")
            params.append(agent_id.strip())
        if profile_id.strip():
            clauses.append("profile_id = ?")
            params.append(profile_id.strip())
        if event_type.strip():
            clauses.append("event_type = ?")
            params.append(event_type.strip())
        if status.strip():
            clauses.append("status = ?")
            params.append(status.strip())
        if tenant.strip():
            clauses.append("tenant LIKE ?")
            params.append(f"%{tenant.strip()}%")
        if date_from.strip():
            clauses.append("created_at >= ?")
            params.append(f"{date_from.strip()[:10]}T00:00:00")
        if date_to.strip():
            clauses.append("created_at <= ?")
            params.append(f"{date_to.strip()[:10]}T23:59:59.999999")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(safe_limit)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM voice_usage_logs {where} ORDER BY id DESC LIMIT ?",
                params,
            ).fetchall()
            return [dict(r) for r in rows]

    def billing_statement(
        self,
        *,
        api_key_id: int | None = None,
        agent_id: str = "",
        profile_id: str = "",
        event_type: str = "",
        status: str = "",
        date_from: str = "",
        date_to: str = "",
    ) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            key_clause = "WHERE id = ?" if api_key_id is not None else ""
            key_params = [int(api_key_id)] if api_key_id is not None else []
            keys = [self._format_key(r) for r in conn.execute(f"SELECT * FROM voice_api_keys {key_clause} ORDER BY id DESC", key_params).fetchall()]

            usage_clauses: list[str] = []
            usage_params: list[Any] = []
            if api_key_id is not None:
                usage_clauses.append("api_key_id = ?")
                usage_params.append(int(api_key_id))
            if agent_id.strip():
                usage_clauses.append("agent_id = ?")
                usage_params.append(agent_id.strip())
            if profile_id.strip():
                usage_clauses.append("profile_id = ?")
                usage_params.append(profile_id.strip())
            if event_type.strip():
                usage_clauses.append("event_type = ?")
                usage_params.append(event_type.strip())
            if status.strip():
                usage_clauses.append("status = ?")
                usage_params.append(status.strip())
            if date_from.strip():
                usage_clauses.append("created_at >= ?")
                usage_params.append(f"{date_from.strip()[:10]}T00:00:00")
            if date_to.strip():
                usage_clauses.append("created_at <= ?")
                usage_params.append(f"{date_to.strip()[:10]}T23:59:59.999999")
            usage_where = f"WHERE {' AND '.join(usage_clauses)}" if usage_clauses else ""

            has_usage_filters = any([
                agent_id.strip(),
                profile_id.strip(),
                event_type.strip(),
                status.strip(),
                date_from.strip(),
                date_to.strip(),
            ])

            by_profile = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT
                        profile_id,
                        event_type,
                        COUNT(*) AS events,
                        ROUND(SUM(duration_seconds) / 60.0, 2) AS minutes,
                        SUM(tts_chars) AS tts_chars,
                        ROUND(SUM(cost_usd), 6) AS cost_usd
                    FROM voice_usage_logs
                    {usage_where}
                    GROUP BY profile_id, event_type
                    ORDER BY cost_usd DESC
                    """,
                    usage_params,
                ).fetchall()
            ]

            totals_row = conn.execute(
                f"""
                SELECT
                    COUNT(*) AS events,
                    ROUND(COALESCE(SUM(duration_seconds), 0.0) / 60.0, 2) AS minutes,
                    COALESCE(SUM(tts_chars), 0) AS tts_chars,
                    ROUND(COALESCE(SUM(cost_usd), 0.0), 6) AS cost_usd
                FROM voice_usage_logs
                {usage_where}
                """,
                usage_params,
            ).fetchone()
            filtered_totals = dict(totals_row) if totals_row else {
                "events": 0,
                "minutes": 0.0,
                "tts_chars": 0,
                "cost_usd": 0.0,
            }

            opt_clause = "AND api_key_id = ?" if api_key_id is not None else ""
            opt_params = [int(api_key_id)] if api_key_id is not None else []
            agents = [
                str(r[0])
                for r in conn.execute(
                    f"SELECT DISTINCT agent_id FROM voice_usage_logs WHERE agent_id IS NOT NULL AND TRIM(agent_id) != '' {opt_clause} ORDER BY agent_id ASC",
                    opt_params,
                ).fetchall()
            ]
            profiles_opts = [
                str(r[0])
                for r in conn.execute(
                    f"SELECT DISTINCT profile_id FROM voice_usage_logs WHERE profile_id IS NOT NULL AND TRIM(profile_id) != '' {opt_clause} ORDER BY profile_id ASC",
                    opt_params,
                ).fetchall()
            ]
            event_types_opts = [
                str(r[0])
                for r in conn.execute(
                    f"SELECT DISTINCT event_type FROM voice_usage_logs WHERE event_type IS NOT NULL AND TRIM(event_type) != '' {opt_clause} ORDER BY event_type ASC",
                    opt_params,
                ).fetchall()
            ]

            ledger_clauses: list[str] = []
            ledger_params: list[Any] = []
            if api_key_id is not None:
                ledger_clauses.append("l.api_key_id = ?")
                ledger_params.append(int(api_key_id))
            if date_from.strip():
                ledger_clauses.append("l.created_at >= ?")
                ledger_params.append(f"{date_from.strip()[:10]}T00:00:00")
            if date_to.strip():
                ledger_clauses.append("l.created_at <= ?")
                ledger_params.append(f"{date_to.strip()[:10]}T23:59:59.999999")
            ledger_where = f"WHERE {' AND '.join(ledger_clauses)}" if ledger_clauses else ""

            ledger = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT l.*, k.name AS api_key_name
                    FROM voice_ledger_entries l
                    LEFT JOIN voice_api_keys k ON k.id = l.api_key_id
                    {ledger_where}
                    ORDER BY l.id DESC LIMIT 100
                    """,
                    ledger_params,
                ).fetchall()
            ]

            payments_map: dict[int, float] = {}
            for row in conn.execute(
                "SELECT api_key_id, SUM(amount_usd) AS paid FROM voice_ledger_entries WHERE entry_type = 'payment' GROUP BY api_key_id"
            ).fetchall():
                payments_map[int(row["api_key_id"])] = float(row["paid"] or 0.0)

            enriched_keys = []
            for k in keys:
                paid = payments_map.get(k["id"], 0.0)
                due = max(0.0, round(float(k["total_cost_usd"] or 0.0) - paid, 4)) if k["billing_mode"] == "postpaid" else 0.0
                k["paid_usd"] = round(paid, 4)
                k["amount_due_usd"] = due
                enriched_keys.append(k)

            return {
                "keys": enriched_keys,
                "by_profile": by_profile,
                "ledger": ledger,
                "filtered_totals": filtered_totals,
                "has_usage_filters": has_usage_filters,
                "filter_options": {
                    "agents": agents,
                    "profiles": profiles_opts,
                    "event_types": event_types_opts,
                },
            }
