"""Remove the starter SAMPLE/demo jobs (and everything that hangs off them) from a live database.

Safety rules (all enforced here, not by the caller):
  * only jobs whose job_number starts with 'SAMPLE-' AND that are not linked to JobTread are ever touched;
  * every row reached through a foreign key chain from those jobs is deleted in dependency order (children first),
    all inside the caller's single transaction (the API commits only after the whole delete succeeded);
  * nullable foreign keys that are ON DELETE SET NULL are cleared instead of deleting the row;
  * dry_run=True (the default in the API) reports exactly what would go and changes nothing.
JobTread-synced jobs, logins, cost codes, QBO settings and JobTread credentials are never read or changed here.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from .. import models as m
from ..database import Base

SAMPLE_PREFIX = "SAMPLE-"


def sample_jobs(session: Session, company_id: int) -> list[m.Job]:
    return list(session.scalars(select(m.Job).where(
        m.Job.company_id == company_id, m.Job.job_number.startswith(SAMPLE_PREFIX),
        m.Job.jobtread_job_id.is_(None)).order_by(m.Job.id)))


def _fk_children(parent_table):
    """(child table, fk column, set_null?) for every foreign key pointing at parent_table's primary key."""
    for t in Base.metadata.sorted_tables:
        for fk in t.foreign_keys:
            if fk.column.table is parent_table and t is not parent_table:
                ondelete = (fk.ondelete or "").upper()
                yield t, fk.parent, ondelete == "SET NULL" and fk.parent.nullable


def collect(session: Session, jobs_table, job_ids: list[int]) -> tuple[dict, list]:
    """Walk the FK graph down from the jobs. Returns ({table_name: set(pk)}, [(table, col, set_null_ids)])."""
    rows: dict[str, set] = defaultdict(set)
    nulls: list[tuple] = []
    queue = [(jobs_table, set(job_ids))]
    rows[jobs_table.name] |= set(job_ids)
    seen = {jobs_table.name}
    while queue:
        parent, ids = queue.pop(0)
        pk_col = list(parent.primary_key.columns)[0]
        for child, col, set_null in _fk_children(parent):
            fk_target = next(fk.column for fk in child.foreign_keys if fk.parent is col)
            vals = ids if fk_target is pk_col else None
            if vals is None:
                continue
            pk_child = list(child.primary_key.columns)[0]
            found = set(session.execute(select(pk_child).where(col.in_(vals))).scalars())
            if not found:
                continue
            if set_null:
                nulls.append((child, col, found))
                continue
            new = found - rows[child.name]
            if new:
                rows[child.name] |= new
                queue.append((child, new))
    return rows, nulls


def purge(session: Session, company_id: int, dry_run: bool = True) -> dict:
    jobs = sample_jobs(session, company_id)
    out: dict[str, Any] = {"dry_run": dry_run,
                           "jobs": [{"id": j.id, "job_number": j.job_number, "name": j.name} for j in jobs]}
    if not jobs:
        out.update(deleted={}, nulled={})
        return out
    jobs_table = m.Job.__table__
    rows, nulls = collect(session, jobs_table, [j.id for j in jobs])
    out["deleted"] = {t: len(v) for t, v in sorted(rows.items())}
    out["nulled"] = {f"{t.name}.{col.name}": len(ids) for t, col, ids in nulls}
    if dry_run:
        return out
    for child, col, ids in nulls:
        session.execute(update(child).where(list(child.primary_key.columns)[0].in_(ids)).values({col.name: None}))
    for t in reversed(Base.metadata.sorted_tables):          # children before parents
        ids = rows.get(t.name)
        if ids:
            session.execute(delete(t).where(list(t.primary_key.columns)[0].in_(ids)))
    session.flush()
    return out
