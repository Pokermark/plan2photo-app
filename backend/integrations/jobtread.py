"""JobTread integration.

1. Budget-vs-actual export (CSV / JSON) keyed by CSI MasterFormat division (our own layout).
2. Phase 9 (v7.1.0): a live, STRICTLY READ-ONLY client for JobTread's Pave API
   (POST https://api.jobtread.com/pave, grant key sent as {"query": {"$": {"grantKey": ...}, ...}}).
   It only ever sends queries for read roots (currentGrant / organization / job / document / account) and
   pages through every connection with Pave's cursor pagination ($.size + $.page <- nextPage).
   The grant key is read from JOBTREAD_GRANT_KEY (JOBTREAD_API_KEY still works) and is never logged,
   returned by the API, or included in error messages.
"""
from __future__ import annotations

import csv
import io
import json
import os
import urllib.error
import urllib.request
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


class JobTreadError(RuntimeError):
    """Any problem talking to JobTread (message never contains the grant key)."""


class JobTreadNotConfigured(JobTreadError):
    pass


PAVE_URL = "https://api.jobtread.com/pave"
# Only these top-level Pave roots are ever queried. Pave mutations are separate root fields (createJob, updateJob,
# deleteDocument, ...) - refusing every other root keeps this client read-only by construction.
READ_ONLY_ROOTS = frozenset({"currentGrant", "organization", "job", "document", "account"})


def grant_key_from_env() -> Optional[str]:
    key = (os.environ.get("JOBTREAD_GRANT_KEY") or os.environ.get("JOBTREAD_API_KEY") or "").strip()
    return key or None


class JobTreadClient:
    """Read-only JobTread Pave client."""

    PAGE_SIZE = 100
    MAX_PAGES = 500

    def __init__(self, api_key: Optional[str] = None, base_url: Optional[str] = None,
                 org_id: Optional[str] = None, timeout: float = 60):
        self.api_key = api_key or grant_key_from_env()
        self.base_url = base_url or os.environ.get("JOBTREAD_API_URL", PAVE_URL)
        self.org_id = (org_id or os.environ.get("JOBTREAD_ORG_ID") or "").strip() or None
        self.timeout = timeout
        self.requests_made = 0

    def __repr__(self) -> str:                      # never show the key
        return f"JobTreadClient(configured={self.configured}, base_url={self.base_url!r}, org_id={self.org_id!r})"

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    # ------------------------------------------------------------------ transport
    def _scrub(self, text: str) -> str:
        return text.replace(self.api_key, "***") if self.api_key else text

    def _post(self, payload: dict) -> dict:
        """One HTTP POST to Pave. Tests replace this method; nothing here logs the payload."""
        from .. import __version__
        req = urllib.request.Request(self.base_url, data=json.dumps(payload).encode("utf-8"), method="POST",
                                     headers={"Content-Type": "application/json", "Accept": "application/json",
                                              "User-Agent": f"contractor-ops/{__version__}"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:400].strip()
            if detail.lstrip().startswith("<"):
                detail = "server error page"
            raise JobTreadError(f"JobTread API error {exc.code}: {self._scrub(detail)}") from None
        except urllib.error.URLError as exc:
            raise JobTreadError(f"Could not reach JobTread: {self._scrub(str(exc.reason))}") from None
        except TimeoutError:
            raise JobTreadError("JobTread did not answer in time") from None
        try:
            return json.loads(body)
        except ValueError:
            raise JobTreadError("JobTread returned something that is not JSON") from None

    def query(self, q: dict) -> dict:
        if not self.configured:
            raise JobTreadNotConfigured("Set JOBTREAD_GRANT_KEY to connect JobTread")
        bad = [k for k in q if k not in READ_ONLY_ROOTS]
        if bad:
            raise JobTreadError(f"Refusing non read-only JobTread query root(s): {', '.join(sorted(bad))}")
        self.requests_made += 1
        res = self._post({"query": {"$": {"grantKey": self.api_key}, **q}})
        if not isinstance(res, dict):
            raise JobTreadError("Unexpected JobTread response")
        return res

    def paginate(self, root: str, root_args: dict, field: str, nodes: dict, page_size: Optional[int] = None) -> list[dict]:
        """Every node of root(root_args).field, following Pave's nextPage cursor until it is empty."""
        out: list[dict] = []
        page = None
        for _ in range(self.MAX_PAGES):
            params: dict = {"size": page_size or self.PAGE_SIZE}
            if page:
                params["page"] = page
            res = self.query({root: {"$": root_args, field: {"$": params, "nextPage": {}, "nodes": nodes}}})
            parent = res.get(root)
            if parent is None:
                raise JobTreadError(f"JobTread returned no {root} - check the grant's access / JOBTREAD_ORG_ID")
            conn = parent.get(field) or {}
            out.extend(conn.get("nodes") or [])
            page = conn.get("nextPage")
            if not page:
                return out
        raise JobTreadError(f"Too many pages while reading {root}.{field}")

    # ------------------------------------------------------------------ read helpers
    def current_grant(self) -> dict:
        res = self.query({"currentGrant": {"id": {}, "user": {"id": {}, "name": {}, "memberships": {"nodes": {
            "id": {}, "role": {"name": {}}, "organization": {"id": {}, "name": {}}}}}}})
        g = res.get("currentGrant")
        if not g:
            raise JobTreadError("JobTread did not accept the grant key")
        return g

    def organization(self) -> dict:
        """{'id', 'name', 'grant_user', 'role'} for JOBTREAD_ORG_ID (or the grant's first organization)."""
        g = self.current_grant()
        user = g.get("user") or {}
        mems = (user.get("memberships") or {}).get("nodes") or []
        if not mems:
            raise JobTreadError("This JobTread grant has no organization membership")
        pick = next((mm for mm in mems if (mm.get("organization") or {}).get("id") == self.org_id), None) if self.org_id else mems[0]
        if pick is None:
            raise JobTreadError("JOBTREAD_ORG_ID does not match any organization on this grant")
        org = pick.get("organization") or {}
        return {"id": org.get("id"), "name": org.get("name"), "grant_user": user.get("name"),
                "role": (pick.get("role") or {}).get("name")}

    JOB_NODES = {"id": {}, "name": {}, "number": {}, "status": {}, "closedOn": {}, "createdAt": {},
                 "location": {"id": {}, "name": {}, "address": {}, "account": {"id": {}, "name": {}, "type": {}}}}
    ACCOUNT_NODES = {"id": {}, "name": {}, "type": {}}
    COST_CODE_NODES = {"id": {}, "name": {}, "number": {}, "parentCostCode": {"id": {}}}
    DOCUMENT_NODES = {"id": {}, "type": {}, "status": {}, "number": {}, "name": {}, "issueDate": {}, "createdAt": {},
                      "cost": {}, "price": {}, "tax": {}, "account": {"id": {}, "name": {}, "type": {}}, "job": {"id": {}},
                      "dueDate": {}, "balance": {}, "amountPaid": {}, "description": {}}
    COST_ITEM_NODES = {"id": {}, "name": {}, "cost": {}, "price": {}, "costCode": {"number": {}, "name": {}},
                       "costType": {"name": {}}, "document": {"id": {}, "type": {}, "status": {}}}

    # Phase 23 (v8.8.0): everything else the office keeps in JobTread (read-only)
    PAYMENT_NODES = {"id": {}, "amount": {}, "description": {}, "paidAt": {}, "createdAt": {}, "type": {},
                     "account": {"id": {}, "name": {}, "type": {}},
                     "documentPayments": {"nodes": {"id": {}, "amount": {}, "document": {
                         "id": {}, "type": {}, "number": {}, "status": {}, "job": {"id": {}}}}}}
    TIME_ENTRY_NODES = {"id": {}, "type": {}, "notes": {}, "minutes": {}, "startedAt": {}, "endedAt": {}, "isApproved": {},
                        "job": {"id": {}, "number": {}}, "user": {"id": {}, "name": {}},
                        "costItem": {"id": {}, "name": {}, "costCode": {"number": {}}}}
    DAILY_LOG_NODES = {"id": {}, "date": {}, "notes": {}, "createdAt": {}, "job": {"id": {}}, "user": {"id": {}, "name": {}}}
    TASK_NODES = {"id": {}, "name": {}, "description": {}, "startDate": {}, "endDate": {}, "progress": {}, "completed": {},
                  "isToDo": {}, "createdAt": {}, "job": {"id": {}}, "assignedMemberships": {"nodes": {"user": {"name": {}}}}}
    FILE_NODES = {"id": {}, "name": {}, "type": {}, "size": {}, "folder": {}, "description": {}, "createdAt": {},
                  "job": {"id": {}}, "document": {"id": {}, "type": {}, "number": {}}}

    def _org_list(self, org_id: str, field: str, nodes: dict, page_size: Optional[int] = None) -> list[dict]:
        return self.paginate("organization", {"id": org_id}, field, nodes, page_size)

    def list_payments(self, org_id: str) -> list[dict]:
        return self._org_list(org_id, "payments", self.PAYMENT_NODES, 20)       # nested -> small pages (Pave size cap)

    def list_time_entries(self, org_id: str) -> list[dict]:
        return self._org_list(org_id, "timeEntries", self.TIME_ENTRY_NODES, 20)

    def list_daily_logs(self, org_id: str) -> list[dict]:
        return self._org_list(org_id, "dailyLogs", self.DAILY_LOG_NODES, 20)

    def list_tasks(self, org_id: str) -> list[dict]:
        return self._org_list(org_id, "tasks", self.TASK_NODES, 10)

    def list_files(self, org_id: str, with_url: bool = False) -> list[dict]:
        nodes = dict(self.FILE_NODES, **({"url": {}} if with_url else {}))
        return self._org_list(org_id, "files", nodes, 20)

    def download(self, url: str, max_bytes: int) -> bytes:
        """GET one JobTread file (signed CDN url). Refuses non-JobTread hosts and anything larger than max_bytes."""
        from urllib.parse import urlparse
        host = (urlparse(url).hostname or "").lower()
        if urlparse(url).scheme != "https" or not (host == "jobtread.com" or host.endswith(".jobtread.com")):
            raise JobTreadError("Refusing to download a file that is not hosted by JobTread")
        req = urllib.request.Request(url, headers={"User-Agent": "contractor-ops"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = resp.read(max_bytes + 1)
        except urllib.error.HTTPError as exc:
            raise JobTreadError(f"JobTread file download failed ({exc.code})") from None
        except (urllib.error.URLError, TimeoutError):
            raise JobTreadError("Could not download the JobTread file") from None
        if len(data) > max_bytes:
            raise JobTreadError(f"File is larger than {max_bytes // (1024 * 1024)} MB")
        return data

    def list_jobs(self, org_id: str) -> list[dict]:
        return self._org_list(org_id, "jobs", self.JOB_NODES)

    def list_accounts(self, org_id: str) -> list[dict]:
        return self._org_list(org_id, "accounts", self.ACCOUNT_NODES)

    def list_cost_codes(self, org_id: str) -> list[dict]:
        return self._org_list(org_id, "costCodes", self.COST_CODE_NODES)

    def list_documents(self, org_id: str) -> list[dict]:
        return self._org_list(org_id, "documents", self.DOCUMENT_NODES)

    MEMBERSHIP_NODES = {"id": {}, "role": {"id": {}, "name": {}}, "user": {"id": {}, "name": {}, "emailAddress": {}}}

    def list_memberships(self, org_id: str) -> list[dict]:
        """Phase 11: the organization's team (read-only): membership id, role {id name}, user {id name emailAddress}."""
        return self._org_list(org_id, "memberships", self.MEMBERSHIP_NODES)

    def list_job_cost_items(self, job_id: str) -> list[dict]:
        """Budget items (document = null) AND document line items (vendor bills, customer orders...) of one job."""
        return self.paginate("job", {"id": job_id}, "costItems", self.COST_ITEM_NODES)

    def snapshot(self, job_filter=None) -> dict:
        """Everything the sync needs, read-only. job_filter(job) -> bool limits which jobs' cost items are read."""
        org = self.organization()
        oid = org["id"]
        jobs = self.list_jobs(oid)
        items = {j["id"]: self.list_job_cost_items(j["id"]) for j in jobs if job_filter is None or job_filter(j)}
        return {"organization": org, "jobs": jobs, "accounts": self.list_accounts(oid),
                "cost_codes": self.list_cost_codes(oid), "documents": self.list_documents(oid),
                "memberships": self.list_memberships(oid),
                "payments": self.list_payments(oid), "time_entries": self.list_time_entries(oid),
                "daily_logs": self.list_daily_logs(oid), "tasks": self.list_tasks(oid), "files": self.list_files(oid),
                "job_cost_items": items, "requests": self.requests_made}

    # ------------------------------------------------------------------ (future) write side - intentionally disabled
    def build_budget_sync_payload(self, report: dict) -> dict:
        return {"jobId": report["job"]["jobtread_job_id"], "source": "contractor-ops",
                "costItems": [{"costCode": f"{r['csi_code']} {r['cost_code_name']}", "budget": r["budget"],
                               "actual": r["actual_total"]} for r in report["lines"]]}

    def push_budget_actuals(self, report: dict) -> dict:
        if not self.configured:
            raise JobTreadNotConfigured("Set JOBTREAD_GRANT_KEY to enable JobTread sync")
        raise NotImplementedError("Writing to JobTread is not enabled - Phase 9 sync is read-only (JobTread -> Contractor Ops). "
                                  "Use the CSV/JSON export meanwhile.")
