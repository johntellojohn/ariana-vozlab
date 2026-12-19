"""OAuth 2.0 + PKCE, Ariana SSO, Client Portal (/portal), and Superadmin OAuth/Org endpoints."""

from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from app.auth.admin_auth import require_admin_api
from app.auth.portal_auth import (
    clear_portal_session_cookie,
    get_optional_portal_context,
    require_portal_api,
    set_portal_session_cookie,
)
from app.storage.config_store import EncryptedConfigStore
from app.storage.identity_store import (
    IdentityOAuthStore,
    normalize_domain,
    redirect_uri_matches_patterns,
    verify_ariana_sso_token,
)
from app.storage.platform_store import VoicePlatformStore

router = APIRouter(tags=["oauth-portal"])
TEMPLATES = Jinja2Templates(directory=str(Path(__file__).resolve().parent.parent / "web" / "templates"))


def _is_secure_request(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").lower() == "https"


def _append_query(url: str, params: dict[str, str]) -> str:
    parsed = urlparse(url)
    existing = dict(parse_qsl(parsed.query, keep_blank_values=True))
    existing.update({k: v for k, v in params.items() if v is not None})
    return urlunparse(parsed._replace(query=urlencode(existing)))


class PortalLoginBody(BaseModel):
    email: str = Field(..., min_length=3)
    password: str = Field(..., min_length=1)


class PortalRegisterBody(BaseModel):
    email: str = Field(..., min_length=3)
    name: str = Field(..., min_length=2)
    org_name: str = Field(..., min_length=2)
    password: str = Field(..., min_length=8)


class SwitchOrgBody(BaseModel):
    organization_id: int


class PortalPasswordBody(BaseModel):
    new_password: str = Field(..., min_length=8, max_length=128)


class OAuthTokenBody(BaseModel):
    grant_type: str = "authorization_code"
    client_id: str
    client_secret: str
    code: str
    redirect_uri: str
    code_verifier: str = ""


class PlatformSettingsBody(BaseModel):
    allow_public_registration: bool | None = None
    default_eva_billing_mode: str | None = None
    default_independent_billing_mode: str | None = None


class CreateOAuthClientBody(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    description: str = ""
    client_id: str | None = None
    allowed_redirect_patterns: str = Field(..., min_length=8)


# ───────────────────────────────────────────────────────────────────────────
# OAUTH 2.0 + PKCE + ARIANA SSO
# ───────────────────────────────────────────────────────────────────────────


@router.get("/oauth/authorize", response_class=HTMLResponse, include_in_schema=False)
def oauth_authorize_page(
    request: Request,
    client_id: str = Query(...),
    redirect_uri: str = Query(...),
    state: str = Query(""),
    code_challenge: str = Query(""),
    scope: str = Query("realtime stt tts"),
    origin_domain: str = Query(""),
    origin_label: str = Query(""),
    sso_hint: str = Query(""),
):
    settings = request.app.state.settings
    config_store: EncryptedConfigStore = request.app.state.config_store
    identity_store: IdentityOAuthStore = request.app.state.identity_store

    client = identity_store.get_oauth_client(client_id)
    if not client:
        return TEMPLATES.TemplateResponse(
            request=request,
            name="oauth_authorize.html",
            context={
                "service_name": "Ariana VozLab",
                "service_accent": "#a855f7",
                "error": f"Aplicación OAuth no reconocida ({client_id}).",
            },
            status_code=400,
        )

    if not redirect_uri_matches_patterns(redirect_uri, client["allowed_redirect_patterns"]):
        return TEMPLATES.TemplateResponse(
            request=request,
            name="oauth_authorize.html",
            context={
                "service_name": "Ariana VozLab",
                "service_accent": "#a855f7",
                "error": "La URL de retorno (redirect_uri) no está autorizada para esta aplicación.",
            },
            status_code=400,
        )

    resolved_domain = normalize_domain(origin_domain or urlparse(redirect_uri).netloc)
    resolved_label = (origin_label or resolved_domain or client["name"]).strip()
    platform_cfg = identity_store.get_platform_settings()

    portal_ctx = get_optional_portal_context(request)
    pending_cookie: tuple[int, int] | None = None

    # Seamless Ariana SSO only for first-party EVA client with valid HMAC signature
    if client["is_first_party"] and sso_hint:
        claims = verify_ariana_sso_token(sso_hint, settings.ariana_sso_secret)
        if claims:
            user, org = identity_store.upsert_eva_sso_identity(
                email=str(claims["email"]),
                name=str(claims.get("name") or claims["email"]),
                tenant_domain=str(claims.get("tenant_domain") or resolved_domain),
                org_name=str(claims.get("org_name") or resolved_label),
                role=str(claims.get("role") or "owner"),
            )
            orgs = identity_store.list_user_organizations(user["id"])
            portal_ctx = {"user": user, "org": org, "orgs": orgs}
            pending_cookie = (int(user["id"]), int(org["id"]))
            if org.get("tenant_domain"):
                resolved_domain = normalize_domain(org["tenant_domain"])
            if org.get("name"):
                resolved_label = str(org["name"])

    existing_key = None
    if portal_ctx:
        existing_key = identity_store.find_active_key_for_origin(
            organization_id=int(portal_ctx["org"]["id"]),
            origin_domain=resolved_domain,
        )

    resp = TEMPLATES.TemplateResponse(
        request=request,
        name="oauth_authorize.html",
        context={
            "service_name": "Ariana VozLab",
            "service_accent": "#a855f7",
            "service_capabilities": "Llamadas Realtime, transcripción STT (Faster-Whisper GPU) y síntesis TTS",
            "error": None,
            "client": client,
            "portal_ctx": portal_ctx,
            "existing_key": existing_key,
            "allow_public_registration": platform_cfg["allow_public_registration"],
            "default_billing_mode": platform_cfg["default_eva_billing_mode"]
            if client["is_first_party"]
            else platform_cfg["default_independent_billing_mode"],
            "oauth_params": {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "state": state,
                "code_challenge": code_challenge,
                "scope": scope,
                "origin_domain": resolved_domain,
                "origin_label": resolved_label,
            },
        },
    )
    if pending_cookie:
        set_portal_session_cookie(
            resp,
            config_store,
            user_id=pending_cookie[0],
            org_id=pending_cookie[1],
            secure=_is_secure_request(request),
        )
    return resp


@router.post("/oauth/authorize/approve", include_in_schema=False)
def oauth_authorize_approve(
    request: Request,
    client_id: str = Form(...),
    redirect_uri: str = Form(...),
    state: str = Form(""),
    code_challenge: str = Form(""),
    scope: str = Form("realtime stt tts"),
    origin_domain: str = Form(""),
    origin_label: str = Form(""),
    organization_id: int = Form(0),
    decision: str = Form("approve"),
    action_mode: str = Form("create"),
):
    identity_store: IdentityOAuthStore = request.app.state.identity_store
    client = identity_store.get_oauth_client(client_id)
    if not client or not redirect_uri_matches_patterns(redirect_uri, client["allowed_redirect_patterns"]):
        raise HTTPException(status_code=400, detail="Solicitud OAuth inválida.")

    if decision != "approve":
        return RedirectResponse(
            url=_append_query(redirect_uri, {"error": "access_denied", "state": state}),
            status_code=302,
        )

    portal_ctx = get_optional_portal_context(request)
    if not portal_ctx:
        raise HTTPException(status_code=401, detail="Debes iniciar sesión antes de autorizar.")

    target_org = portal_ctx["org"]
    if organization_id > 0:
        membership = identity_store.get_user_org_membership(int(portal_ctx["user"]["id"]), int(organization_id))
        if membership:
            target_org = membership

    clean_domain = normalize_domain(origin_domain or urlparse(redirect_uri).netloc)
    existing = identity_store.find_active_key_for_origin(
        organization_id=int(target_org["id"]),
        origin_domain=clean_domain,
    )

    resolved_mode = "rotate" if (action_mode == "rotate" and existing) else "create"
    scopes = [s.strip() for s in scope.replace(",", " ").split() if s.strip()] or ["realtime", "stt", "tts"]

    code = identity_store.create_auth_code(
        client_id=client["client_id"],
        user_id=int(portal_ctx["user"]["id"]),
        organization_id=int(target_org["id"]),
        redirect_uri=redirect_uri,
        origin_domain=clean_domain,
        origin_label=origin_label or target_org["name"],
        action_mode=resolved_mode,
        existing_key_id=int(existing["id"]) if existing else None,
        scopes=scopes,
        code_challenge=code_challenge,
    )

    return RedirectResponse(
        url=_append_query(redirect_uri, {"code": code, "state": state}),
        status_code=302,
    )


@router.post("/oauth/token")
def oauth_token_exchange(request: Request, body: OAuthTokenBody):
    settings = request.app.state.settings
    identity_store: IdentityOAuthStore = request.app.state.identity_store
    platform_store: VoicePlatformStore = request.app.state.platform_store

    client = identity_store.verify_oauth_client_secret(body.client_id, body.client_secret)
    if not client:
        raise HTTPException(status_code=401, detail="Credenciales de cliente OAuth inválidas.")

    code_row = identity_store.consume_auth_code(
        raw_code=body.code,
        client_id=client["client_id"],
        redirect_uri=body.redirect_uri,
        code_verifier=body.code_verifier,
    )
    if not code_row:
        raise HTTPException(status_code=400, detail="Código de autorización inválido, expirado o ya utilizado.")

    user = identity_store.get_portal_user(int(code_row["user_id"]))
    orgs = identity_store.list_user_organizations(int(code_row["user_id"])) if user else []
    org = next((o for o in orgs if int(o["id"]) == int(code_row["organization_id"])), None)
    if not user or not org:
        raise HTTPException(status_code=400, detail="Usuario u organización no disponibles.")

    origin_domain = normalize_domain(code_row["origin_domain"])
    origin_label = str(code_row["origin_label"] or org["name"] or origin_domain)
    key_name = f"{origin_label}" if origin_label else (origin_domain or "Conexión OAuth")
    if origin_domain and origin_domain not in key_name.lower():
        key_name = f"{key_name} ({origin_domain})"

    created = platform_store.create_api_key(
        name=key_name[:120],
        description=f"Conectado vía {client['name']} por {user['email']}",
        billing_mode=str(org.get("billing_mode") or "postpaid"),
        allowed_profiles=["*"],
        allow_realtime=True,
        allow_stt=True,
        allow_tts=True,
        created_by=user["email"],
    )

    origin_type = "eva_oauth" if client["is_first_party"] else "external_oauth"
    identity_store.attach_key_identity(
        key_id=int(created["id"]),
        organization_id=int(org["id"]),
        created_by_user_id=int(user["id"]),
        created_by_email=str(user["email"]),
        created_by_name=str(user["name"]),
        origin_type=origin_type,
        origin_domain=origin_domain,
        oauth_client_id=client["client_id"],
        rotate_existing_key_id=int(code_row["existing_key_id"]) if code_row["action_mode"] == "rotate" and code_row["existing_key_id"] else None,
    )

    base_url = settings.public_base_url.rstrip("/")
    return {
        "ok": True,
        "access_token": created["plaintext_key"],
        "token_type": "Bearer",
        "key_id": int(created["id"]),
        "key_prefix": created["key_prefix"],
        "action_mode": code_row["action_mode"],
        "organization": {
            "id": int(org["id"]),
            "name": org["name"],
            "tenant_domain": org.get("tenant_domain") or origin_domain,
            "billing_mode": org.get("billing_mode") or "postpaid",
        },
        "authorized_by": {
            "email": user["email"],
            "name": user["name"],
        },
        "service_url": base_url,
        "portal_url": f"{base_url}/portal",
    }


# ───────────────────────────────────────────────────────────────────────────
# CLIENT PORTAL (/portal) — STRICTLY SCOPED TO USER'S ORGANIZATION
# ───────────────────────────────────────────────────────────────────────────


@router.get("/portal/sso", include_in_schema=False)
def portal_sso_entrypoint(request: Request, token: str = Query(...)):
    settings = request.app.state.settings
    config_store: EncryptedConfigStore = request.app.state.config_store
    identity_store: IdentityOAuthStore = request.app.state.identity_store

    claims = verify_ariana_sso_token(token, settings.ariana_sso_secret)
    if not claims:
        return RedirectResponse(url="/portal/login?error=sso_expired", status_code=302)

    user, org = identity_store.upsert_eva_sso_identity(
        email=str(claims["email"]),
        name=str(claims.get("name") or claims["email"]),
        tenant_domain=str(claims.get("tenant_domain") or ""),
        org_name=str(claims.get("org_name") or claims.get("tenant_domain") or "Mi Organización"),
        role=str(claims.get("role") or "owner"),
    )
    resp = RedirectResponse(url="/portal", status_code=302)
    set_portal_session_cookie(
        resp,
        config_store,
        user_id=int(user["id"]),
        org_id=int(org["id"]),
        secure=_is_secure_request(request),
    )
    return resp


@router.get("/portal/login", response_class=HTMLResponse, include_in_schema=False)
def portal_login_page(request: Request):
    portal_ctx = get_optional_portal_context(request)
    if portal_ctx:
        return RedirectResponse(url="/portal", status_code=302)
    identity_store: IdentityOAuthStore = request.app.state.identity_store
    platform_cfg = identity_store.get_platform_settings()
    return TEMPLATES.TemplateResponse(
        request=request,
        name="portal_login.html",
        context={
            "service_name": "Ariana VozLab",
            "service_accent": "#a855f7",
            "allow_public_registration": platform_cfg["allow_public_registration"],
        },
    )


@router.get("/portal", response_class=HTMLResponse, include_in_schema=False)
def portal_page(request: Request):
    portal_ctx = get_optional_portal_context(request)
    if not portal_ctx:
        return RedirectResponse(url="/portal/login", status_code=302)
    settings = request.app.state.settings
    return TEMPLATES.TemplateResponse(
        request=request,
        name="portal.html",
        context={
            "service_name": "Ariana VozLab",
            "service_kind": "vozlab",
            "public_base_url": settings.public_base_url.rstrip("/"),
            "user": portal_ctx["user"],
            "org": portal_ctx["org"],
            "orgs": portal_ctx["orgs"],
        },
    )


@router.post("/portal/api/login")
def portal_api_login(request: Request, body: PortalLoginBody):
    config_store: EncryptedConfigStore = request.app.state.config_store
    identity_store: IdentityOAuthStore = request.app.state.identity_store

    if identity_store.is_sso_only_user(body.email):
        raise HTTPException(
            status_code=401,
            detail="Esta cuenta se conectó desde EVA (SSO) y aún no tiene contraseña directa. Entra desde EVA → Integraciones y define una contraseña opcional dentro del Portal.",
        )

    user = identity_store.authenticate_portal_user(body.email, body.password)
    if not user:
        raise HTTPException(status_code=401, detail="Correo o contraseña incorrectos.")
    orgs = identity_store.list_user_organizations(int(user["id"]))
    if not orgs:
        raise HTTPException(status_code=403, detail="Tu usuario no tiene una organización activa asignada.")

    resp = JSONResponse({"ok": True, "user": user, "org": orgs[0]})
    set_portal_session_cookie(
        resp,
        config_store,
        user_id=int(user["id"]),
        org_id=int(orgs[0]["id"]),
        secure=_is_secure_request(request),
    )
    return resp


@router.post("/portal/api/password")
def portal_set_password(request: Request, body: PortalPasswordBody, ctx: dict = Depends(require_portal_api)):
    identity_store: IdentityOAuthStore = request.app.state.identity_store
    if not identity_store.set_portal_user_password(int(ctx["user"]["id"]), body.new_password):
        raise HTTPException(status_code=404, detail="Usuario no encontrado.")
    return {"ok": True, "message": "Contraseña de acceso directo actualizada correctamente."}


@router.post("/portal/api/register")
def portal_api_register(request: Request, body: PortalRegisterBody):
    config_store: EncryptedConfigStore = request.app.state.config_store
    identity_store: IdentityOAuthStore = request.app.state.identity_store

    platform_cfg = identity_store.get_platform_settings()
    if not platform_cfg["allow_public_registration"]:
        raise HTTPException(
            status_code=403,
            detail="El registro público de cuentas independientes está desactivado por el administrador.",
        )

    try:
        user, org = identity_store.register_independent_user(
            email=body.email,
            name=body.name,
            password=body.password,
            org_name=body.org_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    resp = JSONResponse({"ok": True, "user": user, "org": org}, status_code=201)
    set_portal_session_cookie(
        resp,
        config_store,
        user_id=int(user["id"]),
        org_id=int(org["id"]),
        secure=_is_secure_request(request),
    )
    return resp


@router.post("/portal/api/logout")
def portal_api_logout():
    resp = JSONResponse({"ok": True})
    clear_portal_session_cookie(resp)
    return resp


@router.post("/portal/api/switch-org")
def portal_switch_org(request: Request, body: SwitchOrgBody, ctx: dict = Depends(require_portal_api)):
    config_store: EncryptedConfigStore = request.app.state.config_store
    identity_store: IdentityOAuthStore = request.app.state.identity_store

    membership = identity_store.get_user_org_membership(int(ctx["user"]["id"]), int(body.organization_id))
    if not membership:
        raise HTTPException(status_code=403, detail="No perteneces a esa organización.")

    resp = JSONResponse({"ok": True, "org": membership})
    set_portal_session_cookie(
        resp,
        config_store,
        user_id=int(ctx["user"]["id"]),
        org_id=int(membership["id"]),
        secure=_is_secure_request(request),
    )
    return resp


@router.get("/portal/api/me")
def portal_api_me(ctx: dict = Depends(require_portal_api)):
    return {"ok": True, "user": ctx["user"], "org": ctx["org"], "orgs": ctx["orgs"]}


@router.get("/portal/api/dashboard")
def portal_api_dashboard(
    request: Request,
    days: int = 30,
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    model: str | None = Query(default=None),
    key_id: int | None = Query(default=None),
    ctx: dict = Depends(require_portal_api),
):
    identity_store: IdentityOAuthStore = request.app.state.identity_store
    dash = identity_store.get_org_dashboard(
        int(ctx["org"]["id"]),
        days=days,
        date_from=date_from,
        date_to=date_to,
        model=model,
        key_id=key_id,
    )
    return {
        "ok": True,
        "org": ctx["org"],
        "period": dash.get("period", {}),
        "available_models": dash.get("available_models", []),
        "by_profile": dash.get("by_profile", []),
        "dashboard": dash,
    }


@router.get("/portal/api/keys")
def portal_api_keys(request: Request, ctx: dict = Depends(require_portal_api)):
    identity_store: IdentityOAuthStore = request.app.state.identity_store
    return {"ok": True, "items": identity_store.list_org_keys(int(ctx["org"]["id"]))}


@router.post("/portal/api/keys/{key_id}/toggle")
def portal_api_toggle_key(request: Request, key_id: int, ctx: dict = Depends(require_portal_api)):
    if ctx["org"].get("member_role") == "viewer":
        raise HTTPException(status_code=403, detail="Tu rol es solo lectura.")
    identity_store: IdentityOAuthStore = request.app.state.identity_store
    updated = identity_store.toggle_org_key(int(ctx["org"]["id"]), key_id)
    if not updated:
        raise HTTPException(status_code=404, detail="API Key no encontrada en tu organización.")
    return {"ok": True, "item": updated}


@router.delete("/portal/api/keys/{key_id}")
def portal_api_revoke_key(request: Request, key_id: int, ctx: dict = Depends(require_portal_api)):
    if ctx["org"].get("member_role") == "viewer":
        raise HTTPException(status_code=403, detail="Tu rol es solo lectura.")
    identity_store: IdentityOAuthStore = request.app.state.identity_store
    if not identity_store.revoke_org_key(int(ctx["org"]["id"]), key_id):
        raise HTTPException(status_code=404, detail="API Key no encontrada en tu organización.")
    return {"ok": True}


@router.get("/portal/api/logs")
def portal_api_logs(
    request: Request,
    limit: int = 100,
    days: int = 30,
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    model: str | None = Query(default=None),
    key_id: int | None = Query(default=None),
    ctx: dict = Depends(require_portal_api),
):
    identity_store: IdentityOAuthStore = request.app.state.identity_store
    return {
        "ok": True,
        "items": identity_store.list_org_logs(
            int(ctx["org"]["id"]),
            limit=limit,
            days=days,
            date_from=date_from,
            date_to=date_to,
            model=model,
            key_id=key_id,
        ),
    }


@router.get("/portal/api/export.csv")
def portal_export_csv(
    request: Request,
    days: int = 30,
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    model: str | None = Query(default=None),
    key_id: int | None = Query(default=None),
    ctx: dict = Depends(require_portal_api),
):
    identity_store: IdentityOAuthStore = request.app.state.identity_store
    _s, _e, from_ymd, to_ymd = identity_store._parse_date_range(date_from, date_to, days=days)
    items = identity_store.list_org_logs(
        int(ctx["org"]["id"]),
        limit=5000,
        days=days,
        date_from=date_from,
        date_to=date_to,
        model=model,
        key_id=key_id,
    )
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["fecha_utc", "conexion", "origen", "tipo", "perfil", "voz", "segundos", "tts_chars", "costo_usd", "latencia_ms", "estado"])
    for r in items:
        writer.writerow([
            r.get("created_at") or "",
            r.get("key_name") or "",
            r.get("origin_domain") or "",
            r.get("request_type") or "",
            r.get("profile_id") or r.get("model") or "",
            r.get("voice") or "",
            f"{float(r.get('audio_seconds') or 0):.2f}",
            int(r.get("tts_chars") or 0),
            f"{float(r.get('cost_usd') or 0):.6f}",
            int(r.get("total_ms") or 0),
            r.get("status") or "",
        ])
    buf.seek(0)
    filename = f"ariana_vozlab_consumo_{from_ymd}_{to_ymd}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ───────────────────────────────────────────────────────────────────────────
# SUPERADMIN ENDPOINTS (/admin/api/*) — PLATFORM SETTINGS, ORGS & OAUTH APPS
# ───────────────────────────────────────────────────────────────────────────


@router.get("/admin/api/platform-settings")
def admin_get_platform_settings(request: Request, _admin: str = Depends(require_admin_api)):
    identity_store: IdentityOAuthStore = request.app.state.identity_store
    return {"ok": True, "settings": identity_store.get_platform_settings()}


@router.put("/admin/api/platform-settings")
def admin_update_platform_settings(
    request: Request,
    body: PlatformSettingsBody,
    _admin: str = Depends(require_admin_api),
):
    identity_store: IdentityOAuthStore = request.app.state.identity_store
    updated = identity_store.update_platform_settings(body.model_dump(exclude_none=True))
    return {"ok": True, "settings": updated}


@router.get("/admin/api/organizations")
def admin_list_organizations(request: Request, _admin: str = Depends(require_admin_api)):
    identity_store: IdentityOAuthStore = request.app.state.identity_store
    return {"ok": True, "items": identity_store.list_all_organizations()}


@router.get("/admin/api/oauth-clients")
def admin_list_oauth_clients(request: Request, _admin: str = Depends(require_admin_api)):
    identity_store: IdentityOAuthStore = request.app.state.identity_store
    return {"ok": True, "items": identity_store.list_oauth_clients()}


@router.post("/admin/api/oauth-clients")
def admin_create_oauth_client(
    request: Request,
    body: CreateOAuthClientBody,
    _admin: str = Depends(require_admin_api),
):
    identity_store: IdentityOAuthStore = request.app.state.identity_store
    try:
        item = identity_store.create_oauth_client(
            name=body.name,
            description=body.description,
            allowed_redirect_patterns=body.allowed_redirect_patterns,
            client_id=body.client_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "item": item}


@router.delete("/admin/api/oauth-clients/{client_pk}")
def admin_delete_oauth_client(request: Request, client_pk: int, _admin: str = Depends(require_admin_api)):
    identity_store: IdentityOAuthStore = request.app.state.identity_store
    if not identity_store.delete_oauth_client(client_pk):
        raise HTTPException(status_code=400, detail="No se puede eliminar esta aplicación OAuth.")
    return {"ok": True}
