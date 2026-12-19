"""End-to-end tests for OAuth 2.0 + PKCE, Ariana SSO, Client Portal and Superadmin policies in VozLab."""

from __future__ import annotations

import base64
import hashlib
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.storage.identity_store import sign_ariana_sso_token


def _make_pkce() -> tuple[str, str]:
    verifier = "test_verifier_1234567890_abcdef_vozlab"
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def _build_client(tmp_path) -> tuple[TestClient, Settings]:
    settings = Settings(
        app_env="test",
        data_dir=tmp_path,
        admin_bootstrap_user="admin",
        admin_bootstrap_password="secret_admin_password",
        ariana_oauth_client_id="eva_crm",
        ariana_oauth_client_secret="eva_secret_test",
        ariana_sso_secret="sso_secret_test",
    )
    app = create_app(settings)
    return TestClient(app), settings


def test_vozlab_oauth_sso_create_detect_rotate_and_portal_isolation(tmp_path):
    client, settings = _build_client(tmp_path)
    redirect_uri = "https://clinicasancho.sigcrm.pro/integraciones-cuentas/callback/ariana-vozlab"
    verifier, challenge = _make_pkce()

    sso_a = sign_ariana_sso_token(
        {
            "email": "john@clinicasancho.com",
            "name": "John Tello",
            "tenant_domain": "clinicasancho.sigcrm.pro",
            "org_name": "Clínica Sancho",
        },
        settings.ariana_sso_secret,
    )

    # 1. Authorize first time via EVA SSO
    r_auth = client.get(
        "/oauth/authorize",
        params={
            "client_id": "eva_crm",
            "redirect_uri": redirect_uri,
            "state": "st_01",
            "code_challenge": challenge,
            "origin_domain": "clinicasancho.sigcrm.pro",
            "origin_label": "Clínica Sancho",
            "sso_hint": sso_a,
        },
    )
    assert r_auth.status_code == 200
    assert "Clínica Sancho" in r_auth.text
    assert "john@clinicasancho.com" in r_auth.text
    assert "POSTPAID" in r_auth.text

    # 2. Approve -> get one-time code
    r_app = client.post(
        "/oauth/authorize/approve",
        data={
            "client_id": "eva_crm",
            "redirect_uri": redirect_uri,
            "state": "st_01",
            "code_challenge": challenge,
            "origin_domain": "clinicasancho.sigcrm.pro",
            "origin_label": "Clínica Sancho",
            "decision": "approve",
            "action_mode": "create",
        },
        follow_redirects=False,
    )
    assert r_app.status_code == 302
    qs = parse_qs(urlparse(r_app.headers["location"]).query)
    assert qs["state"] == ["st_01"]
    code = qs["code"][0]

    # 3. Exchange code server-to-server -> receives vl_live_...
    r_tok = client.post(
        "/oauth/token",
        json={
            "client_id": "eva_crm",
            "client_secret": "eva_secret_test",
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        },
    )
    assert r_tok.status_code == 200
    body = r_tok.json()
    assert body["access_token"].startswith("vl_live_")
    assert body["organization"]["billing_mode"] == "postpaid"
    assert body["authorized_by"]["email"] == "john@clinicasancho.com"
    key1_id = body["key_id"]
    key1_token = body["access_token"]

    # Replay code must fail
    r_replay = client.post(
        "/oauth/token",
        json={
            "client_id": "eva_crm",
            "client_secret": "eva_secret_test",
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        },
    )
    assert r_replay.status_code == 400

    # Key 1 works against /v1/me/usage
    r_me = client.get("/v1/me/usage", headers={"Authorization": f"Bearer {key1_token}"})
    assert r_me.status_code == 200

    # 4. Second authorize detects existing active key for clinicasancho.sigcrm.pro
    r_auth2 = client.get(
        "/oauth/authorize",
        params={
            "client_id": "eva_crm",
            "redirect_uri": redirect_uri,
            "state": "st_02",
            "code_challenge": challenge,
            "origin_domain": "clinicasancho.sigcrm.pro",
            "origin_label": "Clínica Sancho",
        },
    )
    assert r_auth2.status_code == 200
    assert "Este entorno ya tiene un token activo" in r_auth2.text

    # Rotate & reconnect
    r_app2 = client.post(
        "/oauth/authorize/approve",
        data={
            "client_id": "eva_crm",
            "redirect_uri": redirect_uri,
            "state": "st_02",
            "code_challenge": challenge,
            "origin_domain": "clinicasancho.sigcrm.pro",
            "origin_label": "Clínica Sancho",
            "decision": "approve",
            "action_mode": "rotate",
        },
        follow_redirects=False,
    )
    code2 = parse_qs(urlparse(r_app2.headers["location"]).query)["code"][0]
    r_tok2 = client.post(
        "/oauth/token",
        json={
            "client_id": "eva_crm",
            "client_secret": "eva_secret_test",
            "code": code2,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        },
    )
    assert r_tok2.status_code == 200
    key2_token = r_tok2.json()["access_token"]
    assert key2_token != key1_token

    # Old rotated key is now rejected, new key works
    assert client.get("/v1/me/usage", headers={"Authorization": f"Bearer {key1_token}"}).status_code in (401, 403)
    assert client.get("/v1/me/usage", headers={"Authorization": f"Bearer {key2_token}"}).status_code == 200

    # 5. Portal isolation: Org B cannot see or toggle Org A keys
    client_b = TestClient(client.app)
    sso_b = sign_ariana_sso_token(
        {
            "email": "maria@otraempresa.com",
            "name": "Maria",
            "tenant_domain": "otraempresa.sigcrm.pro",
            "org_name": "Otra Empresa",
        },
        settings.ariana_sso_secret,
    )
    r_sso_b = client_b.get("/portal/sso", params={"token": sso_b}, follow_redirects=False)
    assert r_sso_b.status_code == 302
    assert client_b.get("/portal/api/keys").json()["items"] == []
    assert client_b.post(f"/portal/api/keys/{key1_id}/toggle").status_code == 404


def test_vozlab_public_registration_switch_and_redirect_whitelist(tmp_path):
    client, _settings = _build_client(tmp_path)

    # Blocked by default
    r_blocked = client.post(
        "/portal/api/register",
        json={"email": "ext@acme.com", "name": "Acme", "org_name": "Acme Corp", "password": "password123"},
    )
    assert r_blocked.status_code == 403

    # Evil redirect URI rejected
    r_evil = client.get(
        "/oauth/authorize",
        params={"client_id": "eva_crm", "redirect_uri": "https://evil.attacker.com/steal"},
    )
    assert r_evil.status_code == 400

    # Superadmin enables public registration
    r_adm = client.post("/api/admin/auth/login", json={"username": "admin", "password": "secret_admin_password"})
    assert r_adm.status_code == 200
    r_upd = client.put("/admin/api/platform-settings", json={"allow_public_registration": True})
    assert r_upd.status_code == 200
    assert r_upd.json()["settings"]["allow_public_registration"] is True

    # Now independent registration succeeds
    r_ok = client.post(
        "/portal/api/register",
        json={"email": "ext@acme.com", "name": "Acme", "org_name": "Acme Corp", "password": "password123"},
    )
    assert r_ok.status_code == 201


def test_vozlab_portal_filters_csv_and_direct_password(tmp_path):
    client, settings = _build_client(tmp_path)
    redirect_uri = "https://demo.sigcrm.pro/integraciones-cuentas/callback/ariana-vozlab"
    verifier, challenge = _make_pkce()
    sso = sign_ariana_sso_token(
        {"email": "ana@demo.com", "name": "Ana", "tenant_domain": "demo.sigcrm.pro", "org_name": "Demo Co"},
        settings.ariana_sso_secret,
    )
    assert client.get(
        "/oauth/authorize",
        params={"client_id": "eva_crm", "redirect_uri": redirect_uri, "state": "s1", "code_challenge": challenge, "origin_domain": "demo.sigcrm.pro", "sso_hint": sso},
    ).status_code == 200

    r_no_pw = client.post("/portal/api/login", json={"email": "ana@demo.com", "password": "any"})
    assert r_no_pw.status_code == 401
    assert "SSO" in r_no_pw.json()["detail"]

    r_html = client.get("/portal")
    assert r_html.status_code == 200
    assert "Consumo por Perfil" in r_html.text

    assert client.post("/portal/api/password", json={"new_password": "MiClaveSegura123"}).status_code == 200
    c2 = TestClient(client.app)
    assert c2.post("/portal/api/login", json={"email": "ana@demo.com", "password": "MiClaveSegura123"}).status_code == 200

    r_app = client.post(
        "/oauth/authorize/approve",
        data={"client_id": "eva_crm", "redirect_uri": redirect_uri, "state": "s1", "code_challenge": challenge, "origin_domain": "demo.sigcrm.pro", "decision": "approve", "action_mode": "create"},
        follow_redirects=False,
    )
    code = parse_qs(urlparse(r_app.headers["location"]).query)["code"][0]
    key_id = client.post(
        "/oauth/token",
        json={"client_id": "eva_crm", "client_secret": "eva_secret_test", "code": code, "redirect_uri": redirect_uri, "code_verifier": verifier},
    ).json()["key_id"]

    # Insert 2 usage logs on different profiles & dates
    import sqlite3
    with sqlite3.connect(tmp_path / "vozlab.db") as conn:
        conn.execute(
            """INSERT INTO voice_usage_logs
               (created_at, request_id, api_key_id, api_key_name, event_type, profile_id, duration_seconds, tts_chars, cost_usd, total_ms, status)
               VALUES (?, 'r1', ?, 'Demo', 'realtime_call', 'vozlab-kokoro-gratis', 120.0, 400, 0.0300, 500, 'ok')""",
            ("2026-12-10T12:00:00+00:00", key_id),
        )
        conn.execute(
            """INSERT INTO voice_usage_logs
               (created_at, request_id, api_key_id, api_key_name, event_type, profile_id, duration_seconds, tts_chars, cost_usd, total_ms, status)
               VALUES (?, 'r2', ?, 'Demo', 'stt_transcription', 'vozlab-azure-latam', 60.0, 0, 0.0040, 300, 'ok')""",
            ("2026-12-19T12:00:00+00:00", key_id),
        )
        conn.commit()

    d_all = client.get("/portal/api/dashboard", params={"date_from": "2026-12-01", "date_to": "2026-12-31"}).json()
    assert d_all["dashboard"]["requests"] == 2
    assert len(d_all["by_profile"]) == 2

    d_one = client.get("/portal/api/dashboard", params={"date_from": "2026-12-01", "date_to": "2026-12-31", "model": "vozlab-kokoro-gratis"}).json()
    assert d_one["dashboard"]["requests"] == 1
    assert d_one["dashboard"]["total_minutes"] == 2.0

    r_csv = client.get("/portal/api/export.csv", params={"date_from": "2026-12-01", "date_to": "2026-12-31", "model": "vozlab-azure-latam"})
    assert r_csv.status_code == 200
    assert "vozlab-azure-latam" in r_csv.text
    assert "vozlab-kokoro-gratis" not in r_csv.text
