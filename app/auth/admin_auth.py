"""Cookie session auth for /admin UI and Bearer token auth for EVA/gateways."""

from __future__ import annotations

import hmac
from fastapi import Depends, HTTPException, Request, WebSocket, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.storage.config_store import EncryptedConfigStore

SESSION_COOKIE_NAME = "vozlab_admin_session"
SESSION_MAX_AGE_SECONDS = 60 * 60 * 12  # 12 hours

_bearer_scheme = HTTPBearer(auto_error=False)


def _serializer(store: EncryptedConfigStore) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(store.master_key_bytes, salt="vozlab-admin-session")


def create_session_token(store: EncryptedConfigStore, username: str) -> str:
    return _serializer(store).dumps({"u": username})


def read_session_username(store: EncryptedConfigStore, token: str | None) -> str | None:
    if not token:
        return None
    try:
        data = _serializer(store).loads(token, max_age=SESSION_MAX_AGE_SECONDS)
        username = data.get("u")
        return str(username) if username else None
    except (BadSignature, SignatureExpired):
        return None


def get_store_from_request(request: Request) -> EncryptedConfigStore:
    return request.app.state.config_store


def require_admin_api(
    request: Request,
    store: EncryptedConfigStore = Depends(get_store_from_request),
) -> str:
    """Protect /admin/api/* JSON endpoints using signed HttpOnly cookie."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    username = read_session_username(store, token)
    if not username:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sesion administrativa no valida o expirada.",
        )
    return username


def verify_bearer_token(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    store: EncryptedConfigStore = Depends(get_store_from_request),
) -> str:
    """Protect EVA/gateway API routes via Authorization: Bearer <VOZLAB_API_TOKEN>."""
    expected = store.get_bearer_token()
    provided = credentials.credentials.strip() if credentials else ""
    if not expected or not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token Bearer no autorizado.",
        )
    return provided


def verify_websocket_bearer(websocket: WebSocket, store: EncryptedConfigStore) -> bool:
    """Validate Bearer token from Authorization header or query param on WebSocket handshake."""
    expected = store.get_bearer_token()
    if not expected:
        return False
    auth_header = websocket.headers.get("authorization", "")
    provided = ""
    if auth_header.lower().startswith("bearer "):
        provided = auth_header[7:].strip()
    elif websocket.query_params.get("token"):
        provided = websocket.query_params.get("token", "").strip()
    return bool(provided) and hmac.compare_digest(provided, expected)
