"""Admin login, HTML views, configuration API, and request log endpoints."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from app.auth.admin_auth import (
    SESSION_COOKIE_NAME,
    SESSION_MAX_AGE_SECONDS,
    create_session_token,
    get_store_from_request,
    read_session_username,
    require_admin_api,
)
from app.storage.config_store import EncryptedConfigStore

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "web" / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

router = APIRouter(tags=["admin"])


class AdminConfigUpdatePayload(BaseModel):
    integration: dict[str, Any] | None = None
    stt: dict[str, Any] | None = None
    llm: dict[str, Any] | None = None
    tts: dict[str, Any] | None = None
    latency: dict[str, Any] | None = None


class PasswordUpdatePayload(BaseModel):
    current_password: str = Field(min_length=1)
    new_username: str | None = None
    new_password: str = Field(min_length=6, max_length=128)


@router.get("/", include_in_schema=False)
async def root_redirect() -> RedirectResponse:
    return RedirectResponse(url="/admin", status_code=status.HTTP_302_FOUND)


@router.get("/admin/login", response_class=HTMLResponse)
async def login_page(
    request: Request,
    store: EncryptedConfigStore = Depends(get_store_from_request),
) -> HTMLResponse:
    username = read_session_username(store, request.cookies.get(SESSION_COOKIE_NAME))
    if username:
        return RedirectResponse(url="/admin", status_code=status.HTTP_302_FOUND)  # type: ignore[return-value]
    return templates.TemplateResponse(
        request,
        "login.html",
        {"error": ""},
    )


@router.post("/admin/login")
async def login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    store: EncryptedConfigStore = Depends(get_store_from_request),
):
    if not store.verify_admin_login(username, password):
        return templates.TemplateResponse(
            request,
            "login.html",
            {"error": "Usuario o contraseña incorrectos."},
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    session_token = create_session_token(store, username.strip())
    response = RedirectResponse(url="/admin", status_code=status.HTTP_302_FOUND)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session_token,
        httponly=True,
        samesite="lax",
        max_age=SESSION_MAX_AGE_SECONDS,
    )
    return response


@router.post("/admin/logout")
async def logout_submit() -> RedirectResponse:
    response = RedirectResponse(url="/admin/login", status_code=status.HTTP_302_FOUND)
    response.delete_cookie(SESSION_COOKIE_NAME)
    return response


@router.get("/admin", response_class=HTMLResponse)
async def admin_dashboard(
    request: Request,
    store: EncryptedConfigStore = Depends(get_store_from_request),
):
    username = read_session_username(store, request.cookies.get(SESSION_COOKIE_NAME))
    if not username:
        return RedirectResponse(url="/admin/login", status_code=status.HTTP_302_FOUND)

    return templates.TemplateResponse(
        request,
        "admin.html",
        {
            "username": username,
            "host_port": request.app.state.settings.host_port,
        },
    )


@router.get("/admin/api/config")
async def get_admin_config(
    _: str = Depends(require_admin_api),
    store: EncryptedConfigStore = Depends(get_store_from_request),
) -> dict:
    return {
        "ok": True,
        "config": store.get_public_safe_config(),
    }


@router.post("/admin/api/config")
async def update_admin_config(
    payload: AdminConfigUpdatePayload,
    _: str = Depends(require_admin_api),
    store: EncryptedConfigStore = Depends(get_store_from_request),
) -> dict:
    updated = store.update_operational_config(payload.model_dump(exclude_none=True))
    return {
        "ok": True,
        "message": "Configuracion guardada y cifrada correctamente.",
        "config": updated,
    }


@router.post("/admin/api/token/regenerate")
async def regenerate_api_token(
    _: str = Depends(require_admin_api),
    store: EncryptedConfigStore = Depends(get_store_from_request),
) -> dict:
    new_token = store.regenerate_bearer_token()
    return {
        "ok": True,
        "vozlab_api_token": new_token,
    }


@router.post("/admin/api/password")
async def update_admin_password(
    payload: PasswordUpdatePayload,
    current_username: str = Depends(require_admin_api),
    store: EncryptedConfigStore = Depends(get_store_from_request),
) -> JSONResponse:
    if not store.verify_admin_login(current_username, payload.current_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="La contraseña actual no coincide.",
        )

    store.update_admin_credentials(payload.new_username, payload.new_password)
    final_user = (payload.new_username or "").strip() or current_username
    new_cookie = create_session_token(store, final_user)
    response = JSONResponse(
        {
            "ok": True,
            "message": "Credenciales actualizadas.",
            "username": final_user,
        }
    )
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=new_cookie,
        httponly=True,
        samesite="lax",
        max_age=SESSION_MAX_AGE_SECONDS,
    )
    return response


@router.get("/admin/api/requests")
async def get_recent_requests(
    request: Request,
    limit: int = 100,
    tenant: str = "",
    status_filter: str = "",
    _: str = Depends(require_admin_api),
) -> dict:
    log_store = request.app.state.request_store
    return {
        "ok": True,
        "summary": log_store.metrics_summary(),
        "requests": log_store.list_recent(limit=limit, tenant=tenant, status=status_filter),
    }
