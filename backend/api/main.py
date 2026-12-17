"""Contractor Ops REST API + web UI (+ installable PWA).

Run:  uvicorn backend.api.main:app --reload --port 8000     (UI at http://localhost:8000/)
Auth (Phase 3):
  - People sign in at /v1/auth/login -> HTTP-only cookie 'co_session' (or Authorization: Bearer <token>).
    Every /v1 route is role-checked (owner, pm, bookkeeper, superintendent, field) - see backend/auth.py.
  - Automation / MCP: CONTRACTOR_OPS_API_KEY -> 'X-API-Key: <key>' (or Bearer <key>) acts as owner; pick the
    company with 'X-Company-Id' (or ?company_id=).
  - CONTRACTOR_OPS_AUTH_REQUIRED=false (local dev only, and only when no API key is set) = no login needed.
"""
from __future__ import annotations

import re
import hmac
import os
import secrets
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, Callable, Iterator, Literal, Optional

from fastapi import APIRouter, Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel as _PinBase
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import __version__
from .. import auth
from .. import models as m
from ..auth import Principal, SESSION_COOKIE
from ..database import SessionLocal, get_engine, init_engine
from ..integrations import jobtread, quickbooks, qbo_client
from ..integrations.estimate_import import EstimateParseError, parse_csv_text, parse_json_payload, parse_json_text
from ..schemas import (BudgetLineCreate, BudgetLineUpdate, ChangeOrderCreate, ChangeOrderStatus, ChangeOrderUpdate,
                       CompanyCreate, CompanyUpdate, DrawCreate, DrawStatus, EmployeeCreate, EmployeeUpdate, JobCreate, JobUpdate,
                       LoginRequest, StatusUpdate, SubcontractCreate, SubcontractUpdate, TaxRequest, TimesheetCreate,
                       UserCreate, UserUpdate, AiChatRequest, AiConfirmRequest, CsiClassifyRequest, ClockInRequest,
                       ClockOutRequest, ChatDmRequest, ChatMessageCreate, ChatTranslateRequest,
                       InviteCreate, AcceptInviteRequest, SubJobAssign, JobTreadSyncRequest, QboSettingsUpdate)
from . import legal
from ..services import contracts
from ..services import operations as ops
from ..services.costing import company_overview, job_costing
from ..services import ai_assistant, drilldown, ocr, timeclock
from ..services import rendering
from ..services import takeoff
from ..services import chat as chat_svc
from ..services import invites as invite_svc
from ..services import subportal
from ..services import field_app as field_app_svc
from ..services import photos as photo_svc
from ..services import jobtread_sync, qbo_sync, sample_cleanup, jobtread_extras
from ..services.csi import classify_text
from ..services.tax import calculate_ms_contractors_tax

FRONTEND_DIR = Path(__file__).resolve().parent.parent.parent / "frontend"


class _MCPMount:
    """Holds the Streamable HTTP MCP app that is (re)built on every startup.

    mcp 2.3's session manager can only run once per instance, so each lifespan
    start builds a fresh streamable_http_app() instead of reusing one.
    """

    def __init__(self) -> None:
        self.starlette_app = None


_mcp_mount = _MCPMount()


def _build_mcp_http_app():
    """Streamable HTTP MCP endpoint served at /mcp (same tools as python -m mcp_server.server)."""
    from mcp.server.transport_security import TransportSecuritySettings

    from mcp_server.server import mcp as mcp_instance
    # host="0.0.0.0" + explicit settings: mcp only auto-enables DNS-rebinding protection for localhost
    # binds, and that protection would reject Railway's Host header (*.up.railway.app). Access is
    # controlled by the API-key check in mcp_gateway instead.
    return mcp_instance.streamable_http_app(
        streamable_http_path="/mcp", host="0.0.0.0",
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_engine()
    with SessionLocal() as s:
        ops.ensure_default_company(s)
        s.commit()
    try:                                                 # v8.23.0: one-time temporary-login rollout (existing active logins)
        from ..services import temp_login
        temp_login.run_rollout_at_startup()
    except Exception:                                    # noqa: BLE001 - never stop the app from starting
        import logging
        logging.getLogger(__name__).exception("temporary-login rollout failed")
    from mcp_server.server import mcp as mcp_instance
    _mcp_mount.starlette_app = _build_mcp_http_app()
    try:
        # The mounted Starlette app's own lifespan is not run by FastAPI, so start the
        # MCP session manager here.
        async with mcp_instance.session_manager.run():
            yield
    finally:
        _mcp_mount.starlette_app = None


app = FastAPI(title="Contractor Ops API", version=__version__, lifespan=lifespan,
              description="In-house job costing, field receipts, crew timesheets, change orders and subcontracts by "
                          "CSI MasterFormat division. Same API powers the web/PWA UI and the MCP server.")


@app.exception_handler(ops.ServiceError)
async def _service_error(_req: Request, exc: ops.ServiceError):
    return JSONResponse({"detail": str(exc)}, status_code=exc.status_code)


@app.exception_handler(EstimateParseError)
async def _estimate_error(_req: Request, exc: EstimateParseError):
    return JSONResponse({"detail": str(exc)}, status_code=422)


@app.exception_handler(ai_assistant.AIError)
async def _ai_error(_req: Request, exc: ai_assistant.AIError):
    return JSONResponse({"detail": str(exc)}, status_code=exc.status_code)


@app.exception_handler(PermissionError)
async def _perm_error(_req: Request, exc: PermissionError):
    return JSONResponse({"detail": str(exc) or "Not allowed for your role"}, status_code=403)


# ----------------------------------------------------------------------------- dependencies
def get_session() -> Iterator[Session]:
    get_engine()
    s = SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


DB = Annotated[Session, Depends(get_session)]


def _bearer(authorization: Optional[str]) -> Optional[str]:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip() or None
    return None


def principal_dep(request: Request, db: DB,
                  x_api_key: Annotated[Optional[str], Header()] = None,
                  authorization: Annotated[Optional[str], Header()] = None,
                  x_company_id: Annotated[Optional[int], Header()] = None,
                  company_id: Annotated[Optional[int], Query(description="Alternative to X-Company-Id")] = None) -> Principal:
    """Who is calling: signed-in user (cookie/bearer session) > API-key service > dev mode > 401."""
    expected = os.environ.get("CONTRACTOR_OPS_API_KEY")
    bearer = _bearer(authorization)
    requested = x_company_id if x_company_id is not None else company_id
    if expected:
        supplied = x_api_key or bearer
        if supplied and secrets.compare_digest(supplied, expected):
            return auth.service_principal(ops.resolve_company_id(db, requested))
    token = request.cookies.get(SESSION_COOKIE) or bearer
    if token:
        p = auth.principal_from_token(db, token)
        if p is not None:
            if request.cookies.get("p2p_try_guest"):
                # v8.71.0: free-try guest logins render at preview size (set here, in the endpoint's own thread)
                from ..services import try_guest as _tg
                if _tg.is_guest_user(db, getattr(p, "user_id", None)):
                    _tg.GUEST.set(True)
            if requested is not None and int(requested) != p.company_id:
                raise HTTPException(403, "Your login belongs to a different company")
            return p
    if expected and (x_api_key or bearer):
        raise HTTPException(401, "Missing or invalid API key / session")
    if not auth.auth_required() and not expected:
        return auth.service_principal(ops.resolve_company_id(db, requested), kind="dev")
    raise HTTPException(401, "Sign in required" if not expected else "Missing or invalid API key")


P = Annotated[Principal, Depends(principal_dep)]


def company_id_dep(p: P) -> int:
    return int(p.company_id)


def actor_dep(p: P, x_actor: Annotated[Optional[str], Header(description="Who is acting (name / assistant)")] = None,
              x_channel: Annotated[Optional[str], Header()] = None) -> tuple[str, str]:
    channel = (x_channel or "api").lower()
    if channel not in ("api", "web", "mcp", "ai"):
        channel = "api"
    if p.kind == "user":                       # signed-in people can't impersonate someone else
        return (p.display_name[:120], channel)
    return ((x_actor or "API user")[:120], channel)


CID = Annotated[int, Depends(company_id_dep)]
ACTOR = Annotated[tuple, Depends(actor_dep)]


def need(*perms: str) -> Callable:
    def _check(request: Request, p: P) -> Principal:
        field_only_guard(request, p)                    # a Field App Only login is refused outside the field app, whatever its rights
        if not p.can(*perms):
            raise HTTPException(403, f"Your role ({p.role}) is not allowed to do this")
        return p
    return Depends(_check)


def field_only_guard(request: Request, p: P) -> None:
    """Phase 28 (v8.12.0): a Field App Only login (the Field Crew group by default) may ONLY call the few routes the Calhoun
    Field app needs (services/field_app.py FIELD_ONLY_ROUTES). Everything else - jobs list and detail, costing, accounting,
    pay, security, exports, Ask AI, chat ... - is refused here even if a route forgot its own permission check."""
    if getattr(p, "field_only", False) and not field_app_svc.route_allowed(request.method, request.url.path):
        raise HTTPException(403, "This login can only use the Calhoun Field app (clock in / out, receipts, photos, notes)")


SUB_ALLOWED_PREFIXES = ("/v1/subportal/", "/v1/chat/", "/v1/sub-docs/")


def subcontractor_guard(request: Request, p: P) -> None:
    """Defense in depth (Phase 8): a subcontractor login may ONLY reach the portal, Team Chat and its own documents.
    Everything else under /v1 (jobs, costing, receipts, timesheets, time clock, crew, exports, Ask AI, companies,
    cost codes, tax, ...) is refused here even if a route forgot its permission check."""
    if p.role == "subcontractor" and not request.url.path.startswith(SUB_ALLOWED_PREFIXES):
        raise HTTPException(403, "Subcontractor logins can only use the subcontractor portal and Team Chat")


TESTER_ALLOWED = re.compile(
    r"^/v1/(renders(/.*)?|paint-colors|paint-compare(/.*)?|photo-mode(/.*)?|plan-photos(/.*)?|render-edits/[^/]+/picture|custom-renders(/.*)?|tester/(me|need-more|projects|preferences(/\d+)?)|ai/confirm)$")


def tester_guard(request: Request, p: P) -> None:
    """v8.30.0: a tester login (outside designer / realtor) may ONLY use the rendering feature and its own tester endpoints.
    Everything else under /v1 - jobs, costing, accounting, employees, time clock, chat, Ask AI, setup, security, exports -
    is refused here even if a route forgot its permission check."""
    if getattr(p, "role", "") == "tester" and not TESTER_ALLOWED.match(request.url.path.rstrip("/") or "/"):
        raise HTTPException(403, "Tester logins can only use the rendering feature")


v1 = APIRouter(prefix="/v1", dependencies=[Depends(principal_dep), Depends(subcontractor_guard), Depends(field_only_guard),
                                          Depends(tester_guard)])
auth_router = APIRouter(prefix="/v1/auth", tags=["auth"])

# ----------------------------------------------------------------------------- role-based field stripping
JOB_MONEY_KEYS = ("pre_tax_contract_amount", "ms_contractors_tax", "total_contract_amount", "ms_tax_note",
                  "approved_co_pre_tax", "revised_pre_tax_contract", "revised_ms_contractors_tax",
                  "revised_total_contract", "pending_co_pre_tax", "approved_co_count", "pending_co_count")
SUMMARY_MONEY_KEYS = ("pre_tax_contract_amount", "ms_contractors_tax", "total_contract_amount", "contract",
                      "projected_gross_profit_at_budget", "projected_gross_profit_at_cost")
TS_RATE_KEYS = ("hourly_rate_snapshot", "overtime_multiplier_snapshot", "labor_cost")


def job_view(p: Principal, d: dict) -> dict:
    return d if p.can("costing.full") else {k: v for k, v in d.items() if k not in JOB_MONEY_KEYS}


def costing_view(p: Principal, c: dict) -> dict:
    if p.can("costing.full"):
        return c
    c = dict(c)
    c["job"] = job_view(p, c["job"])
    c["summary"] = {k: v for k, v in c["summary"].items() if k not in SUMMARY_MONEY_KEYS}
    c["restricted"] = "Contract values, change orders and margins hidden for your role"
    return c


def ts_view(p: Principal, t: dict) -> dict:
    return t if p.can("labor_cost.view") else {k: v for k, v in t.items() if k not in TS_RATE_KEYS}


def _own_receipt(p: Principal, r: m.Receipt) -> None:
    if not p.can("receipts.view_all") and r.submitted_by_user_id != p.user_id:
        raise ops.NotFoundError(f"Receipt {r.id} not found")


# v8.23.0: while a login is on the temporary credentials, the server refuses everything except these.
_MUST_CHANGE_ALLOWED = {("/v1/auth/me", "GET"), ("/v1/auth/logout", "POST"), ("/v1/auth/change-credentials", "POST"),
                        ("/v1/auth/credentials-status", "GET"), ("/v1/auth/login", "POST"), ("/v1/auth/config", "GET")}
MUST_CHANGE_DETAIL = "Set your own password and PIN before continuing"


@app.middleware("http")
async def must_change_guard(request: Request, call_next):
    path = request.url.path.rstrip("/") or "/"
    if (path.startswith("/v1/") or path.startswith("/mcp")) and (path, request.method) not in _MUST_CHANGE_ALLOWED \
            and request.method != "OPTIONS":
        expected = os.environ.get("CONTRACTOR_OPS_API_KEY")
        bearer = _bearer(request.headers.get("authorization"))
        supplied = request.headers.get("x-api-key") or bearer
        is_service = bool(expected and supplied and secrets.compare_digest(supplied, expected))
        token = request.cookies.get(SESSION_COOKIE) or bearer
        if not is_service and token:
            get_engine()
            with SessionLocal() as s:
                pr = auth.principal_from_token(s, token)
            if pr is not None and pr.kind == "user" and pr.must_change_credentials:
                return JSONResponse({"detail": MUST_CHANGE_DETAIL, "code": "must_change_credentials",
                                     "must_change_credentials": True}, status_code=403)
    return await call_next(request)


# ----------------------------------------------------------------------------- system + PWA
@app.get("/health", tags=["system"])
def health():
    get_engine()
    vc = ocr.vision_config()
    key = bool(os.environ.get("CONTRACTOR_OPS_API_KEY"))
    return {"status": "ok", "app": "plan2photo" if (os.environ.get("APP_MODE") or "").strip().lower() == "plan2photo" else "contractor-ops", "version": __version__,
            "auth_required": key or auth.auth_required(), "api_key_enabled": key,
            "ocr_engine": ocr.tesseract_info(), "vision_provider": vc["provider"] if vc else None}


# ----------------------------------------------------------------------------- v8.54.0: testers / outside logins get no Calhoun name,
# logo file reference or hidden company-screen text in the page and the files it loads.
LOCKED_OUT_ROLES = ("tester", "customer")
_LOCKED_OUT_HTML = '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Plan2Photo</title></head><body style="font-family:sans-serif;max-width:32rem;margin:4rem auto;padding:0 1rem"><h1>Plan2Photo&#8482;</h1><p>This sign-in does not have access to this app.</p><p><a href="/" id="lockedSignOut">Sign out</a></p><script>document.getElementById("lockedSignOut").onclick=function(e){e.preventDefault();fetch("/v1/auth/logout",{method:"POST",credentials:"same-origin"}).then(function(){location.href="/";});};</script></body></html>'
OUTSIDE_ROLES = ("tester", "subcontractor", "customer")
_STAFF_ONLY_SCRIPTS = ("setup.js", "cos_subs.js", "crewmap.js", "subportal.js", "jobtread.js", "photos.js", "quickbooks.js",
                       "accounting.js", "gl.js", "payables.js", "payroll.js", "security.js", "drilldown.js", "estimating.js",
                       "compliance.js", "aging_aia.js", "field_ops.js", "closeout.js", "plans.js", "reports.js", "takeoff.js",
                       "v828.js", "calhoun_screen_logo.js")
_TEXT_TYPES = (".html", ".js", ".css", ".webmanifest")


def _outside_role(request: Request) -> Optional[str]:
    token = request.cookies.get(SESSION_COOKIE) or _bearer(request.headers.get("authorization"))
    if not token:
        return None
    try:
        db = SessionLocal()
        try:
            pr = auth.principal_from_token(db, token)
        finally:
            db.close()
    except Exception:
        return None
    role = getattr(pr, "role", None) if pr is not None else None
    return role if role in OUTSIDE_ROLES else None


def _neutral_text(text: str) -> str:
    import re as _re
    text = text.replace("/calhoun-logo.svg", "/icons/icon-192.png")
    text = _re.sub(r"(?i)calhoun[-_ ]?(?:&amp;|&)?[-_ ]?co(?:mpany)?", "Company", text)
    text = _re.sub(r"(?i)calhoun", "brand", text)
    return text


def _outside_index(html: str) -> str:
    import re as _re
    # drop company tabs' sections (everything except Rendering, which holds Photo mode and Plan from photos)
    def drop_sections(src: str) -> str:
        out, pos = [], 0
        for m in _re.finditer(r'<section id="tab-([a-z]+)"', src):
            if m.group(1) == "rendering" or m.start() < pos:
                continue
            end = src.find("</section>", m.start())
            if end < 0:
                continue
            out.append(src[pos:m.start()])
            pos = end + len("</section>")
        out.append(src[pos:])
        return "".join(out)
    html = drop_sections(html)
    # drop company tab buttons
    html = _re.sub(r'\s*<button data-tab="(?!rendering")[a-z]+".*?</button>', "", html, flags=_re.S)
    # drop dialogs that belong to company screens
    html = _re.sub(r'\s*<dialog id="(?!settingsDlg")[^"]+".*?</dialog>', "", html, flags=_re.S)
    html = _re.sub(r'\s*<p class="fine"><a href="/field" id="openFieldApp">.*?</a></p>', "", html, flags=_re.S)
    # drop the header logo
    html = _re.sub(r'<img class="plaque" src="/calhoun-logo\.svg"[^>]*>', "", html)
    # drop staff-only scripts
    for name in _STAFF_ONLY_SCRIPTS:
        html = _re.sub(r'\s*<script src="/' + _re.escape(name) + r'"><\/script>', "", html)
    html = html.replace('data-theme="calhoun"', 'data-theme="brand"')
    return _neutral_text(html)


DOCS_PATHS = ("/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json")
DOCS_STAFF_ROLES = ("owner", "pm", "bookkeeper", "superintendent")
_DOCS_SIGNIN_HTML = ("<!doctype html><meta charset=utf-8><title>Sign in</title><body style='font-family:system-ui;padding:2rem'>"
                     "<h1>Sign in required</h1><p>The API documentation is for signed-in office staff. "
                     "<a href='/'>Sign in</a>, then open this page again.</p></body>")


def _docs_allowed(request: Request) -> bool:
    """v8.55.0: /docs, /redoc and /openapi.json need a staff sign-in (or the API key); dev mode stays open like the API."""
    expected = os.environ.get("CONTRACTOR_OPS_API_KEY")
    bearer = _bearer(request.headers.get("authorization"))
    supplied = request.headers.get("x-api-key") or bearer
    if expected and supplied and secrets.compare_digest(supplied, expected):
        return True
    token = request.cookies.get(SESSION_COOKIE) or bearer
    if token:
        try:
            db = SessionLocal()
            try:
                pr = auth.principal_from_token(db, token)
            finally:
                db.close()
        except Exception:
            pr = None
        if pr is not None:
            return getattr(pr, "role", None) in DOCS_STAFF_ROLES and not getattr(pr, "field_only", False)
    return not auth.auth_required() and not expected


# Registered BEFORE outside_branding_filter so that filter (outermost) still answers testers / customers first.
@app.middleware("http")
async def docs_staff_gate(request: Request, call_next):
    if request.url.path in DOCS_PATHS and not _docs_allowed(request):
        if request.url.path == "/openapi.json":
            return JSONResponse({"detail": "Sign in required"}, status_code=401, headers={"Cache-Control": "no-store"})
        return Response(_DOCS_SIGNIN_HTML, status_code=401, media_type="text/html", headers={"Cache-Control": "no-store"})
    return await call_next(request)


@app.middleware("http")
async def outside_branding_filter(request: Request, call_next):
    path = request.url.path
    is_page = path in ("/", "/index.html", "/launch")
    is_text = path.endswith(_TEXT_TYPES) and not path.startswith("/field")
    is_field = path.startswith("/field") or path in ("/eula", "/privacy", "/docs", "/redoc", "/openapi.json")
    is_logo = path == "/calhoun-logo.svg"
    if not (is_page or is_text or is_logo or is_field) or path.startswith("/v1/"):
        return await call_next(request)
    role = _outside_role(request)
    if role is None:
        return await call_next(request)
    if role in LOCKED_OUT_ROLES and request.method in ("GET", "HEAD"):
        # v8.54.0 (Mark): testers and customers get no Contractor Ops pages for now, Field included. Plan2Photo becomes a
        # separate app. Neutral page, no company name.
        return Response(_LOCKED_OUT_HTML, status_code=403, media_type="text/html",
                        headers={"Cache-Control": "no-store", "Vary": "Cookie"})
    if is_logo:
        return Response(status_code=404)
    if is_page:
        html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
        return Response(_outside_index(html), media_type="text/html",
                        headers={"Cache-Control": "no-store", "Vary": "Cookie"})
    response = await call_next(request)
    if path == "/sw.js":
        body = (FRONTEND_DIR / "sw.js").read_text(encoding="utf-8")
        import re as _re
        body = _re.sub(r'const SHELL = \[.*?\];', 'const SHELL = ["/", "/index.html", "/launch", "/styles.css", "/themes.css", '
                       '"/themes.js", "/i18n.js", "/i18n_dict.js", "/i18n.css", "/app.js", "/offline.js", "/ai_drawer.js", '
                       '"/rendering.js", "/photo_mode.js", "/paint_compare.js", "/plan_photos.js", "/testers.js", "/first_login.js", '
                       '"/password_eye.js", "/tabbar.js"];', body, count=1, flags=_re.S)
        return Response(_neutral_text(body), media_type="application/javascript",
                        headers={"Cache-Control": "no-cache", "Vary": "Cookie"})
    f = FRONTEND_DIR / path.lstrip("/")
    if f.is_file():
        text = f.read_text(encoding="utf-8")
        mt = "text/css" if path.endswith(".css") else ("application/manifest+json" if path.endswith(".webmanifest")
                                                      else "application/javascript")
        return Response(_neutral_text(text), media_type=mt, headers={"Cache-Control": "no-cache", "Vary": "Cookie"})
    return response



@app.get("/manifest.webmanifest", include_in_schema=False)
def manifest():
    return FileResponse(FRONTEND_DIR / "manifest.webmanifest", media_type="application/manifest+json",
                        headers={"Cache-Control": "no-cache"})


@app.get("/launch", include_in_schema=False)
def pwa_launch():
    """v8.9.2: installed-app start page. A path no older service worker ever cached, so launching the installed app
    fetches the current index.html from the network even if an old worker still controls the app."""
    return FileResponse(FRONTEND_DIR / "index.html", media_type="text/html",
                        headers={"Cache-Control": "no-store"})


# ----------------------------------------------------------------------------- Phase 28 (v8.12.0): Calhoun Field app (/field)
@app.get("/field", include_in_schema=False)
@app.get("/field/", include_in_schema=False)
def field_app_page():
    """The separate installable phone app for field crews. Its own page, manifest, icon and service worker."""
    return FileResponse(FRONTEND_DIR / "field.html", media_type="text/html", headers={"Cache-Control": "no-store"})


@app.get("/field/manifest.webmanifest", include_in_schema=False)
def field_manifest():
    return FileResponse(FRONTEND_DIR / "field.webmanifest", media_type="application/manifest+json",
                        headers={"Cache-Control": "no-cache"})


@app.get("/field-sw.js", include_in_schema=False)
def field_service_worker():
    return FileResponse(FRONTEND_DIR / "field-sw.js", media_type="application/javascript",
                        headers={"Service-Worker-Allowed": "/field", "Cache-Control": "no-cache"})


@app.get("/sw.js", include_in_schema=False)
def service_worker():
    return FileResponse(FRONTEND_DIR / "sw.js", media_type="application/javascript",
                        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"})


# ----------------------------------------------------------------------------- auth
def _cookie_secure(request: Request) -> bool:
    v = os.environ.get("CONTRACTOR_OPS_COOKIE_SECURE")
    if v is not None:
        return v.strip().lower() in ("1", "true", "yes", "on")
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"


@auth_router.get("/config", summary="Public: is login required + demo logins to show on the sign-in screen")
def auth_config(db: DB):
    from ..seed import DEMO_PASSWORDS
    show = os.environ.get("CONTRACTOR_OPS_SHOW_DEMO_LOGINS", "true").strip().lower() not in ("0", "false", "no", "off")
    demo = []
    if show:
        for u in db.scalars(select(m.UserAccount).where(m.UserAccount.is_demo.is_(True), m.UserAccount.active.is_(True))
                            .order_by(m.UserAccount.id)):
            pw = DEMO_PASSWORDS.get(u.username)
            if pw and auth.verify_password(pw, u.password_hash):     # never show a demo password that was changed
                demo.append({"username": u.username, "password": pw, "role": u.role, "display_name": u.display_name})
    return {"auth_required": auth.auth_required() or bool(os.environ.get("CONTRACTOR_OPS_API_KEY")),
            "demo_accounts": demo, "roles": list(m.USER_ROLES)}


@auth_router.post("/login")
def auth_login(body: LoginRequest, request: Request, response: Response, db: DB):
    try:
        token, u = auth.login(db, body.username, body.password, request.headers.get("user-agent", ""))
    except auth.TooManyAttempts as exc:
        raise HTTPException(429, str(exc))
    except PermissionError as exc:
        db.commit()
        raise HTTPException(401, str(exc))
    response.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax", secure=_cookie_secure(request),
                        max_age=int(auth.session_ttl().total_seconds()), path="/")
    out = {"user": auth.serialize_user(u), "principal": auth.describe(auth.principal_for_user(u))}
    if body.issue_token:
        out["token"] = token
    return out


@auth_router.post("/logout")
def auth_logout(request: Request, response: Response, db: DB,
                authorization: Annotated[Optional[str], Header()] = None):
    token = request.cookies.get(SESSION_COOKIE) or _bearer(authorization)
    revoked = auth.logout(db, token) if token else False
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True, "revoked": revoked}


@auth_router.get("/me")
def auth_me(p: P, db: DB):
    out = auth.describe(p)
    out["company"] = ops.serialize_company(db.get(m.Company, p.company_id)) if p.company_id else None
    if getattr(p, "role", "") == "tester":                # v8.30.0: testers never see company details
        out["company"] = None
    out["employee"] = None
    if p.employee_id:
        e = db.get(m.Employee, p.employee_id)
        out["employee"] = {"id": e.id, "name": e.name, "role": e.role} if e else None
    out["auth_required"] = auth.auth_required() or bool(os.environ.get("CONTRACTOR_OPS_API_KEY"))
    return out


@auth_router.get("/users", dependencies=[need("users.manage")])
def get_users(p: P, db: DB):
    return auth.list_users(db, p.company_id)


@auth_router.post("/users", status_code=201, dependencies=[need("users.manage")])
def post_user(body: UserCreate, p: P, db: DB, actor: Annotated[tuple, Depends(actor_dep)]):
    if body.role == "owner" and p.role != "owner":
        raise HTTPException(403, "Only an owner can create owner logins")
    u = auth.create_user(db, p.company_id, username=body.username, password=body.password, role=body.role,
                         display_name=body.display_name, employee_id=body.employee_id, actor=actor[0], channel=actor[1])
    return auth.serialize_user(u)


@auth_router.patch("/users/{user_id}", dependencies=[need("users.manage")])
def patch_user(user_id: int, body: UserUpdate, p: P, db: DB):
    return auth.serialize_user(auth.update_user(db, p.company_id, user_id, body.model_dump(exclude_unset=True), p))


# ----------------------------------------------------------------------------- v8.23.0: temporary login -> own password + PIN
class _OwnCredentialsBody(_PinBase):
    new_password: str
    confirm_password: Optional[str] = None
    new_pin: Optional[str] = None
    confirm_pin: Optional[str] = None


def _session_token(request: Request, authorization: Optional[str]) -> Optional[str]:
    return request.cookies.get(SESSION_COOKIE) or _bearer(authorization)


@auth_router.get("/credentials-status", summary="v8.23.0: is the signed-in login still on the temporary login?")
def get_credentials_status(p: P, db: DB):
    from ..services import temp_login
    return temp_login.status_for(db, p)


@auth_router.post("/change-credentials",
                  summary="v8.23.0: first sign-in with the temporary login - set your own password (min 8, not the temporary one) "
                          "and your own 4-digit PIN (not the temporary PIN / 1111).")
def post_change_credentials(body: _OwnCredentialsBody, request: Request, p: P, db: DB,
                            authorization: Annotated[Optional[str], Header()] = None):
    from ..services import temp_login
    if p.kind != "user" or p.user_id is None:
        raise HTTPException(400, "Only a signed-in person can change their own password and PIN")
    u = temp_login.change_own_credentials(db, p.user_id, new_password=body.new_password, new_pin=body.new_pin,
                                          confirm_password=body.confirm_password, confirm_pin=body.confirm_pin,
                                          keep_token=_session_token(request, authorization))
    return {"ok": True, "user": auth.serialize_user(u), "must_change_credentials": False}


@auth_router.post("/users/{user_id}/reset-temporary", dependencies=[need("users.manage")],
                  summary="v8.23.0: admin - put a login back on the temporary password + PIN; they must set their own next time.")
def post_reset_temporary(user_id: int, p: P, db: DB, actor: ACTOR):
    from ..services import temp_login
    return auth.serialize_user(temp_login.reset_to_temporary(db, p.company_id, user_id, p, actor[1]))


# ----------------------------------------------------------------------------- Phase 8: invite + reset links
def _public_base(request: Request) -> str:
    env = (os.environ.get("CONTRACTOR_OPS_PUBLIC_URL") or "").strip().rstrip("/")
    if env:
        return env
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme).split(",")[0].strip()
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc).split(",")[0].strip()
    return f"{proto}://{host}"


class _ClockPinBody(_PinBase):
    pin: Optional[str] = None                         # 4 digits; null / "" clears it


def _set_pin(user_id: int, body: "_ClockPinBody", db, cid, p, actor):
    return auth.serialize_user(auth.set_clock_pin(db, cid, user_id, body.pin, p, actor[1]))


@auth_router.post("/users/{user_id}/clock-pin", dependencies=[need("users.manage")],
                  summary="Owner / PM: set (4 digits) or clear (null) a login's time-clock PIN. Never returned - only has_clock_pin.")
def post_user_clock_pin(user_id: int, body: _ClockPinBody, db: DB, cid: CID, p: P, actor: ACTOR):
    return _set_pin(user_id, body, db, cid, p, actor)


@auth_router.post("/invites", status_code=201, dependencies=[need("users.manage")],
                  summary="Create a one-time invite link (or kind='reset' password-reset link). The link is shown ONCE.")
def post_invite(body: InviteCreate, request: Request, p: P, db: DB):
    inv, token = invite_svc.create_invite(db, p, **body.model_dump())
    path = f"/?invite={token}"
    return {**invite_svc.serialize_invite(inv), "invite_path": path, "invite_url": _public_base(request) + path}


@auth_router.get("/invites", dependencies=[need("users.manage")], summary="Pending + recent invite / reset links (never the tokens)")
def get_invites(p: P, db: DB):
    return invite_svc.list_invites(db, p.company_id)


@auth_router.delete("/invites/{invite_id}", dependencies=[need("users.manage")], summary="Revoke an unused invite / reset link")
def delete_invite(invite_id: int, p: P, db: DB):
    invite_svc.revoke_invite(db, p, invite_id)
    return {"ok": True, "revoked": invite_id}


@auth_router.get("/invite-info", summary="Public: check an invite / reset link before setting a password")
def get_invite_info(db: DB, token: str = Query(min_length=10, max_length=200)):
    return invite_svc.invite_info(db, token)


@auth_router.post("/accept-invite", summary="Public: set your password from an invite / reset link and sign in")
def post_accept_invite(body: AcceptInviteRequest, request: Request, response: Response, db: DB):
    token, u = invite_svc.accept(db, body.token, body.password, request.headers.get("user-agent", ""))
    response.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax", secure=_cookie_secure(request),
                        max_age=int(auth.session_ttl().total_seconds()), path="/")
    out = {"user": auth.serialize_user(u), "principal": auth.describe(auth.principal_for_user(u))}
    if body.issue_token:
        out["token"] = token
    return out


# ----------------------------------------------------------------------------- companies & reference
@v1.get("/companies", tags=["companies"])
def get_companies(db: DB, p: P):
    rows = ops.list_companies(db)
    return rows if p.kind != "user" else [c for c in rows if c["id"] == p.company_id]


@v1.post("/users/{user_id}/clock-pin", tags=["auth"], dependencies=[need("users.manage")],
         summary="Alias of /v1/auth/users/{user_id}/clock-pin")
def post_user_clock_pin_alias(user_id: int, body: _ClockPinBody, db: DB, cid: CID, p: P, actor: ACTOR):
    return _set_pin(user_id, body, db, cid, p, actor)


@v1.post("/companies", status_code=201, tags=["companies"], dependencies=[need("companies.manage")])
def post_company(body: CompanyCreate, db: DB, actor: ACTOR):
    return ops.serialize_company(ops.create_company(db, body.name, body.state, actor=actor[0], channel=actor[1]))


def _rename_company(company_id: int, body, db, p, actor):
    if p.role != "owner":
        raise HTTPException(403, f"Only the Owner can rename the company (your role: {p.role})")
    if p.kind == "user" and company_id != p.company_id:
        raise HTTPException(403, "Your login belongs to a different company")
    data = body.model_dump(exclude_unset=True)
    return ops.serialize_company(ops.update_company(db, company_id, data.get("name"), data.get("state"),
                                                    actor=actor[0], channel=actor[1]))


@v1.patch("/companies/{target_company_id}", tags=["companies"], summary="Owner: rename the company (name / state)")
def patch_company(target_company_id: int, body: CompanyUpdate, db: DB, p: P, actor: ACTOR):
    return _rename_company(target_company_id, body, db, p, actor)


@v1.patch("/company", tags=["companies"], summary="Owner: rename your own company (name / state)")
def patch_my_company(body: CompanyUpdate, db: DB, cid: CID, p: P, actor: ACTOR):
    return _rename_company(cid, body, db, p, actor)


@v1.get("/cost-codes", tags=["reference"])
def get_cost_codes(db: DB, cid: CID):
    return ops.list_cost_codes(db, cid)


@v1.get("/tax/ms-contractors", tags=["tax"])
def get_ms_tax(pre_tax_amount: float, project_type: Literal["commercial", "residential"]):
    return calculate_ms_contractors_tax(str(pre_tax_amount), project_type).as_dict()


@v1.post("/tax/ms-contractors", tags=["tax"])
def post_ms_tax(body: TaxRequest):
    return calculate_ms_contractors_tax(body.pre_tax_amount, body.project_type).as_dict()


# ----------------------------------------------------------------------------- employees / crew
@v1.get("/employees", tags=["employees"], dependencies=[need("employees.rates")])
def get_employees(db: DB, cid: CID, active_only: bool = False):
    return ops.list_employees(db, cid, active_only)


@v1.get("/crew", tags=["employees"], dependencies=[need("crew.view")], summary="Crew names and roles (no pay rates)")
def get_crew(db: DB, cid: CID, active_only: bool = True):
    return [{"id": e["id"], "name": e["name"], "role": e["role"], "active": e["active"]}
            for e in ops.list_employees(db, cid, active_only)]


@v1.post("/employees", status_code=201, tags=["employees"], dependencies=[need("employees.manage")])
def post_employee(body: EmployeeCreate, db: DB, cid: CID, actor: ACTOR):
    return ops.serialize_employee(ops.create_employee(db, cid, body.model_dump(), actor[0], actor[1]))


@v1.patch("/employees/{employee_id}", tags=["employees"], dependencies=[need("employees.manage")])
def patch_employee(employee_id: int, body: EmployeeUpdate, db: DB, cid: CID, actor: ACTOR):
    return ops.serialize_employee(ops.update_employee(db, cid, employee_id, body.model_dump(exclude_unset=True),
                                                      actor[0], actor[1]))


# ----------------------------------------------------------------------------- jobs
@v1.get("/jobs", tags=["jobs"], dependencies=[need("jobs.view")])
def get_jobs(db: DB, cid: CID, p: P, status: Optional[Literal["bidding", "active", "completed"]] = None):
    return [job_view(p, j) for j in ops.list_jobs(db, cid, status)]


@v1.post("/jobs", status_code=201, tags=["jobs"], dependencies=[need("jobs.manage")])
def post_job(body: JobCreate, db: DB, cid: CID, actor: ACTOR):
    return ops.serialize_job(ops.create_job(db, cid, body.model_dump(), actor[0], actor[1]))


@v1.get("/jobs/overview", tags=["costing"], dependencies=[need("costing.full")])
def get_overview(db: DB, cid: CID):
    return company_overview(db, cid)


@v1.get("/jobs/{job_id}", tags=["jobs"], dependencies=[need("jobs.view")])
def get_job(job_id: int, db: DB, cid: CID, p: P):
    return job_view(p, ops.serialize_job(ops.get_job(db, cid, job_id)))


@v1.patch("/jobs/{job_id}", tags=["jobs"], dependencies=[need("jobs.manage")])
def patch_job(job_id: int, body: JobUpdate, db: DB, cid: CID, actor: ACTOR):
    return ops.serialize_job(ops.update_job(db, cid, job_id, body.model_dump(exclude_unset=True), actor[0], actor[1]))


@v1.get("/jobs/{job_id}/contract", tags=["change orders"], dependencies=[need("costing.full")],
        summary="Original contract + approved change orders = revised contract (with MS contractor's tax)")
def get_job_contract(job_id: int, db: DB, cid: CID):
    return contracts.job_contract(db, cid, job_id)


@v1.get("/jobs/{job_id}/budget-lines", tags=["jobs"], dependencies=[need("costing.full", "costing.budget")])
def get_budget_lines(job_id: int, db: DB, cid: CID):
    return ops.list_budget_lines(db, cid, job_id)


@v1.post("/jobs/{job_id}/budget-lines", status_code=201, tags=["jobs"], dependencies=[need("jobs.manage")])
def post_budget_line(job_id: int, body: BudgetLineCreate, db: DB, cid: CID, actor: ACTOR):
    return ops.serialize_budget_line(ops.add_budget_line(db, cid, job_id, body.csi_code, body.description,
                                                         body.budget_amount, actor=actor[0], channel=actor[1]))


@v1.patch("/jobs/{job_id}/budget-lines/{line_id}", tags=["jobs"], dependencies=[need("jobs.manage")])
def patch_budget_line(job_id: int, line_id: int, body: BudgetLineUpdate, db: DB, cid: CID, actor: ACTOR):
    ops.get_job(db, cid, job_id)
    return ops.serialize_budget_line(ops.update_budget_line(db, cid, job_id, line_id,
                                                            body.model_dump(exclude_unset=True), actor[0], actor[1]))


@v1.delete("/jobs/{job_id}/budget-lines/{line_id}", tags=["jobs"], dependencies=[need("jobs.manage")])
def delete_budget_line(job_id: int, line_id: int, db: DB, cid: CID, actor: ACTOR):
    ops.get_job(db, cid, job_id)
    return ops.delete_budget_line(db, cid, job_id, line_id, actor[0], actor[1])


@v1.get("/jobs/{job_id}/costing", tags=["costing"], dependencies=[need("costing.full", "costing.budget")])
def get_costing(job_id: int, db: DB, cid: CID, p: P):
    return costing_view(p, job_costing(db, cid, job_id))


@v1.get("/jobs/{job_id}/drilldown", tags=["costing"], dependencies=[need("costing.full", "costing.budget", "accounting.manage")],
        summary="Drill-down: the exact records that add up to one number on a report (rows sum to the cell)")
def get_drilldown(job_id: int, db: DB, cid: CID, p: P, metric: str, csi_code: Optional[str] = None):
    return drilldown.drilldown(db, cid, job_id, p, metric, csi_code)


@v1.get("/jobs/{job_id}/drilldown/record", tags=["costing"], dependencies=[need("costing.full", "costing.budget", "accounting.manage")],
        summary="Drill-down level 2: one record's details and its source document links (existing authenticated file routes)")
def get_drilldown_record(job_id: int, type: str, id: str, db: DB, cid: CID, p: P):
    return drilldown.record_detail(db, cid, job_id, p, type, id)


def _truthy(v) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes", "on")


@v1.post("/jobs/{job_id}/import-estimate", tags=["estimating"], dependencies=[need("jobs.manage")],
         summary="Import CSI MasterFormat estimate line items as the job budget (JSON, CSV body or file upload)")
async def import_estimate(job_id: int, request: Request, db: DB, cid: CID, actor: ACTOR,
                          mode: Optional[Literal["replace", "append"]] = None,
                          set_contract_from_total: Optional[bool] = None,
                          contract_amount: Optional[float] = None):
    ct = (request.headers.get("content-type") or "").lower()
    opts: dict = {}
    if ct.startswith("multipart/form-data"):
        form = await request.form()
        up = form.get("file")
        if up is None or not hasattr(up, "read"):
            raise HTTPException(422, "Upload the estimate as form field 'file' (.json or .csv)")
        text = (await up.read()).decode("utf-8-sig")
        name = (getattr(up, "filename", "") or "").lower()
        if name.endswith(".json") or text.lstrip().startswith(("[", "{")):
            lines, opts = parse_json_text(text)
        else:
            lines = parse_csv_text(text)
        for k in ("mode", "set_contract_from_total", "contract_amount"):
            if form.get(k) not in (None, ""):
                opts[k] = form.get(k)
    elif "json" in ct:
        try:
            payload = await request.json()
        except Exception:
            raise HTTPException(422, "Invalid JSON body")
        lines, opts = parse_json_payload(payload)
    elif "csv" in ct or ct.startswith("text/"):
        lines = parse_csv_text((await request.body()).decode("utf-8-sig"))
    else:
        raise HTTPException(415, "Send application/json, text/csv, or multipart/form-data with a 'file'")
    if mode is not None:
        opts["mode"] = mode
    if set_contract_from_total is not None:
        opts["set_contract_from_total"] = set_contract_from_total
    if contract_amount is not None:
        opts["contract_amount"] = str(contract_amount)
    return ops.import_estimate(db, cid, job_id, lines, mode=str(opts.get("mode", "replace")),
                               set_contract_from_total=_truthy(opts.get("set_contract_from_total", False)),
                               contract_amount=opts.get("contract_amount"), actor=actor[0], channel=actor[1])


# ----------------------------------------------------------------------------- receipts
@v1.get("/receipts", tags=["receipts"], dependencies=[need("receipts.submit", "receipts.view_all")])
def get_receipts(db: DB, cid: CID, p: P, job_id: Optional[int] = None,
                 status: Optional[Literal["pending", "approved", "flagged"]] = None, limit: int = 200,
                 mine: bool = False):
    own = None if (p.can("receipts.view_all") and not mine) else (p.user_id or -1)
    return ops.list_receipts(db, cid, job_id, status, limit, submitted_by_user_id=own)


@v1.post("/receipts", status_code=201, tags=["receipts"], dependencies=[need("receipts.submit")],
         summary="Log a field receipt (multipart form; attach the photo/PDF as 'file')")
async def post_receipt(db: DB, cid: CID, p: P, actor: ACTOR,
                       job_id: Annotated[int, Form()],
                       vendor: Annotated[str, Form()], amount: Annotated[str, Form()],
                       receipt_date: Annotated[date, Form()], submitted_by: Annotated[str, Form()] = "",
                       csi_code: Annotated[Optional[str], Form(description="Optional - auto-classified from the description/vendor if omitted")] = None,
                       csi_division: Annotated[Optional[str], Form(description="Alias of csi_code")] = None,
                       csi_auto: Annotated[Optional[str], Form(description="Field app: Auto-CSI confidence of the suggested code the worker kept")] = None,
                       payment_method: Annotated[str, Form()] = "company_card",
                       description: Annotated[str, Form()] = "",
                       file: Annotated[Optional[UploadFile], File()] = None):
    data = ctype = fname = None
    if file is not None and file.filename:
        data = await file.read()
        ctype, fname = file.content_type, file.filename
    if p.kind == "user" and (not p.can("receipts.view_all") or not submitted_by.strip()):
        submitted_by = p.display_name                  # field users always submit as themselves
    if not submitted_by.strip():
        raise HTTPException(422, "submitted_by is required")
    r = ops.create_receipt(db, cid, job_id=job_id, csi_code=csi_code or csi_division, vendor=vendor, amount=amount,
                           receipt_date=receipt_date, submitted_by=submitted_by, payment_method=payment_method,
                           description=description, file_bytes=data, file_name=fname, content_type=ctype,
                           actor=submitted_by if actor[0] == "API user" else actor[0], channel=actor[1],
                           submitted_by_user_id=p.user_id, csi_auto=csi_auto if csi_auto in ("high", "medium", "low") else None)
    return ops.serialize_receipt(r)


@v1.post("/receipts/scan", tags=["receipts"], dependencies=[need("receipts.submit")],
         summary="Scan a receipt photo (OCR) -> vendor, date, total, description, suggested CSI division. Saves nothing.")
async def scan_receipt(cid: CID, file: Annotated[UploadFile, File()]):
    data = await file.read()
    try:
        result = ocr.scan_receipt(data, file.content_type, file.filename)
    except ocr.ImageError as exc:
        raise HTTPException(422, str(exc))
    except ocr.OcrUnavailable as exc:
        raise HTTPException(503, f"OCR engine unavailable: {exc}")
    result["company_id"] = cid
    return result


@v1.get("/receipts/{receipt_id}", tags=["receipts"], dependencies=[need("receipts.submit", "receipts.view_all")])
def get_receipt(receipt_id: int, db: DB, cid: CID, p: P):
    r = ops.get_receipt(db, cid, receipt_id)
    _own_receipt(p, r)
    return ops.serialize_receipt(r)


@v1.get("/receipts/{receipt_id}/file", tags=["receipts"], dependencies=[need("receipts.submit", "receipts.view_all")])
def get_receipt_file(receipt_id: int, db: DB, cid: CID, p: P):
    r = ops.get_receipt(db, cid, receipt_id)
    _own_receipt(p, r)
    if (r.file_path or "").startswith("stored:"):          # Phase 23: JobTread bill PDF kept in the database
        sf = db.get(m.StoredFile, int(r.file_path.split(":", 1)[1] or 0))
        if sf is None or sf.company_id != cid or sf.file_bytes is None:
            raise HTTPException(404, "No file attached to this receipt")
        return _stored_file_response(sf)
    path = ops.receipt_file_path(r)
    if path is None:
        raise HTTPException(404, "No file attached to this receipt")
    return FileResponse(path)


@v1.post("/receipts/{receipt_id}/status", tags=["receipts"], dependencies=[need("receipts.approve")])
@v1.patch("/receipts/{receipt_id}/status", tags=["receipts"], operation_id="patch_receipt_status",
          dependencies=[need("receipts.approve")])
def set_receipt_status(receipt_id: int, body: StatusUpdate, db: DB, cid: CID, p: P, actor: ACTOR):
    who = actor[0] if p.kind == "user" else (body.reviewed_by or body.approved_by or (actor[0] if actor[0] != "API user" else None))
    return ops.serialize_receipt(ops.set_receipt_status(db, cid, receipt_id, body.status, who, body.note, actor[1],
                                                        csi_code=body.csi_code or body.csi_division))


# ----------------------------------------------------------------------------- timesheets
@v1.get("/timesheets", tags=["timesheets"], dependencies=[need("timesheets.submit", "timesheets.view_all")])
def get_timesheets(db: DB, cid: CID, p: P, job_id: Optional[int] = None, employee_id: Optional[int] = None,
                   status: Optional[Literal["pending", "approved", "flagged"]] = None, limit: int = 200,
                   mine: bool = False):
    if not p.can("timesheets.view_all") or mine:
        if p.employee_id is None:
            return []
        employee_id = p.employee_id
    return [ts_view(p, t) for t in ops.list_timesheets(db, cid, job_id, status, employee_id, limit)]


@v1.post("/timesheets", status_code=201, tags=["timesheets"], dependencies=[need("timesheets.submit")])
def post_timesheet(body: TimesheetCreate, db: DB, cid: CID, p: P, actor: ACTOR):
    if not p.can("timesheets.submit_any") and body.employee_id != p.employee_id:
        raise HTTPException(403, "You can only log your own hours" if p.employee_id else
                            "Your login is not linked to a crew member - ask the office")
    data = body.model_dump(exclude={"csi_division"})
    t = ops.create_timesheet(db, cid, actor=None if actor[0] == "API user" else actor[0], channel=actor[1],
                             created_by_user_id=p.user_id, **data)
    return ts_view(p, ops.serialize_timesheet(t))


@v1.post("/timesheets/{entry_id}/status", tags=["timesheets"], dependencies=[need("timesheets.approve")])
@v1.patch("/timesheets/{entry_id}/status", tags=["timesheets"], operation_id="patch_timesheet_status",
          dependencies=[need("timesheets.approve")])
def set_timesheet_status(entry_id: int, body: StatusUpdate, db: DB, cid: CID, p: P, actor: ACTOR):
    who = actor[0] if p.kind == "user" else (body.reviewed_by or body.approved_by or (actor[0] if actor[0] != "API user" else None))
    return ops.serialize_timesheet(ops.set_timesheet_status(db, cid, entry_id, body.status, who, body.note, actor[1],
                                                            csi_code=body.csi_code or body.csi_division))


@v1.get("/approvals/pending", tags=["approvals"], dependencies=[need("approvals.view")])
def get_pending(db: DB, cid: CID, p: P, job_id: Optional[int] = None):
    out = ops.pending_approvals(db, cid, job_id)
    out["timesheets"] = [ts_view(p, t) for t in out["timesheets"]]
    draws = contracts.list_draws(db, cid, job_id=job_id, status="pending") if p.can("subs.view") else []
    cos = (contracts.list_change_orders(db, cid, job_id, "submitted") if p.can("change_orders.view") else [])
    out["draws"], out["change_orders"] = draws, cos
    out["counts"]["draws"], out["counts"]["change_orders"] = len(draws), len(cos)
    return out


# ----------------------------------------------------------------------------- Phase 5: plain-English CSI + time clock
@v1.post("/csi/classify", tags=["csi"],
         summary="Plain English / Spanish work description -> CSI division (rules first, optional AI fallback). Any signed-in role.")
def post_csi_classify(body: CsiClassifyRequest, cid: CID):
    return classify_text(body.text, use_ai=body.use_ai, budget_key=f"company:{cid}")


_CLOCK_USE = need("timeclock.use")
_CLOCK_ANY = need("timeclock.use", "timeclock.view_all")


def _punch_json(p: Principal, pu) -> dict:
    return timeclock.serialize_punch(pu)          # punches never include pay / cost data, for any role


@v1.get("/timeclock/active", tags=["timeclock"], dependencies=[_CLOCK_ANY],
        summary="Your active punch (or the crew member's you pick, if you may) + recent punches. No pay data.")
def get_timeclock_active(db: DB, p: P, crew_member_id: Optional[int] = None):
    out: dict = {"active_punch": None, "recent_punches": [], "crew_member": None}
    try:
        emp = timeclock.resolve_crew(db, p, crew_member_id)
    except (ops.ServiceError, PermissionError):
        if crew_member_id is not None:
            raise
        emp = None                                # e.g. bookkeeper / unlinked office login: nothing of their own
    if emp is not None:
        out["crew_member"] = {"id": emp.id, "name": emp.name}
        pu = timeclock.active_punch(db, p.company_id, emp.id)
        out["active_punch"] = _punch_json(p, pu) if pu else None
        recent = db.scalars(select(m.TimePunch).where(m.TimePunch.company_id == p.company_id,
                            m.TimePunch.crew_member_id == emp.id).order_by(m.TimePunch.clock_in_at.desc(),
                            m.TimePunch.id.desc()).limit(10))
        out["recent_punches"] = [_punch_json(p, x) for x in recent]
    if p.can("timeclock.view_all"):
        out["company_active_count"] = len(timeclock.list_punches(db, p, status="active", limit=1000))
    return out


@v1.get("/timeclock/map", tags=["timeclock"], dependencies=[need("timeclock.view_all")],
        summary="Crew map data: active jobs + geofence circles, clocked-in crew and recent punches (owner / PM / super / bookkeeper only)")
def get_timeclock_map(db: DB, p: P, hours: int = Query(24, ge=1, le=168)):
    return timeclock.crew_map(db, p, hours)


_CLOCK_BODY_DOC = {"requestBody": {"content": {
    "application/json": {"schema": {"type": "object", "description":
        "Clock fields (job_id, work_description, crew_member_id, lat/lng, ...) plus pin (4 digits), "
        "photo_base64 (JPEG/PNG/WebP/GIF, max 5 MB, data-URL ok) and optional photo_mime."}},
    "multipart/form-data": {"schema": {"type": "object", "properties": {
        "photo": {"type": "string", "format": "binary"}, "pin": {"type": "string"}}}}}, "required": True}}


def _from_field_app(request: Request, p: Principal) -> bool:
    """Phase 31: the Calhoun Field app (header X-Client: field-app) and every Field App Only login must send GPS with each punch,
    and a punch outside the job's geofence needs an excuse note. The full app's time clock keeps GPS optional."""
    return bool(getattr(p, "field_only", False)) or (request.headers.get("x-client") or "").lower() == "field-app"


async def _clock_request(request: Request, model, which: str):
    """JSON (photo_base64) or multipart/form-data (photo file) -> (validated model, pin, (bytes, mime) | None)."""
    from fastapi.exceptions import RequestValidationError
    from pydantic import ValidationError as PydValidationError
    ctype = (request.headers.get("content-type") or "").lower()
    raw = None
    if ctype.startswith("multipart/form-data") or ctype.startswith("application/x-www-form-urlencoded"):
        form = await request.form()
        data = {}
        for k, v in form.multi_items():
            if hasattr(v, "read"):
                if k == "photo":
                    raw = await v.read(timeclock.MAX_PHOTO_BYTES + 1)
                continue
            if str(v).strip() != "":
                data[k] = v
    else:
        try:
            data = await request.json() if (await request.body()) else {}
        except ValueError:
            raise HTTPException(422, "Send JSON or multipart/form-data")
        if not isinstance(data, dict):
            raise HTTPException(422, "Send a JSON object")
    pin = data.pop("pin", None)
    b64 = data.pop("photo_base64", None)
    data.pop("photo_mime", None)                      # the real type is read from the image bytes
    try:
        body = model.model_validate(data)
    except PydValidationError as exc:
        raise RequestValidationError(exc.errors(include_url=False))
    photo = timeclock.decode_photo(raw=raw, b64=b64, which=which)
    return body, (str(pin) if pin is not None else None), photo


@v1.post("/timeclock/clock-in", status_code=201, tags=["timeclock"], dependencies=[_CLOCK_USE], openapi_extra=_CLOCK_BODY_DOC,
         summary="Clock in: 4-digit PIN (yourself) + REQUIRED photo. JSON with photo_base64, or multipart with a photo file.")
async def post_clock_in(request: Request, db: DB, p: P, actor: ACTOR):
    body, pin, photo = await _clock_request(request, ClockInRequest, "clock-in")
    pu = timeclock.clock_in(db, p, actor[0], actor[1], pin=pin, photo=photo, require_gps=_from_field_app(request, p), **body.model_dump())
    return {"punch": _punch_json(p, pu)}


@v1.post("/timeclock/clock-out", tags=["timeclock"], dependencies=[_CLOCK_USE], openapi_extra=_CLOCK_BODY_DOC,
         summary="Clock out: 4-digit PIN + REQUIRED photo; creates a pending timesheet entry. Pay fields are stripped for field.")
async def post_clock_out(request: Request, db: DB, p: P, actor: ACTOR):
    body, pin, photo = await _clock_request(request, ClockOutRequest, "clock-out")
    pu, ts = timeclock.clock_out(db, p, actor[0], actor[1], pin=pin, photo=photo, require_gps=_from_field_app(request, p), **body.model_dump())
    return {"punch": _punch_json(p, pu), "timesheet": ts_view(p, ops.serialize_timesheet(ts, timeclock.punch_brief(pu)))}


@v1.get("/timeclock/punches/{punch_id}/photo/{side}", tags=["timeclock"], dependencies=[_CLOCK_ANY],
        summary="Clock-in / clock-out photo. Office roles: any company punch; field: only their own.")
def get_punch_photo(punch_id: int, side: Literal["in", "out"], db: DB, p: P):
    pu = timeclock.get_punch(db, p.company_id, punch_id)
    if not p.can("timeclock.view_all") and (p.employee_id is None or pu.crew_member_id != p.employee_id):
        raise HTTPException(403, "You can only see your own clock photos")
    data = pu.clock_in_photo_bytes if side == "in" else pu.clock_out_photo_bytes
    mime = pu.clock_in_photo_mime if side == "in" else pu.clock_out_photo_mime
    if not data or not mime:
        raise HTTPException(404, f"No clock-{side} photo on punch {punch_id}")
    return Response(data, media_type=mime, headers={"Cache-Control": "private, max-age=86400",
                                                    "X-Content-Type-Options": "nosniff"})


@v1.get("/timeclock/punches", tags=["timeclock"], dependencies=[_CLOCK_ANY],
        summary="Company punches with GPS (owner/PM/super/bookkeeper) or only your own (field). Never any pay data.")
def get_timeclock_punches(db: DB, p: P, status: Optional[Literal["active", "completed", "cancelled"]] = None,
                          job_id: Optional[int] = None, crew_member_id: Optional[int] = None, limit: int = 100,
                          needs_review: Optional[bool] = None):
    return [_punch_json(p, x) for x in timeclock.list_punches(db, p, status=status, job_id=job_id, limit=limit,
                                                              crew_member_id=crew_member_id, needs_review=needs_review)]


class _PunchReviewBody(_PinBase):
    note: Optional[str] = None


@v1.post("/timeclock/punches/{punch_id}/review", tags=["timeclock"], dependencies=[need("timesheets.approve")],
         summary="Office: mark a flagged punch (outside the geofence, with the worker's excuse) as reviewed")
def post_punch_review(punch_id: int, body: _PunchReviewBody, db: DB, p: P, actor: ACTOR):
    return {"punch": _punch_json(p, timeclock.review_punch(db, p, actor[0], actor[1], punch_id, body.note))}


# ----------------------------------------------------------------------------- Phase 28: Calhoun Field app
_FIELD_ANY = need(*field_app_svc.FIELD_PERMS_ANY)


class _FieldNoteBody(_PinBase):
    job_id: int
    body: str
    client_id: Optional[str] = None


@v1.get("/field/jobs", tags=["field-app"], dependencies=[_FIELD_ANY],
        summary="Calhoun Field app: the jobs a crew member can pick (id, number, name, city only - no money, no client)")
def get_field_jobs(db: DB, p: P):
    return field_app_svc.field_jobs(db, p)


@v1.get("/field/recent", tags=["field-app"], dependencies=[_FIELD_ANY],
        summary="Calhoun Field app: your OWN latest punches, receipts, photos and notes (read only)")
def get_field_recent(db: DB, p: P, limit: int = Query(12, ge=1, le=50)):
    return field_app_svc.recent(db, p, limit)


@v1.get("/field/my-week", tags=["field-app"], dependencies=[_FIELD_ANY],
        summary="Calhoun Field app: your OWN hours for a week (Mon-Sun) from your clock punches - hours only, never pay")
def get_field_my_week(db: DB, p: P, offset: int = Query(0, ge=-12, le=0)):
    return field_app_svc.my_week(db, p, offset)


@v1.get("/field/csi-suggest", tags=["field-app"], dependencies=[_FIELD_ANY],
        summary="Plain-English work description -> suggested CSI code from the job's budget (rules only, instant) + the job's codes")
def get_field_csi_suggest(db: DB, p: P, job_id: int, text: str = Query("", max_length=300), vendor: str = Query("", max_length=200)):
    return field_app_svc.csi_suggest(db, p, job_id, text, vendor)


@v1.post("/field/notes", status_code=201, tags=["field-app"], dependencies=[need("dailylogs.write")],
         summary="Calhoun Field app: a short note on a job (kept with your name and added to the job's daily log for the day)")
def post_field_note(body: _FieldNoteBody, db: DB, p: P, actor: ACTOR):
    return field_app_svc.add_note(db, p, actor[0], actor[1], job_id=body.job_id, body=body.body, client_id=body.client_id)


class _FieldDailyLogBody(_PinBase):
    job_id: int
    log_date: Optional[str] = None
    logged_at: Optional[str] = None
    weather: Optional[str] = None
    weather_delay: Optional[bool] = None
    crew_count: Optional[int] = None
    sub_count: Optional[int] = None
    temp_high_f: Optional[int] = None
    work_completed: Optional[str] = None
    delays_issues: Optional[str] = None
    safety_notes: Optional[str] = None
    materials_delivered: Optional[str] = None
    visitors: Optional[str] = None
    client_id: Optional[str] = None


@v1.get("/field/daily-log", tags=["field-app"], dependencies=[_FIELD_ANY],
        summary="v8.28.0 Calhoun Field: a job's daily log for a day (weather, crew, work done, notes, photo count)")
def get_field_daily_log(db: DB, p: P, job_id: int, day: Optional[str] = None):
    return field_app_svc.daily_log(db, p, job_id, day)


@v1.post("/field/daily-log", tags=["field-app"], dependencies=[need("dailylogs.write")],
         summary="v8.28.0 Calhoun Field: start or add to the day's daily log (text is added with your name and time, never replaced)")
def post_field_daily_log(body: _FieldDailyLogBody, db: DB, p: P, actor: ACTOR):
    return field_app_svc.save_daily_log(db, p, actor[0], actor[1], body.model_dump(exclude={"pin"}, exclude_none=True))


# ----------------------------------------------------------------------------- change orders
@v1.get("/change-orders", tags=["change orders"], dependencies=[need("change_orders.view")])
def get_change_orders(db: DB, cid: CID, job_id: Optional[int] = None,
                      status: Optional[Literal["draft", "submitted", "approved", "rejected"]] = None):
    return contracts.list_change_orders(db, cid, job_id, status)


@v1.get("/change-orders/preview", tags=["change orders"], dependencies=[need("change_orders.view")],
        summary="MS contractor's tax impact of a change order amount if approved now")
def preview_change_order(job_id: int, pre_tax_amount: str, db: DB, cid: CID):
    return contracts.co_tax_impact(db, ops.get_job(db, cid, job_id), pre_tax_amount)


@v1.post("/change-orders", status_code=201, tags=["change orders"], dependencies=[need("change_orders.manage")])
def post_change_order(body: ChangeOrderCreate, db: DB, cid: CID, actor: ACTOR):
    co = contracts.create_change_order(db, cid, actor=actor[0], channel=actor[1], **body.model_dump())
    return contracts.serialize_change_order(db, co)


@v1.get("/change-orders/{co_id}", tags=["change orders"], dependencies=[need("change_orders.view")])
def get_change_order(co_id: int, db: DB, cid: CID):
    return contracts.serialize_change_order(db, contracts.get_change_order(db, cid, co_id))


@v1.get("/change-orders/{co_id}/pdf", tags=["change orders"], dependencies=[need("change_orders.view")],
        summary="Printable change order for the owner to sign (contract sum before / after, MS contractor's tax)")
def get_change_order_pdf(co_id: int, db: DB, cid: CID):
    from ..services import documents
    pdf, name = documents.change_order_pdf(db, cid, co_id)
    return Response(content=pdf, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{name}"',
                                                                        "Cache-Control": "no-store"})


@v1.patch("/change-orders/{co_id}", tags=["change orders"], dependencies=[need("change_orders.manage")])
def patch_change_order(co_id: int, body: ChangeOrderUpdate, db: DB, cid: CID, actor: ACTOR):
    co = contracts.update_change_order(db, cid, co_id, body.model_dump(exclude_unset=True), actor[0], actor[1])
    return contracts.serialize_change_order(db, co)


@v1.post("/change-orders/{co_id}/status", tags=["change orders"], dependencies=[need("change_orders.manage")])
@v1.patch("/change-orders/{co_id}/status", tags=["change orders"], operation_id="patch_change_order_status",
          dependencies=[need("change_orders.manage")])
def set_change_order_status(co_id: int, body: ChangeOrderStatus, db: DB, cid: CID, p: P, actor: ACTOR):
    if body.status in ("approved", "rejected") and not p.can("change_orders.approve"):
        raise HTTPException(403, "Your role cannot approve or reject change orders")
    who = actor[0] if p.kind == "user" else (body.approved_by or actor[0])
    co = contracts.set_change_order_status(db, cid, co_id, body.status, who, body.note, actor[1])
    return contracts.serialize_change_order(db, co)


# ----------------------------------------------------------------------------- subcontracts & draws
@v1.get("/subcontracts", tags=["subcontracts"], dependencies=[need("subs.view")])
def get_subcontracts(db: DB, cid: CID, job_id: Optional[int] = None):
    return contracts.list_subcontracts(db, cid, job_id)


@v1.post("/subcontracts", status_code=201, tags=["subcontracts"], dependencies=[need("subs.manage")])
def post_subcontract(body: SubcontractCreate, db: DB, cid: CID, actor: ACTOR):
    s = contracts.create_subcontract(db, cid, actor=actor[0], channel=actor[1], **body.model_dump())
    return contracts.serialize_subcontract(db, s)


@v1.get("/subcontracts/{sub_id}", tags=["subcontracts"], dependencies=[need("subs.view")])
def get_subcontract(sub_id: int, db: DB, cid: CID):
    s = contracts.get_subcontract(db, cid, sub_id)
    return contracts.serialize_subcontract(db, s) | {"draws": contracts.list_draws(db, cid, subcontract_id=s.id)}


@v1.get("/subcontracts/{sub_id}/pdf", tags=["subcontracts"], dependencies=[need("subs.view")],
        summary="Printable subcontract for the sub to sign (scope, amount, retainage, key terms)")
def get_subcontract_pdf(sub_id: int, db: DB, cid: CID):
    from ..services import documents
    pdf, name = documents.subcontract_pdf(db, cid, sub_id)
    return Response(content=pdf, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{name}"',
                                                                        "Cache-Control": "no-store"})


class _SubCoBody(_PinBase):
    amount: str
    description: str


class _SubCoVoid(_PinBase):
    note: Optional[str] = None


@v1.get("/sub-change-orders", tags=["subcontracts"], dependencies=[need("subs.view")],
        summary="Subcontract change orders (pending / approved / void) for a job or one subcontract")
def get_sub_change_orders(db: DB, cid: CID, job_id: Optional[int] = None, subcontract_id: Optional[int] = None):
    return contracts.list_sub_cos(db, cid, job_id, subcontract_id)


@v1.post("/subcontracts/{sub_id}/change-orders", status_code=201, tags=["subcontracts"], dependencies=[need("subs.manage")],
         summary="Add a change to a subcontract (pending until approved; use a negative amount for a deduct)")
def post_sub_change_order(sub_id: int, body: _SubCoBody, db: DB, cid: CID, actor: ACTOR):
    return contracts.serialize_sub_co(contracts.create_sub_co(db, cid, sub_id, amount=body.amount, description=body.description,
                                                              actor=actor[0], channel=actor[1]))


@v1.post("/sub-change-orders/{sco_id}/approve", tags=["subcontracts"], dependencies=[need("change_orders.approve")],
         summary="Approve a sub change order: its amount is added to the subcontract amount (the amount before is kept)")
def post_sub_change_order_approve(sco_id: int, db: DB, cid: CID, actor: ACTOR):
    return contracts.serialize_sub_co(contracts.approve_sub_co(db, cid, sco_id, actor[0], actor[1]))


@v1.post("/sub-change-orders/{sco_id}/void", tags=["subcontracts"], dependencies=[need("change_orders.approve")],
         summary="Void a sub change order (an approved one is taken back out of the subcontract amount; never deleted)")
def post_sub_change_order_void(sco_id: int, body: _SubCoVoid, db: DB, cid: CID, actor: ACTOR):
    return contracts.serialize_sub_co(contracts.void_sub_co(db, cid, sco_id, body.note, actor[0], actor[1]))


@v1.patch("/subcontracts/{sub_id}", tags=["subcontracts"], dependencies=[need("subs.manage")])
def patch_subcontract(sub_id: int, body: SubcontractUpdate, db: DB, cid: CID, actor: ACTOR):
    s = contracts.update_subcontract(db, cid, sub_id, body.model_dump(exclude_unset=True), actor[0], actor[1])
    return contracts.serialize_subcontract(db, s)


@v1.post("/subcontracts/{sub_id}/draws", status_code=201, tags=["subcontracts"], dependencies=[need("draws.submit")],
         summary="Log a subcontractor draw / pay app (retainage computed automatically)")
def post_draw(sub_id: int, body: DrawCreate, db: DB, cid: CID, actor: ACTOR):
    d = contracts.create_draw(db, cid, subcontract_id=sub_id, actor=actor[0], channel=actor[1], **body.model_dump())
    return contracts.serialize_draw(d)


@v1.get("/draws", tags=["subcontracts"], dependencies=[need("subs.view")])
def get_draws(db: DB, cid: CID, job_id: Optional[int] = None, subcontract_id: Optional[int] = None,
              status: Optional[Literal["pending", "approved", "paid", "flagged"]] = None):
    return contracts.list_draws(db, cid, job_id, subcontract_id, status)


@v1.post("/draws/{draw_id}/status", tags=["subcontracts"], dependencies=[need("draws.approve")])
@v1.patch("/draws/{draw_id}/status", tags=["subcontracts"], operation_id="patch_draw_status",
          dependencies=[need("draws.approve")])
def set_draw_status(draw_id: int, body: DrawStatus, db: DB, cid: CID, p: P, actor: ACTOR):
    who = actor[0] if p.kind == "user" else (body.reviewed_by or actor[0])
    # Phase 18: compliance payment hold (expired docs always; missing docs / lien waiver when enforced). 409 unless an
    # Owner passes override_hold=True (audited); non-owner override -> 403.
    from ..services import compliance as _comp
    try:
        overridden = _comp.guard_draw_status(db, cid, draw_id, body.status, p.role, body.override_hold,
                                             body.override_reason, who, actor[1])
    except _comp.ComplianceHold as hold:
        raise HTTPException(409, detail=hold.detail)
    out = contracts.serialize_draw(contracts.set_draw_status(db, cid, draw_id, body.status, who, body.note, actor[1]))
    if overridden:
        out["compliance_override"] = {"hold_reasons": overridden["hold_reasons"], "override_reason": body.override_reason}
    return out


# ----------------------------------------------------------------------------- exports
def _download(content: str, filename: str, media: str) -> Response:
    return Response(content, media_type=media, headers={"Content-Disposition": f'attachment; filename="{filename}"'})


def _slug(s: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in s).strip("-")


@v1.get("/exports/jobtread/{job_id}", tags=["exports"], dependencies=[need("exports")])
def export_jobtread(job_id: int, db: DB, cid: CID, format: Literal["csv", "json"] = "csv",
                    include_pending: bool = False, download: bool = True):
    report = jobtread.build_report(db, cid, job_id, include_pending)
    name = f"jobtread-budget-actual-{_slug(report['job']['job_number'])}"
    if format == "json":
        return report if not download else JSONResponse(report, headers={
            "Content-Disposition": f'attachment; filename="{name}.json"'})
    return _download(jobtread.report_to_csv(report), f"{name}.csv", "text/csv")


# ----------------------------------------------------------------------------- Phase 9: JobTread read-only sync
def _jobtread_call(fn):
    try:
        return fn()
    except jobtread.JobTreadNotConfigured as exc:
        raise HTTPException(409, str(exc))
    except jobtread.JobTreadError as exc:
        raise HTTPException(502, str(exc))


@v1.get("/integrations/jobtread/status", tags=["integrations"], dependencies=[need("integrations.manage", "exports")],
        summary="JobTread connection status (never returns the grant key)")
def jobtread_status(db: DB, cid: CID):
    return jobtread_sync.status(db, cid)


@v1.post("/integrations/jobtread/preview", tags=["integrations"], dependencies=[need("integrations.manage")],
         summary="Read JobTread and show exactly what a sync would import (nothing is saved)")
def jobtread_preview(cid: CID, body: Optional[JobTreadSyncRequest] = None):
    body = body or JobTreadSyncRequest()
    return _jobtread_call(lambda: jobtread_sync.preview(SessionLocal, cid, body.skip_test_records))


@v1.post("/integrations/jobtread/sync", tags=["integrations"], dependencies=[need("integrations.manage")],
         summary="Idempotent read-only import: JobTread jobs, vendors/customers, budgets, approved vendor bills")
def jobtread_sync_now(db: DB, cid: CID, actor: ACTOR, body: Optional[JobTreadSyncRequest] = None):
    body = body or JobTreadSyncRequest()
    return _jobtread_call(lambda: jobtread_sync.sync(db, cid, body.skip_test_records, actor[0], actor[1],
                                                     sync_team=body.sync_team))



@v1.post("/integrations/jobtread/files/download", tags=["integrations"], dependencies=[need("integrations.manage")],
         summary="Download the next batch of JobTread files into the database (photos -> job photos, PDFs -> bills / invoices)")
def jobtread_files_download(db: DB, cid: CID, limit: int = Query(15, ge=1, le=50), retry_errors: bool = False):
    from ..integrations.jobtread import JobTreadClient
    return _jobtread_call(lambda: jobtread_extras.download_files(db, cid, JobTreadClient(), limit, retry_errors))


@v1.get("/jobtread-files", tags=["integrations"], dependencies=[need("accounting.manage")],
        summary="Documents imported from JobTread (bill / invoice PDFs, spreadsheets, photos) - metadata only")
def list_jobtread_files(db: DB, cid: CID, job_id: Optional[int] = None, receipt_id: Optional[int] = None,
                        invoice_id: Optional[int] = None):
    from sqlalchemy.orm import defer as _defer
    q = select(m.StoredFile).options(_defer(m.StoredFile.file_bytes)).where(m.StoredFile.company_id == cid)
    if job_id is not None:
        q = q.where(m.StoredFile.job_id == job_id)
    if invoice_id is not None:
        q = q.where(m.StoredFile.invoice_id == invoice_id)
    if receipt_id is not None:
        r = db.get(m.Receipt, receipt_id)
        if r is None or r.company_id != cid:
            raise HTTPException(404, "Receipt not found")
        q = q.where(m.StoredFile.linked_external_id == (r.jobtread_document_id or "-"))
    return [jobtread_extras.stored_file_json(sf) for sf in db.scalars(q.order_by(m.StoredFile.id))]


def _stored_file_response(sf):
    safe = "".join(ch for ch in (sf.name or "file") if ch.isalnum() or ch in " ._-")[:120] or "file"
    if "." not in safe and sf.mime == "application/pdf":
        safe += ".pdf"
    return Response(content=sf.file_bytes, media_type=sf.mime or "application/octet-stream",
                    headers={"Content-Disposition": f'inline; filename="{safe}"', "X-Content-Type-Options": "nosniff"})


@v1.get("/jobtread-files/{file_id}/download", tags=["integrations"], dependencies=[need("accounting.manage")])
def download_jobtread_file(file_id: int, db: DB, cid: CID):
    sf = db.get(m.StoredFile, file_id)
    if sf is None or sf.company_id != cid:
        raise HTTPException(404, "File not found")
    if sf.file_bytes is None:
        raise HTTPException(404, "This file has not been downloaded from JobTread yet" if sf.status in ("pending", "error")
                            else "Open this file from the job photos")
    return _stored_file_response(sf)


@v1.get("/jobtread-payments", tags=["integrations"], dependencies=[need("accounting.manage")],
        summary="Payments recorded in JobTread and the bills / invoices they paid (reference only, never sent to QBO)")
def list_jobtread_payments(db: DB, cid: CID, job_id: Optional[int] = None):
    q = select(m.ExternalPayment).where(m.ExternalPayment.company_id == cid)
    if job_id is not None:
        q = q.where(m.ExternalPayment.job_id == job_id)
    return [{"id": p.id, "job_id": p.job_id, "type": p.payment_type, "amount": float(p.amount or 0),
             "paid_date": p.paid_date.isoformat() if p.paid_date else None, "account_name": p.account_name,
             "account_type": p.account_type, "description": p.description, "applications": p.applications or []}
            for p in db.scalars(q.order_by(m.ExternalPayment.paid_date, m.ExternalPayment.id))]


@v1.post("/admin/purge-sample-data", tags=["integrations"], dependencies=[need("integrations.manage")],
         summary="Remove the starter SAMPLE-... jobs and every row that hangs off them (dry run unless dry_run=false)")
def purge_sample_data(db: DB, cid: CID, actor: ACTOR, dry_run: bool = True):
    res = sample_cleanup.purge(db, cid, dry_run=dry_run)
    if not dry_run and res["jobs"]:
        ops.audit(db, cid, "sample.purge", "company", cid, actor[0], actor[1],
                  {"jobs": [j["job_number"] for j in res["jobs"]], "deleted": res["deleted"]})
    return res


# ----------------------------------------------------------------------------- Phase 13: two-way QuickBooks Online sync
def _qbo_call(fn):
    try:
        return fn()
    except qbo_client.QboNotConfigured as exc:
        raise HTTPException(409, str(exc))
    except qbo_client.QboAuthError as exc:
        raise HTTPException(409, str(exc))
    except qbo_client.QboError as exc:
        raise HTTPException(502, str(exc))


QBO_PERM = need("quickbooks.manage")


@v1.get("/integrations/quickbooks/status", tags=["integrations"], dependencies=[QBO_PERM],
        summary="QuickBooks Online connection, settings, account mappings and pulled Chart of Accounts (never tokens)")
def qbo_status(db: DB, cid: CID):
    return qbo_sync.status(db, cid)


@v1.get("/integrations/quickbooks/connect", tags=["integrations"], dependencies=[QBO_PERM],
        summary="Start the Intuit OAuth 2.0 sign-in (returns the authorize URL; ?redirect=true sends a 302)")
def qbo_connect(request: Request, p: P, cid: CID, redirect: bool = False):
    cfg = qbo_client.config()
    if not cfg.configured:
        raise HTTPException(409, "QuickBooks Online is not configured: set QBO_CLIENT_ID and QBO_CLIENT_SECRET on the server")
    redirect_uri = cfg.redirect_for(_public_base(request))
    url = _qbo_call(lambda: qbo_client.authorize_url(cfg, qbo_client.make_state(cid, p.user_id), redirect_uri))
    if redirect:
        return RedirectResponse(url, status_code=302)
    return {"authorize_url": url, "redirect_uri": redirect_uri, "environment": cfg.environment}


@v1.get("/integrations/quickbooks/callback", tags=["integrations"], dependencies=[QBO_PERM], include_in_schema=False)
def qbo_callback(request: Request, db: DB, cid: CID, p: P, actor: ACTOR, code: Optional[str] = None,
                 state: Optional[str] = None, realmId: Optional[str] = None, error: Optional[str] = None):
    from urllib.parse import quote
    back = lambda status, msg="": RedirectResponse(f"/?qbo={status}" + (f"&reason={quote(msg[:200])}" if msg else "") + "#setup",
                                                   status_code=302)
    if error:
        return back("error", f"QuickBooks sign-in was cancelled ({error})")
    if not code or not state or not realmId:
        return back("error", "QuickBooks did not send back a code / company id")
    cfg = qbo_client.config()
    try:
        qbo_client.verify_state(state, cid, p.user_id)
        cfg.require()
        tokens = qbo_client.exchange_code(cfg, code, cfg.redirect_for(_public_base(request)))
        api = qbo_client.QboApi(realmId, tokens["access_token"], tokens["refresh_token"], tokens["expires_at"],
                                cfg.environment, cfg)
        try:
            name = api.company_info().get("CompanyName") or ""
        except qbo_client.QboError:
            name = ""
        conn = qbo_sync.save_connection(db, cid, realmId, tokens, name, cfg.environment, actor[0], actor[1])
        api.on_tokens = lambda tok: None
        try:                                                    # pull Chart of Accounts etc. right away (fail-open)
            qbo_sync.pull(db, cid, api, conn)
        except qbo_client.QboError as exc:
            conn.last_error = str(exc)
        db.commit()
    except qbo_client.QboError as exc:
        db.rollback()
        return back("error", str(exc))
    return back("connected")


@v1.post("/integrations/quickbooks/disconnect", tags=["integrations"], dependencies=[QBO_PERM],
         summary="Disconnect QuickBooks Online (revokes the token at Intuit; sync history is kept)")
def qbo_disconnect(db: DB, cid: CID, actor: ACTOR):
    return qbo_sync.disconnect(db, cid, actor[0], actor[1])


@v1.patch("/integrations/quickbooks/settings", tags=["integrations"], dependencies=[QBO_PERM],
          summary="Auto-sync on approval, Skip JobTread-imported bills, and QBO account mappings")
def qbo_settings(body: QboSettingsUpdate, db: DB, cid: CID, actor: ACTOR):
    return qbo_sync.update_settings(db, cid, body.auto_sync, body.skip_jobtread_bills, body.account_mappings,
                                    actor[0], actor[1])


@v1.post("/integrations/quickbooks/preview", tags=["integrations"], dependencies=[QBO_PERM],
         summary="What a sync would push to QuickBooks (nothing is sent; JobTread bills shown as skipped)")
def qbo_preview(db: DB, cid: CID):
    return qbo_sync.preview(db, cid)


@v1.post("/integrations/quickbooks/sync", tags=["integrations"], dependencies=[QBO_PERM],
         summary="Two-way sync now: pull accounts / vendors / customers / paid status, push approved items (idempotent)")
def qbo_sync_now(db: DB, cid: CID, actor: ACTOR):
    try:
        return _qbo_call(lambda: qbo_sync.sync(db, cid, actor[0], actor[1]))
    except HTTPException:
        db.commit()                                             # keep last_error / partial links for the log
        raise


@v1.get("/integrations/quickbooks/logs", tags=["integrations"], dependencies=[QBO_PERM],
        summary="Recent QuickBooks sync activity and errors")
def qbo_logs(db: DB, cid: CID, limit: int = Query(100, ge=1, le=500),
             status: Optional[Literal["synced", "skipped_jobtread", "error"]] = None):
    return qbo_sync.logs(db, cid, limit, status)


@v1.get("/exports/quickbooks/{job_id}", tags=["exports"], dependencies=[need("exports")])
def export_quickbooks(job_id: int, db: DB, cid: CID, kind: Literal["expenses", "timesheets", "sub_draws"] = "expenses",
                      include_pending: bool = False):
    job = ops.get_job(db, cid, job_id)
    fn = {"expenses": quickbooks.expenses_csv, "timesheets": quickbooks.timesheets_csv,
          "sub_draws": quickbooks.sub_draws_csv}[kind]
    return _download(fn(db, cid, job_id, include_pending), f"quickbooks-{kind}-{_slug(job.job_number)}.csv", "text/csv")


@v1.get("/audit-log", tags=["system"], dependencies=[need("audit.view")])
def get_audit_log(db: DB, cid: CID, limit: int = 100):
    return ops.list_audit_log(db, cid, limit)


# ----------------------------------------------------------------------------- Ask AI (Phase 4)
@v1.get("/ai/providers", tags=["ai"], summary="Ask AI: which providers have a key, and what this login's role may do")
def ai_providers(p: P):
    return {"providers": ai_assistant.provider_list(), "role": p.role, "role_summary": ai_assistant.role_summary(p),
            "allowed_tools": ai_assistant.tools_for(p)}


@v1.post("/ai/chat", tags=["ai"], summary="Ask AI: chat with Grok using only your role's tools")
def ai_chat(body: AiChatRequest, p: P, db: DB):
    return ai_assistant.chat(db, p, body.provider, [x.model_dump() for x in body.messages], body.job_id, lang=body.lang,
                             attachment=body.attachment.model_dump() if body.attachment else None)


@v1.post("/ai/confirm", tags=["ai"], summary="Ask AI: confirm (approve=true) or cancel a proposed approval")
def ai_confirm(body: AiConfirmRequest, p: P, db: DB):
    return ai_assistant.confirm_action(db, p, body.action_id, body.approve, lang=body.lang)


@v1.get("/ai/activity", tags=["ai"], dependencies=[need("audit.view")],
        summary="v8.28.0: Assistant activity - every Ask AI action (who, when, what they asked, the tool, summary, record ids)")
def ai_activity(db: DB, cid: CID, user_id: Optional[int] = None, kind: Optional[str] = None,
                limit: int = Query(200, ge=1, le=1000), before_id: Optional[int] = None):
    return ai_assistant.activity(db, cid, user_id, kind, limit, before_id)


# ----------------------------------------------------------------------------- Phase 34 (v8.18.0): AI receipt / bill reader
from ..services import ai_books  # noqa: E402
from starlette.concurrency import run_in_threadpool  # noqa: E402

_AIDOC = need("receipts.submit")


@v1.get("/ai/documents", tags=["ai"], dependencies=[_AIDOC],
        summary="AI review list: receipts / bills read by the AI and waiting for a person (status=review|posted|discarded|all)")
def ai_documents(p: P, db: DB, status: str = "review"):
    return ai_books.list_docs(db, p, status)


@v1.post("/ai/documents", tags=["ai"], dependencies=[_AIDOC],
         summary="Read receipts / vendor bills (photos, PDFs, saved .eml emails; up to 10) onto the review list. Posts nothing.")
async def ai_documents_read(p: P, db: DB, files: Annotated[list[UploadFile], File()],
                            provider: Annotated[Optional[str], Form()] = None):
    items = [(f.filename or "file", f.content_type or "", await f.read()) for f in files]
    return await run_in_threadpool(ai_books.read_documents, db, p, items, provider)


@v1.patch("/ai/documents/{doc_id}", tags=["ai"], dependencies=[_AIDOC], summary="Edit a review row (vendor, job, CSI, GL, amounts...)")
def ai_documents_edit(doc_id: int, body: dict, p: P, db: DB):
    return ai_books.update_doc(db, p, doc_id, body or {})


@v1.post("/ai/documents/post", tags=["ai"], dependencies=[_AIDOC],
         summary="Approve review rows: each becomes a receipt or AP bill (approved at once when the login may approve receipts)")
def ai_documents_post(body: dict, p: P, db: DB):
    return ai_books.post_documents(db, p, [int(i) for i in (body or {}).get("ids") or []])


@v1.post("/ai/documents/{doc_id}/discard", tags=["ai"], dependencies=[_AIDOC], summary="Take a row off the review list (nothing posts)")
def ai_documents_discard(doc_id: int, p: P, db: DB):
    return ai_books.discard_doc(db, p, doc_id)


@v1.get("/ai/documents/{doc_id}/file", tags=["ai"], dependencies=[_AIDOC], summary="The original photo / PDF / email of a review row")
def ai_documents_file(doc_id: int, p: P, db: DB):
    d = ai_books.get_doc(db, p, doc_id)
    mime = "text/plain; charset=utf-8" if d.mime == "text/plain" else (d.mime or "application/octet-stream")
    return Response(d.file_bytes or b"", media_type=mime, headers={"Cache-Control": "no-store",
                    "Content-Disposition": f'inline; filename="{(d.file_name or "document").replace(chr(34), "")}"'})


# ----------------------------------------------------------------------------- Phase 35 (v8.19.0): Rendering tab
_RVIEW, _RMAKE = need("renders.view"), need("renders.create")


@v1.get("/renders/options", tags=["renderings"], dependencies=[_RVIEW],
        summary="Rendering tab: is the render service connected, scene types and every option it accepts (from its presets)")
def renders_options():
    return rendering.options()


@v1.get("/paint-colors", tags=["renderings"], dependencies=[_RVIEW],
        summary="v8.67.0: paint brand color lookup (Sherwin-Williams, Benjamin Moore, Behr) from the app's static color list")
def paint_colors_search(q: str = "", brand: Optional[str] = None, limit: int = 20):
    from ..services import paint_colors as pc
    q = (q or "")[:80]
    hit = pc.lookup(q) if q.strip() else None
    return {"ok": True, "query": q, "results": pc.search(q, brand, max(1, min(int(limit or 20), 50))) if q.strip() else [],
            "match": hit, "counts": pc.counts(), "brands": pc.BRANDS, "note": pc.NOTE}


@v1.post("/paint-compare/plan", tags=["renderings"], dependencies=[_RVIEW],
         summary="v8.68.0: Compare paint colors - what a comparison would make (colors x times of day) and whether it fits the draft limit; changes nothing")
def paint_compare_plan(body: dict, p: P, db: DB):
    from ..services import paint_compare as pcm
    b = body or {}
    return pcm.plan(db, p, job_id=b.get("job_id"), scene_type=str(b.get("scene_type") or ""), colors=b.get("colors"),
                    times=b.get("times"), front_faces=b.get("front_faces"))


@v1.post("/paint-compare", tags=["renderings"], dependencies=[_RMAKE],
         summary="v8.68.0: Compare paint colors - queue the same view as drafts in 2-3 paint colors at morning, noon and sunset")
def paint_compare_start(body: dict, p: P, db: DB, actor: ACTOR):
    from ..services import paint_compare as pcm
    b = body or {}
    return pcm.start(db, p, actor[0], actor[1], job_id=b.get("job_id"), scene_type=str(b.get("scene_type") or ""),
                     colors=b.get("colors"), times=b.get("times"), front_faces=b.get("front_faces"),
                     options=b.get("options") if isinstance(b.get("options"), dict) else {}, note=b.get("note"))


@v1.get("/paint-compare/{group}", tags=["renderings"], dependencies=[_RVIEW],
        summary="v8.68.0: a color comparison as a grid (rows = colors, columns = times of day), with each draft's status")
def paint_compare_get(group: str, p: P, db: DB):
    from ..services import paint_compare as pcm
    return pcm.grid(db, p, group[:40])


@v1.get("/paint-compare/{group}/grid.png", tags=["renderings"], dependencies=[_RVIEW],
        summary="v8.68.0: the whole color comparison as one labeled picture (PNG); ?download=1 to save it")
def paint_compare_png(group: str, p: P, db: DB, download: int = 0):
    from ..services import paint_compare as pcm
    data = pcm.grid_png(db, p, group[:40])
    hdr = {"Content-Disposition": f'attachment; filename="color-comparison-{group[:12]}.png"'} if download else {}
    return Response(content=data, media_type="image/png", headers=hdr)


@v1.get("/renders", tags=["renderings"], dependencies=[_RVIEW], summary="A job's renderings (drafts and finals), newest first")
def renders_list(p: P, db: DB, job_id: Optional[int] = None):
    return rendering.list_renders(db, p, job_id)


@v1.get("/renders/activity", tags=["renderings"], dependencies=[_RVIEW], summary="Render log: who rendered what and when")
def renders_activity(p: P, db: DB, job_id: Optional[int] = None):
    return rendering.activity(db, p, job_id)


@v1.post("/renders/draft", tags=["renderings"], dependencies=[_RMAKE],
         summary="Make Draft: fast low-resolution rendering for a job (job_id, scene_type, options, note)")
def renders_draft(body: dict, p: P, db: DB, actor: ACTOR):
    b = body or {}
    return rendering.start_draft(db, p, actor[0], actor[1], job_id=b.get("job_id"), scene_type=str(b.get("scene_type") or ""),
                                 options=b.get("options") or {}, note=b.get("note"))


@v1.post("/renders/{render_id}/approve", tags=["renderings"], dependencies=[_RMAKE],
         summary="Approve & make Final: 1920x1080 final from a FINISHED draft, once, with the draft's options")
def renders_approve(render_id: int, p: P, db: DB, actor: ACTOR):
    return rendering.approve_final(db, p, actor[0], render_id, actor[1])


# ----------------------------------------------------------------------------- v8.25.0 (Layer 2): read a sketch / photo / plan page
from ..services import custom_renders as custom_svc  # noqa: E402
from ..services import render_reference  # noqa: E402


@v1.post("/renders/reference", tags=["renderings"], dependencies=[_RMAKE],
         summary="Read sketches / photos / PDF plan pages (up to 4) and / or written instructions into rendering fields. Saves the "
                 "pictures to the job's photos and returns what was read, what was guessed and a summary to confirm. Renders nothing.")
async def renders_reference(p: P, db: DB, actor: ACTOR, job_id: Annotated[int, Form()],
                            files: Annotated[Optional[list[UploadFile]], File()] = None,
                            instructions: Annotated[Optional[str], Form()] = None, provider: Annotated[Optional[str], Form()] = None,
                            scene_type: Annotated[Optional[str], Form()] = None, lang: Annotated[Optional[str], Form()] = None,
                            suggest_colors: Annotated[Optional[str], Form()] = None):
    items = []
    for f in files or []:
        data = await f.read(render_reference.MAX_PDF_BYTES + 1)
        if data:
            items.append((f.filename or "picture", data))
    return await run_in_threadpool(render_reference.read_reference, db, p, actor[0], job_id=job_id, files=items,
                                   instructions=instructions or "", provider=provider, scene_type=scene_type or None,
                                   lang="es" if (lang or "").startswith("es") else "en",
                                   suggest_colors=(suggest_colors or "").lower() in ("1", "true", "yes"))


# ----------------------------------------------------------------------------- v8.26.1 (Layer 3): custom render requests
def _owner_only(p: P) -> Principal:
    if p.role != "owner":
        raise HTTPException(403, "Only an owner can deliver a custom rendering")
    return p


@v1.get("/custom-renders", tags=["renderings"], dependencies=[_RVIEW],
        summary="Custom render requests (things the render service can't build), newest first. status=open (requested + "
                "in_progress) | requested | in_progress | delivered | cancelled | all. Chief of Staff polls ?status=open.")
def custom_renders_list(p: P, db: DB, status: Optional[str] = None, job_id: Optional[int] = None):
    return custom_svc.list_requests(db, p, status, job_id)


@v1.post("/custom-renders", tags=["renderings"], dependencies=[_RMAKE], status_code=201,
         summary="Send a custom render request to Chief of Staff (job_id, title, view, scene_type, parameters, cannot_build, notes, "
                 "reference_photo_ids)")
def custom_renders_create(body: dict, p: P, db: DB, actor: ACTOR):
    b = body or {}
    out = custom_svc.create(db, p, actor[0], actor[1], job_id=b.get("job_id"), title=b.get("title") or "", view=b.get("view") or "",
                            scene_type=b.get("scene_type"), parameters=b.get("parameters"), cannot_build=b.get("cannot_build"),
                            notes=b.get("notes") or "", reference_photo_ids=b.get("reference_photo_ids"))
    db.commit()
    return out


@v1.get("/custom-renders/{request_id}", tags=["renderings"], dependencies=[_RVIEW], summary="One custom render request with its brief")
def custom_renders_get(request_id: int, p: P, db: DB):
    return custom_svc.get(db, p, request_id)


@v1.patch("/custom-renders/{request_id}", tags=["renderings"], dependencies=[_RMAKE],
          summary="Set status: in_progress, requested or cancelled (+ optional note)")
def custom_renders_status(request_id: int, body: dict, p: P, db: DB, actor: ACTOR):
    return custom_svc.set_status(db, p, actor[0], request_id, str((body or {}).get("status") or ""), (body or {}).get("note"))


@v1.post("/custom-renders/{request_id}/deliver", tags=["renderings"], dependencies=[_RMAKE],
         summary="OWNER ONLY: upload the finished render (multipart 'image', optional 'note'). Saved to the job's photos; the "
                 "request is marked delivered.")
async def custom_renders_deliver(request_id: int, p: P, db: DB, actor: ACTOR, image: Annotated[UploadFile, File()],
                                 note: Annotated[Optional[str], Form()] = None):
    _owner_only(p)
    data = await image.read(10 * 1024 * 1024 + 1)
    return custom_svc.deliver(db, p, actor[0], request_id, data, note)


@v1.get("/renders/{render_id}", tags=["renderings"], dependencies=[_RVIEW], summary="One rendering (checks the service while it runs)")
def renders_get(render_id: int, p: P, db: DB):
    return rendering.get_render(db, p, render_id)


@v1.post("/renders/{render_id}/revise", tags=["renderings"], dependencies=[_RMAKE],
         summary="Revise a draft: the typed changes (+ an optional marked-up picture) are read by the app's AI against the draft's "
                 "settings and a NEW draft is started; the earlier draft stays in the list. Never starts a final.")
async def renders_revise(render_id: int, p: P, db: DB, actor: ACTOR, changes: Annotated[Optional[str], Form()] = None,
                         files: Annotated[Optional[list[UploadFile]], File()] = None, provider: Annotated[Optional[str], Form()] = None,
                         lang: Annotated[Optional[str], Form()] = None):
    items = []
    for f in files or []:
        data = await f.read(render_reference.MAX_PDF_BYTES + 1)
        if data:
            items.append((f.filename or "picture", data))
    from ..services import tester_feedback as _tf
    try:
        res = await run_in_threadpool(render_reference.revise_draft, db, p, actor[0], render_id, changes=changes or "", files=items,
                                      provider=provider, lang="es" if (lang or "").startswith("es") else "en", channel=actor[1])
    except ops.ValidationError as e:
        db.rollback()
        _tf.log_edit(db, p, instruction=changes or "(marked-up picture)", source="revise", before_render_id=render_id,
                     interpreted=str(e), outcome="not_possible", could_not=True, could_not_detail=str(e)[:4000])
        db.commit()
        raise
    cannot = res.get("cannot_build") or []
    _tf.log_edit(db, p, instruction=(changes or "") + (" (with marked-up picture)" if items else ""), source="revise",
                 before_render_id=render_id, after_render_id=(res.get("render") or {}).get("id"),
                 interpreted="; ".join(res.get("changed") or []), outcome="kept", could_not=bool(cannot),
                 could_not_detail=("Can't build: " + "; ".join(cannot)) if cannot else None)
    db.commit()
    return res


@v1.post("/renders/{render_id}/edit-preview", tags=["renderings"], dependencies=[_RMAKE],
         summary="v8.29.1: plain-language changes to a draft -> a plain summary + a Confirm card (POST /v1/ai/confirm makes the new draft)")
def renders_edit_preview(render_id: int, body: dict, p: P, db: DB):
    from ..services import ai_assistant as _ai
    text = str((body or {}).get("changes") or "").strip()
    lang = "es" if str((body or {}).get("lang") or "").startswith("es") else "en"
    _ai.CUR_LANG.set(lang)
    _ai.CUR_PROMPT.set(text[:4000])
    try:
        out = _ai.run_tool(db, p, "grok", "revise_render", {"render_id": render_id, "changes": text, "lang": lang})
    except ops.ValidationError as e:
        db.rollback()
        _ai.log_action(db, p, "revise_render", "failed", str(e)[:2000], {"render_id": render_id})
        from ..services import tester_feedback as _tf
        _tf.log_edit(db, p, instruction=text, source="edit_preview", before_render_id=render_id, interpreted=str(e),
                     outcome="not_possible", could_not=True, could_not_detail=str(e)[:4000])
        db.commit()
        return {"ok": False, "message": str(e)}
    db.commit()
    pend = out.get("pending") or {}
    from ..services import tester_feedback as _tf
    prm = (db.get(m.AiPendingAction, pend.get("action_id")).params or {}) if pend.get("action_id") else {}
    _tf.log_edit(db, p, instruction=text, source="edit_preview", action_id=pend.get("action_id"), before_render_id=render_id,
                 interpreted="\n".join(["Changes:"] + ["- " + x for x in (prm.get("edits") or [])]) if prm.get("edits")
                 else (pend.get("detail") or pend.get("summary") or ""),
                 could_not=any(w in (pend.get("detail") or "") for w in ("Not done in this draft", "No se puede en este borrador")),
                 could_not_detail=(pend.get("detail") if any(w in (pend.get("detail") or "") for w in ("Not done in this draft", "No se puede en este borrador")) else None))
    db.commit()
    return {"ok": True, **out}


@v1.post("/renders/{render_id}/restore-preview", tags=["renderings"], dependencies=[_RMAKE],
         summary="v8.29.1: go back to an earlier draft - a Confirm card (nothing is deleted or re-rendered)")
def renders_restore_preview(render_id: int, p: P, db: DB, lang: Optional[str] = None):
    from ..services import ai_assistant as _ai
    _ai.CUR_LANG.set("es" if str(lang or "").startswith("es") else "en")
    _ai.CUR_PROMPT.set(f"Go back to draft #{render_id} (Rendering tab)")
    out = _ai.run_tool(db, p, "grok", "restore_render_draft", {"render_id": render_id})
    db.commit()
    return {"ok": True, **out}


def _edit_row(db, p, action_id: str):
    row = db.get(m.AiPendingAction, str(action_id or ""))
    if row is None or row.company_id != p.company_id or row.user_id != p.user_id or row.tool != "revise_render":
        raise ops.NotFoundError("That change preview was not found for your login")
    return row


@v1.post("/render-edits/{action_id}/picture", tags=["renderings"], dependencies=[_RMAKE],
         summary="v8.29.1: a quick low-sample picture (640x360) of a change preview before Confirm (not saved as a draft)")
def render_edit_picture(action_id: str, p: P, db: DB):
    from ..services import ai_assistant as _ai
    row = _edit_row(db, p, action_id)
    if row.status != "pending":
        raise ops.ConflictError(f"That change preview was already {row.status}")
    prm = dict(row.params or {})
    from ..services import tester_feedback as _tf
    _tf.check_cap(db, p)                                   # v8.30.0 monthly tester cap
    res = rendering.preview_submit(prm["scene_type"], prm["_spec"])
    _tf.record_usage(db, p, "preview")
    prm["_preview_sid"] = res["service_job_id"]
    row.params = prm
    _ai.log_action(db, p, "revise_render", "read", f"quick preview picture for draft #{prm.get('render_id')}", {"render_id": prm.get("render_id")}, row.id)
    db.commit()
    return {"ok": True, "status": res["status"]}


@v1.get("/render-edits/{action_id}/picture", tags=["renderings"], dependencies=[_RMAKE],
        summary="v8.29.1: the quick preview picture's status, or the PNG once it is ready (?image=1)")
def render_edit_picture_get(action_id: str, p: P, db: DB, image: int = 0):
    row = _edit_row(db, p, action_id)
    sid = (row.params or {}).get("_preview_sid")
    if not sid:
        raise ops.NotFoundError("No quick preview picture was asked for")
    st = rendering.preview_status(sid)
    if image and st["status"] == "succeeded":
        data, mime = rendering.preview_image(sid)
        return Response(content=data, media_type=mime, headers={"Cache-Control": "private, max-age=600"})
    return {"status": st["status"], "error": st.get("error"),
            "image_url": f"/v1/render-edits/{action_id}/picture?image=1" if st["status"] == "succeeded" else None}


@v1.delete("/renders/{render_id}", tags=["renderings"], dependencies=[_RMAKE],
           summary="Discard an unwanted draft (removes it from the job's list). A draft that has a final is kept; a final is only "
                   "deleted with ?confirm_final=true (its copy in Job Photos stays).")
def renders_discard(render_id: int, p: P, db: DB, actor: ACTOR, confirm_final: bool = False):
    return rendering.discard(db, p, actor[0], render_id, actor[1], confirm_final)


@v1.get("/renders/{render_id}/image", tags=["renderings"], dependencies=[_RVIEW], summary="The rendered picture (PNG); ?download=1 to save it")
def renders_image(render_id: int, p: P, db: DB, download: bool = False):
    data, mime, name = rendering.image(db, p, render_id)
    return Response(data, media_type=mime, headers={"Cache-Control": "private, max-age=86400",
                    "Content-Disposition": f'{"attachment" if download else "inline"}; filename="{name}"'})


# ----------------------------------------------------------------------------- Phase 6: Team Chat (every role)
_CHAT = need("chat.use")


@v1.get("/chat/channels", tags=["chat"], dependencies=[_CHAT],
        summary="Team Chat: company, job and my direct-message channels (with unread counts) + people I can DM")
def chat_channels(db: DB, p: P):
    return chat_svc.list_channels(db, p)


@v1.get("/chat/unread", tags=["chat"], dependencies=[_CHAT], summary="Team Chat: total unread messages (for the tab badge)")
def chat_unread(db: DB, p: P):
    return {"unread_total": chat_svc.unread_total(db, p)}


@v1.post("/chat/dm", tags=["chat"], dependencies=[_CHAT], summary="Open (or get) my private 1:1 chat with another person")
def chat_open_dm(body: ChatDmRequest, db: DB, p: P):
    ch = chat_svc.open_dm(db, p, body.target_user_id)
    users = {u.id: u for u in db.scalars(select(m.UserAccount).where(m.UserAccount.company_id == p.company_id))}
    return chat_svc.serialize_channel(ch, p.user_id, 0, None, users)


@v1.get("/chat/channels/{channel_id}/messages", tags=["chat"], dependencies=[_CHAT],
        summary="Read a channel (oldest -> newest). after_id = only newer messages (polling). Marks it read.")
def chat_messages(channel_id: int, db: DB, p: P, after_id: Optional[int] = Query(None, ge=0),
                  limit: int = Query(100, ge=1, le=200)):
    return chat_svc.list_messages(db, p, channel_id, after_id, limit)


@v1.post("/chat/channels/{channel_id}/messages", status_code=201, tags=["chat"], dependencies=[_CHAT],
         summary="Post a message: JSON {body} or multipart (body + optional image file, max 5 MB)")
async def chat_post(channel_id: int, request: Request, db: DB, p: P):
    ctype = (request.headers.get("content-type") or "").lower()
    body, data, fname, ftype = "", None, None, None
    if ctype.startswith("multipart/form-data") or ctype.startswith("application/x-www-form-urlencoded"):
        form = await request.form()
        body = str(form.get("body") or "")
        up = form.get("file")
        if up is not None and not isinstance(up, str) and getattr(up, "filename", ""):
            data = await up.read(chat_svc.MAX_ATTACHMENT_BYTES + 1)
            fname, ftype = up.filename, up.content_type
    else:
        try:
            payload = ChatMessageCreate.model_validate(await request.json())
        except Exception as exc:
            raise HTTPException(422, "Send JSON like {\"body\": \"text\"} or a multipart form with body and file") from exc
        body = payload.body
    msg = chat_svc.post_message(db, p, channel_id, body, data, fname, ftype)
    return chat_svc.serialize_message(msg)


@v1.get("/chat/messages/{message_id}/attachment", tags=["chat"], dependencies=[_CHAT],
        summary="A chat photo (same access rules as its channel - DM photos are participants-only)")
def chat_attachment(message_id: int, db: DB, p: P):
    data, mime, name = chat_svc.get_attachment(db, p, message_id)
    return Response(content=data, media_type=mime, headers={
        "Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff",
        "Content-Disposition": 'inline; filename="' + name.replace('"', "") .encode("ascii", "ignore").decode() + '"'})


@v1.post("/chat/messages/{message_id}/translate", tags=["chat"], dependencies=[_CHAT],
         summary="Translate a message's text to English or Spanish (cached on the message; needs an AI key)")
def chat_translate(message_id: int, body: ChatTranslateRequest, db: DB, p: P):
    return chat_svc.translate_message(db, p, message_id, body.target_lang)


# ----------------------------------------------------------------------------- Phase 12: Job Photos
_PHOTO_UP = need("photos.upload")
_PHOTO_VIEW = need("photos.view")
_PHOTO_BODY_DOC = {"requestBody": {"content": {
    "application/json": {"schema": {"type": "object", "required": ["job_id", "photo_base64"], "properties": {
        "job_id": {"type": "integer"}, "photo_base64": {"type": "string", "description": "JPEG/PNG/WebP/GIF, max 10 MB, data-URL ok"},
        "photo_mime": {"type": "string"}, "category": {"type": "string", "enum": list(photo_svc.CATEGORIES), "default": "progress"},
        "caption": {"type": "string"}, "lat": {"type": "number"}, "lng": {"type": "number"}}}},
    "multipart/form-data": {"schema": {"type": "object", "required": ["job_id", "photo"], "properties": {
        "job_id": {"type": "integer"}, "photo": {"type": "string", "format": "binary"}, "category": {"type": "string"},
        "caption": {"type": "string"}, "lat": {"type": "number"}, "lng": {"type": "number"}}}}}, "required": True}}


@v1.post("/job-photos", status_code=201, tags=["photos"], dependencies=[_PHOTO_UP], openapi_extra=_PHOTO_BODY_DOC,
         summary="Send in a jobsite photo: JSON (job_id + photo_base64) or multipart (job_id + photo file). Max 10 MB.")
async def post_job_photo(request: Request, db: DB, p: P, actor: ACTOR):
    ctype = (request.headers.get("content-type") or "").lower()
    raw, data = None, {}
    if ctype.startswith("multipart/form-data") or ctype.startswith("application/x-www-form-urlencoded"):
        form = await request.form()
        for k, v in form.multi_items():
            if hasattr(v, "read"):
                if k == "photo":
                    raw = await v.read(photo_svc.MAX_PHOTO_BYTES + 1)
                continue
            data[k] = v
    else:
        try:
            data = await request.json() if (await request.body()) else {}
        except ValueError:
            raise HTTPException(422, "Send JSON or multipart/form-data")
        if not isinstance(data, dict):
            raise HTTPException(422, "Send a JSON object")
    if data.get("job_id") in (None, ""):
        raise HTTPException(422, "job_id is required")
    photo = photo_svc.decode_photo(raw=raw, b64=data.get("photo_base64"))
    return photo_svc.upload(db, p, actor[0], job_id=data.get("job_id"), photo=photo, category=data.get("category"),
                            caption=data.get("caption"), lat=data.get("lat"), lng=data.get("lng"))


@v1.get("/job-photos", tags=["photos"], dependencies=[_PHOTO_VIEW],
        summary="Job photo metadata (never bytes). Office roles: all company photos; field: only your own. Newest first.")
def get_job_photos(db: DB, p: P, job_id: Optional[int] = None, category: Optional[str] = None,
                   uploaded_by_user_id: Optional[int] = None, date_from: Optional[date] = None, date_to: Optional[date] = None,
                   limit: int = Query(100, ge=1, le=500)):
    return photo_svc.list_photos(db, p, job_id=job_id, category=category, uploaded_by_user_id=uploaded_by_user_id,
                                 date_from=date_from, date_to=date_to, limit=limit)


@v1.get("/job-photos/{photo_id}/image", tags=["photos"], dependencies=[_PHOTO_VIEW],
        summary="The photo itself (authenticated). Office: any company photo; field: only your own; subcontractors: 403.")
def get_job_photo_image(photo_id: int, db: DB, p: P):
    ph = photo_svc.get_photo(db, p, photo_id, with_bytes=True)
    return Response(ph.photo_bytes, media_type=ph.photo_mime, headers={"Cache-Control": "private, max-age=86400",
                                                                         "X-Content-Type-Options": "nosniff"})


@v1.delete("/job-photos/{photo_id}", tags=["photos"], dependencies=[_PHOTO_VIEW],
           summary="Delete a photo: owner, PM, or the person who sent it.")
def delete_job_photo(photo_id: int, db: DB, p: P, actor: ACTOR):
    photo_svc.delete(db, p, actor[0], photo_id)
    return {"deleted": True, "id": photo_id}


# ----------------------------------------------------------------------------- Phase 8: subcontractor portal
@v1.get("/subcontractors", tags=["subportal"], dependencies=[need("subs.view")],
        summary="Subcontractor logins and the jobs each one can see")
def get_subcontractors(db: DB, cid: CID):
    return subportal.list_subcontractors(db, cid)


@v1.post("/subcontractors/{user_id}/jobs", tags=["subportal"], dependencies=[need("subs.manage")],
         summary="Give a subcontractor login access to jobs")
def post_sub_jobs(user_id: int, body: SubJobAssign, db: DB, cid: CID, actor: ACTOR):
    added = subportal.assign_jobs(db, cid, user_id, body.job_ids, body.vendor_name, actor=actor[0])
    sub = next(s for s in subportal.list_subcontractors(db, cid) if s["user_id"] == user_id)
    return {**sub, "added_job_ids": added}


@v1.delete("/subcontractors/{user_id}/jobs/{job_id}", tags=["subportal"], dependencies=[need("subs.manage")],
           summary="Remove a subcontractor's access to a job")
def delete_sub_job(user_id: int, job_id: int, db: DB, cid: CID, actor: ACTOR):
    subportal.unassign_job(db, cid, user_id, job_id, actor=actor[0])
    return {"ok": True}


@v1.get("/jobs/{job_id}/sub-docs", tags=["subportal"], dependencies=[need("subs.view")],
        summary="Every COI / W-9 / invoice / photo subcontractors uploaded to this job")
def get_job_sub_docs(job_id: int, db: DB, cid: CID):
    return subportal.job_docs(db, cid, job_id)


@v1.get("/sub-docs/{doc_id}/file", tags=["subportal"],
        summary="Download a subcontractor document (the sub who uploaded it, or office roles with subs.view)")
def get_sub_doc_file(doc_id: int, db: DB, p: P, download: bool = False):
    d = subportal.get_doc_for(db, p, doc_id)
    name = d.file_name.replace('"', "").encode("ascii", "ignore").decode() or "document"
    return Response(content=bytes(d.file_bytes), media_type=d.file_mime, headers={
        "Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff",
        "Content-Disposition": ("attachment" if download else "inline") + f'; filename="{name}"'})


@v1.get("/subportal/jobs", tags=["subportal"], dependencies=[need("subportal.use")],
        summary="Subcontractor: my assigned jobs (no contract values, budgets or costs)")
def get_subportal_jobs(db: DB, p: P):
    return subportal.my_jobs(db, p)


@v1.get("/subportal/jobs/{job_id}/docs", tags=["subportal"], dependencies=[need("subportal.use")],
        summary="Subcontractor: my uploads on an assigned job")
def get_subportal_docs(job_id: int, db: DB, p: P):
    return subportal.my_docs(db, p, job_id)


@v1.post("/subportal/jobs/{job_id}/docs", status_code=201, tags=["subportal"], dependencies=[need("subportal.use")],
         summary="Subcontractor: upload a COI / W-9 / invoice / progress photo (PDF, JPEG, PNG, WebP; max 10 MB)")
async def post_subportal_doc(job_id: int, db: DB, p: P, doc_type: Annotated[str, Form()],
                             file: Annotated[UploadFile, File()], title: Annotated[str, Form()] = "",
                             notes: Annotated[str, Form()] = ""):
    subportal.require_assigned(db, p, job_id)                  # 403 before reading a big body for an unassigned job
    data = await file.read(subportal.MAX_DOC_BYTES + 1)
    d = subportal.upload_doc(db, p, job_id, doc_type=doc_type, title=title, notes=notes, file_bytes=data,
                             file_name=file.filename, content_type=file.content_type)
    return subportal.serialize_doc(d)


# ----------------------------------------------------------------------------- Phase 15 (v8.0.0): Accounting
from ..schemas import (CommitmentCreate, CommitmentUpdate, CostEntryCreate, CostEntryUpdate,  # noqa: E402
                       InvoiceCreate, InvoiceUpdate, SubcodeCreate, SubcodeUpdate)
from ..services import accounting as acct  # noqa: E402

ACCT = need("accounting.manage")
AP_VIEW, AP_ENTER = need("ap.view"), need("ap.enter")
AR_VIEW, AR_ENTER = need("ar.view"), need("ar.enter")
CostTypeQ = Optional[Literal["material", "labor", "subcontract", "equipment", "other"]]


@v1.get("/jobs/{job_id}/subcodes", tags=["accounting"], dependencies=[ACCT], summary="CSI sub-codes (line items) for a job")
def get_subcodes(job_id: int, db: DB, cid: CID, include_templates: bool = True):
    return acct.list_subcodes(db, cid, job_id, include_templates)


@v1.post("/jobs/{job_id}/subcodes", status_code=201, tags=["accounting"], dependencies=[ACCT])
def post_subcode(job_id: int, body: SubcodeCreate, db: DB, cid: CID, actor: ACTOR):
    data = body.model_dump()
    tmpl = data.pop("company_template", False)
    if tmpl:
        ops.get_job(db, cid, job_id)
    return acct.serialize_subcode(acct.create_subcode(db, cid, None if tmpl else job_id, data, *actor))


@v1.patch("/subcodes/{subcode_id}", tags=["accounting"], dependencies=[ACCT])
def patch_subcode(subcode_id: int, body: SubcodeUpdate, db: DB, cid: CID, actor: ACTOR):
    return acct.serialize_subcode(acct.update_subcode(db, cid, subcode_id, body.model_dump(exclude_unset=True), *actor))


@v1.delete("/subcodes/{subcode_id}", tags=["accounting"], dependencies=[ACCT])
def delete_subcode(subcode_id: int, db: DB, cid: CID, actor: ACTOR):
    return acct.delete_subcode(db, cid, subcode_id, *actor)


@v1.get("/jobs/{job_id}/commitments", tags=["accounting"], dependencies=[ACCT, AP_VIEW], summary="Purchase orders & subcontracts")
def get_commitments(job_id: int, db: DB, cid: CID, kind: Optional[Literal["po", "subcontract"]] = None,
                    status: Optional[Literal["draft", "open", "closed", "void"]] = None):
    return acct.list_commitments(db, cid, job_id, kind, status)


def _commitment_out(db, cid, c):
    sc = db.get(m.CostSubcode, c.subcode_id) if c.subcode_id else None
    from ..services import commit_cos
    return commit_cos.enrich(acct.serialize_commitment(c, sc), commit_cos.log_totals(db, cid, c.id))


@v1.post("/jobs/{job_id}/commitments", status_code=201, tags=["accounting"], dependencies=[ACCT, AP_ENTER])
def post_commitment(job_id: int, body: CommitmentCreate, db: DB, cid: CID, actor: ACTOR):
    return _commitment_out(db, cid, acct.create_commitment(db, cid, job_id, body.model_dump(exclude_unset=True), *actor))


@v1.patch("/commitments/{commitment_id}", tags=["accounting"], dependencies=[ACCT, AP_ENTER])
def patch_commitment(commitment_id: int, body: CommitmentUpdate, db: DB, cid: CID, actor: ACTOR):
    return _commitment_out(db, cid, acct.update_commitment(db, cid, commitment_id, body.model_dump(exclude_unset=True), *actor))


@v1.get("/commitments/{commitment_id}/pdf", tags=["accounting"], dependencies=[ACCT, AP_VIEW],
        summary="Printable purchase order or subcontract for the vendor / sub to sign")
def get_commitment_pdf(commitment_id: int, db: DB, cid: CID):
    from ..services import documents
    pdf, name = documents.commitment_pdf(db, cid, commitment_id)
    return Response(content=pdf, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{name}"',
                                                                        "Cache-Control": "no-store"})


# ----------------------------------------------------------------------------- v8.28.0: PO / commitment change-order log
class _PcoBody(_PinBase):
    amount: str
    description: str


class _PcoVoid(_PinBase):
    note: Optional[str] = None


@v1.get("/commitment-change-orders", tags=["accounting"], dependencies=[ACCT, AP_VIEW],
        summary="PO / commitment change orders (PCO-001...; pending / approved / void) for a job or one commitment")
def get_commitment_change_orders(db: DB, cid: CID, job_id: Optional[int] = None, commitment_id: Optional[int] = None,
                                 status: Optional[Literal["pending", "approved", "void"]] = None):
    from ..services import commit_cos
    return commit_cos.list_cos(db, cid, job_id, commitment_id, status)


@v1.post("/commitments/{commitment_id}/change-orders", status_code=201, tags=["accounting"], dependencies=[ACCT, AP_ENTER],
         summary="Add a change to a PO / commitment (pending until approved; a negative amount is a deduct)")
def post_commitment_change_order(commitment_id: int, body: _PcoBody, db: DB, cid: CID, actor: ACTOR):
    from ..services import commit_cos
    return commit_cos.serialize(commit_cos.create_co(db, cid, commitment_id, amount=body.amount, description=body.description,
                                                     actor=actor[0], channel=actor[1]))


@v1.post("/commitment-change-orders/{pco_id}/approve", tags=["accounting"], dependencies=[ACCT, need("change_orders.approve")],
         summary="Approve a PO change order: its amount is added to the commitment's approved changes (committed cost)")
def post_commitment_change_order_approve(pco_id: int, db: DB, cid: CID, actor: ACTOR):
    from ..services import commit_cos
    return commit_cos.serialize(commit_cos.approve_co(db, cid, pco_id, actor[0], actor[1]))


@v1.post("/commitment-change-orders/{pco_id}/void", tags=["accounting"], dependencies=[ACCT, need("change_orders.approve")],
         summary="Void a PO change order (an approved one is taken back out of committed cost; never deleted)")
def post_commitment_change_order_void(pco_id: int, body: _PcoVoid, db: DB, cid: CID, actor: ACTOR):
    from ..services import commit_cos
    return commit_cos.serialize(commit_cos.void_co(db, cid, pco_id, body.note, actor[0], actor[1]))


# ----------------------------------------------------------------------------- v8.28.0: budget alerts
_BUDGET_SEE = need("costing.full", "costing.budget")


@v1.get("/jobs/{job_id}/budget-alerts", tags=["job costing"], dependencies=[_BUDGET_SEE],
        summary="Cost codes at 90% or more of budget, counting actual cost + open commitments")
def get_job_budget_alerts(job_id: int, db: DB, cid: CID):
    from ..services import budget_alerts
    return budget_alerts.job_alerts(db, cid, job_id)


@v1.get("/budget-alerts", tags=["job costing"], dependencies=[_BUDGET_SEE],
        summary="Every job's cost codes at 90% / 100% of budget (actual + committed)")
def get_budget_alerts(db: DB, cid: CID, include_completed: bool = False):
    from ..services import budget_alerts
    return budget_alerts.company_alerts(db, cid, include_completed)


@v1.delete("/commitments/{commitment_id}", tags=["accounting"], dependencies=[ACCT, AP_ENTER])
def delete_commitment(commitment_id: int, db: DB, cid: CID, actor: ACTOR):
    return acct.delete_commitment(db, cid, commitment_id, *actor)


@v1.get("/jobs/{job_id}/invoices", tags=["accounting"], dependencies=[ACCT, AR_VIEW], summary="Customer progress billing (draws)")
def get_invoices(job_id: int, db: DB, cid: CID):
    return acct.list_invoices(db, cid, job_id)


@v1.post("/jobs/{job_id}/invoices", status_code=201, tags=["accounting"], dependencies=[ACCT, AR_ENTER])
def post_invoice(job_id: int, body: InvoiceCreate, db: DB, cid: CID, actor: ACTOR):
    return acct.invoice_json(db, acct.create_invoice(db, cid, job_id, body.model_dump(exclude_unset=True), *actor))


@v1.patch("/invoices/{invoice_id}", tags=["accounting"], dependencies=[ACCT, AR_ENTER])
def patch_invoice(invoice_id: int, body: InvoiceUpdate, db: DB, cid: CID, actor: ACTOR):
    return acct.invoice_json(db, acct.update_invoice(db, cid, invoice_id, body.model_dump(exclude_unset=True), *actor))


@v1.delete("/invoices/{invoice_id}", tags=["accounting"], dependencies=[ACCT, AR_ENTER])
def delete_invoice(invoice_id: int, db: DB, cid: CID, actor: ACTOR):
    return acct.delete_invoice(db, cid, invoice_id, *actor)


# Phase 16 (v8.1.0): Hobbs's own budget-takeoff / actual material lines under any CSI division or sub-code
@v1.get("/accounting/jobs/{job_id}/cost-entries", tags=["accounting"], dependencies=[ACCT],
        summary="Manual cost-code entries (budget takeoff + actual materials) for a job")
def get_cost_entries(job_id: int, db: DB, cid: CID, division_code: Optional[str] = None, sub_code_id: Optional[int] = None,
                     entry_kind: Optional[Literal["actual", "budget"]] = None, cost_type: CostTypeQ = None):
    return acct.list_cost_entries(db, cid, job_id, division_code, sub_code_id, entry_kind, cost_type)


@v1.post("/accounting/jobs/{job_id}/cost-entries", status_code=201, tags=["accounting"], dependencies=[ACCT],
         summary="Add a material / cost line (qty x unit cost) to a CSI division or sub-code")
def post_cost_entry(job_id: int, body: CostEntryCreate, db: DB, cid: CID, actor: ACTOR):
    return acct.entry_json(db, acct.create_cost_entry(db, cid, job_id, body.model_dump(exclude_unset=True), *actor))


@v1.patch("/accounting/cost-entries/{entry_id}", tags=["accounting"], dependencies=[ACCT])
def patch_cost_entry(entry_id: int, body: CostEntryUpdate, db: DB, cid: CID, actor: ACTOR):
    return acct.entry_json(db, acct.update_cost_entry(db, cid, entry_id, body.model_dump(exclude_unset=True), *actor))


@v1.delete("/accounting/cost-entries/{entry_id}", tags=["accounting"], dependencies=[ACCT])
def delete_cost_entry(entry_id: int, db: DB, cid: CID, actor: ACTOR):
    return acct.delete_cost_entry(db, cid, entry_id, *actor)


@v1.get("/jobs/{job_id}/accounting/ledger", tags=["accounting"], dependencies=[ACCT],
        summary="Unified job cost drill-down ledger by CSI division (every receipt, bill, pay app, labor entry, commitment, CO)")
def get_job_ledger(job_id: int, db: DB, cid: CID, csi_division: Optional[str] = None, cost_type: CostTypeQ = None,
                   source: Optional[str] = None, q: Optional[str] = Query(None, max_length=200)):
    return acct.job_ledger(db, cid, job_id, csi_division=csi_division, cost_type=cost_type, source=source, q=q)


@v1.get("/jobs/{job_id}/accounting/ledger.csv", tags=["accounting"], dependencies=[ACCT])
def get_job_ledger_csv(job_id: int, db: DB, cid: CID, csi_division: Optional[str] = None, cost_type: CostTypeQ = None,
                       source: Optional[str] = None, q: Optional[str] = Query(None, max_length=200)):
    job = ops.get_job(db, cid, job_id)
    content = acct.ledger_csv(db, cid, job_id, csi_division=csi_division, cost_type=cost_type, source=source, q=q)
    return _download(content, f"ledger-{_slug(job.job_number)}.csv", "text/csv")


@v1.get("/jobs/{job_id}/accounting/wip", tags=["accounting"], dependencies=[ACCT], summary="WIP / gross profit for one job")
def get_job_wip(job_id: int, db: DB, cid: CID):
    return acct.job_wip(db, cid, job_id)


@v1.get("/accounting/wip", tags=["accounting"], dependencies=[ACCT],
        summary="Company WIP: contract, earned revenue, billed, over / under billing, gross margin per active job")
def get_company_wip(db: DB, cid: CID, include_completed: bool = False):
    return acct.company_wip(db, cid, include_completed)


@v1.get("/accounting/wip.csv", tags=["accounting"], dependencies=[ACCT])
def get_company_wip_csv(db: DB, cid: CID, include_completed: bool = False):
    from datetime import date as _date
    return _download(acct.wip_csv(db, cid, include_completed), f"wip-{_date.today().isoformat()}.csv", "text/csv")


# Phase 17 (v8.2.0): Estimating & branded Calhoun & Co proposals (estimates.manage: owner, PM, superintendent, bookkeeper; v8.8.0 - top-level Estimating tab, no Accounting access needed)
from ..schemas import EstimateConvert, EstimateCreate, EstimateLineCreate, EstimateLineUpdate, EstimateUpdate  # noqa: E402
from ..services import estimating as est  # noqa: E402

EST = need("estimates.manage")
EstimateStatusQ = Optional[Literal["draft", "sent", "approved", "declined", "converted"]]


@v1.get("/estimates", tags=["estimating"], dependencies=[EST], summary="Estimates / bids with computed totals")
def get_estimates(db: DB, cid: CID, status: EstimateStatusQ = None, job_id: Optional[int] = None):
    return est.list_estimates(db, cid, status, job_id)


@v1.post("/estimates", status_code=201, tags=["estimating"], dependencies=[EST],
         summary="Create an estimate (optionally seed_from_job_id to import that job's budget / takeoff lines)")
def post_estimate(body: EstimateCreate, db: DB, cid: CID, actor: ACTOR):
    return est.estimate_json(db, est.create_estimate(db, cid, body.model_dump(exclude_unset=True), *actor))


@v1.get("/estimates/{estimate_id}", tags=["estimating"], dependencies=[EST],
        summary="Estimate detail: lines, CSI division summary and pricing breakdown")
def get_estimate(estimate_id: int, db: DB, cid: CID):
    return est.estimate_json(db, est.get_estimate(db, cid, estimate_id))


@v1.patch("/estimates/{estimate_id}", tags=["estimating"], dependencies=[EST])
def patch_estimate(estimate_id: int, body: EstimateUpdate, db: DB, cid: CID, actor: ACTOR):
    return est.estimate_json(db, est.update_estimate(db, cid, estimate_id, body.model_dump(exclude_unset=True), *actor))


@v1.delete("/estimates/{estimate_id}", tags=["estimating"], dependencies=[EST])
def delete_estimate(estimate_id: int, db: DB, cid: CID, actor: ACTOR):
    return est.delete_estimate(db, cid, estimate_id, *actor)


@v1.post("/estimates/{estimate_id}/lines", status_code=201, tags=["estimating"], dependencies=[EST],
         summary="Add a takeoff line (qty x unit cost, or lump sum line_cost)")
def post_estimate_line(estimate_id: int, body: EstimateLineCreate, db: DB, cid: CID, actor: ACTOR):
    return est.serialize_line(est.add_line(db, cid, estimate_id, body.model_dump(exclude_unset=True), *actor))


@v1.patch("/estimates/lines/{line_id}", tags=["estimating"], dependencies=[EST])
def patch_estimate_line(line_id: int, body: EstimateLineUpdate, db: DB, cid: CID, actor: ACTOR):
    return est.serialize_line(est.update_line(db, cid, line_id, body.model_dump(exclude_unset=True), *actor))


@v1.delete("/estimates/lines/{line_id}", tags=["estimating"], dependencies=[EST])
def delete_estimate_line(line_id: int, db: DB, cid: CID, actor: ACTOR):
    return est.delete_line(db, cid, line_id, *actor)


@v1.post("/estimates/{estimate_id}/import-job/{job_id}", tags=["estimating"], dependencies=[EST],
         summary="Import a job's budget lines and takeoff entries into this estimate")
def post_estimate_import(estimate_id: int, job_id: int, db: DB, cid: CID, actor: ACTOR):
    res = est.import_job_lines(db, cid, estimate_id, job_id, *actor)
    return {**res, "estimate": est.estimate_json(db, est.get_estimate(db, cid, estimate_id))}


@v1.post("/estimates/{estimate_id}/convert-to-job", tags=["estimating"], dependencies=[need("estimates.convert")],
         summary="Convert the estimate into a live job budget (new job, or the linked job)")
def post_estimate_convert(estimate_id: int, db: DB, cid: CID, actor: ACTOR, body: Optional[EstimateConvert] = None):
    return est.convert_to_job(db, cid, estimate_id, body.model_dump(exclude_unset=True) if body else {}, *actor)


@v1.get("/estimates/{estimate_id}/proposal.pdf", tags=["estimating"], dependencies=[EST],
        summary="Branded Calhoun & Co PDF proposal")
def get_estimate_proposal_pdf(estimate_id: int, db: DB, cid: CID):
    pdf, name = est.proposal_pdf(db, cid, estimate_id)
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


# Phase 18 (v8.3.0): Sub compliance holds & lien waivers (accounting.manage: owner, PM, bookkeeper)
from ..schemas import (ComplianceDocCreate, ComplianceDocUpdate, ComplianceSettingsUpdate,  # noqa: E402
                       LienWaiverCreate, LienWaiverUpdate)
from ..services import compliance as comp  # noqa: E402

DocTypeQ = Optional[Literal["coi_gl", "coi_wc", "coi_auto", "w9", "ms_license", "other"]]
WaiverStatusQ = Optional[Literal["requested", "received", "verified"]]


@v1.get("/compliance/summary", tags=["compliance"], dependencies=[ACCT],
        summary="KPIs + subcontractor compliance matrix (subs from subcontracts, sub commitments, draws, docs, waivers)")
def get_compliance_summary(db: DB, cid: CID):
    out = comp.summary(db, cid)
    db.commit()
    return out


@v1.get("/compliance/settings", tags=["compliance"], dependencies=[ACCT], summary="Payment hold rules")
def get_compliance_settings(db: DB, cid: CID):
    out = comp.settings_json(comp.get_settings(db, cid))
    db.commit()
    return out


@v1.patch("/compliance/settings", tags=["compliance"], dependencies=[ACCT])
def patch_compliance_settings(body: ComplianceSettingsUpdate, db: DB, cid: CID, actor: ACTOR):
    return comp.settings_json(comp.update_settings(db, cid, body.model_dump(exclude_unset=True), *actor))


@v1.get("/compliance/docs", tags=["compliance"], dependencies=[ACCT], summary="COIs, W-9s, MS licenses (with status)")
def get_compliance_docs(db: DB, cid: CID, subcontractor_name: Optional[str] = None, doc_type: DocTypeQ = None):
    return comp.list_docs(db, cid, subcontractor_name, doc_type)


@v1.post("/compliance/docs", status_code=201, tags=["compliance"], dependencies=[ACCT])
def post_compliance_doc(body: ComplianceDocCreate, db: DB, cid: CID, actor: ACTOR):
    d = comp.create_doc(db, cid, body.model_dump(), *actor)
    return comp.serialize_doc(d, comp.get_settings(db, cid).expiring_warning_days)


@v1.patch("/compliance/docs/{doc_id}", tags=["compliance"], dependencies=[ACCT])
def patch_compliance_doc(doc_id: int, body: ComplianceDocUpdate, db: DB, cid: CID, actor: ACTOR):
    d = comp.update_doc(db, cid, doc_id, body.model_dump(exclude_unset=True), *actor)
    return comp.serialize_doc(d, comp.get_settings(db, cid).expiring_warning_days)


@v1.delete("/compliance/docs/{doc_id}", tags=["compliance"], dependencies=[ACCT])
def delete_compliance_doc(doc_id: int, db: DB, cid: CID, actor: ACTOR):
    return comp.delete_doc(db, cid, doc_id, *actor)


@v1.get("/compliance/lien-waivers", tags=["compliance"], dependencies=[ACCT])
def get_lien_waivers(db: DB, cid: CID, job_id: Optional[int] = None, status: WaiverStatusQ = None,
                     subcontractor_name: Optional[str] = None, draw_id: Optional[int] = None):
    return comp.list_waivers(db, cid, job_id, status, subcontractor_name, draw_id)


@v1.post("/compliance/lien-waivers", status_code=201, tags=["compliance"], dependencies=[ACCT],
         summary="Request / log a lien waiver (draw_id fills job, sub, amount and through date)")
def post_lien_waiver(body: LienWaiverCreate, db: DB, cid: CID, actor: ACTOR):
    return comp.serialize_waiver(comp.create_waiver(db, cid, body.model_dump(exclude_none=True), *actor))


@v1.patch("/compliance/lien-waivers/{waiver_id}", tags=["compliance"], dependencies=[ACCT])
def patch_lien_waiver(waiver_id: int, body: LienWaiverUpdate, db: DB, cid: CID, actor: ACTOR):
    return comp.serialize_waiver(comp.update_waiver(db, cid, waiver_id, body.model_dump(exclude_unset=True), *actor))


@v1.delete("/compliance/lien-waivers/{waiver_id}", tags=["compliance"], dependencies=[ACCT])
def delete_lien_waiver(waiver_id: int, db: DB, cid: CID, actor: ACTOR):
    return comp.delete_waiver(db, cid, waiver_id, *actor)


@v1.get("/compliance/lien-waivers/{waiver_id}/pdf", tags=["compliance"], dependencies=[ACCT],
        summary="Printable Mississippi lien waiver (Calhoun & Co letterhead, notary block)")
def get_lien_waiver_pdf(waiver_id: int, db: DB, cid: CID):
    pdf, name = comp.lien_waiver_pdf(db, cid, waiver_id)
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@v1.get("/compliance/check-draw/{draw_id}", tags=["compliance"], dependencies=[ACCT],
        summary="Live pre-payment check: {allowed, hold_reasons, warnings, waiver_status}")
def get_check_draw(draw_id: int, db: DB, cid: CID):
    out = comp.check_draw(db, cid, draw_id)
    db.commit()
    return out


# Phase 19 (v8.4.0): AIA G702 / G703 pay apps, AP / AR aging, cash-flow forecast, labor burden (accounting.manage)
from ..schemas import AiaPayAppCreate, AiaPayAppUpdate, LaborBurdenUpdate, ReceiptPaidUpdate  # noqa: E402
from ..services import aia_aging as aia  # noqa: E402

AsOfQ = Annotated[Optional[str], Query(pattern=r"^\d{4}-\d{2}-\d{2}$", description="Age as of this date (default today)")]


@v1.get("/accounting/labor-burden", tags=["accounting"], dependencies=[ACCT], summary="Payroll labor burden % (0 = off)")
def get_labor_burden(db: DB, cid: CID):
    out = aia.burden_json(aia.get_burden(db, cid))
    db.commit()
    return out


@v1.patch("/accounting/labor-burden", tags=["accounting"], dependencies=[ACCT],
          summary="Set FICA / FUTA-SUTA / WC / GL / benefits % - loads labor in the Job Cost Ledger and WIP")
def patch_labor_burden(body: LaborBurdenUpdate, db: DB, cid: CID, actor: ACTOR):
    return aia.burden_json(aia.update_burden(db, cid, body.model_dump(exclude_unset=True), *actor))


@v1.get("/accounting/aging/ap", tags=["accounting"], dependencies=[ACCT], summary="AP aging (current / 1-30 / 31-60 / 61-90 / 90+)")
def get_ap_aging(db: DB, cid: CID, as_of: AsOfQ = None):
    return aia.ap_aging(db, cid, as_of)


@v1.get("/accounting/aging/ar", tags=["accounting"], dependencies=[ACCT], summary="AR aging (current / 1-30 / 31-60 / 61-90 / 90+)")
def get_ar_aging(db: DB, cid: CID, as_of: AsOfQ = None):
    return aia.ar_aging(db, cid, as_of)


@v1.get("/accounting/cashflow", tags=["accounting"], dependencies=[ACCT], summary="30 / 60 / 90-day cash-flow forecast")
def get_cashflow(db: DB, cid: CID, as_of: AsOfQ = None):
    return aia.cashflow(db, cid, as_of)


@v1.get("/accounting/aging/kpis", tags=["accounting"], dependencies=[ACCT], summary="Open AR, open AP, net 90-day cash, burden %")
def get_aging_kpis(db: DB, cid: CID, as_of: AsOfQ = None):
    return aia.kpis(db, cid, as_of)


@v1.patch("/accounting/payables/receipts/{receipt_id}", tags=["accounting"], dependencies=[ACCT],
          summary="Mark an on-account / reimbursable receipt or vendor bill paid (drops out of AP aging)")
def patch_receipt_paid(receipt_id: int, body: ReceiptPaidUpdate, db: DB, cid: CID, actor: ACTOR):
    pd = (body.paid_date or "") if "paid_date" in body.model_fields_set else None   # unset = today, null = unpaid
    return aia.mark_receipt_paid(db, cid, receipt_id, pd, *actor)


@v1.get("/jobs/{job_id}/aia-pay-apps", tags=["accounting"], dependencies=[ACCT], summary="AIA G702 / G703 applications on a job")
def get_aia_pay_apps(job_id: int, db: DB, cid: CID):
    return aia.list_pay_apps(db, cid, job_id)


@v1.post("/jobs/{job_id}/aia-pay-apps", status_code=201, tags=["accounting"], dependencies=[ACCT],
         summary="New application (seed_from_budget fills the SOV; later apps carry column D forward)")
def post_aia_pay_app(job_id: int, body: AiaPayAppCreate, db: DB, cid: CID, actor: ACTOR):
    a = aia.create_pay_app(db, cid, job_id, body.model_dump(exclude_none=True), *actor)
    return aia.serialize(db, a)


@v1.get("/aia-pay-apps/{pay_app_id}", tags=["accounting"], dependencies=[ACCT], summary="G702 summary (lines 1-9) + G703 lines")
def get_aia_pay_app(pay_app_id: int, db: DB, cid: CID):
    return aia.serialize(db, aia.get_pay_app(db, cid, pay_app_id))


@v1.patch("/aia-pay-apps/{pay_app_id}", tags=["accounting"], dependencies=[ACCT])
def patch_aia_pay_app(pay_app_id: int, body: AiaPayAppUpdate, db: DB, cid: CID, actor: ACTOR):
    data = body.model_dump(exclude_unset=True)              # nested lines keep only the fields actually sent
    return aia.serialize(db, aia.update_pay_app(db, cid, pay_app_id, data, *actor))


@v1.delete("/aia-pay-apps/{pay_app_id}", tags=["accounting"], dependencies=[ACCT])
def delete_aia_pay_app(pay_app_id: int, db: DB, cid: CID, actor: ACTOR):
    return aia.delete_pay_app(db, cid, pay_app_id, *actor)


@v1.get("/aia-pay-apps/{pay_app_id}/pdf", tags=["accounting"], dependencies=[ACCT],
        summary="Printable Calhoun & Co G702 + G703 (AIA-style) PDF")
def get_aia_pay_app_pdf(pay_app_id: int, db: DB, cid: CID):
    pdf, name = aia.pay_app_pdf(db, cid, pay_app_id)
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})



# ----------------------------------------------------------------------------- Phase 20 (v8.5.0): daily field logs & job schedules
from ..schemas import DailyLogCreate, DailyLogUpdate, ScheduleTaskCreate, ScheduleTaskUpdate  # noqa: E402
from ..services import field_ops  # noqa: E402

DateQ = Annotated[Optional[str], Query(pattern=r"^\d{4}-\d{2}-\d{2}$")]


@v1.get("/jobs/{job_id}/daily-logs", tags=["field-ops"], dependencies=[need("dailylogs.view")],
        summary="Daily field logs (newest first), each with photo_count / photo_ids of job photos sent in that day")
def get_daily_logs(job_id: int, db: DB, cid: CID, start_date: DateQ = None, end_date: DateQ = None):
    return field_ops.list_logs(db, cid, job_id, start_date, end_date)


@v1.post("/jobs/{job_id}/daily-logs", status_code=201, tags=["field-ops"], dependencies=[need("dailylogs.write")],
         summary="New daily log (one per job per day)")
def post_daily_log(job_id: int, body: DailyLogCreate, db: DB, cid: CID, actor: ACTOR):
    return field_ops.create_log(db, cid, job_id, body.model_dump(exclude_none=True), *actor)


@v1.get("/jobs/{job_id}/daily-logs/weekly-report.pdf", tags=["field-ops"], dependencies=[need("dailylogs.view")],
        summary="Branded Calhoun & Co Weekly Owner Update PDF (default: the last 7 days)")
def get_weekly_report_pdf(job_id: int, db: DB, cid: CID, start_date: DateQ = None, end_date: DateQ = None):
    pdf, name = field_ops.weekly_report_pdf(db, cid, job_id, start_date, end_date)
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@v1.get("/jobs/{job_id}/daily-logs/weekly-summary", tags=["field-ops"], dependencies=[need("dailylogs.view")],
        summary="Weekly totals (man-days, weather delay days, photos) + the day-by-day logs")
def get_weekly_summary(job_id: int, db: DB, cid: CID, start_date: DateQ = None, end_date: DateQ = None):
    return field_ops.weekly_summary(db, cid, job_id, start_date, end_date)


@v1.patch("/daily-logs/{log_id}", tags=["field-ops"], dependencies=[need("dailylogs.write")])
def patch_daily_log(log_id: int, body: DailyLogUpdate, db: DB, cid: CID, actor: ACTOR):
    return field_ops.update_log(db, cid, log_id, body.model_dump(exclude_unset=True), *actor)


@v1.delete("/daily-logs/{log_id}", tags=["field-ops"], dependencies=[need("dailylogs.delete")])
def delete_daily_log(log_id: int, db: DB, cid: CID, actor: ACTOR):
    return field_ops.delete_log(db, cid, log_id, *actor)


@v1.get("/jobs/{job_id}/schedule", tags=["field-ops"], dependencies=[need("schedule.view")],
        summary="Ordered schedule tasks + KPIs (total, completed, in progress, delayed, milestones, overall %) + slip alerts")
def get_job_schedule(job_id: int, db: DB, cid: CID, as_of: DateQ = None):
    return field_ops.schedule(db, cid, job_id, as_of)


@v1.post("/jobs/{job_id}/schedule", status_code=201, tags=["field-ops"], dependencies=[need("schedule.manage")],
         summary="Add a schedule task or milestone")
def post_schedule_task(job_id: int, body: ScheduleTaskCreate, db: DB, cid: CID, actor: ACTOR):
    return field_ops.create_task(db, cid, job_id, body.model_dump(exclude_none=True), *actor)


@v1.patch("/schedule/{task_id}", tags=["field-ops"], dependencies=[need("schedule.manage")])
def patch_schedule_task(task_id: int, body: ScheduleTaskUpdate, db: DB, cid: CID, actor: ACTOR):
    return field_ops.update_task(db, cid, task_id, body.model_dump(exclude_unset=True), *actor)


@v1.delete("/schedule/{task_id}", tags=["field-ops"], dependencies=[need("schedule.manage")])
def delete_schedule_task(task_id: int, db: DB, cid: CID, actor: ACTOR):
    return field_ops.delete_task(db, cid, task_id, *actor)


@v1.get("/subportal/jobs/{job_id}/schedule", tags=["subportal"], dependencies=[need("subportal.use")],
        summary="Read-only job schedule for a subcontractor assigned to the job")
def get_subportal_schedule(job_id: int, db: DB, p: P):
    subportal.require_assigned(db, p, job_id)
    out = field_ops.schedule(db, int(p.company_id), job_id)
    for t in out["tasks"]:
        t.pop("notes", None)
        t.pop("created_by", None)
    return out



# ----------------------------------------------------------------------------- Phase 21 (v8.6.0): RFIs, submittals & punch lists
from ..schemas import (PunchItemCreate, PunchItemUpdate, PunchSignOff, RfiCreate, RfiUpdate, SubmittalCreate,  # noqa: E402
                       SubmittalResubmit, SubmittalUpdate, SubPunchUpdate)
from ..services import closeout  # noqa: E402


def _pdf(pdf_name: tuple) -> Response:
    pdf, name = pdf_name
    return Response(content=pdf, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{name}"'})


@v1.get("/jobs/{job_id}/rfis", tags=["closeout"], dependencies=[need("rfis.view")],
        summary="RFI log for the job + KPIs (open, answered, closed, void, overdue, cost / schedule impact). Filter by status / CSI division")
def get_job_rfis(job_id: int, db: DB, cid: CID, status: Optional[str] = None, csi_division: Optional[str] = None, as_of: DateQ = None):
    return closeout.list_rfis(db, cid, job_id, status, csi_division, as_of)


@v1.post("/jobs/{job_id}/rfis", status_code=201, tags=["closeout"], dependencies=[need("rfis.manage")],
         summary="New RFI (auto-numbered RFI-001, RFI-002 ... per job; due date defaults to 7 days out)")
def post_job_rfi(job_id: int, body: RfiCreate, db: DB, cid: CID, actor: ACTOR):
    return closeout.create_rfi(db, cid, job_id, body.model_dump(exclude_none=True), *actor)


@v1.get("/jobs/{job_id}/rfis/log.pdf", tags=["closeout"], dependencies=[need("rfis.view")],
        summary="Branded Calhoun & Co RFI Log PDF (every RFI on the job)")
def get_rfi_log_pdf(job_id: int, db: DB, cid: CID):
    return _pdf(closeout.rfi_log_pdf(db, cid, job_id))


@v1.get("/rfis/{rfi_id}", tags=["closeout"], dependencies=[need("rfis.view")])
def get_one_rfi(rfi_id: int, db: DB, cid: CID):
    return closeout.serialize_rfi(closeout.get_rfi(db, cid, rfi_id))


@v1.get("/rfis/{rfi_id}/pdf", tags=["closeout"], dependencies=[need("rfis.view")],
        summary="Branded Calhoun & Co Official RFI PDF (question, official response, cost / schedule impact, signature lines)")
def get_rfi_pdf(rfi_id: int, db: DB, cid: CID):
    return _pdf(closeout.rfi_pdf(db, cid, rfi_id))


@v1.patch("/rfis/{rfi_id}", tags=["closeout"], dependencies=[need("rfis.manage")],
          summary="Edit / answer an RFI (adding the official response to an open RFI marks it answered)")
def patch_rfi(rfi_id: int, body: RfiUpdate, db: DB, cid: CID, actor: ACTOR):
    return closeout.update_rfi(db, cid, rfi_id, body.model_dump(exclude_unset=True), *actor)


@v1.delete("/rfis/{rfi_id}", tags=["closeout"], dependencies=[need("rfis.manage")])
def delete_rfi(rfi_id: int, db: DB, cid: CID, actor: ACTOR):
    return closeout.delete_rfi(db, cid, rfi_id, *actor)


@v1.get("/jobs/{job_id}/submittals", tags=["closeout"], dependencies=[need("submittals.view")],
        summary="Material submittals + KPIs (pending / submitted, approved, revise / rejected, overdue, procurement risk). Filter by status / CSI division")
def get_job_submittals(job_id: int, db: DB, cid: CID, status: Optional[str] = None, csi_division: Optional[str] = None, as_of: DateQ = None):
    return closeout.list_submittals(db, cid, job_id, status, csi_division, as_of)


@v1.post("/jobs/{job_id}/submittals", status_code=201, tags=["closeout"], dependencies=[need("submittals.manage")],
         summary="New submittal (auto-numbered SUB-001 ... per job, revision 0)")
def post_job_submittal(job_id: int, body: SubmittalCreate, db: DB, cid: CID, actor: ACTOR):
    return closeout.create_submittal(db, cid, job_id, body.model_dump(exclude_none=True), *actor)


@v1.patch("/submittals/{sub_id}", tags=["closeout"], dependencies=[need("submittals.manage")])
def patch_submittal(sub_id: int, body: SubmittalUpdate, db: DB, cid: CID, actor: ACTOR):
    return closeout.update_submittal(db, cid, sub_id, body.model_dump(exclude_unset=True), *actor)


@v1.post("/submittals/{sub_id}/resubmit", tags=["closeout"], dependencies=[need("submittals.manage")],
         summary="Revise & resubmit: bumps the revision, status back to submitted, new submitted / due dates")
def post_submittal_resubmit(sub_id: int, db: DB, cid: CID, actor: ACTOR, body: Optional[SubmittalResubmit] = None):
    return closeout.resubmit_submittal(db, cid, sub_id, body.model_dump(exclude_none=True) if body else {}, *actor)


@v1.delete("/submittals/{sub_id}", tags=["closeout"], dependencies=[need("submittals.manage")])
def delete_submittal(sub_id: int, db: DB, cid: CID, actor: ACTOR):
    return closeout.delete_submittal(db, cid, sub_id, *actor)


@v1.get("/jobs/{job_id}/punch-items", tags=["closeout"], dependencies=[need("punch.view")],
        summary="Punch list + retainage release gate (open_count, signed_off_count, retainage_release_ready). Filter by status / trade / room / priority / sub")
def get_job_punch(job_id: int, db: DB, cid: CID, status: Optional[str] = None, trade: Optional[str] = None,
                  room_location: Optional[str] = None, priority: Optional[str] = None, assigned_sub_id: Optional[int] = None,
                  csi_division: Optional[str] = None, as_of: DateQ = None):
    return closeout.list_punch(db, cid, job_id, status, trade, room_location, priority, assigned_sub_id, csi_division, as_of)


@v1.post("/jobs/{job_id}/punch-items", status_code=201, tags=["closeout"], dependencies=[need("punch.write")],
         summary="New punch item (auto-numbered PL-001 ... per job)")
def post_job_punch(job_id: int, body: PunchItemCreate, db: DB, cid: CID, p: P, actor: ACTOR):
    return closeout.create_punch(db, cid, job_id, body.model_dump(exclude_none=True), p.can("punch.manage"), *actor)


@v1.get("/jobs/{job_id}/punch-list.pdf", tags=["closeout"], dependencies=[need("punch.view")],
        summary="Branded Calhoun & Co Punch List PDF grouped by room / location with a sign-off column")
def get_punch_pdf(job_id: int, db: DB, cid: CID, include_signed_off: bool = True):
    return _pdf(closeout.punch_list_pdf(db, cid, job_id, include_signed_off))


@v1.patch("/punch-items/{item_id}", tags=["closeout"], dependencies=[need("punch.write")],
          summary="Edit a punch item (field: up to ready_for_review; owner / PM / super can also sign off or reopen)")
def patch_punch(item_id: int, body: PunchItemUpdate, db: DB, cid: CID, p: P, actor: ACTOR):
    return closeout.update_punch(db, cid, item_id, body.model_dump(exclude_unset=True), p.can("punch.manage"), *actor)


@v1.post("/punch-items/{item_id}/sign-off", tags=["closeout"], dependencies=[need("punch.manage")],
         summary="Final sign-off of a punch item (optional sign-off photo from Job Photos)")
def post_punch_signoff(item_id: int, db: DB, cid: CID, actor: ACTOR, body: Optional[PunchSignOff] = None):
    return closeout.sign_off_punch(db, cid, item_id, body.model_dump(exclude_none=True) if body else {}, *actor)


@v1.delete("/punch-items/{item_id}", tags=["closeout"], dependencies=[need("punch.manage")])
def delete_punch(item_id: int, db: DB, cid: CID, actor: ACTOR):
    return closeout.delete_punch(db, cid, item_id, *actor)


@v1.get("/subportal/punch-items", tags=["subportal"], dependencies=[need("subportal.use")],
        summary="Punch items assigned to me (subcontractor) on my assigned jobs - internal notes hidden")
def get_subportal_punch(db: DB, p: P, job_id: Optional[int] = None):
    uid = subportal.require_sub(p)
    return closeout.sub_punch_items(db, uid, int(p.company_id), subportal.assigned_job_ids(db, uid, int(p.company_id)), job_id)


@v1.patch("/subportal/punch-items/{item_id}", tags=["subportal"], dependencies=[need("subportal.use")],
          summary="Subcontractor: mark my punch item In Progress or Ready for Review (cannot sign off or delete)")
def patch_subportal_punch(item_id: int, body: SubPunchUpdate, db: DB, p: P):
    uid = subportal.require_sub(p)
    return closeout.sub_update_punch(db, uid, int(p.company_id), subportal.assigned_job_ids(db, uid, int(p.company_id)), item_id,
                                     body.status, actor=(p.display_name or "Subcontractor")[:120])


# ----------------------------------------------------------------------------- Phase 22 (v8.7.0): Plan Room & estimate import
from ..schemas import PlanSheetUpdate  # noqa: E402
from ..services import plans as plan_svc  # noqa: E402
from ..services import takeoff_import  # noqa: E402

PlanDisciplineQ = Optional[Literal["architectural", "structural", "mechanical", "electrical", "plumbing", "fire_life_safety",
                                   "civil", "interior", "other"]]
PlanStampQ = Optional[Literal["draft", "out_for_pe_stamp", "stamped_ifc", "as_built", "superseded"]]


def _plan_file(db: Session, s: m.PlanSheet, download: bool) -> Response:
    return Response(content=plan_svc.file_bytes(db, s), media_type=s.mime_type or "application/octet-stream",
                    headers={"Content-Disposition": plan_svc.content_disposition(s, download),
                             "X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=0, no-store"})


@v1.get("/jobs/{job_id}/plans", tags=["plans"], dependencies=[need("plans.view")],
        summary="Plan Room: current sheets (or include_history=true for every revision) + KPIs. Filter by discipline / stamp_status")
def get_job_plans(job_id: int, db: DB, cid: CID, include_history: bool = False, discipline: PlanDisciplineQ = None,
                  stamp_status: PlanStampQ = None):
    return plan_svc.list_plans(db, cid, job_id, include_history, discipline, stamp_status)


@v1.post("/jobs/{job_id}/plans", status_code=201, tags=["plans"], dependencies=[need("plans.manage")],
         summary="Upload a sheet (PDF / DXF / DWG / PNG / JPG / WebP). Same sheet number again = next revision (older ones superseded)")
def post_job_plan(job_id: int, db: DB, cid: CID, actor: ACTOR, file: UploadFile = File(...), sheet_number: str = Form(...),
                  title: Optional[str] = Form(None), discipline: Optional[str] = Form(None),
                  stamp_status: Optional[str] = Form(None), engineer_name: Optional[str] = Form(None),
                  stamped_date: Optional[str] = Form(None), revision_label: Optional[str] = Form(None),
                  notes: Optional[str] = Form(None)):
    content = file.file.read(plan_svc.MAX_PLAN_BYTES + 1)
    data = {"sheet_number": sheet_number, "title": title, "discipline": discipline, "stamp_status": stamp_status,
            "engineer_name": engineer_name, "stamped_date": stamped_date, "revision_label": revision_label, "notes": notes}
    s = plan_svc.upload_sheet(db, cid, job_id, data, file.filename or "sheet", content, *actor)
    return plan_svc.sheet_json(db, s)


@v1.get("/plans/{sheet_id}", tags=["plans"], dependencies=[need("plans.view")])
def get_plan(sheet_id: int, db: DB, cid: CID):
    return plan_svc.sheet_json(db, plan_svc.get_sheet(db, cid, sheet_id))


@v1.patch("/plans/{sheet_id}", tags=["plans"], dependencies=[need("plans.manage")],
          summary="Edit a sheet / update its PE-stamp status (moving to stamped_ifc fills stamped_date with today if blank)")
def patch_plan(sheet_id: int, body: PlanSheetUpdate, db: DB, cid: CID, actor: ACTOR):
    return plan_svc.sheet_json(db, plan_svc.update_sheet(db, cid, sheet_id, body.model_dump(exclude_unset=True), *actor))


@v1.delete("/plans/{sheet_id}", tags=["plans"], dependencies=[need("plans.manage")],
           summary="Delete a sheet revision (deleting the current one promotes the latest remaining revision back to current)")
def delete_plan(sheet_id: int, db: DB, cid: CID, actor: ACTOR):
    return plan_svc.delete_sheet(db, cid, sheet_id, *actor)


@v1.get("/plans/{sheet_id}/file", tags=["plans"], dependencies=[need("plans.view")],
        summary="Open (inline) or download (?download=true) the sheet file")
def get_plan_file(sheet_id: int, db: DB, cid: CID, download: bool = False):
    return _plan_file(db, plan_svc.get_sheet(db, cid, sheet_id), download)


@v1.get("/subportal/plans", tags=["subportal"], dependencies=[need("subportal.use")],
        summary="Stamped plans (IFC / as-built, current revision only) on my assigned jobs - internal notes hidden")
def get_subportal_plans(db: DB, p: P, job_id: Optional[int] = None):
    uid = subportal.require_sub(p)
    return plan_svc.sub_plans(db, int(p.company_id), subportal.assigned_job_ids(db, uid, int(p.company_id)), job_id)


@v1.get("/subportal/plans/{sheet_id}/file", tags=["subportal"], dependencies=[need("subportal.use")])
def get_subportal_plan_file(sheet_id: int, db: DB, p: P, download: bool = False):
    uid = subportal.require_sub(p)
    s = plan_svc.sub_get_sheet(db, int(p.company_id), subportal.assigned_job_ids(db, uid, int(p.company_id)), sheet_id)
    return _plan_file(db, s, download)


_IMPORT_OVERRIDES = ("name", "title", "job_type", "contract_type", "client_name", "project_address", "job_id",
                     "overhead_pct", "profit_pct", "contingency_pct", "notes")


@v1.get("/accounting/estimates/import-template", tags=["estimating"], dependencies=[need("estimates.import")],
        summary="Download the Calhoun & Co estimate import template (CSV or JSON) - the format an AI tool should output")
def get_estimate_import_template(fmt: Literal["csv", "json"] = "csv"):
    content, name, media = takeoff_import.template(fmt)
    return Response(content=content, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@v1.post("/accounting/estimates/import", status_code=201, tags=["estimating"], dependencies=[need("estimates.import")],
         summary="Import AI JSON / CSV, PlanSwift CSV or a DXF CAD takeoff: new estimate, or append / replace lines on estimate_id")
async def post_estimate_import(request: Request, db: DB, cid: CID, actor: ACTOR, estimate_id: Optional[int] = None,
                               mode: Optional[Literal["append", "replace"]] = None,
                               fmt: Optional[Literal["json", "csv", "dxf"]] = None):
    ctype = (request.headers.get("content-type") or "").lower()
    kw: dict = {"estimate_id": estimate_id, "mode": mode or "append", "fmt": fmt, "overrides": {}}
    if ctype.startswith("multipart/form-data"):
        form = await request.form()
        up = form.get("file")
        if up is None or isinstance(up, str):
            raise HTTPException(422, "Attach the estimate file as 'file' (CSV, JSON or DXF)")
        content = await up.read(takeoff_import.MAX_IMPORT_BYTES + 1)
        kw.update(content=content, filename=up.filename or "")
        for k in ("estimate_id", "mode", "format", "fmt"):
            v = form.get(k)
            if isinstance(v, str) and v.strip():
                kw["fmt" if k in ("format", "fmt") else k] = v.strip().lower() if k != "estimate_id" else v.strip()
        kw["overrides"] = {k: form.get(k) for k in _IMPORT_OVERRIDES if isinstance(form.get(k), str) and form.get(k).strip()}
    else:
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(422, "Send multipart/form-data with a file, or a JSON body (the estimate JSON)")
        if isinstance(body, dict):
            body = dict(body)
            for k in ("estimate_id", "mode"):
                if body.get(k) not in (None, ""):
                    kw[k] = body.pop(k)
                else:
                    body.pop(k, None)
            f = body.pop("format", None)
            if f:
                kw["fmt"] = str(f).lower()
            if isinstance(body.get("content"), str):            # {"format": "csv"|"dxf"|"json", "content": "..."}
                kw.update(content=body["content"].encode("utf-8"), filename=str(body.get("file_name") or ""))
            else:
                kw["payload"] = body
        else:
            kw["payload"] = body
    if kw.get("estimate_id") not in (None, ""):
        try:
            kw["estimate_id"] = int(kw["estimate_id"])
        except (TypeError, ValueError):
            raise HTTPException(422, "estimate_id must be a number")
    else:
        kw["estimate_id"] = None
    return takeoff_import.run_import(db, cid, actor=actor[0], channel=actor[1], **kw)



# ----------------------------------------------------------------------------- Phase 27 (v8.11.0): Sage-style security + GL
from ..services import gl as gl_svc  # noqa: E402
from ..services import security as sec  # noqa: E402


def need_all(*perms: str) -> Callable:
    def _check(p: P) -> Principal:
        if not all(p.can(x) for x in perms):
            raise HTTPException(403, f"Your security groups do not allow this ({', '.join(perms)})")
        return p
    return Depends(_check)


def _company_admin(p: P) -> Principal:
    """Sage: only company administrators set up security. Here: owners (or the API service key)."""
    if p.kind == "user" and (p.role != "owner" or not p.can("security.manage")):
        raise HTTPException(403, "Only a company administrator (owner) can change security")
    return p


ADMIN = Depends(_company_admin)


class _GroupBody(_PinBase):
    group_number: Optional[int] = None
    name: Optional[str] = None
    save: Optional[bool] = None
    delete: Optional[bool] = None
    void: Optional[bool] = None
    chg_period: Optional[bool] = None
    print_checks: Optional[bool] = None
    print: Optional[bool] = None
    gl_sources: Optional[list[str]] = None
    notes: Optional[str] = None
    field_app_only: Optional[bool] = None


class _IdsBody(_PinBase):
    group_ids: Optional[list[int]] = None


class _FieldAppBody(_PinBase):
    field_app_only: Optional[bool] = None


@v1.get("/security", tags=["security"], dependencies=[ADMIN],
        summary="Sage-style security: 7-2-1 Security Groups, window / menu / command access and the User List groups")
def get_security(db: DB, cid: CID):
    return sec.overview(db, cid)


@v1.post("/security/groups", status_code=201, tags=["security"], dependencies=[ADMIN], summary="Add a security group")
def post_security_group(body: _GroupBody, db: DB, cid: CID, actor: ACTOR):
    return sec.create_group(db, cid, body.model_dump(exclude_unset=True), actor[0], actor[1])


@v1.patch("/security/groups/{group_id}", tags=["security"], dependencies=[ADMIN],
          summary="Edit a security group (name, Save / Delete / Void / Chg Period / Print Checks, GL sources, notes)")
def patch_security_group(group_id: int, body: _GroupBody, db: DB, cid: CID, actor: ACTOR):
    return sec.update_group(db, cid, group_id, body.model_dump(exclude_unset=True), actor[0], actor[1])


@v1.delete("/security/groups/{group_id}", tags=["security"], dependencies=[ADMIN], summary="Delete an empty custom group")
def delete_security_group(group_id: int, db: DB, cid: CID, actor: ACTOR):
    return sec.delete_group(db, cid, group_id, actor[0], actor[1])


@v1.put("/security/menu/{item_key}", tags=["security"], dependencies=[ADMIN],
        summary="Permit Access to: the groups allowed to use one window / menu / command (empty = every group, Sage rule)")
def put_menu_security(item_key: str, body: _IdsBody, db: DB, cid: CID, actor: ACTOR):
    return sec.set_menu_access(db, cid, item_key, body.group_ids, actor[0], actor[1])


@v1.put("/security/users/{user_id}/groups", tags=["security"], dependencies=[ADMIN],
        summary="User List: put a login in up to five security groups (null = back to the default group for its role)")
def put_user_groups(user_id: int, body: _IdsBody, db: DB, cid: CID, p: P, actor: ACTOR):
    return sec.set_user_groups(db, cid, user_id, body.group_ids, p.user_id, actor[0], actor[1])


@v1.put("/security/users/{user_id}/field-app", tags=["security"], dependencies=[ADMIN],
        summary="Field App Only for one login: true = always the field app, false = always the full app, null = follow its groups")
def put_user_field_app(user_id: int, body: _FieldAppBody, db: DB, cid: CID, actor: ACTOR):
    return sec.set_user_field_app(db, cid, user_id, body.field_app_only, actor[0], actor[1])


@v1.get("/security/users/{user_id}", tags=["security"], dependencies=[ADMIN],
        summary="What one login can do: its groups and the resulting access, grouped by area")
def get_user_security(user_id: int, db: DB, cid: CID):
    return sec.user_security(db, cid, user_id)


GL_VIEW = need("gl.view")


def _gl_sync(db, cid) -> Optional[str]:
    try:
        with db.begin_nested():
            gl_svc.sync_postings(db, cid)
        return None
    except ops.ValidationError as exc:
        return str(exc)


def _d_or_none(v: Optional[str]) -> Optional[date]:
    if not v:
        return None
    try:
        return date.fromisoformat(v)
    except ValueError:
        raise HTTPException(422, f"Not a date: {v}")


@v1.get("/gl/accounts", tags=["general ledger"], dependencies=[GL_VIEW],
        summary="Numbered chart of accounts (Sage 100 Contractor-style ranges) with balances and posting accounts")
def get_gl_accounts(db: DB, cid: CID):
    warn = _gl_sync(db, cid)
    out = gl_svc.chart_of_accounts(db, cid)
    out["warning"] = warn
    return out


@v1.post("/gl/accounts", status_code=201, tags=["general ledger"], dependencies=[need("gl.accounts")])
def post_gl_account(body: dict, db: DB, cid: CID, actor: ACTOR):
    return gl_svc.create_account(db, cid, body, actor[0], actor[1])


@v1.patch("/gl/accounts/{number}", tags=["general ledger"], dependencies=[need("gl.accounts")])
def patch_gl_account(number: int, body: dict, db: DB, cid: CID, actor: ACTOR):
    return gl_svc.update_account(db, cid, number, body, actor[0], actor[1])


@v1.patch("/gl/setup", tags=["general ledger"], dependencies=[need("gl.accounts")],
          summary="General Ledger Setup: posting accounts, fiscal year-end, account ranges (before posting), auto-post")
def patch_gl_setup(body: dict, db: DB, cid: CID, actor: ACTOR):
    return gl_svc.update_setup(db, cid, body, actor[0], actor[1])


@v1.post("/gl/post", tags=["general ledger"], dependencies=[need("gl.journal", "gl.accounts")],
         summary="Post now: bring the GL up to date with invoices, receipts, bills, sub pay apps and labor")
def post_gl_sync(db: DB, cid: CID, actor: ACTOR):
    return gl_svc.sync_postings(db, cid, actor[0])


@v1.get("/gl/periods", tags=["general ledger"], dependencies=[GL_VIEW])
def get_gl_periods(db: DB, cid: CID, fiscal_year: Optional[int] = None):
    return gl_svc.list_periods(db, cid, fiscal_year)


@v1.post("/gl/periods", tags=["general ledger"], dependencies=[need("gl.periods")],
         summary="Close or reopen a posting period (needs the Chg Period right)")
def post_gl_period(body: dict, db: DB, cid: CID, actor: ACTOR):
    return gl_svc.set_period(db, cid, int(body.get("fiscal_year")), int(body.get("period")), bool(body.get("closed", True)),
                             actor[0], actor[1])


@v1.get("/gl/trial-balance", tags=["general ledger"], dependencies=[GL_VIEW])
def get_trial_balance(db: DB, cid: CID, as_of: Optional[str] = None, include_zero: bool = False):
    warn = _gl_sync(db, cid)
    out = gl_svc.trial_balance(db, cid, _d_or_none(as_of), include_zero)
    out["warning"] = warn
    return out


@v1.get("/gl/accounts/{number}/inquiry", tags=["general ledger"], dependencies=[GL_VIEW],
        summary="Account inquiry: beginning balance, every posting with running balance, ending balance")
def get_account_inquiry(number: int, db: DB, cid: CID, p: P, start: Optional[str] = None, end: Optional[str] = None,
                        job_id: Optional[int] = None):
    _gl_sync(db, cid)
    return gl_svc.account_inquiry(db, cid, number, _d_or_none(start), _d_or_none(end), p.gl_sources, job_id)


@v1.get("/gl/journal", tags=["general ledger"], dependencies=[GL_VIEW], summary="Journal list (newest first)")
def get_journal(db: DB, cid: CID, p: P, start: Optional[str] = None, end: Optional[str] = None, source: Optional[str] = None,
                q: Optional[str] = None, job_id: Optional[int] = None, limit: int = Query(200, ge=1, le=1000), offset: int = 0):
    _gl_sync(db, cid)
    return gl_svc.journal_list(db, cid, _d_or_none(start), _d_or_none(end), source, q, job_id, p.gl_sources, limit, offset)


@v1.get("/gl/journal/{entry_id}", tags=["general ledger"], dependencies=[GL_VIEW])
def get_journal_entry(entry_id: int, db: DB, cid: CID, p: P):
    return gl_svc.entry_detail(db, cid, entry_id, p.gl_sources)


@v1.post("/gl/journal", status_code=201, tags=["general ledger"], dependencies=[need("gl.journal")],
         summary="1-3 Journal Transactions: post a balanced journal entry")
def post_journal_entry(body: dict, db: DB, cid: CID, actor: ACTOR):
    return gl_svc.create_journal_entry(db, cid, body, actor[0], actor[1])


@v1.post("/gl/journal/{entry_id}/void", tags=["general ledger"], dependencies=[need("gl.void")],
         summary="Void a journal transaction (posts a reversing entry; needs the Void right)")
def post_void_journal(entry_id: int, db: DB, cid: CID, actor: ACTOR):
    return gl_svc.void_entry(db, cid, entry_id, actor[0], actor[1])


# ============================================================================= Phase 29 (v8.13.0): cash, checks, bank rec, 1099s
from ..services import payables as pay_svc  # noqa: E402

CHK_VIEW, CHK_PRINT = need("checks.view"), need("checks.print")


def _pdf_resp(data: bytes, name: str) -> Response:
    return Response(data, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{name}"',
                                                                  "Cache-Control": "no-store"})


@v1.get("/cash/accounts", tags=["cash"], dependencies=[CHK_VIEW],
        summary="Cash accounts (1000-1099) with balance, next check number, check form setup and last reconciliation")
def get_cash_accounts(db: DB, cid: CID):
    _gl_sync(db, cid)
    return pay_svc.cash_accounts(db, cid)


@v1.patch("/cash/accounts/{number}", tags=["cash"], dependencies=[CHK_PRINT],
          summary="Check setup for one cash account: bank, next check number, company name / address, stub style, alignment")
def patch_cash_account(number: int, body: dict, db: DB, cid: CID, actor: ACTOR):
    return pay_svc.update_setup(db, cid, number, body, actor[0], actor[1])


@v1.get("/payables/open", tags=["cash"], dependencies=[CHK_VIEW],
        summary="4-3-1 Set Invoices to Pay: approved bills, receipts on account / reimbursable, sub pay apps and retainage still owed")
def get_open_payables(db: DB, cid: CID, payee: Optional[str] = None, include_retainage: bool = True):
    return pay_svc.open_items(db, cid, payee, include_retainage)


@v1.post("/payables/pay", tags=["cash"], dependencies=[CHK_PRINT],
         summary="4-3-2 Pay Vendors: one payment per payee (check, EFT or hand-written); partial amounts allowed")
def post_pay_vendors(body: dict, db: DB, cid: CID, actor: ACTOR):
    return pay_svc.pay_items(db, cid, body, actor[0], actor[1])


@v1.get("/checks", tags=["cash"], dependencies=[CHK_VIEW], summary="Check register (newest first)")
def get_check_register(db: DB, cid: CID, cash_account: Optional[int] = None, start: Optional[str] = None,
                       end: Optional[str] = None, status: Optional[str] = None, payee: Optional[str] = None,
                       kind: Optional[str] = None):
    _gl_sync(db, cid)
    return pay_svc.register(db, cid, cash_account, _d_or_none(start), _d_or_none(end), status, payee, kind)


@v1.post("/checks", status_code=201, tags=["cash"], dependencies=[CHK_PRINT],
         summary="1-1 Checks: a general-ledger check (lines to any accounts) or a single vendor payment")
def post_check(body: dict, db: DB, cid: CID, actor: ACTOR):
    return pay_svc.create_payment(db, cid, body, actor[0], actor[1])


@v1.post("/checks/print", tags=["cash"], dependencies=[CHK_PRINT],
         summary="Print checks: assigns the next numbers for each cash account, posts the CD entries, returns the PDF")
def post_print_checks(body: dict, db: DB, cid: CID, actor: ACTOR):
    ids = [int(x) for x in (body.get("ids") or [])]
    ds = pay_svc.assign_numbers(db, cid, ids, body.get("start_number"), actor[0], actor[1])
    data = pay_svc.check_pdf(db, cid, ds)
    return _pdf_resp(data, f"checks-{ds[0].check_number}-{ds[-1].check_number}.pdf")


@v1.get("/checks/{check_id}", tags=["cash"], dependencies=[CHK_VIEW])
def get_check(check_id: int, db: DB, cid: CID):
    return pay_svc.serialize_payment(db, cid, pay_svc.get_payment(db, cid, check_id))


@v1.get("/checks/{check_id}/pdf", tags=["cash"], dependencies=[CHK_VIEW], summary="A copy of the check (marked COPY / VOID)")
def get_check_pdf(check_id: int, db: DB, cid: CID):
    d = pay_svc.get_payment(db, cid, check_id)
    return _pdf_resp(pay_svc.check_pdf(db, cid, [d], copy=True), f"check-{d.check_number or d.id}-copy.pdf")


@v1.post("/checks/{check_id}/reprint", tags=["cash"], dependencies=[CHK_PRINT],
         summary="Reprint a check: same number (printer jam) or a new number (the old number is recorded as spoiled)")
def post_reprint_check(check_id: int, body: dict, db: DB, cid: CID, actor: ACTOR):
    d = pay_svc.reprint(db, cid, check_id, bool(body.get("new_number")), actor[0], actor[1])
    return _pdf_resp(pay_svc.check_pdf(db, cid, [d]), f"check-{d.check_number}.pdf")


@v1.post("/checks/{check_id}/void", tags=["cash"], dependencies=[need("checks.void")],
         summary="Void a check (posts a reversing CD entry on the void date; cleared checks can't be voided)")
def post_void_check(check_id: int, body: dict, db: DB, cid: CID, actor: ACTOR):
    return pay_svc.void_payment(db, cid, check_id, body, actor[0], actor[1])


@v1.delete("/checks/{check_id}", tags=["cash"], dependencies=[CHK_PRINT], summary="Delete an unprinted check")
def delete_check(check_id: int, db: DB, cid: CID, actor: ACTOR):
    return pay_svc.delete_payment(db, cid, check_id, actor[0], actor[1])


@v1.get("/vendors", tags=["vendors"], dependencies=[need("ap.view", "checks.view")], summary="4-4 Vendors")
def get_vendors(db: DB, cid: CID, q: Optional[str] = None):
    return pay_svc.list_vendors(db, cid, q)


@v1.post("/vendors", status_code=201, tags=["vendors"], dependencies=[AP_ENTER])
def post_vendor(body: dict, db: DB, cid: CID, actor: ACTOR):
    return pay_svc.create_vendor(db, cid, body, actor[0], actor[1])


@v1.post("/vendors/import", tags=["vendors"], dependencies=[AP_ENTER],
         summary="Make vendor records from the names already used on receipts, bills, subcontracts and POs")
def post_vendor_import(db: DB, cid: CID, actor: ACTOR):
    return pay_svc.import_vendor_names(db, cid, actor[0])


@v1.patch("/vendors/{vendor_id}", tags=["vendors"], dependencies=[AP_ENTER])
def patch_vendor(vendor_id: int, body: dict, db: DB, cid: CID, actor: ACTOR):
    return pay_svc.update_vendor(db, cid, vendor_id, body, actor[0], actor[1])


@v1.post("/vendors/{vendor_id}/1099-adjustments", status_code=201, tags=["vendors"], dependencies=[AP_ENTER],
         summary="1099 balance startup / adjustment (payments made outside this app, e.g. in QuickBooks)")
def post_vendor_1099_adjustment(vendor_id: int, body: dict, db: DB, cid: CID, actor: ACTOR):
    return pay_svc.add_adjustment(db, cid, vendor_id, body, actor[0], actor[1])


@v1.get("/reports/1099", tags=["vendors"], dependencies=[CHK_VIEW], summary="Year-end 1099 vendor report (data only, no e-filing)")
def get_1099_report(db: DB, cid: CID, year: int = Query(..., ge=2000, le=2100)):
    return pay_svc.report_1099(db, cid, year)


@v1.get("/reports/1099/pdf", tags=["vendors"], dependencies=[CHK_VIEW])
def get_1099_pdf(db: DB, cid: CID, year: int = Query(..., ge=2000, le=2100)):
    return _pdf_resp(pay_svc.pdf_1099(db, cid, year), f"1099-report-{year}.pdf")


@v1.get("/reports/1099/csv", tags=["vendors"], dependencies=[need_all("checks.print", "ap.enter")],
        summary="1099 data file with full Federal Id#s (for a filing service) - needs Print Checks + AP entry")
def get_1099_csv(db: DB, cid: CID, actor: ACTOR, year: int = Query(..., ge=2000, le=2100)):
    ops.audit(db, cid, "vendor.1099_export", "vendor", None, actor[0], actor[1], {"year": year})
    return Response(pay_svc.csv_1099(db, cid, year), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="1099-data-{year}.csv"'})


@v1.get("/bankrec", tags=["cash"], dependencies=[CHK_VIEW],
        summary="1-5 Bank Reconciliation: the working statement for a cash account (draft or new) with uncleared items")
def get_bankrec(db: DB, cid: CID, cash_account: int, statement_date: Optional[str] = None, rec_id: Optional[int] = None):
    _gl_sync(db, cid)
    return pay_svc.rec_state(db, cid, cash_account, _d_or_none(statement_date), rec_id)


@v1.get("/bankrec/history", tags=["cash"], dependencies=[CHK_VIEW])
def get_bankrec_history(db: DB, cid: CID, cash_account: Optional[int] = None):
    return pay_svc.rec_history(db, cid, cash_account)


class _BankImportBody(_PinBase):
    cash_account: int
    statement_date: str
    text: str
    filename: str = ""
    rec_id: Optional[int] = None


@v1.post("/bankrec/import", tags=["cash"], dependencies=[need("bankrec.manage")],
         summary="Read a bank statement (CSV, OFX, QFX or QBO) and match it to the uncleared book lines - read only, saves nothing")
def post_bankrec_import(body: _BankImportBody, db: DB, cid: CID, actor: ACTOR):
    from ..services import bank_import
    _gl_sync(db, cid)
    sd = _d_or_none(body.statement_date)
    if sd is None:
        raise HTTPException(422, "statement_date is required (YYYY-MM-DD)")
    out = bank_import.match_statement(db, cid, body.cash_account, sd, body.text, body.filename, body.rec_id)
    ops.audit(db, cid, "bankrec.import_match", "bank_reconciliation", body.rec_id, actor[0], actor[1],
              {"account": body.cash_account, "statement_date": sd.isoformat(), "bank_lines": out["bank_lines"],
               "matched": out["matched"], "file": body.filename[:80]})
    return out


@v1.post("/bankrec", tags=["cash"], dependencies=[need("bankrec.manage")],
         summary="Save the reconciliation (statement date / balance, cleared lines); finalize=true finishes it when it balances")
def post_bankrec(body: dict, db: DB, cid: CID, actor: ACTOR):
    _gl_sync(db, cid)
    return pay_svc.save_rec(db, cid, body, actor[0], actor[1])


@v1.post("/bankrec/{rec_id}/finalize", tags=["cash"], dependencies=[need("bankrec.manage")])
def post_bankrec_finalize(rec_id: int, db: DB, cid: CID, actor: ACTOR):
    return pay_svc.finalize_rec(db, cid, rec_id, actor[0], actor[1])


@v1.post("/bankrec/{rec_id}/reopen", tags=["cash"], dependencies=[need("bankrec.manage")])
def post_bankrec_reopen(rec_id: int, db: DB, cid: CID, actor: ACTOR):
    return pay_svc.reopen_rec(db, cid, rec_id, actor[0], actor[1])


@v1.delete("/bankrec/{rec_id}", tags=["cash"], dependencies=[need("bankrec.manage")])
def delete_bankrec(rec_id: int, db: DB, cid: CID, actor: ACTOR):
    return pay_svc.delete_draft(db, cid, rec_id, actor[0], actor[1])


@v1.get("/bankrec/{rec_id}/report.pdf", tags=["cash"], dependencies=[CHK_VIEW], summary="Reconciliation report (PDF)")
def get_bankrec_pdf(rec_id: int, db: DB, cid: CID):
    return _pdf_resp(pay_svc.rec_report_pdf(db, cid, rec_id), f"bank-reconciliation-{rec_id}.pdf")


class _BankItemBody(_PinBase):
    cash_account: int
    amount: str
    entry_date: str
    description: str = ""
    gl_account: int


@v1.get("/bankrec/item-accounts", tags=["cash"], dependencies=[need("bankrec.manage")],
        summary="v8.28.0: GL accounts a bank-only line (fee, interest) can be entered to, with the defaults (8900 / 9100)")
def get_bankrec_item_accounts(db: DB, cid: CID):
    from ..services import bank_import
    _gl_sync(db, cid)                                       # makes sure the default chart exists
    return bank_import.item_accounts(db, cid)


@v1.post("/bankrec/bank-item", status_code=201, tags=["cash"], dependencies=[need("bankrec.manage"), need("gl.journal")],
         summary="v8.28.0: enter a 'Not in the books' bank line (fee / interest) as a journal entry; returns the cash line to tick")
def post_bankrec_bank_item(body: _BankItemBody, db: DB, cid: CID, actor: ACTOR):
    from ..services import bank_import
    _gl_sync(db, cid)
    return bank_import.record_bank_item(db, cid, body.model_dump(exclude={"pin"}), actor[0], actor[1])


# ============================================================================= Phase 30 (v8.14.0): payroll (Sage 5-x)
from ..services import payroll as pr_svc  # noqa: E402

PR_VIEW, PR_ENTER, PR_SETUP = need("payroll.view"), need("payroll.enter"), need("payroll.setup")


@v1.get("/payroll/settings", tags=["payroll"], dependencies=[PR_VIEW], summary="5-6 Payroll Setup + withholding tables (with sources)")
def get_payroll_settings(db: DB, cid: CID):
    return pr_svc.settings_json(db, cid)


@v1.patch("/payroll/settings", tags=["payroll"], dependencies=[PR_SETUP])
def patch_payroll_settings(body: dict, db: DB, cid: CID, actor: ACTOR):
    return pr_svc.update_settings(db, cid, body, actor[0], actor[1])


@v1.put("/payroll/tax-tables/{jurisdiction}/{year}", tags=["payroll"], dependencies=[PR_SETUP],
        summary="Enter / replace a withholding table (fed or ms) for a year, with its source")
def put_payroll_tax_table(jurisdiction: str, year: int, body: dict, db: DB, cid: CID, actor: ACTOR):
    return pr_svc.put_table(db, cid, jurisdiction, year, body, actor[0], actor[1])


@v1.get("/payroll/employees", tags=["payroll"], dependencies=[PR_VIEW], summary="Employees' payroll setup (SSN / bank masked)")
def get_payroll_employees(db: DB, cid: CID):
    return pr_svc.list_employees(db, cid)


@v1.patch("/payroll/employees/{employee_id}", tags=["payroll"], dependencies=[PR_SETUP],
          summary="Pay rate, frequency, W-4 (2020+), MS 89-350, direct deposit")
def patch_payroll_employee(employee_id: int, body: dict, db: DB, cid: CID, actor: ACTOR):
    return pr_svc.update_employee(db, cid, employee_id, body, actor[0], actor[1])


@v1.get("/payroll/runs", tags=["payroll"], dependencies=[PR_VIEW])
def get_payroll_runs(db: DB, cid: CID):
    return pr_svc.list_runs(db, cid)


@v1.post("/payroll/runs", status_code=201, tags=["payroll"], dependencies=[PR_ENTER],
         summary="Start a payroll: paychecks from approved timesheets in the period + salaries (draft)")
def post_payroll_run(body: dict, db: DB, cid: CID, actor: ACTOR):
    return pr_svc.create_run(db, cid, body, actor[0], actor[1])


@v1.get("/payroll/runs/{run_id}", tags=["payroll"], dependencies=[PR_VIEW])
def get_payroll_run(run_id: int, db: DB, cid: CID):
    return pr_svc.serialize_run(db, cid, pr_svc._run(db, cid, run_id))


@v1.delete("/payroll/runs/{run_id}", tags=["payroll"], dependencies=[PR_ENTER])
def delete_payroll_run(run_id: int, db: DB, cid: CID, actor: ACTOR):
    return pr_svc.delete_run(db, cid, run_id, actor[0], actor[1])


@v1.post("/payroll/runs/{run_id}/recalc", tags=["payroll"], dependencies=[PR_ENTER])
def post_payroll_recalc(run_id: int, db: DB, cid: CID):
    return pr_svc.recalc_run(db, cid, run_id)


@v1.post("/payroll/runs/{run_id}/import", tags=["payroll"], dependencies=[PR_ENTER],
         summary="Import tax amounts from a payroll service (CSV text: employee + fit, ss_ee, medicare_ee, ms_wh, ...)")
def post_payroll_import(run_id: int, body: dict, db: DB, cid: CID, actor: ACTOR):
    return pr_svc.import_amounts(db, cid, run_id, str(body.get("csv") or ""), actor[0], actor[1])


@v1.post("/payroll/runs/{run_id}/finalize", tags=["payroll"], dependencies=[PR_ENTER],
         summary="Final: posts one PR journal entry per paycheck and makes the paychecks / direct-deposit advices")
def post_payroll_finalize(run_id: int, db: DB, cid: CID, actor: ACTOR):
    out = pr_svc.finalize_run(db, cid, run_id, actor[0], actor[1])
    _gl_sync(db, cid)
    return out


@v1.post("/payroll/runs/{run_id}/print", tags=["payroll"], dependencies=[need_all("payroll.enter", "checks.print")],
         summary="Print paychecks (numbers from the payroll cash account) and direct-deposit advices (PDF)")
def post_payroll_print(run_id: int, body: dict, db: DB, cid: CID, actor: ACTOR):
    data = pr_svc.paycheck_pdf(db, cid, run_id, body.get("start_number"), actor[0], actor[1])
    return _pdf_resp(data, f"paychecks-{run_id}.pdf")


@v1.get("/payroll/runs/{run_id}/dd.csv", tags=["payroll"], dependencies=[PR_SETUP], summary="Direct deposit list (CSV)")
def get_payroll_dd_csv(run_id: int, db: DB, cid: CID, actor: ACTOR):
    ops.audit(db, cid, "payroll.dd_export", "payroll_run", run_id, actor[0], actor[1], {"format": "csv"})
    return Response(pr_svc.dd_csv(db, cid, run_id), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="direct-deposit-{run_id}.csv"'})


@v1.get("/payroll/runs/{run_id}/dd.ach", tags=["payroll"], dependencies=[PR_SETUP],
        summary="Direct deposit NACHA PPD file - send a prenote / test file to your bank before using it live")
def get_payroll_dd_ach(run_id: int, db: DB, cid: CID, actor: ACTOR):
    ops.audit(db, cid, "payroll.dd_export", "payroll_run", run_id, actor[0], actor[1], {"format": "nacha"})
    return Response(pr_svc.dd_nacha(db, cid, run_id), media_type="text/plain",
                    headers={"Content-Disposition": f'attachment; filename="direct-deposit-{run_id}.ach"'})


@v1.patch("/payroll/paychecks/{paycheck_id}", tags=["payroll"], dependencies=[PR_ENTER],
          summary="Other pay, check / direct deposit, tax overrides (draft payroll only)")
def patch_paycheck(paycheck_id: int, body: dict, db: DB, cid: CID, actor: ACTOR):
    return pr_svc.update_paycheck(db, cid, paycheck_id, body, actor[0], actor[1])


@v1.get("/payroll/paychecks/{paycheck_id}/time", tags=["payroll"], dependencies=[PR_VIEW])
def get_paycheck_time(paycheck_id: int, db: DB, cid: CID):
    pr_svc._pc(db, cid, paycheck_id)
    return pr_svc.time_lines(db, cid, paycheck_id)


@v1.post("/payroll/paychecks/{paycheck_id}/void", tags=["payroll"], dependencies=[need_all("payroll.enter", "checks.void")],
         summary="Void a paycheck: reversing PR entry on the void date; its time can be paid again")
def post_void_paycheck(paycheck_id: int, body: dict, db: DB, cid: CID, actor: ACTOR):
    out = pr_svc.void_paycheck(db, cid, paycheck_id, body, actor[0], actor[1])
    _gl_sync(db, cid)
    return out


@v1.get("/payroll/reports/{kind}", tags=["payroll"], dependencies=[PR_VIEW],
        summary="Payroll exports for your payroll service (no e-filing): register, 941, 940, ms-withholding, ms-ui, w2")
def get_payroll_report(kind: str, db: DB, cid: CID, p: P, actor: ACTOR, year: int = Query(2026, ge=2000, le=2100),
                       quarter: Optional[int] = None, start: Optional[str] = None, end: Optional[str] = None,
                       format: str = "json"):
    reveal = format == "csv" and p.can("payroll.setup")
    if kind == "register":
        d = pr_svc.register_report(db, cid, _d_or_none(start) or date(year, 1, 1), _d_or_none(end) or date(year, 12, 31))
    elif kind == "941":
        d = pr_svc.report_941(db, cid, year, quarter or 1)
    elif kind == "940":
        d = pr_svc.report_940(db, cid, year)
    elif kind == "ms-withholding":
        d = pr_svc.report_ms_withholding(db, cid, year, quarter)
    elif kind == "ms-ui":
        d = pr_svc.report_ms_ui(db, cid, year, quarter or 1, reveal)
    elif kind == "w2":
        d = {**pr_svc.report_w2(db, cid, year), "rows": pr_svc._w2_rows(db, cid, year, reveal)}
    else:
        raise HTTPException(404, "Unknown payroll report")
    if format != "csv":
        return d
    if reveal:
        ops.audit(db, cid, "payroll.export", "payroll_report", None, actor[0], actor[1], {"kind": kind, "year": year, "quarter": quarter})
    body = pr_svc.to_csv(d["rows"]) if d.get("rows") else pr_svc.summary_csv(d)
    return Response(body, media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="payroll-{kind}-{year}.csv"'})


@v1.get("/payroll/worksheets/{kind}.pdf", tags=["payroll"], dependencies=[PR_VIEW],
        summary="v8.28.0: printable WORKSHEETS (not official forms) - 941 (quarter), w2 (year), ms-89-140 (year)")
def get_payroll_worksheet(kind: Literal["941", "w2", "ms-89-140"], db: DB, cid: CID, p: P, actor: ACTOR,
                          year: int = Query(2026, ge=2000, le=2100), quarter: int = Query(1, ge=1, le=4), reveal: bool = False):
    from ..services import payroll_forms
    if kind == "941":
        pdf, name = payroll_forms.f941_pdf(db, cid, year, quarter)
    elif kind == "w2":
        rv = bool(reveal and p.can("payroll.setup"))
        pdf, name = payroll_forms.w2_pdf(db, cid, year, rv)
        if rv:
            ops.audit(db, cid, "payroll.export", "payroll_report", None, actor[0], actor[1], {"kind": "w2-pdf", "year": year})
    else:
        pdf, name = payroll_forms.ms_89140_pdf(db, cid, year)
    return _pdf_resp(pdf, name)


# ============================================================================= Phase 32 (v8.16.0): Reports menu
from ..services import reports as rep_svc  # noqa: E402


def _rep_query(request: Request) -> dict:
    return {k: v for k, v in request.query_params.items()}


def _rep_doc(key: str, request: Request, db, cid: int, p: Principal) -> dict:
    rep_svc.check(p, key)
    _gl_sync(db, cid)
    return rep_svc.run(db, cid, p, key, _rep_query(request))


@v1.get("/reports", tags=["reports"],
        summary="Reports menu: Sage-style numbered groups this login may open (numbers are this app's labels only)")
def get_reports_menu(p: P):
    return rep_svc.menu(p)


@v1.get("/reports/{key}", tags=["reports"], summary="Run a report: date / period filters as query parameters; JSON table")
def get_report(key: str, request: Request, db: DB, cid: CID, p: P):
    return _rep_doc(key, request, db, cid, p)


@v1.get("/reports/{key}/pdf", tags=["reports"], summary="Report as a print-ready PDF (needs the Print right)")
def get_report_pdf(key: str, request: Request, db: DB, cid: CID, p: P):
    if not p.can("reports.print"):
        raise PermissionError(rep_svc.PRINT_DENIED)
    doc = _rep_doc(key, request, db, cid, p)
    return _pdf_resp(rep_svc.to_pdf(doc), rep_svc.file_name(doc, "pdf"))


@v1.get("/reports/{key}/csv", tags=["reports"], summary="Report as CSV (needs the Print right)")
def get_report_csv(key: str, request: Request, db: DB, cid: CID, p: P):
    if not p.can("reports.print"):
        raise PermissionError(rep_svc.PRINT_DENIED)
    doc = _rep_doc(key, request, db, cid, p)
    return _download(rep_svc.to_csv(doc), rep_svc.file_name(doc, "csv"), "text/csv")


# ----------------------------------------------------------------------------- Phase 36 (v8.20.0): On-Screen Takeoff
_TVIEW, _TEDIT = need("takeoff.view"), need("takeoff.edit")


@v1.get("/takeoff", tags=["takeoff"], dependencies=[_TVIEW], summary="A job's takeoff: sheets + scales, items with measurements and totals, assembly library")
def takeoff_job(job_id: int, p: P, db: DB):
    return takeoff.job_takeoff(db, p.company_id, job_id)


@v1.get("/takeoff/sources", tags=["takeoff"], dependencies=[_TVIEW], summary="Plan PDFs the job's takeoff can open (Plan Room sheets + job PDF files)")
def takeoff_sources(job_id: int, p: P, db: DB):
    return takeoff.sources(db, p.company_id, job_id)


@v1.get("/takeoff/source/{kind}/{source_id}/file", tags=["takeoff"], dependencies=[_TVIEW], summary="The plan PDF bytes (for pdf.js)")
def takeoff_source_file(kind: str, source_id: int, p: P, db: DB):
    data, name = takeoff.source_bytes(db, p.company_id, kind, source_id)
    return Response(data, media_type="application/pdf", headers={"Cache-Control": "private, max-age=3600",
                    "Content-Disposition": f'inline; filename="{name.replace(chr(34), "")}"'})


@v1.put("/takeoff/sheets", tags=["takeoff"], dependencies=[_TEDIT], summary="Open / calibrate a sheet page: scale {standard} or {p1, p2, feet, inches}")
def takeoff_sheet_put(body: dict, p: P, db: DB, actor: ACTOR):
    return takeoff.save_sheet(db, p.company_id, body or {}, actor[0])


@v1.post("/takeoff/items", status_code=201, tags=["takeoff"], dependencies=[_TEDIT], summary="New takeoff item / layer")
def takeoff_item_post(body: dict, p: P, db: DB, actor: ACTOR):
    return takeoff.save_item(db, p.company_id, body or {}, actor[0])


@v1.patch("/takeoff/items/{item_id}", tags=["takeoff"], dependencies=[_TEDIT], summary="Edit a takeoff item")
def takeoff_item_patch(item_id: int, body: dict, p: P, db: DB, actor: ACTOR):
    return takeoff.save_item(db, p.company_id, body or {}, actor[0], item_id)


@v1.delete("/takeoff/items/{item_id}", tags=["takeoff"], dependencies=[_TEDIT], summary="Delete a takeoff item and its measurements")
def takeoff_item_delete(item_id: int, p: P, db: DB, actor: ACTOR):
    return takeoff.delete_item(db, p.company_id, item_id, actor[0])


@v1.post("/takeoff/measures", status_code=201, tags=["takeoff"], dependencies=[_TEDIT], summary="Add a measurement (item_id, sheet_id, points, holes)")
def takeoff_measure_post(body: dict, p: P, db: DB, actor: ACTOR):
    return takeoff.save_measure(db, p.company_id, body or {}, actor[0])


@v1.patch("/takeoff/measures/{measure_id}", tags=["takeoff"], dependencies=[_TEDIT], summary="Move a measurement's points")
def takeoff_measure_patch(measure_id: int, body: dict, p: P, db: DB, actor: ACTOR):
    return takeoff.save_measure(db, p.company_id, body or {}, actor[0], measure_id)


@v1.delete("/takeoff/measures/{measure_id}", tags=["takeoff"], dependencies=[_TEDIT], summary="Delete a measurement")
def takeoff_measure_delete(measure_id: int, p: P, db: DB, actor: ACTOR):
    return takeoff.delete_measure(db, p.company_id, measure_id, actor[0])


@v1.get("/takeoff/assemblies", tags=["takeoff"], dependencies=[_TVIEW], summary="The company's assembly library (starter set seeded once)")
def takeoff_asm_list(p: P, db: DB):
    return takeoff.list_assemblies(db, p.company_id)


@v1.post("/takeoff/assemblies", status_code=201, tags=["takeoff"], dependencies=[_TEDIT], summary="New assembly")
def takeoff_asm_post(body: dict, p: P, db: DB, actor: ACTOR):
    return takeoff.save_assembly(db, p.company_id, body or {}, actor[0])


@v1.patch("/takeoff/assemblies/{asm_id}", tags=["takeoff"], dependencies=[_TEDIT], summary="Edit an assembly")
def takeoff_asm_patch(asm_id: int, body: dict, p: P, db: DB, actor: ACTOR):
    return takeoff.save_assembly(db, p.company_id, body or {}, actor[0], asm_id)


@v1.delete("/takeoff/assemblies/{asm_id}", tags=["takeoff"], dependencies=[_TEDIT], summary="Delete an assembly (refused while items use it)")
def takeoff_asm_delete(asm_id: int, p: P, db: DB, actor: ACTOR):
    return takeoff.delete_assembly(db, p.company_id, asm_id, actor[0])


@v1.post("/takeoff/send-to-estimate", tags=["takeoff"], dependencies=[need_all("takeoff.edit", "estimates.manage")],
         summary="Send to Estimate: upsert the takeoff's lines on the job's estimate (no duplicates; MS tax by the estimate's rules)")
def takeoff_send(body: dict, p: P, db: DB, actor: ACTOR):
    b = body or {}
    return takeoff.send_to_estimate(db, p.company_id, int(b.get("job_id") or 0), actor[0], b.get("estimate_id"))


@v1.get("/takeoff/export.csv", tags=["takeoff"], dependencies=[_TVIEW], summary="Takeoff CSV")
def takeoff_csv(job_id: int, p: P, db: DB):
    return Response(takeoff.export_csv(db, p.company_id, job_id), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="takeoff-job{job_id}.csv"'})


@v1.get("/takeoff/export.pdf", tags=["takeoff"], dependencies=[_TVIEW], summary="Takeoff PDF: summary + marked-up sheets")
def takeoff_pdf(job_id: int, p: P, db: DB):
    return Response(takeoff.export_pdf(db, p.company_id, job_id), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="takeoff-job{job_id}.pdf"'})


# v8.31.0 Photo mode (AI photo staging / remodel) - routes live in api/photo_mode.py
from . import photo_mode as _photo_mode_routes  # noqa: E402
_photo_mode_routes.register(v1, P, DB, ACTOR, need)

# v8.43.0 Plan from photos (floor plan drawn from customer photos / a sketch) - routes live in api/plan_photos.py
from . import plan_photos as _plan_photos_routes  # noqa: E402
_plan_photos_routes.register(v1, P, DB, ACTOR, need)
# ----------------------------------------------------------------------------- v8.56.0: Bids
from ..services import bids as bids_svc  # noqa: E402


@v1.get("/bids", tags=["bids"], dependencies=[EST], summary="Bids (due-soon first), invited subs and outcomes")
def get_bids(db: DB, cid: CID, outcome: Optional[str] = None):
    return bids_svc.list_bids(db, cid, outcome)


@v1.post("/bids", status_code=201, tags=["bids"], dependencies=[EST])
def post_bid(body: dict, db: DB, cid: CID, actor: ACTOR):
    return bids_svc.create_bid(db, cid, body, *actor)


@v1.get("/bids/{bid_id}", tags=["bids"], dependencies=[EST])
def get_bid(bid_id: int, db: DB, cid: CID):
    return bids_svc.serialize_bid(db, bids_svc.get_bid(db, cid, bid_id))


@v1.patch("/bids/{bid_id}", tags=["bids"], dependencies=[EST])
def patch_bid(bid_id: int, body: dict, db: DB, cid: CID, actor: ACTOR):
    return bids_svc.update_bid(db, cid, bid_id, body, *actor)


@v1.post("/bids/{bid_id}/invites", status_code=201, tags=["bids"], dependencies=[EST])
def post_bid_invite(bid_id: int, body: dict, db: DB, cid: CID, actor: ACTOR):
    return bids_svc.add_invite(db, cid, bid_id, body, *actor)


@v1.patch("/bid-invites/{invite_id}", tags=["bids"], dependencies=[EST])
def patch_bid_invite(invite_id: int, body: dict, db: DB, cid: CID, actor: ACTOR):
    return bids_svc.update_invite(db, cid, invite_id, body, *actor)


@v1.get("/bids/{bid_id}/leveling", tags=["bids"], dependencies=[EST],
        summary="Bid leveling: quotes side by side by CSI division / scope, low quote, spread, picked sub")
def get_bid_leveling(bid_id: int, db: DB, cid: CID):
    from ..services import bid_leveling as lvl
    return lvl.leveling(db, cid, bid_id)


@v1.patch("/bid-invites/{invite_id}/leveling", tags=["bids"], dependencies=[EST],
          summary="Bid leveling: scope, inclusions, exclusions, pick this sub for its scope")
def patch_bid_leveling(invite_id: int, body: dict, db: DB, cid: CID, actor: ACTOR):
    from ..services import bid_leveling as lvl
    return lvl.update_leveling(db, cid, invite_id, body, *actor)


@v1.get("/bids/{bid_id}/leveling.pdf", tags=["bids"], dependencies=[EST], summary="Branded Calhoun & Co bid leveling sheet PDF")
def get_bid_leveling_pdf(bid_id: int, db: DB, cid: CID):
    from ..services import bid_leveling as lvl
    pdf, name = lvl.leveling_pdf(db, cid, bid_id)
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@v1.get("/bids/{bid_id}/proposal", tags=["bids"], dependencies=[EST], summary="Bid proposal built from the leveled bid")
def get_bid_proposal(bid_id: int, db: DB, cid: CID):
    from ..services import bid_proposal as bp
    return bp.proposal(db, cid, bid_id)


@v1.patch("/bids/{bid_id}/proposal", tags=["bids"], dependencies=[EST], summary="Bid proposal settings")
def patch_bid_proposal(bid_id: int, body: dict, db: DB, cid: CID, actor: ACTOR):
    from ..services import bid_proposal as bp
    return bp.save_settings(db, cid, bid_id, body, *actor)


@v1.get("/bids/{bid_id}/proposal.pdf", tags=["bids"], dependencies=[EST], summary="Branded Calhoun & Co bid proposal PDF")
def get_bid_proposal_pdf(bid_id: int, db: DB, cid: CID):
    from ..services import bid_proposal as bp
    pdf, name = bp.proposal_pdf(db, cid, bid_id)
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@v1.post("/bids/{bid_id}/convert-to-job", tags=["bids"], dependencies=[EST, need("jobs.manage")],
         summary="Won bid -> job (through the linked estimate when there is one)")
def post_bid_convert(bid_id: int, db: DB, cid: CID, actor: ACTOR, body: Optional[dict] = None):
    return bids_svc.convert_to_job(db, cid, bid_id, body or {}, *actor)


app.include_router(auth_router)
app.include_router(v1)


# ----------------------------------------------------------------------------- v8.30.0: tester logins + render feedback loop
from ..services import tester_feedback as tfb  # noqa: E402


def _tf_owner(p: P) -> None:
    if p.role != "owner":
        raise HTTPException(403, "Only an owner can manage testers and approve render defaults")


@v1.get("/tester/me", tags=["testers"], summary="v8.30.0: tester login - own monthly render cap and usage")
def tester_me(p: P, db: DB):
    return tfb.cap_status(db, p)


@v1.post("/tester/need-more", tags=["testers"],
         summary="v8.65.0: tester tapped 'Need more?' - instantly grants 3 bonus finals and 10 bonus drafts, once per 24 hours; recorded for staff (no email)")
def tester_need_more(p: P, db: DB, body: Optional[dict] = None):
    try:
        return tfb.request_more(db, p, (body or {}).get("limit_kind"))
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from None


@v1.get("/tester/projects", tags=["testers"], summary="v8.30.0: tester login - ONLY this tester's own private projects")
def tester_projects(p: P, db: DB):
    return tfb.list_projects(db, p)


@v1.post("/tester/projects", tags=["testers"], status_code=201,
         summary="v8.30.0: tester login - 'Name your project': make a new private project (name, project_type)")
def tester_project_create(body: dict, p: P, db: DB):
    b = body or {}
    return tfb.create_project(db, p, str(b.get("name") or ""), str(b.get("project_type") or "residential"))


@v1.get("/tester/preferences", tags=["testers"],
        summary="v8.30.0: my personal render preferences (fixes I kept asking for, applied to my own new drafts)")
def tester_prefs(p: P, db: DB):
    return {"preferences": tfb.my_preferences(db, p)}


@v1.patch("/tester/preferences/{pref_id}", tags=["testers"], summary="v8.30.0: turn one of my personal preferences on / off")
def tester_pref_set(pref_id: int, body: dict, p: P, db: DB):
    return tfb.set_preference(db, p, pref_id, bool((body or {}).get("enabled", True)))


@v1.get("/render-feedback/testers", tags=["testers"], summary="OWNER: tester logins with cap and this month's usage")
def rf_testers(p: P, db: DB):
    if p.role not in ("owner", "pm", "bookkeeper", "superintendent"):
        raise HTTPException(403, "Only staff can manage testers")
    return tfb.list_testers(db, p)


@v1.post("/render-feedback/testers", tags=["testers"], status_code=201,
         summary="OWNER: create a tester login (email, name, password optional - generated if blank, monthly_cap default 30)")
def rf_tester_create(body: dict, p: P, db: DB, actor: ACTOR):
    _tf_owner(p)
    b = body or {}
    return tfb.create_tester(db, p, actor[0], email=str(b.get("email") or ""), name=str(b.get("name") or ""),
                             password=b.get("password") or None, monthly_cap=b.get("monthly_cap"), notes=b.get("notes"))


@v1.patch("/render-feedback/testers/{user_id}", tags=["testers"],
          summary="OWNER: change a tester's monthly cap, notes, on/off, name, or set a new password for that tester")
def rf_tester_update(user_id: int, body: dict, p: P, db: DB, actor: ACTOR):
    if p.role not in ("owner", "pm", "bookkeeper", "superintendent"):
        raise HTTPException(403, "Only staff can manage testers")
    return tfb.update_tester(db, p, actor[0], user_id, body or {})


@v1.get("/render-feedback/log", tags=["testers"], summary="OWNER: render change log for the last N days")
def rf_log(p: P, db: DB, days: int = 7, limit: int = 500, user_id: Optional[int] = None):
    _tf_owner(p)
    return tfb.change_log(db, p, days, limit, user_id)


@v1.get("/render-feedback/queue", tags=["testers"],
        summary="OWNER: approval queue - similar fixes grouped across people (status=pending|approved|rejected|all)")
def rf_queue(p: P, db: DB, status: str = "pending"):
    _tf_owner(p)
    return tfb.approval_queue(db, p, status)


@v1.post("/render-feedback/queue/decide", tags=["testers"],
         summary="OWNER: approve / reject a suggested global default (fix_key, decision approved|rejected|pending, note). "
                 "Approving only records it; nothing changes defaults automatically.")
def rf_decide(body: dict, p: P, db: DB, actor: ACTOR):
    _tf_owner(p)
    b = body or {}
    return tfb.decide(db, p, actor[0], str(b.get("fix_key") or ""), str(b.get("decision") or ""), b.get("note"))


@v1.patch("/render-feedback/approved/{suggestion_id}", tags=["testers"],
          summary="OWNER: mark an approved default as built into the render defaults (done, note)")
def rf_engine(suggestion_id: int, body: dict, p: P, db: DB, actor: ACTOR):
    _tf_owner(p)
    b = body or {}
    return tfb.mark_engine_default(db, p, actor[0], suggestion_id, bool(b.get("done", True)), b.get("note"))


@v1.get("/render-feedback/approved", tags=["testers"], summary="OWNER: approved global defaults (to turn into engine defaults)")
def rf_approved(p: P, db: DB):
    _tf_owner(p)
    return tfb.approved_defaults(db, p)


@v1.get("/render-feedback/summary", tags=["testers"],
        summary="OWNER: tester summary for the last N days - most common fixes, things the app couldn't do, tester usage vs cap. "
                "format=json (default) or text (plain text, for the weekly summary).")
def rf_summary(p: P, db: DB, days: int = 7, format: str = "json"):
    _tf_owner(p)
    s = tfb.summary(db, p, days)
    if str(format).lower() in ("text", "txt", "plain"):
        return Response(tfb.summary_text(s), media_type="text/plain; charset=utf-8")
    return s



# ----------------------------------------------------------------------------- MCP over HTTP (/mcp), API-key protected
def _mcp_api_key_ok(request: Request) -> Optional[JSONResponse]:
    """None if the caller may use /mcp, otherwise the 401 JSON response to send."""
    expected = (os.environ.get("CONTRACTOR_OPS_API_KEY") or "").strip()
    supplied = [v for v in (request.headers.get("x-api-key"), _bearer(request.headers.get("authorization"))) if v]
    if expected:
        if any(hmac.compare_digest(v.encode("utf-8"), expected.encode("utf-8")) for v in supplied):
            return None
        return JSONResponse({"detail": "Missing or invalid API key"}, status_code=401,
                            headers={"WWW-Authenticate": "Bearer"})
    if not auth.auth_required():
        return None                                   # dev mode only (CONTRACTOR_OPS_AUTH_REQUIRED=false)
    return JSONResponse({"detail": "Set CONTRACTOR_OPS_API_KEY to enable remote MCP access"}, status_code=401,
                        headers={"WWW-Authenticate": "Bearer"})


async def mcp_gateway(scope, receive, send):
    """ASGI wrapper: API-key check, then hand /mcp and /mcp/ to the MCP Streamable HTTP app (no redirects)."""
    if scope["type"] != "http":
        return
    request = Request(scope, receive)
    denied = _mcp_api_key_ok(request)
    if denied is not None:
        await denied(scope, receive, send)
        return
    inner = _mcp_mount.starlette_app
    if inner is None:
        await JSONResponse({"detail": "MCP server is not running"}, status_code=503)(scope, receive, send)
        return
    sub = dict(scope)
    sub["path"] = "/mcp"                              # /mcp/ is served as /mcp, no 307 redirect
    sub["raw_path"] = b"/mcp"
    sub["root_path"] = ""
    await inner(sub, receive, send)


class _MCPGatewayApp:
    """Class instance => Starlette treats it as a raw ASGI app (a plain function would be a request handler)."""

    async def __call__(self, scope, receive, send):
        await mcp_gateway(scope, receive, send)


mcp_gateway_app = _MCPGatewayApp()

from starlette.routing import Route  # noqa: E402

for _p in ("/mcp", "/mcp/"):
    app.router.routes.append(Route(_p, endpoint=mcp_gateway_app,
                                   methods=["GET", "POST", "DELETE", "OPTIONS", "HEAD"]))

# Phase 14: public legal pages (Intuit Developer production) - registered before the static mount below
app.include_router(legal.router)

@app.middleware("http")
async def _static_no_cache(request, call_next):
    """v8.9.2: browsers must revalidate the app shell (HTML/JS/CSS) every time, so installed apps never keep an old build."""
    response = await call_next(request)
    path = request.url.path
    if path in ("/", "/index.html") or path.endswith((".html", ".js", ".css", ".webmanifest")):
        response.headers["Cache-Control"] = "no-cache"
    return response


# v8.54.0: Plan2Photo app mode (APP_MODE=plan2photo on its own Railway service). Outermost middleware; a no-op otherwise.
from . import plan2photo as _p2p  # noqa: E402
app.include_router(_p2p.router)
app.include_router(_p2p.staff_router)
from . import try_free as _p2p_try  # noqa: E402  (v8.69.0 Plan2Photo "Try it free")
app.include_router(_p2p_try.router)
app.include_router(_p2p_try.internal_router)
app.include_router(_p2p_try.staff_router)
from . import p2p_assistant as _p2p_ai  # noqa: E402  (Plan2Photo AI design assistant)
app.include_router(_p2p_ai.router)
app.middleware("http")(_p2p.middleware)

if FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")


def _custom_openapi():
    """Document X-API-Key / Bearer auth so ChatGPT Actions (and other clients) can see how to authenticate."""
    if app.openapi_schema:
        return app.openapi_schema
    schema = _default_openapi()
    schemes = schema.setdefault("components", {}).setdefault("securitySchemes", {})
    schemes["ApiKeyAuth"] = {"type": "apiKey", "in": "header", "name": "X-API-Key",
                             "description": "CONTRACTOR_OPS_API_KEY sent as the X-API-Key header."}
    schemes["BearerAuth"] = {"type": "http", "scheme": "bearer",
                             "description": "CONTRACTOR_OPS_API_KEY sent as 'Authorization: Bearer <key>'."}
    for path, ops_ in schema.get("paths", {}).items():
        if path.startswith("/v1/") and not path.startswith("/v1/auth/login") and path != "/v1/auth/config":
            for op in ops_.values():
                if isinstance(op, dict):
                    op["security"] = [{"ApiKeyAuth": []}, {"BearerAuth": []}]
    schema["paths"]["/mcp"] = {"post": {
        "tags": ["mcp"], "operationId": "mcp_streamable_http",
        "summary": "MCP Streamable HTTP endpoint for Grok (JSON-RPC; requires the API key)",
        "description": "Model Context Protocol endpoint. Use an MCP client, not ChatGPT Actions. "
                       "Send X-API-Key or Authorization: Bearer with CONTRACTOR_OPS_API_KEY.",
        "security": [{"ApiKeyAuth": []}, {"BearerAuth": []}],
        "responses": {"200": {"description": "MCP JSON-RPC response"},
                      "401": {"description": "Missing or invalid API key"}}}}
    app.openapi_schema = schema
    return schema


_default_openapi = app.openapi
app.openapi = _custom_openapi
