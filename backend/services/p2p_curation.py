"""Favorites and room-board collections for Plan2Photo(TM).

The browser stores the same shape in localStorage so guests and signed-out visitors keep working.
Signed-in accounts also read and write this module. Built-in room boards always come back, even
if a client omits them.
"""
from __future__ import annotations

import re
from typing import Any, Optional

from sqlalchemy.orm import Session

from ..models import utcnow
from ..p2p_curation_models import P2PCuration

BUILTIN: tuple[tuple[str, str], ...] = (
    ("kitchen", "Kitchen"),
    ("living_room", "Living Room"),
    ("master_bath", "Master Bath"),
    ("outdoor", "Outdoor"),
)
BUILTIN_IDS = {cid for cid, _name in BUILTIN}
_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
_MAX_IDS = 500
_MAX_BOARDS = 24
_NAME_MAX = 40


def _clean_name(name: Any) -> str:
    text = re.sub(r"[\x00-\x1f]", "", str(name or "")).strip()
    return text[:_NAME_MAX]


def _clean_ids(raw: Any) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    if not isinstance(raw, (list, tuple)):
        return out
    for item in raw:
        sid = str(item or "").strip()
        if not _ID.match(sid) or sid in seen:
            continue
        seen.add(sid)
        out.append(sid)
        if len(out) >= _MAX_IDS:
            break
    return out


def normalize(payload: Optional[dict]) -> dict:
    """Return a stable favorites + collections document. Built-in boards are always present."""
    data = payload if isinstance(payload, dict) else {}
    favorites = _clean_ids(data.get("favorites"))
    incoming = data.get("collections") if isinstance(data.get("collections"), list) else []
    builtin_items: dict[str, list[str]] = {cid: [] for cid, _name in BUILTIN}
    custom: list[dict] = []
    seen_custom: set[str] = set()
    for row in incoming:
        if not isinstance(row, dict):
            continue
        cid = str(row.get("id") or "").strip()
        ids = _clean_ids(row.get("item_ids"))
        if cid in BUILTIN_IDS:
            builtin_items[cid] = ids
            continue
        name = _clean_name(row.get("name"))
        if not _ID.match(cid) or cid in seen_custom or not name or row.get("builtin"):
            continue
        seen_custom.add(cid)
        custom.append({"id": cid, "name": name, "builtin": False, "item_ids": ids})
        if len(custom) >= _MAX_BOARDS:
            break
    collections = [
        {"id": cid, "name": name, "builtin": True, "item_ids": builtin_items[cid]}
        for cid, name in BUILTIN
    ]
    collections.extend(custom)
    return {"favorites": favorites, "collections": collections}


def empty_document() -> dict:
    return normalize({})


def public_view(user_id: int, doc: dict) -> dict:
    clean = normalize(doc)
    return {"ok": True, "user_id": int(user_id), "favorites": clean["favorites"], "collections": clean["collections"]}


def load(db: Session, user_id: int) -> dict:
    row = db.get(P2PCuration, int(user_id))
    if row is None:
        return empty_document()
    return normalize({"favorites": row.favorites or [], "collections": row.collections or []})


def save(db: Session, user_id: int, company_id: int, payload: Optional[dict]) -> dict:
    clean = normalize(payload)
    uid = int(user_id)
    row = db.get(P2PCuration, uid)
    if row is None:
        row = P2PCuration(user_id=uid, company_id=int(company_id), favorites=[], collections=[])
        db.add(row)
    row.company_id = int(company_id)
    row.favorites = clean["favorites"]
    row.collections = clean["collections"]
    row.updated_at = utcnow()
    db.flush()
    return clean
