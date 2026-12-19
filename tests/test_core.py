"""Core unit and integration tests for Ariana VozLab Phase 1."""

from __future__ import annotations

from pathlib import Path
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def _make_client(tmp_path: Path) -> tuple[TestClient, str]:
    settings = Settings(
        app_env="test",
        port=3003,
        host_port=249,
        data_dir=tmp_path,
        admin_bootstrap_user="admin",
        admin_bootstrap_password="initial_password_123",
    )
    app = create_app(settings)
    created = app.state.platform_store.create_api_key(name="Test Suite Key")
    return TestClient(app), created["plaintext_key"]


def test_health_endpoint_reports_ok(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    response = client.get("/api/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["service"] == "ariana-vozlab"


def test_models_and_voices_require_valid_bearer_token(tmp_path: Path) -> None:
    client, token = _make_client(tmp_path)

    unauthorized = client.get("/api/models")
    assert unauthorized.status_code == 401

    authorized = client.get("/api/models", headers={"Authorization": f"Bearer {token}"})
    assert authorized.status_code == 200
    assert authorized.json()["provider"] == "ARIANA_VOZLAB"

    voices = client.get("/api/voices", headers={"Authorization": f"Bearer {token}"})
    assert voices.status_code == 200
    assert len(voices.json()["voices"]) >= 1


def test_admin_login_config_encryption_and_password_update(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)

    # Unauthenticated admin API should fail.
    assert client.get("/admin/api/config").status_code == 401

    login_res = client.post(
        "/admin/login",
        data={"username": "admin", "password": "initial_password_123"},
        follow_redirects=False,
    )
    assert login_res.status_code == 302
    assert login_res.headers["location"] == "/app"

    # Save STT secret and verify encrypted file does not store plaintext secret.
    save_res = client.post(
        "/admin/api/config",
        json={"stt": {"provider": "deepgram", "model": "nova-3", "language": "es-419", "api_key": "dg_secret_key_999"}},
    )
    assert save_res.status_code == 200
    assert save_res.json()["config"]["stt"]["api_key_configured"] is True
    assert save_res.json()["config"]["stt"]["api_key"] == ""

    raw_enc_file = (tmp_path / "config.enc.json").read_text(encoding="utf-8")
    assert "dg_secret_key_999" not in raw_enc_file
    assert "AES-256-GCM" in raw_enc_file

    # Update password and verify login works with new password.
    pw_res = client.post(
        "/admin/api/password",
        json={"current_password": "initial_password_123", "new_password": "new_secure_password_456"},
    )
    assert pw_res.status_code == 200
    client.post("/admin/logout", follow_redirects=False)

    bad_login = client.post(
        "/admin/login",
        data={"username": "admin", "password": "initial_password_123"},
        follow_redirects=False,
    )
    assert bad_login.status_code == 401

    good_login = client.post(
        "/admin/login",
        data={"username": "admin", "password": "new_secure_password_456"},
        follow_redirects=False,
    )
    assert good_login.status_code == 302


def test_realtime_websocket_handshake_and_request_logging(tmp_path: Path) -> None:
    client, token = _make_client(tmp_path)

    with client.websocket_connect(f"/ws/realtime?token={token}&model=vozlab-es-rapido") as ws:
        ws.send_json(
            {
                "type": "session.update",
                "session": {
                    "model": "vozlab-es-rapido",
                    "tenant": "sigcrm_arianaoficial",
                    "agent_id": 4,
                    "call_id": "call-test-01",
                    "audio": {"output": {"voice": "es_female_warm", "speed": 1.15}},
                },
            }
        )
        reply = ws.receive_json()
        assert reply["type"] == "session.updated"

    client.post("/admin/login", data={"username": "admin", "password": "initial_password_123"})
    logs_res = client.get("/admin/api/requests")
    assert logs_res.status_code == 200
    rows = logs_res.json()["requests"]
    assert any(row["tenant"] == "sigcrm_arianaoficial" and row["request_type"] == "ws_session_start" for row in rows)
