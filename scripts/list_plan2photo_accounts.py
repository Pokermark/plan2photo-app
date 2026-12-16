"""Staff-only list of Plan2Photo accounts (v8.56.0).

Run by staff from a machine that can read the Plan2Photo database, e.g. on the box:
    railway run -s plan2photo -- python -m scripts.list_plan2photo_accounts
or with PLAN2PHOTO_DATABASE_URL set. Read only: it never writes, and it prints no password hashes or secrets.
"""
from __future__ import annotations

import os
import sys

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend import models as m


def rows(db: Session) -> list[dict]:
    out = []
    for prof in db.scalars(select(m.TesterProfile)).all():
        notes = prof.notes or ""
        if not notes.startswith("plan2photo:"):
            continue
        u = db.get(m.UserAccount, prof.user_id)
        if u is None:
            continue
        out.append({"email": u.username, "kind": notes.split(":", 1)[1] or "tester",
                    "active": bool(getattr(u, "active", True)), "monthly_cap": prof.monthly_cap,
                    "created": str(getattr(prof, "created_at", "") or "")[:19]})
    return sorted(out, key=lambda r: r["email"])


def main(argv=None) -> int:
    url = os.environ.get("PLAN2PHOTO_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not url:
        print("Set PLAN2PHOTO_DATABASE_URL (or DATABASE_URL) to the Plan2Photo database.", file=sys.stderr)
        return 2
    with Session(create_engine(url, future=True)) as db:
        rs = rows(db)
    print(f"{len(rs)} Plan2Photo account(s)")
    for r in rs:
        print(f"{r['email']}\t{r['kind']}\t{'active' if r['active'] else 'inactive'}\tcap {r['monthly_cap']}\t{r['created']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
