"""Platform tests: multi-API keys, legacy token cutover, immutable tariffs, quotas & console UI."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.config import Settings
from app.main import create_app
from app.pipeline.audio_utils import pcm16_to_wav


def _make_app_client(tmp_path: Path) -> tuple[TestClient, object]:
    settings = Settings(
        app_env="test",
        port=3003,
        host_port=249,
        data_dir=tmp_path,
        admin_bootstrap_user="admin",
        admin_bootstrap_password="admin_pass_999",
    )
    app = create_app(settings)
    return TestClient(app), app


def _login_admin(client: TestClient) -> None:
    res = client.post(
        "/api/admin/auth/login",
        json={"identifier": "admin", "password": "admin_pass_999"},
    )
    assert res.status_code == 200
    assert res.json()["ok"] is True


def test_legacy_static_token_is_rejected_on_http_and_websocket(tmp_path: Path) -> None:
    client, app = _make_app_client(tmp_path)
    legacy_token = app.state.config_store.get_bearer_token()

    res_models = client.get("/api/models", headers={"Authorization": f"Bearer {legacy_token}"})
    assert res_models.status_code == 401

    res_voices = client.get("/api/voices", headers={"Authorization": f"Bearer {legacy_token}"})
    assert res_voices.status_code == 401

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/realtime?token={legacy_token}&model=vozlab-kokoro-gratis"):
            pass


def test_multi_key_lifecycle_capabilities_and_profile_restrictions(tmp_path: Path) -> None:
    client, _ = _make_app_client(tmp_path)
    _login_admin(client)

    # Create restricted key: only kokoro profile, TTS + Realtime allowed, STT disabled.
    create_res = client.post(
        "/api/admin/keys",
        json={
            "name": "Demo Clinica X",
            "billing_mode": "postpaid",
            "allowed_profiles": ["vozlab-kokoro-gratis"],
            "allow_realtime": True,
            "allow_stt": False,
            "allow_tts": True,
        },
    )
    assert create_res.status_code == 200
    key_obj = create_res.json()["key"]
    raw_key = key_obj["plaintext_key"]
    key_id = key_obj["id"]
    assert raw_key.startswith("vl_live_")

    # /api/models only returns the allowed profile
    models_res = client.get("/api/models", headers={"Authorization": f"Bearer {raw_key}"})
    assert models_res.status_code == 200
    ids = [m["id"] for m in models_res.json()["models"]]
    assert ids == ["vozlab-kokoro-gratis"]

    # STT blocked because allow_stt=False
    fake_wav = pcm16_to_wav(b"\x00\x01" * 800, sample_rate=16000)
    stt_res = client.post(
        "/v1/audio/transcriptions",
        headers={"Authorization": f"Bearer {raw_key}"},
        files={"file": ("a.wav", fake_wav, "audio/wav")},
    )
    assert stt_res.status_code == 403

    # TTS blocked on disallowed profile (vozlab-eleven-flash)
    tts_denied = client.post(
        "/v1/audio/speech",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={"model": "vozlab-eleven-flash", "input": "Hola prueba"},
    )
    assert tts_denied.status_code == 403

    # TTS allowed on vozlab-kokoro-gratis
    with patch("app.api.preview.StreamingTtsRouter.synthesize_preview_wav", new=AsyncMock(return_value=fake_wav)):
        tts_ok = client.post(
            "/v1/audio/speech",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "vozlab-kokoro-gratis", "voice": "ef_dora", "input": "Hola mundo comercial"},
        )
    assert tts_ok.status_code == 200
    assert tts_ok.headers["content-type"].startswith("audio/wav")
    assert float(tts_ok.headers["X-Ariana-Cost-USD"]) > 0

    # Pause key -> 403
    assert client.patch(f"/api/admin/keys/{key_id}", json={"status": "paused"}).status_code == 200
    paused_res = client.get("/api/models", headers={"Authorization": f"Bearer {raw_key}"})
    assert paused_res.status_code == 403

    # Reactivate key -> 200
    assert client.patch(f"/api/admin/keys/{key_id}", json={"status": "active"}).status_code == 200
    assert client.get("/api/models", headers={"Authorization": f"Bearer {raw_key}"}).status_code == 200


def test_prepaid_credits_and_immutable_versioned_pricing(tmp_path: Path) -> None:
    client, _ = _make_app_client(tmp_path)
    _login_admin(client)

    # Create prepaid key with $0 balance -> must be blocked
    key_res = client.post(
        "/api/admin/keys",
        json={"name": "Cliente Prepago", "billing_mode": "prepaid", "credit_balance_usd": 0.0},
    )
    key_id = key_res.json()["key"]["id"]
    raw_key = key_res.json()["key"]["plaintext_key"]
    fake_wav = pcm16_to_wav(b"\x00\x01" * 1600, sample_rate=16000)

    blocked = client.post(
        "/api/tts/preview",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={"model": "vozlab-kokoro-gratis", "text": "a" * 1000},
    )
    assert blocked.status_code == 403

    # Top up $1.00
    topup = client.post(
        f"/api/admin/keys/{key_id}/ledger",
        json={"entry_type": "credit_topup", "amount_usd": 1.0, "notes": "Recarga inicial"},
    )
    assert topup.status_code == 200
    assert topup.json()["key"]["credit_balance_usd"] == pytest.approx(1.0, abs=1e-6)

    # Execute 1000 chars TTS under v1 ($0.0020 / 1k chars)
    with patch("app.api.preview.StreamingTtsRouter.synthesize_preview_wav", new=AsyncMock(return_value=fake_wav)):
        r1 = client.post(
            "/api/tts/preview",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "vozlab-kokoro-gratis", "text": "x" * 1000},
        )
    assert r1.status_code == 200
    assert r1.json()["cost_usd"] == pytest.approx(0.0020, abs=1e-6)

    # Publish v2 price ($0.0100 / 1k chars)
    v2 = client.post(
        "/api/admin/profiles/vozlab-kokoro-gratis/price",
        json={
            "call_price_per_min": 0.02,
            "stt_price_per_min": 0.005,
            "tts_price_per_1k_chars": 0.0100,
            "notes": "Subida comercial v2",
        },
    )
    assert v2.status_code == 200
    assert v2.json()["profile"]["current_price_version"] == 2

    # Execute another 1000 chars TTS -> billed at v2 ($0.0100)
    with patch("app.api.preview.StreamingTtsRouter.synthesize_preview_wav", new=AsyncMock(return_value=fake_wav)):
        r2 = client.post(
            "/api/tts/preview",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "vozlab-kokoro-gratis", "text": "y" * 1000},
        )
    assert r2.status_code == 200
    assert r2.json()["cost_usd"] == pytest.approx(0.0100, abs=1e-6)

    # Self-service /v1/me/usage shows exact cumulative cost ($0.0020 + $0.0100 = $0.0120) and deducted balance
    me = client.get("/v1/me/usage", headers={"Authorization": f"Bearer {raw_key}"})
    assert me.status_code == 200
    assert me.json()["api_key"]["total_cost_usd"] == pytest.approx(0.0120, abs=1e-6)
    assert me.json()["api_key"]["credit_balance_usd"] == pytest.approx(0.9880, abs=1e-6)

    # Price history has 2 versions
    hist = client.get("/api/admin/profiles/vozlab-kokoro-gratis/price-history")
    assert hist.status_code == 200
    assert [h["version"] for h in hist.json()["history"]] == [2, 1]


def test_console_pages_docs_dashboard_and_csv_export(tmp_path: Path) -> None:
    client, _ = _make_app_client(tmp_path)

    # Redirects and public docs work cleanly
    assert client.get("/", follow_redirects=False).headers["location"] == "/app"
    assert client.get("/admin", follow_redirects=False).headers["location"] == "/app"
    assert client.get("/app", follow_redirects=False).headers["location"] == "/login"
    assert client.get("/login").status_code == 200
    assert client.get("/docs").status_code == 200

    cat = client.get("/api/public/catalog")
    assert cat.status_code == 200
    assert len(cat.json()["profiles"]) >= 7

    _login_admin(client)
    assert client.get("/app").status_code == 200

    dash = client.get("/api/admin/dashboard?days=7")
    assert dash.status_code == 200
    assert dash.json()["ok"] is True
    assert "metrics" in dash.json()
    assert "gpu" in dash.json()

    csv_res = client.get("/api/admin/billing/export.csv")
    assert csv_res.status_code == 200
    assert "text/csv" in csv_res.headers["content-type"]
    assert "api_key_name,event_type,profile_id" in csv_res.text
