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
