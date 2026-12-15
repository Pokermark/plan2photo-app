"""v8.28.0: job cost vs budget alerts by CSI cost code, INCLUDING committed cost.

For each cost code: exposure = actual cost + open (unbilled) commitments (POs, subcontracts and their approved change
orders). Alert at 90% of the revised budget ("near") and at 100% ("over"). A code with cost but no budget is "over".
Numbers come from accounting.job_ledger (the Accounting > Job Cost Ledger figures), so the alerts never disagree with it."""
from __future__ import annotations

from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from . import accounting as acct

NEAR_PCT, OVER_PCT = 90.0, 100.0


def _level(exposure: float, budget: float) -> tuple[Optional[str], Optional[float]]:
    if budget <= 0:
        return ("over", None) if exposure > 0.004 else (None, None)
    pct = round(exposure / budget * 100.0, 1)
    if pct >= OVER_PCT:
        return "over", pct
    if pct >= NEAR_PCT:
        return "near", pct
    return None, pct


def job_alerts(session: Session, cid: int, job_id: int) -> dict:
    L = acct.job_ledger(session, cid, job_id)
    out = []
    for d in L["divisions"]:
        budget, actual, open_c = float(d["revised_budget"] or 0), float(d["actual"] or 0), float(d["open_commitments"] or 0)
        exposure = round(actual + open_c, 2)
        lvl, pct = _level(exposure, budget)
        if lvl:
            out.append({"job_id": L["job"]["id"], "job_number": L["job"]["job_number"], "job_name": L["job"]["name"],
                        "csi_code": d["csi_code"], "label": d["label"], "level": lvl, "percent": pct, "budget": budget,
                        "actual": actual, "open_commitments": open_c, "committed": float(d["committed"] or 0),
                        "exposure": exposure, "over_by": round(exposure - budget, 2), "subcode": None})
        for sc in d.get("subcodes") or []:
            sb = float(sc["budget"] or 0)
            if sb <= 0:
                continue
            sx = round(float(sc["actual"] or 0) + max(float(sc["committed"] or 0) - float(sc["actual"] or 0), 0.0), 2)
            sl, sp = _level(sx, sb)
            if sl:
                out.append({"job_id": L["job"]["id"], "job_number": L["job"]["job_number"], "job_name": L["job"]["name"],
                            "csi_code": d["csi_code"], "label": f"{d['label']} / {sc['code']} {sc['name']}", "level": sl,
                            "percent": sp, "budget": sb, "actual": float(sc["actual"] or 0),
                            "open_commitments": round(sx - float(sc["actual"] or 0), 2), "committed": float(sc["committed"] or 0),
                            "exposure": sx, "over_by": round(sx - sb, 2), "subcode": sc["code"]})
    out.sort(key=lambda a: (0 if a["level"] == "over" else 1, -(a["percent"] or 1000)))
    return {"job": L["job"], "alerts": out, "over": sum(1 for a in out if a["level"] == "over"),
            "near": sum(1 for a in out if a["level"] == "near"), "thresholds": {"near": NEAR_PCT, "over": OVER_PCT},
            "note": "Exposure = actual cost + open (unbilled) commitments. Alerts at 90% and 100% of the revised budget."}


def company_alerts(session: Session, cid: int, include_completed: bool = False) -> dict:
    q = select(m.Job).where(m.Job.company_id == cid)
    if not include_completed:
        q = q.where(m.Job.status != "completed")
    rows, jobs = [], 0
    for j in session.scalars(q.order_by(m.Job.job_number)):
        jobs += 1
        rows += job_alerts(session, cid, j.id)["alerts"]
    rows.sort(key=lambda a: (0 if a["level"] == "over" else 1, -(a["percent"] or 1000)))
    return {"alerts": rows, "over": sum(1 for a in rows if a["level"] == "over"), "near": sum(1 for a in rows if a["level"] == "near"),
            "jobs_checked": jobs, "thresholds": {"near": NEAR_PCT, "over": OVER_PCT}}
