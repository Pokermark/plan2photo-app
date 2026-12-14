"""Phase 8: one-time invite links and password-reset links.

- The token is secrets.token_urlsafe(32) (256 bits). ONLY its SHA-256 is stored; the plain link is returned once to the
  admin who made it. Links expire after 7 days (CONTRACTOR_OPS_INVITE_DAYS) and work exactly once (atomic UPDATE).
- Accepting an invite creates (or updates) the login, sets the password the person chose, adds subcontractor job access,
  and signs them in. Accepting a reset link sets a new password and signs out every other session.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from .. import auth
from .. import models as m
from ..auth import Principal
from .operations import ConflictError, NotFoundError, ServiceError, ValidationError, audit, get_employee, get_job


class GoneError(ServiceError):
    status_code = 410


def invite_ttl() -> timedelta:
    return timedelta(days=float(os.environ.get("CONTRACTOR_OPS_INVITE_DAYS", "7")))


def hash_token(token: str) -> str:
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return _aware(dt).isoformat() if dt else None


def job_ids_of(inv: m.UserInvite) -> list[int]:
    try:
        return [int(x) for x in json.loads(inv.assigned_job_ids_json or "[]")]
    except (ValueError, TypeError):
        return []


def status_of(inv: m.UserInvite, now: Optional[datetime] = None) -> str:
    now = now or datetime.now(timezone.utc)
    if inv.used_at:
        return "used"
    return "expired" if _aware(inv.expires_at) <= now else "pending"


def serialize_invite(inv: m.UserInvite) -> dict:
    """Never includes the token (it isn't stored)."""
    return {"invite_id": inv.id, "id": inv.id, "email": inv.email, "display_name": inv.display_name, "role": inv.role,
            "kind": inv.kind, "user_id": inv.user_id, "employee_id": inv.employee_id, "job_ids": job_ids_of(inv),
            "vendor_name": inv.vendor_name, "status": status_of(inv), "expires_at": _iso(inv.expires_at),
            "used_at": _iso(inv.used_at), "created_at": _iso(inv.created_at), "created_by_user_id": inv.created_by_user_id}


def create_invite(db: Session, p: Principal, *, email: Optional[str] = None, display_name: str = "",
                  role: Optional[str] = None, employee_id: Optional[int] = None, job_ids: Optional[list[int]] = None,
                  vendor_name: str = "", kind: str = "invite", user_id: Optional[int] = None) -> tuple[m.UserInvite, str]:
    cid = p.company_id
    existing: Optional[m.UserAccount] = None
    if user_id is not None:
        existing = auth.get_user(db, cid, user_id)                              # 404 for other companies
    elif email:
        u = db.scalar(select(m.UserAccount).where(m.UserAccount.username == email.strip().lower()))
        if u is not None and u.company_id != cid:
            raise ConflictError("That email already has a login with another company")
        existing = u
    if kind == "reset":
        if existing is None:
            raise NotFoundError("No login with that email - send an invite instead")
        if not existing.active:
            raise ValidationError("That login is turned off - turn it back on first")
        if existing.role == "owner" and p.role != "owner":
            raise PermissionError("Only an owner can reset an owner's password")
        email, role, display_name = existing.username, existing.role, existing.display_name
        employee_id, job_ids, vendor_name = existing.employee_id, [], ""
    else:
        email = (email or (existing.username if existing else "")).strip().lower()
        if "@" not in email or len(email) < 5 or " " in email:
            raise ValidationError("Enter a valid email address")
        role = role or (existing.role if existing else None)
        if role not in m.USER_ROLES:
            raise ValidationError(f"role must be one of {', '.join(m.USER_ROLES)}")
        if (role == "owner" or (existing is not None and existing.role == "owner")) and p.role != "owner":
            raise PermissionError("Only an owner can invite or change an owner login")
        if role == "subcontractor":
            employee_id = None
            job_ids = sorted({int(j) for j in (job_ids or [])})
            for j in job_ids:
                get_job(db, cid, j)                                             # 404 for jobs of other companies
        else:
            job_ids, vendor_name = [], ""
            if employee_id is not None:
                employee_id = get_employee(db, cid, employee_id).id
            elif existing is not None and existing.employee_id:
                employee_id = existing.employee_id
            if role == "field" and employee_id is None:
                raise ValidationError("Field logins must be linked to a crew member (employee_id)")
        display_name = (display_name or (existing.display_name if existing else "") or email.split("@")[0]).strip()[:120]
    # a new link replaces older unused links of the same kind for the same person
    db.execute(delete(m.UserInvite).where(m.UserInvite.company_id == cid, m.UserInvite.email == email,
                                          m.UserInvite.kind == kind, m.UserInvite.used_at.is_(None)))
    token = secrets.token_urlsafe(32)
    inv = m.UserInvite(company_id=cid, user_id=existing.id if existing else None, email=email, display_name=display_name,
                       role=role, kind=kind, employee_id=employee_id, token_hash=hash_token(token),
                       assigned_job_ids_json=json.dumps(job_ids or []), vendor_name=(vendor_name or "").strip()[:200],
                       created_by_user_id=p.user_id, expires_at=datetime.now(timezone.utc) + invite_ttl())
    db.add(inv)
    db.flush()
    audit(db, cid, f"auth.{kind}_link", "user_invite", inv.id, p.display_name or "API", "api",
          {"email": email, "role": role, "job_ids": job_ids or []})
    return inv, token


def list_invites(db: Session, company_id: int, days: int = 30) -> list[dict]:
    since = datetime.now(timezone.utc) - timedelta(days=days)
    rows = db.scalars(select(m.UserInvite).where(m.UserInvite.company_id == company_id,
                                                 (m.UserInvite.used_at.is_(None)) | (m.UserInvite.created_at >= since))
                      .order_by(m.UserInvite.id.desc()).limit(200))
    return [serialize_invite(i) for i in rows]


def revoke_invite(db: Session, p: Principal, invite_id: int) -> None:
    inv = db.get(m.UserInvite, int(invite_id))
    if inv is None or inv.company_id != p.company_id:
        raise NotFoundError(f"Invite {invite_id} not found")
    if inv.used_at:
        raise ConflictError("That link was already used")
    db.delete(inv)
    audit(db, p.company_id, "auth.invite_revoke", "user_invite", invite_id, p.display_name or "API", "api", {"email": inv.email})


def find_valid(db: Session, token: str) -> m.UserInvite:
    inv = db.scalar(select(m.UserInvite).where(m.UserInvite.token_hash == hash_token(token)))
    if inv is None:
        raise NotFoundError("This link isn't valid. Ask your office for a new one.")
    if inv.used_at:
        raise GoneError("This link was already used. Sign in, or ask your office for a new link.")
    if _aware(inv.expires_at) <= datetime.now(timezone.utc):
        raise GoneError("This link has expired. Ask your office for a new one.")
    return inv


def invite_info(db: Session, token: str) -> dict:
    inv = find_valid(db, token)
    co = db.get(m.Company, inv.company_id)
    return {"valid": True, "email": inv.email, "display_name": inv.display_name, "role": inv.role, "kind": inv.kind,
            "company_name": co.name if co else "", "expires_at": _iso(inv.expires_at)}


def accept(db: Session, token: str, password: str, user_agent: str = "") -> tuple[str, m.UserAccount]:
    inv = find_valid(db, token)
    auth._check_password(password)                     # same policy as everywhere (min 8 chars)
    now = datetime.now(timezone.utc)
    # single use, even if two phones tap the link at the same moment
    won = db.execute(update(m.UserInvite).where(m.UserInvite.id == inv.id, m.UserInvite.used_at.is_(None))
                     .values(used_at=now)).rowcount
    if won != 1:
        raise GoneError("This link was already used. Sign in, or ask your office for a new link.")
    cid = inv.company_id
    u = db.get(m.UserAccount, inv.user_id) if inv.user_id else \
        db.scalar(select(m.UserAccount).where(m.UserAccount.username == inv.email))
    if u is not None and u.company_id != cid:
        raise ConflictError("That email already has a login with another company")
    if inv.kind == "reset":
        if u is None or not u.active:
            raise GoneError("This login no longer exists or was turned off. Ask your office.")
        u.password_hash = auth.hash_password(password)
        u.must_change_credentials = False              # v8.23.0: they chose their own password
        auth.revoke_all(db, u.id)                      # every old session (e.g. a lost phone) is signed out
        db.flush()
        audit(db, cid, "auth.password_reset", "user_account", u.id, u.display_name, "web", {"via": "reset link"})
    else:
        if u is None:
            u = auth.create_user(db, cid, username=inv.email, password=password, role=inv.role,
                                 display_name=inv.display_name, employee_id=inv.employee_id, actor=inv.email, channel="web")
        else:
            u.password_hash = auth.hash_password(password)
            u.must_change_credentials = False
            u.role, u.active = inv.role, True
            u.display_name = inv.display_name or u.display_name
            u.employee_id = inv.employee_id if inv.role != "subcontractor" else None
            auth.revoke_all(db, u.id)
            db.flush()
            audit(db, cid, "user.update", "user_account", u.id, inv.email, "web", {"via": "invite link", "role": inv.role})
        if inv.role == "subcontractor":
            from .subportal import assign_jobs
            ids = [j for j in job_ids_of(inv) if (job := db.get(m.Job, j)) is not None and job.company_id == cid]
            if ids:
                assign_jobs(db, cid, u.id, ids, inv.vendor_name, actor=inv.email)
    auth._FAILS.pop(u.username, None)
    return auth.start_session(db, u, user_agent, how=f"{inv.kind} link"), u
