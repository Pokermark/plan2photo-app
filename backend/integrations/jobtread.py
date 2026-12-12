"""JobTread integration: budget-vs-actual export (CSV / JSON) + API client stub.

NOTE: The CSV/JSON column layout here is our own clean budget/actual format keyed by CSI
MasterFormat division. It has NOT been verified against JobTread's import templates or API
schema yet - confirm field mapping with JobTread (or a test account) before live sync.
"""
from __future__ import annotations

import csv
import io
import os
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from ..services.costing import job_costing

CSV_COLUMNS = ["Job Number", "Job Name", "JobTread Job ID", "Cost Code", "Cost Code Name", "Budget",
               "Actual Materials", "Actual Labor", "Actual Subs", "Actual Total", "Variance", "Percent Used", "Status"]


def build_report(session: Session, company_id: int, job_id: int, include_pending: bool = False) -> dict:
    """Budget vs actual by CSI division. Default = approved costs only (accounting-grade)."""
    c = job_costing(session, company_id, job_id)
    job = c["job"]
    rows = []
    for d in c["divisions"]:
        mat = d["actual_materials"]["total"] if include_pending else d["actual_materials"]["approved"]
        lab = d["actual_labor"]["total"] if include_pending else d["actual_labor"]["approved"]
        sub = d["actual_subs"]["total"] if include_pending else d["actual_subs"]["approved"]
        actual = round(mat + lab + sub, 2)
        budget = d["budget"]
        pct = round(actual / budget * 100, 1) if budget else None
        status = ("over_budget" if actual > 0 else "ok") if not budget else (
            "over_budget" if pct > 100 else "warning" if pct >= 85 else "ok")
        rows.append({"csi_code": d["csi_code"], "cost_code_name": d["csi_title"], "budget": budget,
                     "actual_materials": mat, "actual_labor": lab, "actual_subs": sub, "actual_total": actual,
                     "variance": round(budget - actual, 2), "percent_used": pct, "status": status})
    totals = {k: round(sum(r[k] for r in rows), 2) for k in ("budget", "actual_materials", "actual_labor",
                                                             "actual_subs", "actual_total", "variance")}
    return {
        "format": "contractor-ops.jobtread-budget-actual.v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "basis": "approved + pending" if include_pending else "approved only",
        "job": {"job_number": job["job_number"], "name": job["name"], "client_name": job["client_name"],
                "jobtread_job_id": job["jobtread_job_id"], "project_type": job["project_type"],
                "pre_tax_contract_amount": job["pre_tax_contract_amount"],
                "ms_contractors_tax": job["ms_contractors_tax"], "total_contract_amount": job["total_contract_amount"],
                "revised_pre_tax_contract": job["revised_pre_tax_contract"],
                "revised_ms_contractors_tax": job["revised_ms_contractors_tax"],
                "revised_total_contract": job["revised_total_contract"]},
        "cost_code_system": "CSI MasterFormat divisions",
        "lines": rows, "totals": totals,
    }


def report_to_csv(report: dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(CSV_COLUMNS)
    j = report["job"]
    for r in report["lines"]:
        w.writerow([j["job_number"], j["name"], j["jobtread_job_id"] or "", r["csi_code"], r["cost_code_name"],
                    f"{r['budget']:.2f}", f"{r['actual_materials']:.2f}", f"{r['actual_labor']:.2f}",
                    f"{r['actual_subs']:.2f}", f"{r['actual_total']:.2f}", f"{r['variance']:.2f}",
                    "" if r["percent_used"] is None else f"{r['percent_used']:.1f}", r["status"]])
    t = report["totals"]
    w.writerow([j["job_number"], j["name"], j["jobtread_job_id"] or "", "TOTAL", "", f"{t['budget']:.2f}",
                f"{t['actual_materials']:.2f}", f"{t['actual_labor']:.2f}", f"{t['actual_subs']:.2f}", f"{t['actual_total']:.2f}",
                f"{t['variance']:.2f}", "", ""])
    return buf.getvalue()


class JobTreadNotConfigured(RuntimeError):
    pass


class JobTreadClient:
    """Stub for live JobTread sync (Phase 2).

    Reads JOBTREAD_API_KEY (and optional JOBTREAD_API_URL). Network calls are intentionally NOT
    implemented yet: JobTread's API ("Pave" query API) schema must be confirmed with JobTread first.
    build_budget_sync_payload() shows exactly what we would send.
    """

    def __init__(self, api_key: Optional[str] = None, base_url: Optional[str] = None):
        self.api_key = api_key or os.environ.get("JOBTREAD_API_KEY")
        self.base_url = base_url or os.environ.get("JOBTREAD_API_URL", "https://api.jobtread.com/pave")

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def build_budget_sync_payload(self, report: dict) -> dict:
        return {"jobId": report["job"]["jobtread_job_id"], "source": "contractor-ops",
                "costItems": [{"costCode": f"{r['csi_code']} {r['cost_code_name']}", "budget": r["budget"],
                               "actual": r["actual_total"]} for r in report["lines"]]}

    def push_budget_actuals(self, report: dict) -> dict:
        if not self.configured:
            raise JobTreadNotConfigured("Set JOBTREAD_API_KEY to enable JobTread sync")
        raise NotImplementedError("Live JobTread sync is Phase 2 - confirm API schema with JobTread first. "
                                  "Use the CSV/JSON export meanwhile.")
