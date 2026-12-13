"""Phase 9 (v7.1.0): live READ-ONLY JobTread -> Contractor Ops sync.

JobTread is only ever read (see integrations/jobtread.py). Everything written goes into this app's own database and
is keyed by JobTread ids, so running the sync any number of times creates zero duplicates:
  jobs          -> jobs.jobtread_job_id               (name "Customer (#5001)", site address, status, contract)
  accounts      -> external_accounts(source, external_id)   (vendors + customers)
  budget items  -> job_budget_lines.external_ref "jobtread:<job>:<div>:<cost type>"  (CSI division x cost type)
  vendor bills  -> receipts.external_ref "jobtread:bill:<doc>:<div>" + receipts.jobtread_document_id
                   (APPROVED bills only, one approved actual per bill x CSI division)
Cost codes: first 2 digits -> CSI division (00 / 41 / ... are auto-created as cost codes when used);
suffix .01 labor, .02 subcontractor, .03 equipment, .05 material (else JobTread's cost type, else 'other').
Budget basis: line COST when the job's JobTread budget has costs; when every cost is $0 (price-only budgets) the
line PRICE is used and the job is flagged budget_basis='price'.
"""
from __future__ import annotations

import re
import secrets
import time
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import models as m
from ..integrations.jobtread import JobTreadClient, JobTreadError, JobTreadNotConfigured
from .csi import ALL_CSI_TITLES
from .operations import _apply_tax, audit

SOURCE = "jobtread"
SKIP_NAMES = ("template", "jason test")
COST_TYPE_SUFFIX = {"01": "labor", "02": "subcontractor", "03": "equipment", "05": "material"}
COST_TYPE_NAMES = {"labor": "labor", "materials": "material", "material": "material", "subcontractor": "subcontractor",
                   "subcontractors": "subcontractor", "equipment": "equipment"}
COST_TYPE_LABEL = {"labor": "Labor", "subcontractor": "Subcontractor", "equipment": "Equipment", "material": "Material",
                   "other": "Other"}
ZERO = Decimal("0")
CENT = Decimal("0.01")


def _dec(v: Any) -> Decimal:
    return Decimal(str(v or 0)).quantize(CENT)


def _usd(v: Decimal) -> str:
    return "$" + f"{v:,.2f}"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def is_test_name(name: Optional[str]) -> bool:
    n = (name or "").strip().lower()
    return bool(n) and (n in SKIP_NAMES or n.startswith("template") or re.search(r"\btest\b", n) is not None)


def division_of(number: Optional[str]) -> tuple[str, bool]:
    """'08 51 13.05' -> ('08', True). Unknown / missing -> ('01', False)."""
    mm = re.match(r"\s*(\d{2})", number or "")
    if mm and mm.group(1) in ALL_CSI_TITLES:
        return mm.group(1), True
    return "01", False


def cost_type_of(number: Optional[str], cost_type_name: Optional[str] = None) -> str:
    mm = re.search(r"\.(\d{2})\s*$", number or "")
    if mm and mm.group(1) in COST_TYPE_SUFFIX:
        return COST_TYPE_SUFFIX[mm.group(1)]
    return COST_TYPE_NAMES.get((cost_type_name or "").strip().lower(), "other")


def job_status(jt: dict) -> str:
    if jt.get("closedOn"):
        return "completed"
    return "active" if (jt.get("status") or "").lower() in ("approved", "active", "in progress") else "bidding"


def _customer(jt: dict) -> dict:
    return ((jt.get("location") or {}).get("account")) or {}


def job_display_name(jt: dict) -> str:
    cust = (_customer(jt).get("name") or "").strip()
    num = (jt.get("number") or "").strip()
    base = cust or (jt.get("name") or "").strip() or "JobTread job"
    return f"{base} (#{num})" if num else base


def is_test_job(jt: dict) -> bool:
    return is_test_name(_customer(jt).get("name")) or is_test_name(jt.get("name"))


# ----------------------------------------------------------------------------- Phase 11: employees (JobTread team)
def map_role(jobtread_role: Optional[str]) -> str:
    """JobTread membership role name -> Contractor Ops user role (default: field)."""
    r = re.sub(r"[^a-z]+", " ", (jobtread_role or "").lower()).strip()
    if r in ("admin", "administrator", "owner") or r.endswith(" admin") or r.startswith("owner"):
        return "owner"
    if "project manager" in r or r == "pm":
        return "pm"
    if "superintendent" in r:
        return "superintendent"
    if any(w in r for w in ("bookkeeper", "accountant", "accounting")):
        return "bookkeeper"
    return "field"                                     # Field Employee / Field / Crew / anything else


def _employees_from_memberships(memberships: list[dict], skip_test_records: bool) -> tuple[list[dict], list[dict]]:
    """(importable team members, skipped) - one entry per JobTread user; the highest mapped role wins when a
    user holds several memberships."""
    rank = {"owner": 0, "pm": 1, "superintendent": 2, "bookkeeper": 3, "field": 4}
    by_user: dict[str, dict] = {}
    skipped = []
    for mem in memberships or []:
        u = mem.get("user") or {}
        uid = u.get("id")
        name = (u.get("name") or "").strip()
        email = (u.get("emailAddress") or "").strip().lower()
        role_name = (mem.get("role") or {}).get("name")
        if not uid:
            continue
        if not email or "@" not in email or len(email) < 5:
            skipped.append({"jobtread_user_id": uid, "name": name, "email": email, "jobtread_role": role_name,
                            "mapped_role": map_role(role_name), "action": "skipped", "reason": "no email address in JobTread"})
            continue
        if skip_test_records and is_test_name(name):
            skipped.append({"jobtread_user_id": uid, "name": name, "email": email, "jobtread_role": role_name,
                            "mapped_role": map_role(role_name), "action": "skipped", "reason": "test record"})
            continue
        e = {"jobtread_user_id": uid, "name": name or email, "email": email, "jobtread_role": role_name,
             "mapped_role": map_role(role_name)}
        old = by_user.get(uid)
        if old is None or rank[e["mapped_role"]] < rank[old["mapped_role"]]:
            by_user[uid] = e
    return sorted(by_user.values(), key=lambda x: (x["name"].lower(), x["email"])), skipped


# ============================================================================= plan (pure: no database)
def build_plan(snap: dict, skip_test_records: bool = True) -> dict:
    jobs, skipped_jobs = [], []
    for jt in snap.get("jobs") or []:
        (skipped_jobs if skip_test_records and is_test_job(jt) else jobs).append(jt)
    keep_ids = {j["id"] for j in jobs}
    items_by_job = snap.get("job_cost_items") or {}
    docs = snap.get("documents") or []
    unmapped_codes: set[str] = set()

    plan_jobs = []
    for jt in jobs:
        items = items_by_job.get(jt["id"]) or []
        budget_items = [i for i in items if not i.get("document")]
        cost_total = sum((_dec(i.get("cost")) for i in budget_items), ZERO)
        price_total = sum((_dec(i.get("price")) for i in budget_items), ZERO)
        basis = "cost" if cost_total > 0 else ("price" if price_total > 0 else "none")
        groups: dict[tuple[str, str], dict] = {}
        for i in budget_items:
            num = (i.get("costCode") or {}).get("number")
            div, ok = division_of(num)
            if not ok:
                unmapped_codes.add(num or "(none)")
            ct = cost_type_of(num, (i.get("costType") or {}).get("name"))
            g = groups.setdefault((div, ct), {"csi_code": div, "cost_type": ct, "amount": ZERO, "items": 0})
            g["amount"] += _dec(i.get("cost") if basis == "cost" else i.get("price"))
            g["items"] += 1
        lines = []
        for (div, ct), g in sorted(groups.items()):
            if g["amount"] == 0:
                continue
            n = g["items"]
            lines.append({**g, "external_ref": f"jobtread:{jt['id']}:{div}:{ct}",
                          "description": f"JobTread budget - {COST_TYPE_LABEL[ct]} ({n} item{'s' if n != 1 else ''})"
                                         + (" [price basis]" if basis == "price" else "")})
        orders = [d for d in docs if d.get("type") == "customerOrder" and d.get("status") == "approved"
                  and (d.get("job") or {}).get("id") == jt["id"]]
        contract = sum((_dec(d.get("price")) for d in orders), ZERO) if orders else price_total
        loc = jt.get("location") or {}
        plan_jobs.append({
            "jobtread_job_id": jt["id"], "number": (jt.get("number") or "").strip(), "name": job_display_name(jt)[:200],
            "client_name": (_customer(jt).get("name") or "")[:200],
            "site": (loc.get("address") or loc.get("name") or "")[:120], "status": job_status(jt),
            "jobtread_status": jt.get("status"), "contract_price": contract, "contract_source":
                "approved customer order" if orders else "budget price", "budget_basis": basis,
            "budget_total": sum((ln["amount"] for ln in lines), ZERO), "budget_items": len(budget_items),
            "budget_lines": lines})

    lines_by_doc: dict[str, list[dict]] = defaultdict(list)
    for jid, items in items_by_job.items():
        for i in items:
            if (i.get("document") or {}).get("id"):
                lines_by_doc[i["document"]["id"]].append(i)

    def bill_entry(d: dict) -> dict:
        per_div: dict[str, dict] = {}
        for i in lines_by_doc.get(d["id"], []):
            num = (i.get("costCode") or {}).get("number")
            div, ok = division_of(num)
            if not ok:
                unmapped_codes.add(num or "(none)")
            ct = cost_type_of(num, (i.get("costType") or {}).get("name"))
            g = per_div.setdefault(div, {"csi_code": div, "amount": ZERO, "by_type": defaultdict(lambda: ZERO)})
            g["amount"] += _dec(i.get("cost"))
            g["by_type"][ct] += _dec(i.get("cost"))
        if not per_div and _dec(d.get("cost")) != 0:      # header-only bill: whole amount to 01
            per_div["01"] = {"csi_code": "01", "amount": _dec(d.get("cost")), "by_type": {"other": _dec(d.get("cost"))}}
        bdate = d.get("issueDate") or (d.get("createdAt") or "")[:10] or None
        return {"jobtread_document_id": d["id"], "jobtread_job_id": (d.get("job") or {}).get("id"), "number": d.get("number"),
                "status": d.get("status"),
                "vendor": ((d.get("account") or {}).get("name") or "Unknown vendor")[:200],
                "date": bdate, "total": sum((g["amount"] for g in per_div.values()), ZERO),
                "lines": [{"csi_code": div, "amount": g["amount"], "by_type": dict(g["by_type"]),
                           "external_ref": f"jobtread:bill:{d['id']}:{div}"} for div, g in sorted(per_div.items())]}

    bills, bills_skipped = [], 0
    unapproved, unapproved_skipped = [], 0
    for d in docs:
        if d.get("type") != "vendorBill":
            continue
        jid = (d.get("job") or {}).get("id")
        if d.get("status") == "approved":
            if jid not in keep_ids:
                bills_skipped += 1
                continue
            bills.append(bill_entry(d))
        elif d.get("status") in ("pending", "draft"):      # Phase 23: unapproved bills come in as PENDING receipts
            if jid not in keep_ids:
                unapproved_skipped += 1
                continue
            unapproved.append(bill_entry(d))

    accounts, accounts_skipped = [], 0
    for a in snap.get("accounts") or []:
        if skip_test_records and a.get("type") == "customer" and is_test_name(a.get("name")):
            accounts_skipped += 1
            continue
        accounts.append({"external_id": a["id"], "name": (a.get("name") or "")[:200], "account_type": a.get("type") or "other"})

    ccs = snap.get("cost_codes") or []
    divisions_used = sorted({ln["csi_code"] for j in plan_jobs for ln in j["budget_lines"]}
                            | {ln["csi_code"] for b in bills + unapproved for ln in b["lines"]})
    employees, employees_skipped = _employees_from_memberships(snap.get("memberships") or [], skip_test_records)
    return {
        "organization": snap.get("organization") or {}, "skip_test_records": skip_test_records,
        "employees": employees, "employees_skipped": employees_skipped,
        "jobs": plan_jobs, "skipped_jobs": [{"jobtread_job_id": j["id"], "number": j.get("number"),
                                             "name": job_display_name(j)} for j in skipped_jobs],
        "accounts": accounts, "accounts_skipped": accounts_skipped, "bills": bills, "bills_skipped": bills_skipped,
        "unapproved_bills": unapproved, "unapproved_bills_skipped": unapproved_skipped,
        "extras": {"documents": docs, "payments": snap.get("payments") or [], "time_entries": snap.get("time_entries") or [],
                   "daily_logs": snap.get("daily_logs") or [], "tasks": snap.get("tasks") or [],
                   "files": snap.get("files") or []},
        "cost_codes": {"total": len(ccs), "divisions": sum(1 for c in ccs if not c.get("parentCostCode")),
                       "detail_codes": sum(1 for c in ccs if c.get("parentCostCode"))},
        "divisions_used": divisions_used, "unmapped_cost_codes": sorted(unmapped_codes),
    }


# ============================================================================= apply (database only, never JobTread)
def _ensure_divisions(session: Session, company_id: int, codes: list[str]) -> list[str]:
    have = set(session.scalars(select(m.CostCode.code).where(m.CostCode.company_id == company_id)))
    created = []
    for c in codes:
        if c not in have:
            session.add(m.CostCode(company_id=company_id, code=c, title=ALL_CSI_TITLES.get(c, f"Division {c}")[:120]))
            created.append(c)
    session.flush()
    return created


def _set(obj, field: str, value) -> bool:
    if getattr(obj, field) != value:
        setattr(obj, field, value)
        return True
    return False


def _apply_employees(session: Session, company_id: int, plan: dict, actor: str, channel: str) -> list[dict]:
    """JobTread team -> user_accounts. Existing logins keep their password, PIN, active flag and role (an owner is never
    downgraded); only jobtread_user_id and the display name are filled in. New logins get a random unguessable password."""
    from .. import auth
    out: list[dict] = [dict(e) for e in plan.get("employees_skipped") or []]
    for e in plan.get("employees") or []:
        row = {k: e[k] for k in ("jobtread_user_id", "name", "email", "jobtread_role", "mapped_role")}
        u = session.scalar(select(m.UserAccount).where(m.UserAccount.company_id == company_id,
                                                       m.UserAccount.jobtread_user_id == e["jobtread_user_id"]))
        if u is None:
            u = session.scalar(select(m.UserAccount).where(func.lower(m.UserAccount.username) == e["email"]))
            if u is not None and u.company_id != company_id:
                out.append({**row, "action": "skipped", "reason": "email already used by a login in another company"})
                continue
            if u is not None and u.jobtread_user_id and u.jobtread_user_id != e["jobtread_user_id"]:
                out.append({**row, "action": "skipped", "reason": "login already linked to a different JobTread user"})
                continue
        if u is None:
            emp = None
            if e["mapped_role"] == "field":      # the app requires every field login to be linked to a crew member
                emp = session.scalar(select(m.Employee).where(
                    m.Employee.company_id == company_id, func.lower(m.Employee.name) == e["name"].lower(),
                    m.Employee.active.is_(True)))
                if emp is not None and session.scalar(select(m.UserAccount.id).where(
                        m.UserAccount.company_id == company_id, m.UserAccount.employee_id == emp.id)):
                    emp = None                   # that crew member already has a login
                if emp is None:
                    emp = m.Employee(company_id=company_id, name=e["name"][:120], role="field")
                    session.add(emp)
                    session.flush()
            u = m.UserAccount(company_id=company_id, username=e["email"], display_name=e["name"][:120],
                              password_hash=auth.hash_password(secrets.token_urlsafe(32)), role=e["mapped_role"],
                              employee_id=emp.id if emp else None, active=True, is_demo=False,
                              jobtread_user_id=e["jobtread_user_id"])
            session.add(u)
            session.flush()
            audit(session, company_id, "user.create", "user_account", u.id, actor, channel,
                  {"username": u.username, "role": u.role, "source": SOURCE, "jobtread_user_id": u.jobtread_user_id})
            out.append({**row, "action": "created", "role": u.role})
            continue
        changed = _set(u, "jobtread_user_id", e["jobtread_user_id"]) | (bool(e["name"]) and _set(u, "display_name", e["name"][:120]))
        if changed:
            audit(session, company_id, "user.jobtread_link", "user_account", u.id, actor, channel,
                  {"username": u.username, "jobtread_user_id": u.jobtread_user_id})
        out.append({**row, "action": "updated" if changed else "unchanged", "role": u.role})
    session.flush()
    return out


def _apply_unapproved_bills(session: Session, company_id: int, plan: dict, job_map: dict, now, c) -> set:
    """Pending / draft JobTread vendor bills -> PENDING receipts (one per bill x CSI division), keyed like approved
    bills (jobtread:bill:<doc>:<div>) so the same rows simply turn approved when JobTread approves the bill.
    A row the office already approved in Contractor Ops is left alone. Draft bills are labelled [JobTread DRAFT].
    Returns the JobTread document ids handled here (so the 'no longer approved' flagging skips them)."""
    handled: set = set()
    for bill in plan.get("unapproved_bills") or []:
        job = job_map.get(bill["jobtread_job_id"])
        if job is None:
            continue
        doc = bill["jobtread_document_id"]
        have = {r.external_ref: r for r in session.scalars(select(m.Receipt).where(
            m.Receipt.company_id == company_id, m.Receipt.jobtread_document_id == doc))}
        if any(r.status == "approved" and (r.approved_by or "") == "JobTread" for r in have.values()):
            continue                                   # was approved in JobTread before -> flag it (old behaviour)
        handled.add(doc)
        if any(r.status == "approved" for r in have.values()):
            c["ubills_office_approved"] += 1           # approved in Contractor Ops - keep the office's decision
            continue
        draft = bill["status"] == "draft"
        c["ubills_draft" if draft else "ubills_pending"] += 1
        tag = "[JobTread DRAFT] " if draft else "[JobTread PENDING] "
        bdate = date.fromisoformat(bill["date"]) if bill["date"] else now.date()
        state = "created" if not have else "unchanged"
        want = set()
        for ln in bill["lines"]:
            want.add(ln["external_ref"])
            split = ", ".join(f"{COST_TYPE_LABEL[k]} " + _usd(v) for k, v in sorted(ln["by_type"].items()) if v)
            desc = tag + f"JobTread vendor bill #{bill['number']} - {ln['csi_code']} {ALL_CSI_TITLES.get(ln['csi_code'], '')}"                 + (f" ({split})" if split else "")
            note = f"JobTread status: {bill['status']} - approve it in JobTread (JobTread posts approved bills to QuickBooks)"
            r = have.get(ln["external_ref"])
            if r is None:
                session.add(m.Receipt(company_id=company_id, job_id=job.id, csi_code=ln["csi_code"],
                                      submitted_by="JobTread sync", vendor=bill["vendor"], receipt_date=bdate,
                                      amount=ln["amount"], payment_method="vendor_account", description=desc,
                                      status="pending", review_note=note,
                                      jobtread_document_id=doc, external_ref=ln["external_ref"]))
                c["ubill_lines_created"] += 1
                if have:
                    state = "updated"
            else:
                ch = False
                for f, v in (("job_id", job.id), ("csi_code", ln["csi_code"]), ("vendor", bill["vendor"]),
                             ("receipt_date", bdate), ("description", desc), ("status", "pending"), ("review_note", note)):
                    ch |= _set(r, f, v)
                if _dec(r.amount) != ln["amount"]:
                    r.amount = ln["amount"]
                    ch = True
                if ch:
                    state = "updated"
        for ref, r in have.items():
            if ref not in want:
                session.delete(r)
                state = "updated"
        c[f"ubills_{state}"] += 1
    session.flush()
    return handled


def apply_plan(session: Session, company_id: int, plan: dict, actor: str = "JobTread sync", channel: str = "api",
               sync_team: bool = True) -> dict:
    c: dict[str, Any] = defaultdict(int)
    c["divisions_created"] = _ensure_divisions(session, company_id, plan["divisions_used"])
    now = utcnow()

    # ---- employees (JobTread team members -> logins)
    employees = _apply_employees(session, company_id, plan, actor, channel) if sync_team else []
    ecount = defaultdict(int)
    for e in employees:
        ecount[e["action"]] += 1

    # ---- accounts
    existing = {a.external_id: a for a in session.scalars(select(m.ExternalAccount).where(
        m.ExternalAccount.company_id == company_id, m.ExternalAccount.source == SOURCE))}
    for a in plan["accounts"]:
        kind = "vendors" if a["account_type"] == "vendor" else "customers"
        row = existing.get(a["external_id"])
        if row is None:
            row = m.ExternalAccount(company_id=company_id, source=SOURCE, external_id=a["external_id"],
                                    name=a["name"], account_type=a["account_type"])
            session.add(row)
            existing[a["external_id"]] = row
            c[f"{kind}_created"] += 1
        elif _set(row, "name", a["name"]) | _set(row, "account_type", a["account_type"]):
            row.updated_at = now
            c[f"{kind}_updated"] += 1
        else:
            c[f"{kind}_unchanged"] += 1
    session.flush()

    # ---- jobs
    job_map: dict[str, m.Job] = {}
    for pj in plan["jobs"]:
        job = session.scalar(select(m.Job).where(m.Job.company_id == company_id,
                                                 m.Job.jobtread_job_id == pj["jobtread_job_id"]))
        if job is None and pj["number"]:
            same = session.scalar(select(m.Job).where(m.Job.company_id == company_id, m.Job.job_number == pj["number"]))
            if same is not None and not same.jobtread_job_id:
                job = same                                     # link the job the office already typed in
                job.jobtread_job_id = pj["jobtread_job_id"]
                c["jobs_linked"] += 1
        if job is None:
            number = pj["number"] or pj["jobtread_job_id"]
            if session.scalar(select(m.Job.id).where(m.Job.company_id == company_id, m.Job.job_number == number)):
                number = f"JT-{number}"[:40]
            job = m.Job(company_id=company_id, job_number=number, name=pj["name"], client_name=pj["client_name"],
                        city_state=pj["site"], project_type="residential", status=pj["status"],
                        pre_tax_contract_amount=pj["contract_price"], jobtread_job_id=pj["jobtread_job_id"])
            _apply_tax(job)
            session.add(job)
            session.flush()
            audit(session, company_id, "job.create", "job", job.id, actor, channel,
                  {"source": SOURCE, "jobtread_job_id": pj["jobtread_job_id"], "name": job.name})
            c["jobs_created"] += 1
        else:
            changed = False
            for f, v in (("name", pj["name"]), ("client_name", pj["client_name"]), ("city_state", pj["site"]),
                         ("status", pj["status"])):
                changed |= _set(job, f, v)
            if pj["contract_price"] > 0 and _dec(job.pre_tax_contract_amount) != pj["contract_price"]:
                job.pre_tax_contract_amount = pj["contract_price"]
                _apply_tax(job)
                changed = True
            if changed:
                c["jobs_updated"] += 1
            else:
                c["jobs_unchanged"] += 1
        job_map[pj["jobtread_job_id"]] = job

        # budget lines for this job
        have = {b.external_ref: b for b in session.scalars(select(m.JobBudgetLine).where(
            m.JobBudgetLine.company_id == company_id, m.JobBudgetLine.job_id == job.id,
            m.JobBudgetLine.source == SOURCE))}
        want = set()
        for ln in pj["budget_lines"]:
            want.add(ln["external_ref"])
            b = have.get(ln["external_ref"])
            if b is None:
                session.add(m.JobBudgetLine(company_id=company_id, job_id=job.id, csi_code=ln["csi_code"],
                                            description=ln["description"][:300], budget_amount=ln["amount"],
                                            source=SOURCE, external_ref=ln["external_ref"]))
                c["budget_lines_created"] += 1
            else:
                ch = _set(b, "csi_code", ln["csi_code"]) | _set(b, "description", ln["description"][:300])
                if _dec(b.budget_amount) != ln["amount"]:
                    b.budget_amount = ln["amount"]
                    ch = True
                c["budget_lines_updated" if ch else "budget_lines_unchanged"] += 1
        for ref, b in have.items():
            if ref not in want:
                session.delete(b)
                c["budget_lines_removed"] += 1
    session.flush()

    # ---- approved vendor bills -> approved receipts (job actuals)
    approved_ids = set()
    for bill in plan["bills"]:
        job = job_map.get(bill["jobtread_job_id"])
        if job is None:
            continue
        approved_ids.add(bill["jobtread_document_id"])
        have = {r.external_ref: r for r in session.scalars(select(m.Receipt).where(
            m.Receipt.company_id == company_id, m.Receipt.jobtread_document_id == bill["jobtread_document_id"]))}
        bdate = date.fromisoformat(bill["date"]) if bill["date"] else now.date()
        state = "created" if not have else "unchanged"
        want = set()
        for ln in bill["lines"]:
            want.add(ln["external_ref"])
            split = ", ".join(f"{COST_TYPE_LABEL[k]} " + _usd(v) for k, v in sorted(ln["by_type"].items()) if v)
            desc = f"JobTread vendor bill #{bill['number']} - {ln['csi_code']} {ALL_CSI_TITLES.get(ln['csi_code'], '')}" \
                   + (f" ({split})" if split else "")
            r = have.get(ln["external_ref"])
            if r is None:
                session.add(m.Receipt(company_id=company_id, job_id=job.id, csi_code=ln["csi_code"],
                                      submitted_by="JobTread sync", vendor=bill["vendor"], receipt_date=bdate,
                                      amount=ln["amount"], payment_method="vendor_account", description=desc,
                                      status="approved", approved_by="JobTread", reviewed_by="JobTread", reviewed_at=now,
                                      jobtread_document_id=bill["jobtread_document_id"], external_ref=ln["external_ref"]))
                c["bill_lines_created"] += 1
                if have:
                    state = "updated"
            else:
                ch = False
                for f, v in (("job_id", job.id), ("csi_code", ln["csi_code"]), ("vendor", bill["vendor"]),
                             ("receipt_date", bdate), ("description", desc),
                             ("approved_by", r.approved_by if r.status == "approved" else "JobTread"),
                             ("status", "approved")):
                    ch |= _set(r, f, v)
                if _dec(r.amount) != ln["amount"]:
                    r.amount = ln["amount"]
                    ch = True
                if ch:
                    c["bill_lines_updated"] += 1
                    state = "updated"
                else:
                    c["bill_lines_unchanged"] += 1
        for ref, r in have.items():
            if ref not in want:
                session.delete(r)
                c["bill_lines_removed"] += 1
                state = "updated"
        c[f"bills_{state}"] += 1
        c["actuals_imported"] += bill["total"]
    session.flush()

    # ---- Phase 23: pending / draft JobTread bills -> PENDING receipts (never approved here automatically)
    handled = _apply_unapproved_bills(session, company_id, plan, job_map, now, c)
    # bills imported earlier that are no longer approved in JobTread: flag them (flagged = excluded from actuals)
    synced_job_ids = {j.id for j in job_map.values()}
    for r in session.scalars(select(m.Receipt).where(m.Receipt.company_id == company_id,
                                                     m.Receipt.jobtread_document_id.is_not(None))):
        if r.jobtread_document_id in approved_ids or r.jobtread_document_id in handled:
            continue
        if r.job_id in synced_job_ids and r.status != "flagged":
            r.status = "flagged"
            r.review_note = "No longer an approved vendor bill in JobTread"
            c["bill_lines_flagged"] += 1
    session.flush()
    # QuickBooks duplicate guard: every receipt that came from a JobTread bill is registered as block_qbo
    from .jobtread_extras import register, apply_extras
    for rid, ref in session.execute(select(m.Receipt.id, m.Receipt.external_ref).where(
            m.Receipt.company_id == company_id, m.Receipt.jobtread_document_id.is_not(None))):
        register(session, company_id, "receipt", rid, "vendorBillLine", ref or f"receipt:{rid}")
    session.flush()
    extras = apply_extras(session, company_id, plan, job_map, actor, channel)
    session.flush()

    org = plan["organization"]
    result = {
        "organization_name": org.get("name"), "organization_id": org.get("id"),
        "skip_test_records": plan["skip_test_records"],
        "employees_synced": ecount["created"] + ecount["updated"] + ecount["unchanged"],
        "employees_created": ecount["created"], "employees_updated": ecount["updated"],
        "employees_unchanged": ecount["unchanged"], "employees_skipped": ecount["skipped"],
        "employees": employees,
        "jobs_created": c["jobs_created"], "jobs_updated": c["jobs_updated"], "jobs_unchanged": c["jobs_unchanged"],
        "jobs_linked": c["jobs_linked"], "jobs_skipped": len(plan["skipped_jobs"]),
        "vendors_synced": c["vendors_created"] + c["vendors_updated"] + c["vendors_unchanged"],
        "vendors_created": c["vendors_created"], "vendors_updated": c["vendors_updated"],
        "customers_synced": c["customers_created"] + c["customers_updated"] + c["customers_unchanged"],
        "customers_created": c["customers_created"], "customers_updated": c["customers_updated"],
        "accounts_skipped": plan["accounts_skipped"],
        "budget_lines_synced": c["budget_lines_created"] + c["budget_lines_updated"] + c["budget_lines_unchanged"],
        "budget_lines_created": c["budget_lines_created"], "budget_lines_updated": c["budget_lines_updated"],
        "budget_lines_removed": c["budget_lines_removed"],
        "bills_synced": c["bills_created"] + c["bills_updated"] + c["bills_unchanged"],
        "bills_created": c["bills_created"], "bills_updated": c["bills_updated"], "bills_unchanged": c["bills_unchanged"],
        "bills_skipped": plan["bills_skipped"],
        "bill_lines_created": c["bill_lines_created"], "bill_lines_updated": c["bill_lines_updated"],
        "bill_lines_removed": c["bill_lines_removed"], "bill_lines_flagged": c["bill_lines_flagged"],
        "budget_total": float(sum((j["budget_total"] for j in plan["jobs"]), ZERO)),
        "actuals_imported": float(c["actuals_imported"] or 0),
        "divisions_created": c["divisions_created"], "unmapped_cost_codes": plan["unmapped_cost_codes"],
        "unapproved_bills_synced": c["ubills_created"] + c["ubills_updated"] + c["ubills_unchanged"],
        "unapproved_bills_created": c["ubills_created"], "unapproved_bills_updated": c["ubills_updated"],
        "unapproved_bills_pending": c["ubills_pending"], "unapproved_bills_draft": c["ubills_draft"],
        "unapproved_bills_kept_office_approval": c["ubills_office_approved"],
        "unapproved_bill_lines_created": c["ubill_lines_created"],
        "unapproved_bills_total": float(sum((b["total"] for b in plan.get("unapproved_bills") or []), ZERO)),
        **{k: v for k, v in extras.items()},
    }
    company = session.get(m.Company, company_id)
    settings = dict(company.settings or {})
    settings["jobtread"] = {"last_sync_at": now.isoformat(), "organization_id": org.get("id"),
                            "organization_name": org.get("name"),
                            "last_result": {k: v for k, v in result.items() if isinstance(v, (int, float, str))}}
    company.settings = settings
    audit(session, company_id, "jobtread.sync", "company", company_id, actor, channel,
          {k: v for k, v in result.items() if isinstance(v, (int, float, bool, str))})
    return result


def plan_summary(plan: dict) -> dict:
    """JSON-friendly read-only view of what JobTread holds (no database comparison)."""
    f = float
    return {
        "organization": plan["organization"],
        "employees": [{k: e[k] for k in ("name", "email", "jobtread_role", "mapped_role")} for e in plan["employees"]],
        "employees_skipped": [{k: e.get(k) for k in ("name", "email", "jobtread_role", "reason")}
                              for e in plan["employees_skipped"]],
        "jobs": [{"jobtread_job_id": j["jobtread_job_id"], "number": j["number"], "name": j["name"],
                  "client_name": j["client_name"], "site": j["site"], "status": j["status"],
                  "jobtread_status": j["jobtread_status"], "contract_price": f(j["contract_price"]),
                  "contract_source": j["contract_source"], "budget_basis": j["budget_basis"],
                  "budget_total": f(j["budget_total"]), "budget_items": j["budget_items"],
                  "budget_lines": len(j["budget_lines"]),
                  "by_division": [{"csi_code": ln["csi_code"], "cost_type": ln["cost_type"], "amount": f(ln["amount"])}
                                  for ln in j["budget_lines"]],
                  "approved_bills": sum(1 for b in plan["bills"] if b["jobtread_job_id"] == j["jobtread_job_id"]),
                  "approved_bills_total": f(sum((b["total"] for b in plan["bills"]
                                                 if b["jobtread_job_id"] == j["jobtread_job_id"]), ZERO))}
                 for j in plan["jobs"]],
        "skipped_jobs": plan["skipped_jobs"],
        "vendors": sum(1 for a in plan["accounts"] if a["account_type"] == "vendor"),
        "customers": sum(1 for a in plan["accounts"] if a["account_type"] == "customer"),
        "vendor_names": sorted(a["name"] for a in plan["accounts"] if a["account_type"] == "vendor")[:15],
        "accounts_skipped": plan["accounts_skipped"],
        "budget_lines": sum(len(j["budget_lines"]) for j in plan["jobs"]),
        "approved_bills": len(plan["bills"]), "approved_bill_lines": sum(len(b["lines"]) for b in plan["bills"]),
        "approved_bills_total": f(sum((b["total"] for b in plan["bills"]), ZERO)),
        "bills_skipped": plan["bills_skipped"], "cost_codes": plan["cost_codes"],
        "unapproved_bills": len(plan.get("unapproved_bills") or []),
        "unapproved_bills_total": f(sum((b["total"] for b in plan.get("unapproved_bills") or []), ZERO)),
        "customer_invoices": sum(1 for d in (plan.get("extras") or {}).get("documents") or []
                                 if d.get("type") == "customerInvoice" and d.get("status") == "approved"),
        "payments": len((plan.get("extras") or {}).get("payments") or []),
        "time_entries": len((plan.get("extras") or {}).get("time_entries") or []),
        "daily_logs": len((plan.get("extras") or {}).get("daily_logs") or []),
        "tasks": len((plan.get("extras") or {}).get("tasks") or []),
        "files": len((plan.get("extras") or {}).get("files") or []),
        "divisions_used": plan["divisions_used"], "unmapped_cost_codes": plan["unmapped_cost_codes"],
    }


# ============================================================================= entry points used by the API
def fetch_plan(skip_test_records: bool = True, client: Optional[JobTreadClient] = None) -> dict:
    client = client or JobTreadClient()
    flt = (lambda j: not is_test_job(j)) if skip_test_records else None
    return build_plan(client.snapshot(job_filter=flt), skip_test_records)


def preview(session_factory, company_id: int, skip_test_records: bool = True,
            client: Optional[JobTreadClient] = None) -> dict:
    """Read JobTread, then run the import in a throw-away transaction that is ROLLED BACK - exact would-be counts."""
    plan = fetch_plan(skip_test_records, client)
    s = session_factory()
    try:
        would = apply_plan(s, company_id, plan, actor="JobTread preview")
    finally:
        s.rollback()
        s.close()
    return {"preview": True, "would_import": would, "jobtread": plan_summary(plan)}


def sync(session: Session, company_id: int, skip_test_records: bool = True, actor: str = "JobTread sync",
         channel: str = "api", client: Optional[JobTreadClient] = None, sync_team: bool = True) -> dict:
    plan = fetch_plan(skip_test_records, client)
    res = apply_plan(session, company_id, plan, actor, channel, sync_team=sync_team)
    return {"synced": True, **res, "jobs": [{"number": j["number"], "name": j["name"], "status": j["status"],
                                              "budget_basis": j["budget_basis"]} for j in plan["jobs"]]}


_STATUS_CACHE: dict[str, tuple[float, dict]] = {}
STATUS_TTL = 60.0


def status(session: Session, company_id: int, client: Optional[JobTreadClient] = None) -> dict:
    client = client or JobTreadClient()
    company = session.get(m.Company, company_id)
    last = ((company.settings or {}).get("jobtread") or {}) if company else {}
    out = {"configured": client.configured, "connected": False, "organization_name": None, "organization_id": None,
           "grant_user": None, "grant_role": None, "last_sync_at": last.get("last_sync_at"),
           "last_result": last.get("last_result"), "read_only": True, "error": None}
    if not client.configured:
        out["error"] = "JOBTREAD_GRANT_KEY is not set on the server"
        return out
    import hashlib
    ck = hashlib.sha256(f"{client.api_key}|{client.org_id}|{client.base_url}".encode()).hexdigest()
    hit = _STATUS_CACHE.get(ck)
    if hit and time.monotonic() - hit[0] < STATUS_TTL:
        org = hit[1]
    else:
        try:
            org = client.organization()
        except JobTreadError as exc:
            out["error"] = str(exc)
            return out
        _STATUS_CACHE[ck] = (time.monotonic(), org)
    out.update(connected=True, organization_name=org.get("name"), organization_id=org.get("id"),
               grant_user=org.get("grant_user"), grant_role=org.get("role"))
    return out


__all__ = ["map_role", "build_plan", "apply_plan", "preview", "sync", "status", "fetch_plan", "plan_summary", "is_test_name",
           "division_of", "cost_type_of", "JobTreadError", "JobTreadNotConfigured"]
