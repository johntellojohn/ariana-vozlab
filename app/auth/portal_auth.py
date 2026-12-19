"""Portal client session cookie auth (strictly isolated from superadmin /app session)."""

from __future__ import annotations

from fastapi import Depends, HTTPException, Request, Response, status
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.storage.config_store import EncryptedConfigStore
from app.storage.identity_store import IdentityOAuthStore

PORTAL_COOKIE_NAME = "vozlab_portal_session"
PORTAL_SESSION_MAX_AGE = 60 * 60 * 24 * 7  # 7 days


def _serializer(store: EncryptedConfigStore) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(store.master_key_bytes, salt="vozlab-portal-session")


def set_portal_session_cookie(
    response: Response,
    config_store: EncryptedConfigStore,
    *,
    user_id: int,
    org_id: int,
    secure: bool = False,
) -> str:
    token = _serializer(config_store).dumps({"uid": int(user_id), "oid": int(org_id)})
    response.set_cookie(
        key=PORTAL_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=secure,
        max_age=PORTAL_SESSION_MAX_AGE,
        path="/",
    )
    return token


def clear_portal_session_cookie(response: Response) -> None:
    response.delete_cookie(key=PORTAL_COOKIE_NAME, path="/")


def read_portal_session(config_store: EncryptedConfigStore, token: str | None) -> dict[str, int] | None:
    if not token:
        return None
    try:
        data = _serializer(config_store).loads(token, max_age=PORTAL_SESSION_MAX_AGE)
        uid = int(data.get("uid") or 0)
        oid = int(data.get("oid") or 0)
        if uid <= 0:
            return None
        return {"uid": uid, "oid": oid}
    except (BadSignature, SignatureExpired, ValueError, TypeError):
        return None


def get_optional_portal_context(request: Request) -> dict | None:
    config_store: EncryptedConfigStore = request.app.state.config_store
    identity_store: IdentityOAuthStore = request.app.state.identity_store
    session = read_portal_session(config_store, request.cookies.get(PORTAL_COOKIE_NAME))
    if not session:
        return None
    user = identity_store.get_portal_user(session["uid"])
    if not user:
        return None
    orgs = identity_store.list_user_organizations(user["id"])
    if not orgs:
        return None
    active_org = next((o for o in orgs if int(o["id"]) == session["oid"]), orgs[0])
    return {"user": user, "org": active_org, "orgs": orgs}


def require_portal_api(ctx: dict | None = Depends(get_optional_portal_context)) -> dict:
    if not ctx:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sesión de portal requerida.",
        )
    return ctx
