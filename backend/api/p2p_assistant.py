"""Plan2Photo(TM) AI Assistant REST API (/v1/p2p/assistant/*, APP_MODE=plan2photo only)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import auth
from ..database import SessionLocal
from ..services import p2p_assistant as svc
from ..services import try_free as tf
from ..services import try_guest as gs
from . import plan2photo as p2p_api
from . import try_free as try_api

router = APIRouter(
    prefix="/v1/p2p/assistant",
    tags=["plan2photo-assistant"],
    include_in_schema=False,
    dependencies=[Depends(p2p_api._p2p_only)],
)


class HistoryItem(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(min_length=1, max_length=2000)


class ChatBody(BaseModel):
    message: str = Field(min_length=1, max_length=1600)
    history: list[HistoryItem] = Field(default_factory=list)
    context: dict[str, Any] = Field(default_factory=dict)


def _auth_context(request: Request, db: Session) -> tuple[Any, bool, str, str]:
    token = request.cookies.get(auth.SESSION_COOKIE)
    if not token:
        h = request.headers.get("authorization") or ""
        token = h[7:].strip() if h.lower().startswith("bearer ") else None
    if not token:
        raise HTTPException(401, "Sign in to use the Plan2Photo AI assistant")
    pr = auth.principal_from_token(db, token)
    if pr is None:
        raise HTTPException(401, "Session expired - please sign in again")
    if getattr(pr, "role", "") != p2p_api.ACCOUNT_ROLE:
        raise HTTPException(403, "Plan2Photo accounts only")

    is_guest = gs.is_guest_user(db, getattr(pr, "user_id", None))
    if is_guest:
        dev = (request.cookies.get(try_api.COOKIE) or "").strip()
        actor_key = tf.hash_key("dev", dev) if dev else f"guest:{pr.user_id}"
        ip_key = tf.hash_key("ip", try_api.client_ip(request))
    else:
        actor_key = f"u:{pr.user_id}"
        ip_key = ""
    return pr, is_guest, actor_key, ip_key


@router.get("/status")
def assistant_status(request: Request):
    db = SessionLocal()
    try:
        _pr, is_guest, actor_key, ip_key = _auth_context(request, db)
        info = svc.provider_info()
        usage = svc.usage_status(db, is_guest, actor_key, ip_key)
        return {
            "enabled": info["configured"],
            "provider": info["provider"],
            "model": info["model"],
            **usage,
        }
    finally:
        db.close()


@router.post("/chat")
def assistant_chat(body: ChatBody, request: Request):
    db = SessionLocal()
    try:
        _pr, is_guest, actor_key, ip_key = _auth_context(request, db)
        return svc.chat(
            db,
            message=body.message,
            history=[{"role": h.role, "content": h.content} for h in body.history],
            context=body.context or {},
            is_guest=is_guest,
            actor_key=actor_key,
            ip_key=ip_key,
        )
    except svc.AssistantLimitReached as exc:
        return JSONResponse(
            {
                "detail": str(exc),
                "reason": exc.reason,
                "free_try": exc.free_try,
                "waitlist_url": tf.waitlist_url(),
            },
            status_code=429,
        )
    except svc.AssistantError as exc:
        raise HTTPException(exc.status_code, str(exc)) from None
    finally:
        db.close()
