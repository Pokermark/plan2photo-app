"""Contractor Ops MCP server - lets Grok, Claude (or any MCP client) run the job-costing system.

Transports:
    python -m mcp_server.server                         # stdio (Claude Desktop, Grok, Cursor ...)
    python -m mcp_server.server --http --port 8766      # Streamable HTTP at http://host:8766/mcp

Uses the same database (CONTRACTOR_OPS_DATABASE_URL) and the same service layer as the REST API,
so every action is validated identically and recorded in the audit log with channel='mcp'.
Company: pass company_id to a tool, or set CONTRACTOR_OPS_COMPANY_ID; default = first company.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Literal, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:  # mcp >= 2.x
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server  # type: ignore

from backend import __version__  # noqa: E402
from backend.database import session_scope  # noqa: E402
from backend.integrations import jobtread, quickbooks  # noqa: E402
from backend.integrations.estimate_import import normalize_line  # noqa: E402
from backend.services import operations as ops  # noqa: E402
from backend.services import ocr  # noqa: E402
from backend.services import contracts  # noqa: E402
from backend.services.costing import job_costing  # noqa: E402
from backend.services.tax import calculate_ms_contractors_tax  # noqa: E402

CHANNEL = "mcp"
DEFAULT_ACTOR = os.environ.get("CONTRACTOR_OPS_MCP_ACTOR", "AI assistant (MCP)")

mcp = _Server(
    name="contractor-ops",
    instructions=(
        "In-house contractor job costing by CSI MasterFormat division (01-33). Start with list_jobs. "
        "Money is USD. Mississippi contractor's tax applies ONLY to commercial contracts over $10,000 "
        "(pre-tax total x 1.0362694); residential is always $0. Receipts and timesheets you log start as "
        "'pending' and count in live costs immediately; approve or flag them with approve_receipt / approve_timesheet. "
        "Change orders revise the contract (and MS tax) only when approved; subcontractor draws hold retainage automatically. "
        "This server is a trusted back-office service: it acts with owner-level access, so only connect it for the owner/office."
    ),
    version=__version__,
)


def _cid(s, company_id: Optional[int]) -> int:
    return ops.resolve_company_id(s, company_id)


@mcp.tool(description="List jobs with contract value and MS contractor's tax. Optional status filter: bidding, active, completed.")
def list_jobs(status: Optional[Literal["bidding", "active", "completed"]] = None,
              company_id: Optional[int] = None) -> dict:
    with session_scope() as s:
        return {"jobs": ops.list_jobs(s, _cid(s, company_id), status)}


@mcp.tool(description="Live job costing for one job: budget vs actual (materials + labor, approved/pending) per CSI "
                      "MasterFormat division, variance, percent used and alert (ok / warning / over_budget).")
def get_job_costing(job_id: int, company_id: Optional[int] = None) -> dict:
    with session_scope() as s:
        return job_costing(s, _cid(s, company_id), job_id)


@mcp.tool(description="List CSI MasterFormat divisions (cost codes) and active employees with burdened rates.")
def list_cost_codes_and_crew(company_id: Optional[int] = None) -> dict:
    with session_scope() as s:
        cid = _cid(s, company_id)
        return {"cost_codes": ops.list_cost_codes(s, cid), "employees": ops.list_employees(s, cid, active_only=True)}


@mcp.tool(description="Log a field receipt (materials/expense) against a job and CSI division. Starts as 'pending'. "
                      "receipt_date is YYYY-MM-DD; csi_code like '06' or '06 Wood, Plastics, and Composites'.")
def log_receipt(job_id: int, csi_code: str, vendor: str, amount: float, receipt_date: str,
                description: str = "", submitted_by: str = DEFAULT_ACTOR,
                payment_method: Literal["company_card", "cash", "check", "vendor_account",
                                        "personal_reimbursable", "other"] = "company_card",
                attach_file_path: Optional[str] = None, company_id: Optional[int] = None) -> dict:
    data = name = None
    if attach_file_path:
        fp = Path(attach_file_path).expanduser()
        if not fp.is_file():
            raise ValueError(f"File not found: {attach_file_path}")
        data, name = fp.read_bytes(), fp.name
    with session_scope() as s:
        r = ops.create_receipt(s, _cid(s, company_id), job_id=job_id, csi_code=csi_code, vendor=vendor,
                               amount=str(amount), receipt_date=receipt_date, submitted_by=submitted_by,
                               payment_method=payment_method, description=description, file_bytes=data,
                               file_name=name, actor=submitted_by, channel=CHANNEL)
        return ops.serialize_receipt(r)


@mcp.tool(description="Scan a receipt photo on this machine (JPG/PNG/WEBP path) with local OCR. Returns vendor, "
                      "receipt_date, amount (final total), description, suggested CSI division, confidence and raw_text. "
                      "Saves nothing - review the fields, then call log_receipt (pass the same file_path as attach_file_path "
                      "to keep the photo with the receipt).")
def scan_receipt_photo(file_path: str) -> dict:
    p = Path(file_path).expanduser()
    if not p.is_file():
        raise ValueError(f"File not found: {file_path}")
    if p.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp"):
        raise ValueError("Use a JPG, PNG or WEBP receipt photo")
    if p.stat().st_size > ocr.MAX_SCAN_BYTES:
        raise ValueError("Image is larger than 15 MB")
    return ocr.scan_receipt(p.read_bytes(), None, p.name)


@mcp.tool(description="Approve or flag a receipt (status: approved | flagged | pending). Add a note when flagging.")
def approve_receipt(receipt_id: int, status: Literal["approved", "flagged", "pending"] = "approved",
                    reviewed_by: str = DEFAULT_ACTOR, note: Optional[str] = None,
                    company_id: Optional[int] = None) -> dict:
    with session_scope() as s:
        return ops.serialize_receipt(ops.set_receipt_status(s, _cid(s, company_id), receipt_id, status, reviewed_by,
                                                            note, CHANNEL))


@mcp.tool(description="Log crew hours for one employee/day on a job + CSI division. Labor cost is calculated from the "
                      "employee's burdened rate: regular x rate + OT x rate x OT multiplier (default 1.5). Starts 'pending'.")
def log_timesheet(job_id: int, csi_code: str, employee_id: int, work_date: str, regular_hours: float = 0,
                  overtime_hours: float = 0, notes: str = "", company_id: Optional[int] = None) -> dict:
    with session_scope() as s:
        t = ops.create_timesheet(s, _cid(s, company_id), job_id=job_id, csi_code=csi_code, employee_id=employee_id,
                                 work_date=work_date, regular_hours=str(regular_hours),
                                 overtime_hours=str(overtime_hours), notes=notes, actor=DEFAULT_ACTOR,
                                 channel=CHANNEL)
        return ops.serialize_timesheet(t)


@mcp.tool(description="Approve or flag a timesheet entry (status: approved | flagged | pending).")
def approve_timesheet(entry_id: int, status: Literal["approved", "flagged", "pending"] = "approved",
                      reviewed_by: str = DEFAULT_ACTOR, note: Optional[str] = None,
                      company_id: Optional[int] = None) -> dict:
    with session_scope() as s:
        return ops.serialize_timesheet(ops.set_timesheet_status(s, _cid(s, company_id), entry_id, status,
                                                                reviewed_by, note, CHANNEL))


@mcp.tool(description="List everything waiting for office approval (receipts and timesheets), optionally for one job.")
def list_pending_approvals(job_id: Optional[int] = None, company_id: Optional[int] = None) -> dict:
    with session_scope() as s:
        return ops.pending_approvals(s, _cid(s, company_id), job_id)


@mcp.tool(name="calculate_ms_contractors_tax", description="Mississippi contractor's tax: commercial contracts over $10,000 -> pre-tax total x 1.0362694 "
                      "(3.5% incl. tax on the tax); commercial <= $10,000 and all residential -> $0.00.")
def calculate_ms_contractors_tax_tool(pre_tax_amount: float,
                                      project_type: Literal["commercial", "residential"]) -> dict:
    return calculate_ms_contractors_tax(str(pre_tax_amount), project_type).as_dict()


@mcp.tool(description="Import estimate line items as the job budget. line_items: [{csi_code, description, amount}]. "
                      "mode 'replace' (default) clears the old budget; set_contract_from_total sets the pre-tax contract "
                      "to the line-item total (MS tax is recalculated automatically).")
def import_estimate(job_id: int, line_items: list[dict], mode: Literal["replace", "append"] = "replace",
                    set_contract_from_total: bool = False, contract_amount: Optional[float] = None,
                    company_id: Optional[int] = None) -> dict:
    lines = [normalize_line(x, i) for i, x in enumerate(line_items, start=1)]
    with session_scope() as s:
        return ops.import_estimate(s, _cid(s, company_id), job_id, lines, mode, set_contract_from_total,
                                   None if contract_amount is None else str(contract_amount),
                                   actor=DEFAULT_ACTOR, channel=CHANNEL)


@mcp.tool(description="JobTread budget-vs-actual report by CSI division. format 'json' (default) or 'csv' text. "
                      "Approved costs only unless include_pending=true.")
def export_jobtread_report(job_id: int, format: Literal["json", "csv"] = "json", include_pending: bool = False,
                           company_id: Optional[int] = None) -> dict:
    with session_scope() as s:
        report = jobtread.build_report(s, _cid(s, company_id), job_id, include_pending)
        if format == "csv":
            return {"filename": f"jobtread-budget-actual-{report['job']['job_number']}.csv",
                    "csv": jobtread.report_to_csv(report)}
        return report


@mcp.tool(description="QuickBooks-ready CSV for a job: kind 'expenses' (receipts) or 'timesheets' (labor). Approved only "
                      "unless include_pending=true.")
def export_quickbooks_csv(job_id: int, kind: Literal["expenses", "timesheets", "sub_draws"] = "expenses",
                          include_pending: bool = False, company_id: Optional[int] = None) -> dict:
    with session_scope() as s:
        cid = _cid(s, company_id)
        fn = {"expenses": quickbooks.expenses_csv, "timesheets": quickbooks.timesheets_csv,
              "sub_draws": quickbooks.sub_draws_csv}[kind]
        return {"kind": kind, "csv": fn(s, cid, job_id, include_pending)}


# ----------------------------------------------------------------------------- Phase 3: change orders + subs
@mcp.tool(description="List change orders (optionally one job / status: draft, submitted, approved, rejected) with MS "
                      "contractor's tax impact, plus the job's original vs revised contract when job_id is given.")
def list_change_orders(job_id: Optional[int] = None,
                       status: Optional[Literal["draft", "submitted", "approved", "rejected"]] = None,
                       company_id: Optional[int] = None) -> dict:
    with session_scope() as s:
        cid = _cid(s, company_id)
        out = {"change_orders": contracts.list_change_orders(s, cid, job_id, status)}
        if job_id is not None:
            out["contract"] = ops.contract_summary(s, ops.get_job(s, cid, job_id))
        return out


@mcp.tool(description="Create a change order (CO-### auto-numbered). pre_tax_amount may be negative (deductive). "
                      "Optional csi_code + budget_adjustment revises that division's budget when approved. "
                      "MS tax impact is computed on the revised contract (commercial > $10k only). status: draft|submitted.")
def create_change_order(job_id: int, title: str, pre_tax_amount: float, description: str = "",
                        csi_code: Optional[str] = None, budget_adjustment: float = 0,
                        status: Literal["draft", "submitted"] = "submitted", created_by: str = DEFAULT_ACTOR,
                        company_id: Optional[int] = None) -> dict:
    with session_scope() as s:
        co = contracts.create_change_order(s, _cid(s, company_id), job_id=job_id, title=title,
                                           pre_tax_amount=str(pre_tax_amount), description=description, csi_code=csi_code,
                                           budget_adjustment=str(budget_adjustment), status=status,
                                           actor=created_by, channel=CHANNEL)
        return contracts.serialize_change_order(s, co)


@mcp.tool(description="Approve (default) or reject a change order. Approval freezes its MS contractor's tax delta, "
                      "updates the revised contract and adds its budget adjustment as a budget line.")
def approve_change_order(change_order_id: int, status: Literal["approved", "rejected"] = "approved",
                         approved_by: str = DEFAULT_ACTOR, note: Optional[str] = None,
                         company_id: Optional[int] = None) -> dict:
    with session_scope() as s:
        cid = _cid(s, company_id)
        co = contracts.set_change_order_status(s, cid, change_order_id, status, approved_by, note, CHANNEL)
        return {"change_order": contracts.serialize_change_order(s, co),
                "contract": ops.contract_summary(s, co.job)}


@mcp.tool(description="List subcontracts (sub POs) with billed to date, retainage held and balance to finish.")
def list_subcontracts(job_id: Optional[int] = None, company_id: Optional[int] = None) -> dict:
    with session_scope() as s:
        cid = _cid(s, company_id)
        return {"subcontracts": contracts.list_subcontracts(s, cid, job_id),
                "draws": contracts.list_draws(s, cid, job_id=job_id)}


@mcp.tool(description="Create a subcontract / sub PO on a job + CSI division. retainage_pct defaults to 10 for "
                      "commercial jobs and 0 for residential.")
def create_subcontract(job_id: int, csi_code: str, subcontractor_name: str, contract_amount: float,
                       trade_description: str = "", retainage_pct: Optional[float] = None, notes: str = "",
                       company_id: Optional[int] = None) -> dict:
    with session_scope() as s:
        sc = contracts.create_subcontract(s, _cid(s, company_id), job_id=job_id, csi_code=csi_code,
                                          subcontractor_name=subcontractor_name, contract_amount=str(contract_amount),
                                          trade_description=trade_description,
                                          retainage_pct=None if retainage_pct is None else str(retainage_pct),
                                          notes=notes, actor=DEFAULT_ACTOR, channel=CHANNEL)
        return contracts.serialize_subcontract(s, sc)


@mcp.tool(description="Log a subcontractor draw / pay application (gross amount). Retainage and net payable are "
                      "computed from the subcontract's retainage %. Starts 'pending'; cannot over-bill the subcontract.")
def log_subcontractor_draw(subcontract_id: int, gross_amount: float, invoice_date: Optional[str] = None,
                           notes: str = "", company_id: Optional[int] = None) -> dict:
    with session_scope() as s:
        d = contracts.create_draw(s, _cid(s, company_id), subcontract_id=subcontract_id, gross_amount=str(gross_amount),
                                  invoice_date=invoice_date, notes=notes, actor=DEFAULT_ACTOR, channel=CHANNEL)
        return contracts.serialize_draw(d)


@mcp.tool(description="Approve, flag, or mark paid a subcontractor draw (approve before paid).")
def approve_subcontractor_draw(draw_id: int, status: Literal["approved", "paid", "flagged", "pending"] = "approved",
                               reviewed_by: str = DEFAULT_ACTOR, note: Optional[str] = None,
                               company_id: Optional[int] = None) -> dict:
    with session_scope() as s:
        return contracts.serialize_draw(contracts.set_draw_status(s, _cid(s, company_id), draw_id, status, reviewed_by,
                                                                  note, CHANNEL))


# ----------------------------------------------------------------------------- Phase 34 (v8.18.0): reports + AP for the bookkeeper
@mcp.tool(description="Run a Reports-menu report and return its table. report: trial-balance, balance-sheet, income-statement, "
                      "gl-detail, ar-aging, ap-aging, vendor-payments, 1099-summary, job-cost-summary, job-cost-division, "
                      "wip-schedule, payroll-register. filters: query values such as as_of, start, end (YYYY-MM-DD), "
                      "compare (prior_year | prior_period | none), job_id, vendor, year.")
def run_report(report: str, filters: Optional[dict] = None, company_id: Optional[int] = None) -> dict:
    from backend.auth import service_principal
    from backend.services import gl, reports
    with session_scope() as s:
        cid = _cid(s, company_id)
        p = service_principal(cid)
        reports.check(p, report)
        gl.sync_postings(s, cid)
        return reports.run(s, cid, p, report, {k: str(v) for k, v in (filters or {}).items() if v not in (None, "")})


@mcp.tool(description="What we owe: open AP items (approved bills, on-account / reimbursable receipts, sub pay apps net of "
                      "retainage, retainage) with open amounts, optionally for one payee (exact vendor name).")
def open_payables(vendor: Optional[str] = None, company_id: Optional[int] = None) -> dict:
    from backend.services import payables
    with session_scope() as s:
        rows = payables.open_items(s, _cid(s, company_id), payee=vendor or None)
        return {"items": rows, "open_total": round(sum(r["open"] for r in rows), 2), "count": len(rows)}


def main(argv: Optional[list[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="Contractor Ops MCP server")
    ap.add_argument("--http", action="store_true", help="Streamable HTTP transport at /mcp")
    ap.add_argument("--host", default=os.environ.get("MCP_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("MCP_PORT", "8766")))
    a = ap.parse_args(argv)
    if a.http:
        import uvicorn
        uvicorn.run(mcp.streamable_http_app(host=a.host), host=a.host, port=a.port)
    else:
        mcp.run("stdio")


if __name__ == "__main__":
    main()
