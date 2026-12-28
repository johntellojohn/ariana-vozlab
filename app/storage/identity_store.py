"""Identity, Organizations, Portal Users, OAuth 2.0 + PKCE and Ariana SSO store for VozLab."""

from __future__ import annotations

import base64
import fnmatch
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DEFAULT_PLATFORM_SETTINGS: dict[str, str] = {
    "allow_public_registration": "0",
    "default_eva_billing_mode": "postpaid",
    "default_independent_billing_mode": "prepaid",
}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _utcnow_iso() -> str:
    return _utcnow().isoformat()


def hash_secret_sha256(value: str) -> str:
    return hashlib.sha256((value or "").encode("utf-8")).hexdigest()


def hash_password_pbkdf2(password: str) -> str:
    salt = secrets.token_bytes(16)
    iterations = 210_000
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return (
        f"pbkdf2_sha256${iterations}$"
        f"{base64.b64encode(salt).decode('ascii')}$"
        f"{base64.b64encode(dk).decode('ascii')}"
    )


def verify_password_pbkdf2(password: str, stored_hash: str | None) -> bool:
    if not stored_hash or "$" not in stored_hash:
        return False
    try:
        algo, iters_s, salt_b64, dk_b64 = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        salt = base64.b64decode(salt_b64.encode("ascii"))
        expected = base64.b64decode(dk_b64.encode("ascii"))
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(iters_s))
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def _b64url_decode(raw: str) -> bytes:
    padding = "=" * (-len(raw) % 4)
    return base64.urlsafe_b64decode((raw + padding).encode("ascii"))


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def verify_pkce_s256(code_verifier: str, code_challenge: str) -> bool:
    if not code_verifier or not code_challenge:
        return False
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    computed = _b64url_encode(digest)
    return hmac.compare_digest(computed, code_challenge.strip())


def sign_ariana_sso_token(payload: dict[str, Any], secret: str, ttl_seconds: int = 120) -> str:
    """Create a compact HMAC-SHA256 signed SSO token (shared contract with EVA)."""
    body = dict(payload)
    body.setdefault("iss", "eva_crm")
    body["exp"] = int(time.time()) + max(15, int(ttl_seconds))
    body.setdefault("nonce", secrets.token_hex(8))
    b64 = _b64url_encode(json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    sig = _b64url_encode(hmac.new(secret.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).digest())
    return f"{b64}.{sig}"


def verify_ariana_sso_token(token: str | None, secret: str) -> dict[str, Any] | None:
    if not token or not secret or "." not in token:
        return None
    try:
        b64, sig = token.strip().split(".", 1)
        expected_sig = _b64url_encode(hmac.new(secret.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected_sig):
            return None
        data = json.loads(_b64url_decode(b64).decode("utf-8"))
        if not isinstance(data, dict):
            return None
        exp = int(data.get("exp") or 0)
        if exp <= int(time.time()):
            return None
        email = str(data.get("email") or "").strip().lower()
        if not email or "@" not in email:
            return None
        return data
    except Exception:
        return None


def _slugify(text: str) -> str:
    clean = re.sub(r"[^a-z0-9]+", "-", (text or "").strip().lower()).strip("-")
    return clean[:48] or f"org-{secrets.token_hex(3)}"


def normalize_domain(raw: str | None) -> str:
    val = (raw or "").strip().lower()
    val = re.sub(r"^https?://", "", val)
    val = val.split("/", 1)[0].strip()
    return val[:180]


def redirect_uri_matches_patterns(redirect_uri: str, patterns_raw: str) -> bool:
    uri = (redirect_uri or "").strip()
    if not uri or not (uri.startswith("https://") or uri.startswith("http://")):
        return False
    patterns = [p.strip() for p in re.split(r"[\n,]+", patterns_raw or "") if p.strip()]
    for pat in patterns:
        if fnmatch.fnmatch(uri, pat):
            return True
    return False


class IdentityOAuthStore:
    """SQLite-backed Identity, Organizations, Portal Users, OAuth 2.0 & Settings store."""

    def __init__(
        self,
        data_dir: Path,
        *,
        eva_client_id: str = "eva_crm",
        eva_client_secret: str = "ariana_eva_oauth_change_me_2026",
        eva_allowed_redirects: str = "",
    ) -> None:
        self.db_path = data_dir / "vozlab.db"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._eva_client_id = eva_client_id.strip() or "eva_crm"
        self._eva_client_secret = eva_client_secret.strip() or "ariana_eva_oauth_change_me_2026"
        self._eva_allowed_redirects = eva_allowed_redirects.strip()
        self._init_schema()
        self._seed_defaults()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS platform_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS organizations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    slug TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    account_type TEXT NOT NULL DEFAULT 'eva_tenant',
                    tenant_domain TEXT NOT NULL DEFAULT '',
                    billing_mode TEXT NOT NULL DEFAULT 'postpaid',
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS portal_users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    email TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    password_hash TEXT,
                    auth_provider TEXT NOT NULL DEFAULT 'ariana_sso',
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    last_login_at TEXT
                );

                CREATE TABLE IF NOT EXISTS organization_members (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    organization_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    role TEXT NOT NULL DEFAULT 'owner',
                    created_at TEXT NOT NULL,
                    UNIQUE(organization_id, user_id),
                    FOREIGN KEY (organization_id) REFERENCES organizations(id) ON DELETE CASCADE,
                    FOREIGN KEY (user_id) REFERENCES portal_users(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS oauth_clients (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    client_id TEXT NOT NULL UNIQUE,
                    client_secret_hash TEXT NOT NULL,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    allowed_redirect_patterns TEXT NOT NULL,
                    is_first_party INTEGER NOT NULL DEFAULT 0,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS oauth_auth_codes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code_hash TEXT NOT NULL UNIQUE,
                    client_id TEXT NOT NULL,
                    user_id INTEGER NOT NULL,
                    organization_id INTEGER NOT NULL,
                    redirect_uri TEXT NOT NULL,
                    origin_domain TEXT NOT NULL DEFAULT '',
                    origin_label TEXT NOT NULL DEFAULT '',
                    action_mode TEXT NOT NULL DEFAULT 'create',
                    existing_key_id INTEGER,
                    scopes_json TEXT NOT NULL DEFAULT '["realtime","stt","tts"]',
                    code_challenge TEXT NOT NULL DEFAULT '',
                    expires_at TEXT NOT NULL,
                    used_at TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_orgs_tenant_domain ON organizations(tenant_domain);
                CREATE INDEX IF NOT EXISTS idx_oauth_codes_exp ON oauth_auth_codes(expires_at);
                """
            )

            # Safe idempotent ALTER TABLE on voice_api_keys
            cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(voice_api_keys)").fetchall()
            }
            if cols:
                additions = [
                    ("organization_id", "INTEGER"),
                    ("created_by_user_id", "INTEGER"),
                    ("created_by_email", "TEXT NOT NULL DEFAULT ''"),
                    ("created_by_name", "TEXT NOT NULL DEFAULT ''"),
                    ("origin_type", "TEXT NOT NULL DEFAULT 'manual'"),
                    ("origin_domain", "TEXT NOT NULL DEFAULT ''"),
                    ("oauth_client_id", "TEXT NOT NULL DEFAULT ''"),
                    ("replaced_by_key_id", "INTEGER"),
                ]
                for col_name, col_def in additions:
                    if col_name not in cols:
                        conn.execute(f"ALTER TABLE voice_api_keys ADD COLUMN {col_name} {col_def}")
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_voice_keys_org_origin ON voice_api_keys(organization_id, origin_domain)"
                )

    def _seed_defaults(self) -> None:
        now = _utcnow_iso()
        with self._lock, self._connect() as conn:
            for k, v in DEFAULT_PLATFORM_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO platform_settings (key, value, updated_at) VALUES (?, ?, ?)",
                    (k, v, now),
                )

            existing = conn.execute(
                "SELECT id FROM oauth_clients WHERE client_id = ?",
                (self._eva_client_id,),
            ).fetchone()
            secret_hash = hash_secret_sha256(self._eva_client_secret)
            if not existing:
                conn.execute(
                    """
                    INSERT INTO oauth_clients (
                        client_id, client_secret_hash, name, description,
                        allowed_redirect_patterns, is_first_party, is_active, created_at
                    ) VALUES (?, ?, ?, ?, ?, 1, 1, ?)
                    """,
                    (
                        self._eva_client_id,
                        secret_hash,
                        "Ariana CRM / EVA",
                        "Integración nativa 1-click para todos los entornos y demos de EVA.",
                        self._eva_allowed_redirects
                        or "https://sigcrm.pro/integraciones-cuentas/callback/*,https://*.sigcrm.pro/integraciones-cuentas/callback/*",
                        now,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE oauth_clients
                    SET client_secret_hash = ?, allowed_redirect_patterns = ?
                    WHERE client_id = ? AND is_first_party = 1
                    """,
                    (
                        secret_hash,
                        self._eva_allowed_redirects
                        or "https://sigcrm.pro/integraciones-cuentas/callback/*,https://*.sigcrm.pro/integraciones-cuentas/callback/*",
                        self._eva_client_id,
                    ),
                )

    # ── Platform Settings ───────────────────────────────────────────────

    def get_platform_settings(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM platform_settings").fetchall()
            raw = {r["key"]: r["value"] for r in rows}
        return {
            "allow_public_registration": raw.get("allow_public_registration", "0") == "1",
            "default_eva_billing_mode": raw.get("default_eva_billing_mode", "postpaid") or "postpaid",
            "default_independent_billing_mode": raw.get("default_independent_billing_mode", "prepaid") or "prepaid",
        }

    def update_platform_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        now = _utcnow_iso()
        with self._lock, self._connect() as conn:
            if "allow_public_registration" in updates:
                val = "1" if bool(updates["allow_public_registration"]) else "0"
                conn.execute(
                    "INSERT INTO platform_settings (key, value, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                    ("allow_public_registration", val, now),
                )
            for field in ("default_eva_billing_mode", "default_independent_billing_mode"):
                if field in updates and updates[field] in ("postpaid", "prepaid", "demo"):
                    conn.execute(
                        "INSERT INTO platform_settings (key, value, updated_at) VALUES (?, ?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                        (field, str(updates[field]), now),
                    )
        return self.get_platform_settings()

    # ── Portal Users & Organizations ────────────────────────────────────

    def upsert_eva_sso_identity(
        self,
        *,
        email: str,
        name: str,
        tenant_domain: str,
        org_name: str,
        role: str = "owner",
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        clean_email = email.strip().lower()
        clean_name = (name or clean_email.split("@")[0]).strip()[:120]
        clean_domain = normalize_domain(tenant_domain)
        clean_org = (org_name or clean_domain or clean_name).strip()[:120]
        clean_role = role if role in ("owner", "admin", "viewer") else "owner"
        now = _utcnow_iso()
        settings = self.get_platform_settings()

        with self._lock, self._connect() as conn:
            user_row = conn.execute(
                "SELECT * FROM portal_users WHERE email = ?", (clean_email,)
            ).fetchone()
            if user_row:
                conn.execute(
                    "UPDATE portal_users SET name = ?, last_login_at = ?, is_active = 1 WHERE id = ?",
                    (clean_name, now, user_row["id"]),
                )
                user_id = int(user_row["id"])
            else:
                cur = conn.execute(
                    """
                    INSERT INTO portal_users (email, name, password_hash, auth_provider, is_active, created_at, last_login_at)
                    VALUES (?, ?, NULL, 'ariana_sso', 1, ?, ?)
                    """,
                    (clean_email, clean_name, now, now),
                )
                user_id = int(cur.lastrowid)

            org_row = None
            if clean_domain:
                org_row = conn.execute(
                    "SELECT * FROM organizations WHERE tenant_domain = ? AND account_type = 'eva_tenant'",
                    (clean_domain,),
                ).fetchone()
            if org_row:
                org_id = int(org_row["id"])
                if clean_org and org_row["name"] != clean_org:
                    conn.execute(
                        "UPDATE organizations SET name = ?, updated_at = ? WHERE id = ?",
                        (clean_org, now, org_id),
                    )
            else:
                base_slug = _slugify(clean_domain or clean_org)
                slug = base_slug
                suffix = 1
                while conn.execute("SELECT 1 FROM organizations WHERE slug = ?", (slug,)).fetchone():
                    suffix += 1
                    slug = f"{base_slug}-{suffix}"
                cur = conn.execute(
                    """
                    INSERT INTO organizations (slug, name, account_type, tenant_domain, billing_mode, is_active, created_at, updated_at)
                    VALUES (?, ?, 'eva_tenant', ?, ?, 1, ?, ?)
                    """,
                    (slug, clean_org, clean_domain, settings["default_eva_billing_mode"], now, now),
                )
                org_id = int(cur.lastrowid)

            conn.execute(
                """
                INSERT INTO organization_members (organization_id, user_id, role, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(organization_id, user_id) DO NOTHING
                """,
                (org_id, user_id, clean_role, now),
            )

            user_out = dict(conn.execute("SELECT * FROM portal_users WHERE id = ?", (user_id,)).fetchone())
            org_out = dict(conn.execute("SELECT * FROM organizations WHERE id = ?", (org_id,)).fetchone())
        user_out.pop("password_hash", None)
        return user_out, org_out

    def register_independent_user(
        self,
        *,
        email: str,
        name: str,
        password: str,
        org_name: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        clean_email = email.strip().lower()
        clean_name = name.strip()[:120]
        clean_org = (org_name or clean_name).strip()[:120]
        if not clean_email or "@" not in clean_email:
            raise ValueError("Correo electrónico inválido.")
        if len(password or "") < 8:
            raise ValueError("La contraseña debe tener al menos 8 caracteres.")

        now = _utcnow_iso()
        settings = self.get_platform_settings()
        pw_hash = hash_password_pbkdf2(password)

        with self._lock, self._connect() as conn:
            if conn.execute("SELECT 1 FROM portal_users WHERE email = ?", (clean_email,)).fetchone():
                raise ValueError("Ya existe una cuenta registrada con ese correo.")

            cur_u = conn.execute(
                """
                INSERT INTO portal_users (email, name, password_hash, auth_provider, is_active, created_at, last_login_at)
                VALUES (?, ?, ?, 'local', 1, ?, ?)
                """,
                (clean_email, clean_name or clean_email.split("@")[0], pw_hash, now, now),
            )
            user_id = int(cur_u.lastrowid)

            base_slug = _slugify(clean_org)
            slug = base_slug
            suffix = 1
            while conn.execute("SELECT 1 FROM organizations WHERE slug = ?", (slug,)).fetchone():
                suffix += 1
                slug = f"{base_slug}-{suffix}"

            cur_o = conn.execute(
                """
                INSERT INTO organizations (slug, name, account_type, tenant_domain, billing_mode, is_active, created_at, updated_at)
                VALUES (?, ?, 'independent', '', ?, 1, ?, ?)
                """,
                (slug, clean_org, settings["default_independent_billing_mode"], now, now),
            )
            org_id = int(cur_o.lastrowid)

            conn.execute(
                "INSERT INTO organization_members (organization_id, user_id, role, created_at) VALUES (?, ?, 'owner', ?)",
                (org_id, user_id, now),
            )

            user_out = dict(conn.execute("SELECT * FROM portal_users WHERE id = ?", (user_id,)).fetchone())
            org_out = dict(conn.execute("SELECT * FROM organizations WHERE id = ?", (org_id,)).fetchone())
        user_out.pop("password_hash", None)
        return user_out, org_out

    def authenticate_portal_user(self, email: str, password: str) -> dict[str, Any] | None:
        clean_email = (email or "").strip().lower()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM portal_users WHERE email = ? AND is_active = 1",
                (clean_email,),
            ).fetchone()
            if not row or not verify_password_pbkdf2(password, row["password_hash"]):
                return None
            conn.execute(
                "UPDATE portal_users SET last_login_at = ? WHERE id = ?",
                (_utcnow_iso(), row["id"]),
            )
            out = dict(row)
        out.pop("password_hash", None)
        return out

    def is_sso_only_user(self, email: str) -> bool:
        clean_email = (email or "").strip().lower()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT password_hash FROM portal_users WHERE email = ? AND is_active = 1",
                (clean_email,),
            ).fetchone()
            return bool(row and not row["password_hash"])

    def set_portal_user_password(self, user_id: int, new_password: str) -> bool:
        pw_hash = hash_password_pbkdf2(new_password)
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE portal_users
                SET password_hash = ?,
                    auth_provider = CASE WHEN auth_provider = 'ariana_sso' THEN 'both' ELSE auth_provider END
                WHERE id = ? AND is_active = 1
                """,
                (pw_hash, int(user_id)),
            )
            return cur.rowcount > 0

    def get_portal_user(self, user_id: int) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM portal_users WHERE id = ? AND is_active = 1",
                (int(user_id),),
            ).fetchone()
            if not row:
                return None
            out = dict(row)
        out.pop("password_hash", None)
        return out

    def list_user_organizations(self, user_id: int) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT o.*, m.role AS member_role
                FROM organizations o
                INNER JOIN organization_members m ON m.organization_id = o.id
                WHERE m.user_id = ? AND o.is_active = 1
                ORDER BY o.id ASC
                """,
                (int(user_id),),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_user_org_membership(self, user_id: int, org_id: int) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT o.*, m.role AS member_role
                FROM organizations o
                INNER JOIN organization_members m ON m.organization_id = o.id
                WHERE m.user_id = ? AND o.id = ? AND o.is_active = 1
                """,
                (int(user_id), int(org_id)),
            ).fetchone()
            return dict(row) if row else None

    def list_all_organizations(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    o.*,
                    (SELECT COUNT(*) FROM organization_members m WHERE m.organization_id = o.id) AS members_count,
                    (SELECT COUNT(*) FROM voice_api_keys k WHERE k.organization_id = o.id) AS keys_count,
                    (SELECT COUNT(*) FROM voice_api_keys k WHERE k.organization_id = o.id AND k.status = 'active') AS active_keys_count
                FROM organizations o
                ORDER BY o.id DESC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    # ── OAuth Clients ───────────────────────────────────────────────────

    def get_oauth_client(self, client_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM oauth_clients WHERE client_id = ? AND is_active = 1",
                ((client_id or "").strip(),),
            ).fetchone()
            return dict(row) if row else None

    def list_oauth_clients(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, client_id, name, description, allowed_redirect_patterns, is_first_party, is_active, created_at "
                "FROM oauth_clients ORDER BY is_first_party DESC, id ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def create_oauth_client(
        self,
        *,
        name: str,
        description: str = "",
        allowed_redirect_patterns: str,
        client_id: str | None = None,
    ) -> dict[str, Any]:
        cid = (client_id or f"app_{secrets.token_hex(6)}").strip()
        raw_secret = f"vl_sec_{secrets.token_urlsafe(24)}"
        now = _utcnow_iso()
        with self._lock, self._connect() as conn:
            if conn.execute("SELECT 1 FROM oauth_clients WHERE client_id = ?", (cid,)).fetchone():
                raise ValueError(f"Ya existe una app OAuth con client_id '{cid}'.")
            cur = conn.execute(
                """
                INSERT INTO oauth_clients (
                    client_id, client_secret_hash, name, description,
                    allowed_redirect_patterns, is_first_party, is_active, created_at
                ) VALUES (?, ?, ?, ?, ?, 0, 1, ?)
                """,
                (cid, hash_secret_sha256(raw_secret), name.strip(), description.strip(), allowed_redirect_patterns.strip(), now),
            )
            row = dict(
                conn.execute(
                    "SELECT id, client_id, name, description, allowed_redirect_patterns, is_first_party, is_active, created_at "
                    "FROM oauth_clients WHERE id = ?",
                    (cur.lastrowid,),
                ).fetchone()
            )
        row["client_secret"] = raw_secret
        return row

    def delete_oauth_client(self, client_pk: int) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT is_first_party FROM oauth_clients WHERE id = ?", (int(client_pk),)).fetchone()
            if not row or row["is_first_party"]:
                return False
            conn.execute("DELETE FROM oauth_clients WHERE id = ?", (int(client_pk),))
            return True

    def verify_oauth_client_secret(self, client_id: str, client_secret: str) -> dict[str, Any] | None:
        client = self.get_oauth_client(client_id)
        if not client or not client_secret:
            return None
        if not hmac.compare_digest(client["client_secret_hash"], hash_secret_sha256(client_secret.strip())):
            return None
        return client

    # ── Existing Key Detection & Auth Codes ─────────────────────────────

    def find_active_key_for_origin(self, *, organization_id: int, origin_domain: str) -> dict[str, Any] | None:
        clean_domain = normalize_domain(origin_domain)
        with self._lock, self._connect() as conn:
            if clean_domain:
                row = conn.execute(
                    """
                    SELECT id, name, key_prefix, billing_mode, status, created_at,
                           created_by_email, created_by_name, origin_domain, origin_type
                    FROM voice_api_keys
                    WHERE organization_id = ? AND origin_domain = ? AND status = 'active'
                    ORDER BY id DESC LIMIT 1
                    """,
                    (int(organization_id), clean_domain),
                ).fetchone()
                if row:
                    d = dict(row)
                    d["is_active"] = d["status"] == "active"
                    return d
            return None

    def create_auth_code(
        self,
        *,
        client_id: str,
        user_id: int,
        organization_id: int,
        redirect_uri: str,
        origin_domain: str,
        origin_label: str,
        action_mode: str = "create",
        existing_key_id: int | None = None,
        scopes: list[str] | None = None,
        code_challenge: str = "",
        ttl_seconds: int = 90,
    ) -> str:
        raw_code = f"vlcode_{secrets.token_urlsafe(32)}"
        now = _utcnow()
        expires = now + timedelta(seconds=max(30, ttl_seconds))
        mode = action_mode if action_mode in ("create", "rotate") else "create"
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO oauth_auth_codes (
                    code_hash, client_id, user_id, organization_id, redirect_uri,
                    origin_domain, origin_label, action_mode, existing_key_id,
                    scopes_json, code_challenge, expires_at, used_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                """,
                (
                    hash_secret_sha256(raw_code),
                    client_id,
                    int(user_id),
                    int(organization_id),
                    redirect_uri,
                    normalize_domain(origin_domain),
                    (origin_label or "").strip()[:120],
                    mode,
                    int(existing_key_id) if existing_key_id else None,
                    json.dumps(scopes or ["realtime", "stt", "tts"]),
                    (code_challenge or "").strip(),
                    expires.isoformat(),
                    now.isoformat(),
                ),
            )
        return raw_code

    def consume_auth_code(
        self,
        *,
        raw_code: str,
        client_id: str,
        redirect_uri: str,
        code_verifier: str = "",
    ) -> dict[str, Any] | None:
        hashed = hash_secret_sha256((raw_code or "").strip())
        now_iso = _utcnow_iso()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM oauth_auth_codes WHERE code_hash = ?",
                (hashed,),
            ).fetchone()
            if not row:
                return None
            if row["used_at"] is not None:
                return None
            if row["client_id"] != client_id:
                return None
            if row["redirect_uri"] != redirect_uri:
                return None
            if str(row["expires_at"]) < now_iso:
                return None
            if row["code_challenge"]:
                if not verify_pkce_s256(code_verifier, row["code_challenge"]):
                    return None
            cur = conn.execute(
                "UPDATE oauth_auth_codes SET used_at = ? WHERE id = ? AND used_at IS NULL",
                (now_iso, row["id"]),
            )
            if cur.rowcount != 1:
                return None
            return dict(row)

    # ── Organization-Scoped Portal Queries ──────────────────────────────

    def attach_key_identity(
        self,
        *,
        key_id: int,
        organization_id: int,
        created_by_user_id: int,
        created_by_email: str,
        created_by_name: str,
        origin_type: str,
        origin_domain: str,
        oauth_client_id: str,
        rotate_existing_key_id: int | None = None,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE voice_api_keys
                SET organization_id = ?,
                    created_by_user_id = ?,
                    created_by_email = ?,
                    created_by_name = ?,
                    origin_type = ?,
                    origin_domain = ?,
                    oauth_client_id = ?
                WHERE id = ?
                """,
                (
                    int(organization_id),
                    int(created_by_user_id),
                    created_by_email.strip().lower(),
                    created_by_name.strip()[:120],
                    origin_type,
                    normalize_domain(origin_domain),
                    oauth_client_id,
                    int(key_id),
                ),
            )
            if rotate_existing_key_id and int(rotate_existing_key_id) != int(key_id):
                conn.execute(
                    """
                    UPDATE voice_api_keys
                    SET status = 'revoked', replaced_by_key_id = ?, updated_at = ?
                    WHERE id = ? AND organization_id = ?
                    """,
                    (int(key_id), _utcnow_iso(), int(rotate_existing_key_id), int(organization_id)),
                )

    def list_org_keys(self, organization_id: int) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, name, description, key_prefix, billing_mode, status,
                       allow_realtime, allow_stt, allow_tts, credit_balance_usd,
                       spending_limit_usd, minutes_limit, total_requests,
                       total_call_seconds, total_stt_seconds,
                       total_tts_chars, total_cost_usd, last_used_at, created_at,
                       created_by_email, created_by_name, origin_type, origin_domain,
                       oauth_client_id, replaced_by_key_id
                FROM voice_api_keys
                WHERE organization_id = ?
                ORDER BY id DESC
                """,
                (int(organization_id),),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["is_active"] = d["status"] == "active"
                d["total_minutes"] = round(
                    (float(d.get("total_call_seconds") or 0) + float(d.get("total_stt_seconds") or 0)) / 60.0,
                    2,
                )
                out.append(d)
            return out

    def toggle_org_key(self, organization_id: int, key_id: int) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT id, status FROM voice_api_keys WHERE id = ? AND organization_id = ?",
                (int(key_id), int(organization_id)),
            ).fetchone()
            if not row:
                return None
            new_status = "paused" if str(row["status"]) == "active" else "active"
            conn.execute(
                "UPDATE voice_api_keys SET status = ?, updated_at = ? WHERE id = ?",
                (new_status, _utcnow_iso(), int(key_id)),
            )
            res = dict(
                conn.execute(
                    "SELECT id, name, key_prefix, status FROM voice_api_keys WHERE id = ?",
                    (int(key_id),),
                ).fetchone()
            )
            res["is_active"] = res["status"] == "active"
            return res

    def revoke_org_key(self, organization_id: int, key_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE voice_api_keys SET status = 'revoked', updated_at = ? WHERE id = ? AND organization_id = ?",
                (_utcnow_iso(), int(key_id), int(organization_id)),
            )
            return cur.rowcount > 0

    def _parse_date_range(
        self,
        date_from: str | None,
        date_to: str | None,
        days: int = 30,
    ) -> tuple[str, str, str, str]:
        now = _utcnow()
        start_dt: datetime | None = None
        end_dt: datetime | None = None
        if date_from:
            try:
                start_dt = datetime.strptime(date_from.strip()[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
            except ValueError:
                start_dt = None
        if date_to:
            try:
                end_dt = (
                    datetime.strptime(date_to.strip()[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
                    + timedelta(days=1)
                    - timedelta(microseconds=1)
                )
            except ValueError:
                end_dt = None
        if start_dt is None:
            start_dt = (now - timedelta(days=max(1, days) - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
        if end_dt is None:
            end_dt = now
        if end_dt < start_dt:
            start_dt, end_dt = (
                end_dt.replace(hour=0, minute=0, second=0, microsecond=0),
                start_dt.replace(hour=23, minute=59, second=59, microsecond=999999),
            )
        return start_dt.isoformat(), end_dt.isoformat(), start_dt.strftime("%Y-%m-%d"), end_dt.strftime("%Y-%m-%d")

    def get_org_dashboard(
        self,
        organization_id: int,
        *,
        days: int = 30,
        date_from: str | None = None,
        date_to: str | None = None,
        model: str | None = None,
        key_id: int | None = None,
    ) -> dict[str, Any]:
        start_iso, end_iso, from_ymd, to_ymd = self._parse_date_range(date_from, date_to, days=days)
        clean_model = (model or "").strip()

        with self._lock, self._connect() as conn:
            all_keys = conn.execute(
                "SELECT id, status FROM voice_api_keys WHERE organization_id = ?",
                (int(organization_id),),
            ).fetchall()
            all_key_ids = [int(r["id"]) for r in all_keys]
            active_keys = sum(1 for r in all_keys if str(r["status"]) == "active")
            target_key_ids = [int(key_id)] if (key_id and int(key_id) in all_key_ids) else ([] if key_id else all_key_ids)

            available_models: list[str] = []
            if all_key_ids:
                ph_all = ",".join("?" for _ in all_key_ids)
                m_rows = conn.execute(
                    f"""
                    SELECT DISTINCT COALESCE(NULLIF(profile_id, ''), NULLIF(llm_model, ''), 'vozlab') AS m
                    FROM voice_usage_logs
                    WHERE api_key_id IN ({ph_all})
                    ORDER BY m ASC
                    """,
                    all_key_ids,
                ).fetchall()
                available_models = [str(r["m"]) for r in m_rows if r["m"]]

            if not target_key_ids:
                return {
                    "period": {"date_from": from_ymd, "date_to": to_ymd, "model": clean_model or "all", "key_id": key_id},
                    "available_models": available_models,
                    "days": days,
                    "keys_total": len(all_key_ids),
                    "keys_active": active_keys,
                    "requests": 0,
                    "total_minutes": 0.0,
                    "total_tts_chars": 0,
                    "total_cost_usd": 0.0,
                    "by_profile": [],
                }

            placeholders = ",".join("?" for _ in target_key_ids)
            params: list[Any] = [*target_key_ids, start_iso, end_iso]
            model_clause = ""
            if clean_model and clean_model.lower() != "all":
                model_clause = " AND COALESCE(NULLIF(profile_id, ''), NULLIF(llm_model, ''), 'vozlab') = ?"
                params.append(clean_model)

            summary = conn.execute(
                f"""
                SELECT
                    COUNT(*) AS requests,
                    COALESCE(SUM(duration_seconds), 0) / 60.0 AS total_minutes,
                    COALESCE(SUM(tts_chars), 0) AS total_tts_chars,
                    COALESCE(SUM(cost_usd), 0) AS total_cost_usd
                FROM voice_usage_logs
                WHERE api_key_id IN ({placeholders}) AND created_at >= ? AND created_at <= ? {model_clause}
                """,
                params,
            ).fetchone()
            total_cost = float(summary["total_cost_usd"] or 0.0)

            by_profile_rows = conn.execute(
                f"""
                SELECT
                    COALESCE(NULLIF(profile_id, ''), NULLIF(llm_model, ''), 'vozlab') AS profile_id,
                    COUNT(*) AS requests,
                    ROUND(COALESCE(SUM(duration_seconds), 0) / 60.0, 3) AS minutes,
                    COALESCE(SUM(tts_chars), 0) AS tts_chars,
                    ROUND(COALESCE(SUM(cost_usd), 0), 6) AS cost_usd
                FROM voice_usage_logs
                WHERE api_key_id IN ({placeholders}) AND created_at >= ? AND created_at <= ? {model_clause}
                GROUP BY 1
                ORDER BY cost_usd DESC, requests DESC
                """,
                params,
            ).fetchall()

            by_profile = []
            for r in by_profile_rows:
                d = dict(r)
                m_cost = float(d.get("cost_usd") or 0.0)
                d["share_pct"] = round((m_cost / total_cost) * 100.0, 1) if total_cost > 0 else 0.0
                by_profile.append(d)

        return {
            "period": {"date_from": from_ymd, "date_to": to_ymd, "model": clean_model or "all", "key_id": key_id},
            "available_models": available_models,
            "days": days,
            "keys_total": len(all_key_ids),
            "keys_active": int(active_keys),
            "requests": int(summary["requests"] or 0),
            "total_minutes": round(float(summary["total_minutes"] or 0.0), 3),
            "total_tts_chars": int(summary["total_tts_chars"] or 0),
            "total_cost_usd": round(total_cost, 6),
            "by_profile": by_profile,
        }

    def list_org_logs(
        self,
        organization_id: int,
        *,
        limit: int = 100,
        days: int = 30,
        date_from: str | None = None,
        date_to: str | None = None,
        model: str | None = None,
        key_id: int | None = None,
    ) -> list[dict[str, Any]]:
        start_iso, end_iso, _f, _t = self._parse_date_range(date_from, date_to, days=days)
        clean_model = (model or "").strip()
        params: list[Any] = [int(organization_id), start_iso, end_iso]
        extra = ""
        if key_id and int(key_id) > 0:
            extra += " AND k.id = ?"
            params.append(int(key_id))
        if clean_model and clean_model.lower() != "all":
            extra += " AND COALESCE(NULLIF(l.profile_id, ''), NULLIF(l.llm_model, ''), 'vozlab') = ?"
            params.append(clean_model)
        params.append(max(1, min(limit, 5000)))

        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT l.id, l.created_at, l.event_type AS request_type, l.profile_id,
                       l.llm_model AS model, l.voice, l.duration_seconds AS audio_seconds,
                       l.tts_chars, l.cost_usd, l.total_ms, l.status,
                       l.summary, l.error, k.name AS key_name, k.origin_domain
                FROM voice_usage_logs l
                INNER JOIN voice_api_keys k ON k.id = l.api_key_id
                WHERE k.organization_id = ? AND l.created_at >= ? AND l.created_at <= ? {extra}
                ORDER BY l.id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            return [dict(r) for r in rows]
