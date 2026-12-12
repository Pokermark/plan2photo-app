"""Contractor Ops REST API + web UI.

Run:  uvicorn backend.api.main:app --reload --port 8000     (UI at http://localhost:8000/)
Auth: set CONTRACTOR_OPS_API_KEY to require 'X-API-Key: <key>' (or 'Authorization: Bearer <key>') on /v1/*.
Company: send 'X-Company-Id: <id>' (or ?company_id=) to pick a company; default = first company.
"""
from __future__ import annotations

import os
import secrets
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, Iterator, Literal, Optional

from fastapi import APIRouter, Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session

from .. import __version__
from ..database import SessionLocal, get_engine, init_engine
from ..integrations import jobtread, quickbooks
from ..integrations.estimate_import import EstimateParseError, parse_csv_text, parse_json_payload, parse_json_text
from ..schemas import (BudgetLineCreate, BudgetLineUpdate, CompanyCreate, EmployeeCreate, EmployeeUpdate, JobCreate, JobUpdate,
                       StatusUpdate, TaxRequest, TimesheetCreate)
from ..services import operations as ops
from ..services.costing import company_overview, job_costing
from ..services import ocr
from ..services.tax import calculate_ms_contractors_tax

FRONTEND_DIR = Path(__file__).resolve().parent.parent.parent / "frontend"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_engine()
    with SessionLocal() as s:
        ops.ensure_default_company(s)
        s.commit()
    yield


app = FastAPI(title="Contractor Ops API", version=__version__, lifespan=lifespan,
              description="In-house job costing, field receipts and crew timesheets by CSI MasterFormat division. "
                          "Same API powers the web UI and the MCP server for Grok / Claude.")


@app.exception_handler(ops.ServiceError)
async def _service_error(_req: Request, exc: ops.ServiceError):
    return JSONResponse({"detail": str(exc)}, status_code=exc.status_code)


@app.exception_handler(EstimateParseError)
async def _estimate_error(_req: Request, exc: EstimateParseError):
    return JSONResponse({"detail": str(exc)}, status_code=422)


# ----------------------------------------------------------------------------- dependencies
def get_session() -> Iterator[Session]:
    get_engine()
    s = SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def require_api_key(x_api_key: Annotated[Optional[str], Header()] = None,
                    authorization: Annotated[Optional[str], Header()] = None) -> None:
    expected = os.environ.get("CONTRACTOR_OPS_API_KEY")
    if not expected:
        return
    supplied = x_api_key or (authorization[7:] if authorization and authorization.lower().startswith("bearer ") else None)
    if not supplied or not secrets.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="Missing or invalid API key")


def company_id_dep(session: Annotated[Session, Depends(get_session)],
                   x_company_id: Annotated[Optional[int], Header()] = None,
                   company_id: Annotated[Optional[int], Query(description="Alternative to X-Company-Id")] = None) -> int:
    return ops.resolve_company_id(session, x_company_id if x_company_id is not None else company_id)


def actor_dep(x_actor: Annotated[Optional[str], Header(description="Who is acting (name / assistant)")] = None,
              x_channel: Annotated[Optional[str], Header()] = None) -> tuple[str, str]:
    channel = (x_channel or "api").lower()
    if channel not in ("api", "web", "mcp", "ai"):
        channel = "api"
    return ((x_actor or "API user")[:120], channel)


DB = Annotated[Session, Depends(get_session)]
CID = Annotated[int, Depends(company_id_dep)]
ACTOR = Annotated[tuple, Depends(actor_dep)]

v1 = APIRouter(prefix="/v1", dependencies=[Depends(require_api_key)])


@app.get("/health", tags=["system"])
def health():
    get_engine()
    vc = ocr.vision_config()
    return {"status": "ok", "app": "contractor-ops", "version": __version__,
            "auth_required": bool(os.environ.get("CONTRACTOR_OPS_API_KEY")),
            "ocr_engine": ocr.tesseract_info(), "vision_provider": vc["provider"] if vc else None}


# ----------------------------------------------------------------------------- companies & reference
@v1.get("/companies", tags=["companies"])
def get_companies(db: DB):
    return ops.list_companies(db)


@v1.post("/companies", status_code=201, tags=["companies"])
def post_company(body: CompanyCreate, db: DB, actor: ACTOR):
    return ops.serialize_company(ops.create_company(db, body.name, body.state, actor=actor[0], channel=actor[1]))


@v1.get("/cost-codes", tags=["reference"])
def get_cost_codes(db: DB, cid: CID):
    return ops.list_cost_codes(db, cid)


@v1.get("/tax/ms-contractors", tags=["tax"])
def get_ms_tax(pre_tax_amount: float, project_type: Literal["commercial", "residential"]):
    return calculate_ms_contractors_tax(str(pre_tax_amount), project_type).as_dict()


@v1.post("/tax/ms-contractors", tags=["tax"])
def post_ms_tax(body: TaxRequest):
    return calculate_ms_contractors_tax(body.pre_tax_amount, body.project_type).as_dict()


# ----------------------------------------------------------------------------- employees
@v1.get("/employees", tags=["employees"])
def get_employees(db: DB, cid: CID, active_only: bool = False):
    return ops.list_employees(db, cid, active_only)


@v1.post("/employees", status_code=201, tags=["employees"])
def post_employee(body: EmployeeCreate, db: DB, cid: CID, actor: ACTOR):
    return ops.serialize_employee(ops.create_employee(db, cid, body.model_dump(), actor[0], actor[1]))


@v1.patch("/employees/{employee_id}", tags=["employees"])
def patch_employee(employee_id: int, body: EmployeeUpdate, db: DB, cid: CID, actor: ACTOR):
    return ops.serialize_employee(ops.update_employee(db, cid, employee_id, body.model_dump(exclude_unset=True),
                                                      actor[0], actor[1]))


# ----------------------------------------------------------------------------- jobs
@v1.get("/jobs", tags=["jobs"])
def get_jobs(db: DB, cid: CID, status: Optional[Literal["bidding", "active", "completed"]] = None):
    return ops.list_jobs(db, cid, status)


@v1.post("/jobs", status_code=201, tags=["jobs"])
def post_job(body: JobCreate, db: DB, cid: CID, actor: ACTOR):
    return ops.serialize_job(ops.create_job(db, cid, body.model_dump(), actor[0], actor[1]))


@v1.get("/jobs/overview", tags=["costing"])
def get_overview(db: DB, cid: CID):
    return company_overview(db, cid)


@v1.get("/jobs/{job_id}", tags=["jobs"])
def get_job(job_id: int, db: DB, cid: CID):
    return ops.serialize_job(ops.get_job(db, cid, job_id))


@v1.patch("/jobs/{job_id}", tags=["jobs"])
def patch_job(job_id: int, body: JobUpdate, db: DB, cid: CID, actor: ACTOR):
    return ops.serialize_job(ops.update_job(db, cid, job_id, body.model_dump(exclude_unset=True), actor[0], actor[1]))


@v1.get("/jobs/{job_id}/budget-lines", tags=["jobs"])
def get_budget_lines(job_id: int, db: DB, cid: CID):
    return ops.list_budget_lines(db, cid, job_id)


@v1.post("/jobs/{job_id}/budget-lines", status_code=201, tags=["jobs"])
def post_budget_line(job_id: int, body: BudgetLineCreate, db: DB, cid: CID, actor: ACTOR):
    return ops.serialize_budget_line(ops.add_budget_line(db, cid, job_id, body.csi_code, body.description,
                                                         body.budget_amount, actor=actor[0], channel=actor[1]))


@v1.patch("/jobs/{job_id}/budget-lines/{line_id}", tags=["jobs"])
def patch_budget_line(job_id: int, line_id: int, body: BudgetLineUpdate, db: DB, cid: CID, actor: ACTOR):
    ops.get_job(db, cid, job_id)
    return ops.serialize_budget_line(ops.update_budget_line(db, cid, job_id, line_id,
                                                            body.model_dump(exclude_unset=True), actor[0], actor[1]))


@v1.delete("/jobs/{job_id}/budget-lines/{line_id}", tags=["jobs"])
def delete_budget_line(job_id: int, line_id: int, db: DB, cid: CID, actor: ACTOR):
    ops.get_job(db, cid, job_id)
    return ops.delete_budget_line(db, cid, job_id, line_id, actor[0], actor[1])


@v1.get("/jobs/{job_id}/costing", tags=["costing"])
def get_costing(job_id: int, db: DB, cid: CID):
    return job_costing(db, cid, job_id)


def _truthy(v) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes", "on")


@v1.post("/jobs/{job_id}/import-estimate", tags=["estimating"],
         summary="Import CSI MasterFormat estimate line items as the job budget (JSON, CSV body or file upload)")
async def import_estimate(job_id: int, request: Request, db: DB, cid: CID, actor: ACTOR,
                          mode: Optional[Literal["replace", "append"]] = None,
                          set_contract_from_total: Optional[bool] = None,
                          contract_amount: Optional[float] = None):
    ct = (request.headers.get("content-type") or "").lower()
    opts: dict = {}
    if ct.startswith("multipart/form-data"):
        form = await request.form()
        up = form.get("file")
        if up is None or not hasattr(up, "read"):
            raise HTTPException(422, "Upload the estimate as form field 'file' (.json or .csv)")
        text = (await up.read()).decode("utf-8-sig")
        name = (getattr(up, "filename", "") or "").lower()
        if name.endswith(".json") or text.lstrip().startswith(("[", "{")):
            lines, opts = parse_json_text(text)
        else:
            lines = parse_csv_text(text)
        for k in ("mode", "set_contract_from_total", "contract_amount"):
            if form.get(k) not in (None, ""):
                opts[k] = form.get(k)
    elif "json" in ct:
        try:
            payload = await request.json()
        except Exception:
            raise HTTPException(422, "Invalid JSON body")
        lines, opts = parse_json_payload(payload)
    elif "csv" in ct or ct.startswith("text/"):
        lines = parse_csv_text((await request.body()).decode("utf-8-sig"))
    else:
        raise HTTPException(415, "Send application/json, text/csv, or multipart/form-data with a 'file'")
    if mode is not None:
        opts["mode"] = mode
    if set_contract_from_total is not None:
        opts["set_contract_from_total"] = set_contract_from_total
    if contract_amount is not None:
        opts["contract_amount"] = str(contract_amount)
    return ops.import_estimate(db, cid, job_id, lines, mode=str(opts.get("mode", "replace")),
                               set_contract_from_total=_truthy(opts.get("set_contract_from_total", False)),
                               contract_amount=opts.get("contract_amount"), actor=actor[0], channel=actor[1])


# ----------------------------------------------------------------------------- receipts
@v1.get("/receipts", tags=["receipts"])
def get_receipts(db: DB, cid: CID, job_id: Optional[int] = None,
                 status: Optional[Literal["pending", "approved", "flagged"]] = None, limit: int = 200):
    return ops.list_receipts(db, cid, job_id, status, limit)


@v1.post("/receipts", status_code=201, tags=["receipts"],
         summary="Log a field receipt (multipart form; attach the photo/PDF as 'file')")
async def post_receipt(db: DB, cid: CID, actor: ACTOR,
                       job_id: Annotated[int, Form()], csi_code: Annotated[str, Form()],
                       vendor: Annotated[str, Form()], amount: Annotated[str, Form()],
                       receipt_date: Annotated[date, Form()], submitted_by: Annotated[str, Form()],
                       payment_method: Annotated[str, Form()] = "company_card",
                       description: Annotated[str, Form()] = "",
                       file: Annotated[Optional[UploadFile], File()] = None):
    data = ctype = fname = None
    if file is not None and file.filename:
        data = await file.read()
        ctype, fname = file.content_type, file.filename
    r = ops.create_receipt(db, cid, job_id=job_id, csi_code=csi_code, vendor=vendor, amount=amount,
                           receipt_date=receipt_date, submitted_by=submitted_by, payment_method=payment_method,
                           description=description, file_bytes=data, file_name=fname, content_type=ctype,
                           actor=submitted_by if actor[0] == "API user" else actor[0], channel=actor[1])
    return ops.serialize_receipt(r)


@v1.post("/receipts/scan", tags=["receipts"],
         summary="Scan a receipt photo (OCR) -> vendor, date, total, description, suggested CSI division. Saves nothing.")
async def scan_receipt(cid: CID, actor: ACTOR, file: Annotated[UploadFile, File()]):
    data = await file.read()
    try:
        result = ocr.scan_receipt(data, file.content_type, file.filename)
    except ocr.ImageError as exc:
        raise HTTPException(422, str(exc))
    except ocr.OcrUnavailable as exc:
        raise HTTPException(503, f"OCR engine unavailable: {exc}")
    result["company_id"] = cid
    return result


@v1.get("/receipts/{receipt_id}", tags=["receipts"])
def get_receipt(receipt_id: int, db: DB, cid: CID):
    return ops.serialize_receipt(ops.get_receipt(db, cid, receipt_id))


@v1.get("/receipts/{receipt_id}/file", tags=["receipts"])
def get_receipt_file(receipt_id: int, db: DB, cid: CID):
    p = ops.receipt_file_path(ops.get_receipt(db, cid, receipt_id))
    if p is None:
        raise HTTPException(404, "No file attached to this receipt")
    return FileResponse(p)


@v1.post("/receipts/{receipt_id}/status", tags=["receipts"])
@v1.patch("/receipts/{receipt_id}/status", tags=["receipts"], operation_id="patch_receipt_status")
def set_receipt_status(receipt_id: int, body: StatusUpdate, db: DB, cid: CID, actor: ACTOR):
    who = body.reviewed_by or body.approved_by or (actor[0] if actor[0] != "API user" else None)
    return ops.serialize_receipt(ops.set_receipt_status(db, cid, receipt_id, body.status, who, body.note, actor[1]))


# ----------------------------------------------------------------------------- timesheets
@v1.get("/timesheets", tags=["timesheets"])
def get_timesheets(db: DB, cid: CID, job_id: Optional[int] = None, employee_id: Optional[int] = None,
                   status: Optional[Literal["pending", "approved", "flagged"]] = None, limit: int = 200):
    return ops.list_timesheets(db, cid, job_id, status, employee_id, limit)


@v1.post("/timesheets", status_code=201, tags=["timesheets"])
def post_timesheet(body: TimesheetCreate, db: DB, cid: CID, actor: ACTOR):
    t = ops.create_timesheet(db, cid, actor=None if actor[0] == "API user" else actor[0], channel=actor[1],
                             **body.model_dump())
    return ops.serialize_timesheet(t)


@v1.post("/timesheets/{entry_id}/status", tags=["timesheets"])
@v1.patch("/timesheets/{entry_id}/status", tags=["timesheets"], operation_id="patch_timesheet_status")
def set_timesheet_status(entry_id: int, body: StatusUpdate, db: DB, cid: CID, actor: ACTOR):
    who = body.reviewed_by or body.approved_by or (actor[0] if actor[0] != "API user" else None)
    return ops.serialize_timesheet(ops.set_timesheet_status(db, cid, entry_id, body.status, who, body.note, actor[1]))


@v1.get("/approvals/pending", tags=["approvals"])
def get_pending(db: DB, cid: CID, job_id: Optional[int] = None):
    return ops.pending_approvals(db, cid, job_id)


# ----------------------------------------------------------------------------- exports
def _download(content: str, filename: str, media: str) -> Response:
    return Response(content, media_type=media, headers={"Content-Disposition": f'attachment; filename="{filename}"'})


def _slug(s: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in s).strip("-")


@v1.get("/exports/jobtread/{job_id}", tags=["exports"])
def export_jobtread(job_id: int, db: DB, cid: CID, format: Literal["csv", "json"] = "csv",
                    include_pending: bool = False, download: bool = True):
    report = jobtread.build_report(db, cid, job_id, include_pending)
    name = f"jobtread-budget-actual-{_slug(report['job']['job_number'])}"
    if format == "json":
        return report if not download else JSONResponse(report, headers={
            "Content-Disposition": f'attachment; filename="{name}.json"'})
    return _download(jobtread.report_to_csv(report), f"{name}.csv", "text/csv")


@v1.get("/exports/quickbooks/{job_id}", tags=["exports"])
def export_quickbooks(job_id: int, db: DB, cid: CID, kind: Literal["expenses", "timesheets"] = "expenses",
                      include_pending: bool = False):
    job = ops.get_job(db, cid, job_id)
    if kind == "expenses":
        content = quickbooks.expenses_csv(db, cid, job_id, include_pending)
    else:
        content = quickbooks.timesheets_csv(db, cid, job_id, include_pending)
    return _download(content, f"quickbooks-{kind}-{_slug(job.job_number)}.csv", "text/csv")


@v1.get("/audit-log", tags=["system"])
def get_audit_log(db: DB, cid: CID, limit: int = 100):
    return ops.list_audit_log(db, cid, limit)


app.include_router(v1)

if FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
