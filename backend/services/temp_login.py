"""v8.23.0: shared temporary login for the office app and the Calhoun Field app.

Mark's request (Dec 14, 2026): every login gets the same temporary password and temporary PIN, sent to the team in one
email. The first time a person signs in with the temporary credentials they must choose their own password AND their own
PIN before they can do anything else (enforced on the server, see api/main.py must_change_guard).

- Temporary password: Calhoun1 (override with env CONTRACTOR_OPS_TEMP_PASSWORD). Temporary PIN: 1111 (env
  CONTRACTOR_OPS_TEMP_PIN). Both are stored hashed exactly like normal passwords (scrypt) and PINs (PBKDF2-SHA256).
- New password: at least 8 characters and not the temporary password.
- New PIN: exactly 4 digits (the clock PIN has always been 4 digits) and not the temporary PIN (or 111).
- The rollout to existing active logins runs ONCE per database (marker row in app_meta), at startup.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from .operations import NotFoundError, ValidationError, audit

ROLLOUT_KEY = "temp_login_rollout_v8_23"


def temp_password() -> str:
    return os.environ.get("CONTRACTOR_OPS_TEMP_PASSWORD") or "Calhoun1"


def temp_pin() -> str:
    return os.environ.get("CONTRACTOR_OPS_TEMP_PIN") or "1111"


def rollout_enabled() -> bool:
    return os.environ.get("CONTRACTOR_OPS_TEMP_LOGIN_ROLLOUT", "true").strip().lower() not in ("0", "false", "no", "off")


# ----------------------------------------------------------------------------- hashing (same formats as backend/auth.py)
def hash_any_pin(pin: str) -> str:
    """Salted PBKDF2-HMAC-SHA256 like auth.hash_pin, but accepts the 3-digit temporary PIN too."""
    from ..auth import PIN_ITERATIONS
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, PIN_ITERATIONS, dklen=32)
    return "$".join(["pbkdf2_sha256", str(PIN_ITERATIONS), base64.b64encode(salt).decode(), base64.b64encode(dk).decode()])


def pin_matches(pin: Optional[str], stored: Optional[str]) -> bool:
    if not pin or not stored:
        return False
    try:
        algo, iters, salt, want = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", str(pin).encode("utf-8"), base64.b64decode(salt), int(iters), dklen=32)
        return hmac.compare_digest(dk, base64.b64decode(want))
    except (ValueError, TypeError):
        return False


def must_change(u: Optional[m.UserAccount]) -> bool:
    return bool(u is not None and getattr(u, "must_change_credentials", False))


# ----------------------------------------------------------------------------- setting the temporary credentials
def apply_temporary(session: Session, u: m.UserAccount) -> None:
    from .. import auth
    u.password_hash = auth.hash_password(temp_password())
    if u.role != "subcontractor":                 # subcontractor portal logins never use the time clock / PIN
        u.clock_pin_hash = hash_any_pin(temp_pin())
    u.must_change_credentials = True
    auth.clear_pin_failures(u.id)


def rollout_existing_users(session: Session) -> Optional[list[dict]]:
    """One-time: every existing ACTIVE login gets the temporary password + PIN with must-change on. Returns the affected
    logins (id, username, role) the first time it runs, None when it already ran (or is switched off)."""
    if not rollout_enabled():
        return None
    if session.get(m.AppMeta, ROLLOUT_KEY) is not None:
        return None
    from .. import auth
    done = []
    for u in session.scalars(select(m.UserAccount).order_by(m.UserAccount.id)):
        if not u.active:
            continue
        apply_temporary(session, u)
        auth.revoke_all(session, u.id)
        audit(session, u.company_id, "user.temp_login_rollout", "user_account", u.id, "system", "system",
              {"username": u.username, "role": u.role})
        done.append({"id": u.id, "username": u.username, "display_name": u.display_name, "role": u.role,
                     "company_id": u.company_id})
    session.add(m.AppMeta(key=ROLLOUT_KEY, value=f"reset {len(done)} active logins"))
    session.flush()
    return done


def run_rollout_at_startup() -> Optional[list[dict]]:
    from ..database import SessionLocal
    with SessionLocal() as s:
        out = rollout_existing_users(s)
        s.commit()
    return out


# ----------------------------------------------------------------------------- validation of the new credentials
def check_new_password(pw: str, confirm: Optional[str] = None) -> None:
    from ..auth import MIN_PASSWORD_LEN
    if not pw or len(pw) < MIN_PASSWORD_LEN:
        raise ValidationError(f"Your new password must be at least {MIN_PASSWORD_LEN} characters")
    if len(pw) > 200:
        raise ValidationError("Your new password is too long")
    if hmac.compare_digest(pw, temp_password()):
        raise ValidationError("Your new password must be different from the temporary password")
    if confirm is not None and pw != confirm:
        raise ValidationError("The two new passwords do not match")


def pin_required_for(u: m.UserAccount) -> bool:
    return u.role != "subcontractor"


def check_new_pin(pin: str, confirm: Optional[str] = None) -> None:
    pin = (pin or "").strip()
    if pin in (temp_pin(), "1111", "111"):
        raise ValidationError("Your new PIN must be different from the temporary PIN")
    if not (len(pin) == 4 and pin.isdigit()):
        raise ValidationError("Your new PIN must be exactly 4 digits")
    if confirm is not None and pin != (confirm or "").strip():
        raise ValidationError("The two new PINs do not match")


def change_own_credentials(session: Session, user_id: int, *, new_password: str, new_pin: Optional[str],
                           confirm_password: Optional[str] = None, confirm_pin: Optional[str] = None,
                           keep_token: Optional[str] = None) -> m.UserAccount:
    """The signed-in user replaces the temporary password and PIN with their own. Other sessions are signed out."""
    from .. import auth
    u = session.get(m.UserAccount, int(user_id))
    if u is None or not u.active:
        raise NotFoundError("Login not found")
    if not must_change(u):
        raise ValidationError("Your password and PIN are already set. Ask the office if you need them reset.")
    check_new_password(new_password, confirm_password)
    need_pin = pin_required_for(u)
    if need_pin:
        check_new_pin(new_pin or "", confirm_pin)
    u.password_hash = auth.hash_password(new_password)
    if need_pin:
        u.clock_pin_hash = auth.hash_pin((new_pin or "").strip())
    u.must_change_credentials = False
    auth.clear_pin_failures(u.id)
    # sign out the user's other sessions; keep the one doing the change
    keep_hash = auth._hash_token(keep_token) if keep_token else None
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    for s in session.scalars(select(m.UserSession).where(m.UserSession.user_id == u.id, m.UserSession.revoked_at.is_(None))):
        if keep_hash is None or s.token_hash != keep_hash:
            s.revoked_at = now
    session.flush()
    audit(session, u.company_id, "user.own_credentials_set", "user_account", u.id, u.display_name, "web",
          {"username": u.username, "pin_set": need_pin})
    return u


def reset_to_temporary(session: Session, company_id: int, user_id: int, by, channel: str = "api") -> m.UserAccount:
    from .. import auth
    u = auth.get_user(session, company_id, user_id)
    if u.role == "owner" and by.role != "owner":
        raise PermissionError("Only an owner can reset an owner's login")
    apply_temporary(session, u)
    auth.revoke_all(session, u.id)
    session.flush()
    audit(session, company_id, "user.reset_to_temporary", "user_account", u.id, by.display_name or "API user", channel,
          {"username": u.username})
    return u


def status_for(session: Session, p) -> dict:
    if p.kind != "user" or p.user_id is None:
        return {"must_change_credentials": False}
    u = session.get(m.UserAccount, p.user_id)
    return {"must_change_credentials": must_change(u), "pin_required": pin_required_for(u) if u else True,
            "pin_length": 4}
