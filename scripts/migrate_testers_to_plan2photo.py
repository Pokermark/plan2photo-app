"""Copy tester logins from the Contractor Ops database into the Plan2Photo database (v8.54.0).

Dry run by default: it only reads both databases and prints what it WOULD do (emails, caps, kinds - never passwords,
hashes or connection strings). Add --apply to write. Nobody is emailed or contacted; welcome / reset links wait for Mark.

    SOURCE_DATABASE_URL=...  TARGET_DATABASE_URL=...  python -m scripts.migrate_testers_to_plan2photo [--apply]

What is copied for each active or inactive tester login: email, display name, password hash (so the same password keeps
working), active flag, monthly cap and notes. Accounts that already exist in the target (same email) are skipped.
Projects, renders and photo edits are NOT copied yet (they reference Contractor Ops jobs; see the report for the plan).
"""
from __future__ import annotations

import argparse
import os
import sys

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session


def _engine(url: str):
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return create_engine(url, future=True)


def plan(source: Session, target: Session) -> list[dict]:
    from backend import models as m
    existing = {u for (u,) in target.execute(select(m.UserAccount.username))}
    out = []
    for u in source.scalars(select(m.UserAccount).where(m.UserAccount.role == "tester").order_by(m.UserAccount.id)):
        prof = source.scalar(select(m.TesterProfile).where(m.TesterProfile.user_id == u.id))
        out.append({"email": u.username, "name": u.display_name or "", "active": bool(u.active),
                    "monthly_cap": prof.monthly_cap if prof else None, "notes": (prof.notes if prof else None),
                    "action": "skip (already in Plan2Photo)" if u.username in existing else "copy",
                    "_hash": u.password_hash})
    return out


def apply(target: Session, rows: list[dict]) -> int:
    from backend.api import plan2photo as p2p
    from backend import models as m
    n = 0
    for r in rows:
        if r["action"] != "copy":
            continue
        u = p2p.create_account(target, email=r["email"], password=None, name=r["name"], kind="tester",
                               monthly_cap=r["monthly_cap"] if r["monthly_cap"] is not None else 30,
                               password_hash=r["_hash"], actor="migration from Contractor Ops")
        u.active = r["active"]
        prof = target.scalar(select(m.TesterProfile).where(m.TesterProfile.user_id == u.id))
        if prof is not None and r["notes"]:
            prof.notes = ("plan2photo:tester; " + r["notes"])[:300]
        n += 1
    target.commit()
    return n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--apply", action="store_true", help="write to the target database (default: dry run)")
    a = ap.parse_args(argv)
    src, dst = os.environ.get("SOURCE_DATABASE_URL"), os.environ.get("TARGET_DATABASE_URL")
    if not src or not dst:
        print("Set SOURCE_DATABASE_URL (Contractor Ops) and TARGET_DATABASE_URL (Plan2Photo).", file=sys.stderr)
        return 2
    if src == dst:
        print("Source and target are the same database - refusing.", file=sys.stderr)
        return 2
    from backend.database import Base
    import backend.models  # noqa: F401  (register tables)
    te = _engine(dst)
    Base.metadata.create_all(te)
    with Session(_engine(src)) as s, Session(te) as t:
        rows = plan(s, t)
        for r in rows:
            print(f"{r['action']:<28} {r['email']:<40} cap={r['monthly_cap']} active={r['active']}")
        print(f"{sum(1 for r in rows if r['action'] == 'copy')} to copy, {len(rows)} tester logins found")
        if not a.apply:
            print("DRY RUN - nothing written. Re-run with --apply to copy.")
            return 0
        print(f"copied {apply(t, rows)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
