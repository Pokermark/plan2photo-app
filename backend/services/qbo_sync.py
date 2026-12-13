"""Phase 13 (v7.5.0): two-way, auto QuickBooks Online sync.

Decisions (Hobbs, Calhoun & Co): sync ALL (receipts/expenses, sub draws + retainage / vendor bills, approved
timesheets, customer invoices when a model exists, jobs/customers/vendors) - TWO-WAY - AUTO on approval - posted to
SPECIFIC QBO expense accounts chosen in Setup > Integrations > QuickBooks Online.

PULL  (QBO -> Contractor Ops): Chart of Accounts (cached on the connection for the mapping dropdowns), Vendors and
      Customers (external_accounts source='quickbooks'), and PAID status of linked Bills / Invoices (a sub draw whose
      QBO bill balance hits 0 is marked paid here).
PUSH  (Contractor Ops -> QBO):
      job        -> Customer (sub-customer / project under the client when the job has a client name)
      receipt    -> Purchase (company card / cash / check / other) or Bill (vendor account / reimbursable)
      sub_draw   -> Bill: gross to Subcontractors + NEGATIVE retainage line to Retainage Payable
      timesheet  -> TimeActivity (Employee + Customer/job, burdened cost rate)
      invoice    -> Invoice (Phase 15 customer progress billing: SENT / PAID draws; gross line + NEGATIVE retainage
                    withheld line, linked to the job's QBO customer; balance 0 in QBO marks the draw paid here)

DOUBLE-ENTRY GUARD: JobTread already posts its vendor bills to QBO. Any receipt imported from JobTread
(external_ref 'jobtread:*' or jobtread_document_id set) is ALWAYS skipped while skip_jobtread_bills is on (default)
and recorded as status 'skipped_jobtread'.

Idempotency: qbo_entity_links has one row per (company, local_type, local_id); a 'synced' row is never re-posted.
Auto-sync runs AFTER the approval commits, in its own session, and swallows every error (logged on the link), so a
QuickBooks hiccup can never fail or roll back an approval.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable, Optional

from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

from .. import models as m
from ..integrations import qbo_client as qc
from ..integrations.qbo_client import QboApi, QboAuthError, QboError, QboNotConfigured
from .csi import ALL_CSI_TITLES
from .operations import ConflictError, ValidationError, audit

log = logging.getLogger("contractor_ops.qbo")

MAPPING_KEYS = ("materials", "subcontractors", "equipment", "labor", "other_expense", "retainage_payable", "income",
                "checking", "credit_card", "petty_cash", "accounts_payable")
MAPPING_LABELS = {"materials": "Materials", "subcontractors": "Subcontractors", "equipment": "Equipment",
                  "labor": "Labor", "other_expense": "Other Expense", "retainage_payable": "Retainage Payable",
                  "income": "Income", "checking": "Checking", "credit_card": "Credit Card", "petty_cash": "Petty Cash",
                  "accounts_payable": "Accounts Payable"}
# receipt payment method -> (QBO entity, QBO PaymentType, payment account mapping key)
PAYMENT_ROUTE = {"company_card": ("Purchase", "CreditCard", "credit_card"), "cash": ("Purchase", "Cash", "petty_cash"),
                 "check": ("Purchase", "Check", "checking"), "other": ("Purchase", "Cash", "checking"),
                 "vendor_account": ("Bill", None, "accounts_payable"),
                 "personal_reimbursable": ("Bill", None, "accounts_payable")}
SOURCE = "quickbooks"
CENT = Decimal("0.01")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _money(v: Any) -> float:
    return float(Decimal(str(v or 0)).quantize(CENT))


def _usd(v: Any) -> str:
    return "$" + f"{_money(v):,.2f}"


def _iso(d: Optional[datetime]) -> Optional[str]:
    if d is None:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).isoformat()


HISTORICAL_DETAIL = ("Imported from JobTread - permanent duplicate guard: JobTread already posts this record to "
                     "QuickBooks, so Contractor Ops never pushes it (independent of the Skip JobTread bills setting)")


def is_jobtread_historical(session: Session, company_id: int, local_type: str, local_id: int) -> bool:
    """True for any record the JobTread import registered with block_qbo (bills, invoices, time, the unassigned job).
    These are NEVER pushed to QuickBooks - not by a manual sync, not by auto-sync on approval, not with the
    'Skip JobTread bills' setting turned off."""
    return session.scalar(select(m.ExternalRecord.id).where(
        m.ExternalRecord.company_id == company_id, m.ExternalRecord.local_type == local_type,
        m.ExternalRecord.local_id == int(local_id), m.ExternalRecord.block_qbo.is_(True)).limit(1)) is not None


def is_jobtread_receipt(r: m.Receipt) -> bool:
    return (r.external_ref or "").startswith("jobtread:") or r.jobtread_document_id is not None


# ----------------------------------------------------------------------------- connection helpers
def get_connection(session: Session, company_id: int) -> Optional[m.QboConnection]:
    return session.scalar(select(m.QboConnection).where(m.QboConnection.company_id == company_id))


def require_connection(session: Session, company_id: int) -> m.QboConnection:
    conn = get_connection(session, company_id)
    if conn is None:
        raise ConflictError("QuickBooks Online is not connected - tap Connect in Setup > Integrations first")
    return conn


def mappings(conn: Optional[m.QboConnection]) -> dict[str, str]:
    try:
        d = json.loads(conn.account_mappings_json or "{}") if conn else {}
    except ValueError:
        d = {}
    return {k: str(v) for k, v in d.items() if k in MAPPING_KEYS and v}


def accounts_cache(conn: Optional[m.QboConnection]) -> list[dict]:
    try:
        return json.loads(conn.accounts_cache_json or "[]") if conn else []
    except ValueError:
        return []


def api_for(session: Session, conn: m.QboConnection, cfg: Optional[qc.QboConfig] = None) -> QboApi:
    cfg = (cfg or qc.config()).require()

    def save(tok: dict) -> None:
        conn.access_token_enc = qc.encrypt_token(tok["access_token"])
        conn.refresh_token_enc = qc.encrypt_token(tok["refresh_token"])
        conn.token_expires_at = tok["expires_at"]
        session.flush()

    return QboApi(conn.realm_id, qc.decrypt_token(conn.access_token_enc), qc.decrypt_token(conn.refresh_token_enc),
                  conn.token_expires_at, conn.environment, cfg, on_tokens=save)


def _counts(session: Session, company_id: int) -> dict:
    rows = session.execute(select(m.QboEntityLink.status, func.count()).where(m.QboEntityLink.company_id == company_id)
                           .group_by(m.QboEntityLink.status)).all()
    out = {s: 0 for s in m.QBO_LINK_STATUSES}
    out.update({s: int(n) for s, n in rows})
    return out


def status(session: Session, company_id: int) -> dict:
    cfg = qc.config()
    conn = get_connection(session, company_id)
    st = "connected" if conn else ("ready" if cfg.configured else "not_configured")
    label = {"connected": f"Connected to {conn.company_name or 'QuickBooks'}" if conn else "",
             "ready": "Ready to Connect", "not_configured": "Not Configured"}[st]
    return {
        "configured": cfg.configured, "connected": conn is not None, "state": st, "label": label,
        "environment": conn.environment if conn else cfg.environment,
        "company_name": conn.company_name if conn else None, "realm_id": conn.realm_id if conn else None,
        "auto_sync": conn.auto_sync if conn else True, "skip_jobtread_bills": conn.skip_jobtread_bills if conn else True,
        "account_mappings": mappings(conn), "mapping_keys": [{"key": k, "label": MAPPING_LABELS[k]} for k in MAPPING_KEYS],
        "accounts": accounts_cache(conn), "last_synced_at": _iso(conn.last_synced_at) if conn else None,
        "last_error": conn.last_error if conn else None, "connected_by": conn.connected_by if conn else None,
        "counts": _counts(session, company_id),
        "error": None if cfg.configured else "QBO_CLIENT_ID and QBO_CLIENT_SECRET are not set on the server",
    }


def save_connection(session: Session, company_id: int, realm_id: str, tokens: dict, company_name: str,
                    environment: str, connected_by: str, channel: str = "web") -> m.QboConnection:
    conn = get_connection(session, company_id)
    if conn is None:
        conn = m.QboConnection(company_id=company_id, realm_id=str(realm_id), auto_sync=True, skip_jobtread_bills=True,
                               account_mappings_json="{}", accounts_cache_json="[]")
        session.add(conn)
    elif conn.realm_id != str(realm_id):          # a different QBO company: old mappings don't apply
        conn.account_mappings_json, conn.accounts_cache_json = "{}", "[]"
    conn.realm_id = str(realm_id)
    conn.company_name = (company_name or "")[:200]
    conn.environment = environment if environment in m.QBO_ENVIRONMENTS else "production"
    conn.access_token_enc = qc.encrypt_token(tokens["access_token"])
    conn.refresh_token_enc = qc.encrypt_token(tokens["refresh_token"])
    conn.token_expires_at = tokens["expires_at"]
    conn.connected_by = (connected_by or "")[:120]
    conn.last_error = None
    conn.updated_at = utcnow()
    session.flush()
    audit(session, company_id, "qbo.connect", "qbo_connection", conn.id, connected_by, channel,
          {"realm_id": conn.realm_id, "company_name": conn.company_name, "environment": conn.environment})
    return conn


def disconnect(session: Session, company_id: int, actor: str = "Office", channel: str = "web") -> dict:
    conn = require_connection(session, company_id)
    revoked = False
    try:
        tok = qc.decrypt_token(conn.refresh_token_enc) or qc.decrypt_token(conn.access_token_enc)
        revoked = qc.revoke(qc.config(), tok or "")
    except Exception as exc:                                  # noqa: BLE001 - disconnect must always work locally
        log.warning("QBO token revoke failed: %s", type(exc).__name__)
    realm = conn.realm_id
    session.delete(conn)
    session.flush()
    audit(session, company_id, "qbo.disconnect", "qbo_connection", None, actor, channel, {"realm_id": realm, "revoked": revoked})
    return {"disconnected": True, "revoked": revoked}


def update_settings(session: Session, company_id: int, auto_sync: Optional[bool] = None,
                    skip_jobtread_bills: Optional[bool] = None, account_mappings: Optional[dict] = None,
                    actor: str = "Office", channel: str = "web") -> dict:
    conn = require_connection(session, company_id)
    changes: dict[str, Any] = {}
    if auto_sync is not None:
        conn.auto_sync = bool(auto_sync)
        changes["auto_sync"] = conn.auto_sync
    if skip_jobtread_bills is not None:
        conn.skip_jobtread_bills = bool(skip_jobtread_bills)
        changes["skip_jobtread_bills"] = conn.skip_jobtread_bills
    if account_mappings is not None:
        bad = [k for k in account_mappings if k not in MAPPING_KEYS]
        if bad:
            raise ValidationError(f"Unknown account mapping(s): {', '.join(bad)}")
        known = {str(a["id"]) for a in accounts_cache(conn)}
        cur = mappings(conn)
        for k, v in account_mappings.items():
            if v in (None, ""):
                cur.pop(k, None)
                continue
            if known and str(v) not in known:
                raise ValidationError(f"{MAPPING_LABELS[k]}: QuickBooks account {v} is not in the pulled Chart of Accounts")
            cur[k] = str(v)
        conn.account_mappings_json = json.dumps(cur, sort_keys=True)
        changes["account_mappings"] = cur
    conn.updated_at = utcnow()
    session.flush()
    audit(session, company_id, "qbo.settings", "qbo_connection", conn.id, actor, channel, changes)
    return status(session, company_id)


# ----------------------------------------------------------------------------- links
def get_link(session: Session, company_id: int, local_type: str, local_id: int) -> Optional[m.QboEntityLink]:
    return session.scalar(select(m.QboEntityLink).where(
        m.QboEntityLink.company_id == company_id, m.QboEntityLink.local_type == local_type,
        m.QboEntityLink.local_id == int(local_id)))


def _set_link(session: Session, company_id: int, local_type: str, local_id: int, status_: str,
              qbo_entity_type: Optional[str] = None, qbo_obj: Optional[dict] = None, detail: Optional[str] = None,
              direction: str = "push") -> m.QboEntityLink:
    ln = get_link(session, company_id, local_type, local_id)
    if ln is None:
        ln = m.QboEntityLink(company_id=company_id, local_type=local_type, local_id=int(local_id))
        session.add(ln)
    ln.status, ln.direction = status_, direction
    ln.detail = str(detail)[:1000] if detail else None
    if qbo_entity_type:
        ln.qbo_entity_type = qbo_entity_type
    if qbo_obj:
        if qbo_obj.get("Id") is not None:
            ln.qbo_id = str(qbo_obj.get("Id"))
        if qbo_obj.get("SyncToken") is not None:
            ln.qbo_sync_token = str(qbo_obj.get("SyncToken"))
    ln.last_synced_at = utcnow()
    session.flush()
    return ln


def link_json(ln: m.QboEntityLink) -> dict:
    return {"id": ln.id, "local_type": ln.local_type, "local_id": ln.local_id, "qbo_entity_type": ln.qbo_entity_type,
            "qbo_id": ln.qbo_id, "direction": ln.direction, "status": ln.status, "detail": ln.detail,
            "last_synced_at": _iso(ln.last_synced_at)}


def logs(session: Session, company_id: int, limit: int = 100, status_: Optional[str] = None) -> list[dict]:
    qy = select(m.QboEntityLink).where(m.QboEntityLink.company_id == company_id)
    if status_:
        qy = qy.where(m.QboEntityLink.status == status_)
    qy = qy.order_by(m.QboEntityLink.last_synced_at.desc(), m.QboEntityLink.id.desc()).limit(max(1, min(limit, 500)))
    return [link_json(x) for x in session.scalars(qy)]


# ----------------------------------------------------------------------------- pull (QBO -> Contractor Ops)
def _account_row(a: dict) -> dict:
    return {"id": str(a.get("Id")), "name": a.get("FullyQualifiedName") or a.get("Name") or "",
            "type": a.get("AccountType") or "", "subtype": a.get("AccountSubType") or "",
            "classification": a.get("Classification") or ""}


def _upsert_external(session: Session, company_id: int, kind: str, qid: str, name: str, active: bool = True) -> m.ExternalAccount:
    row = session.scalar(select(m.ExternalAccount).where(
        m.ExternalAccount.company_id == company_id, m.ExternalAccount.source == SOURCE, m.ExternalAccount.external_id == str(qid)))
    if row is None:
        row = m.ExternalAccount(company_id=company_id, source=SOURCE, external_id=str(qid), account_type=kind, name=name[:200])
        session.add(row)
    else:
        row.name, row.account_type = name[:200], kind
    row.active, row.updated_at = bool(active), utcnow()
    session.flush()
    return row


def pull(session: Session, company_id: int, api: QboApi, conn: m.QboConnection) -> dict:
    accts = sorted((_account_row(a) for a in api.accounts()), key=lambda a: (a["type"], a["name"].lower()))
    conn.accounts_cache_json = json.dumps(accts)
    vendors = api.vendors()
    customers = api.customers()
    for v in vendors:
        _upsert_external(session, company_id, "vendor", v["Id"], v.get("DisplayName") or "", v.get("Active", True))
    for c in customers:
        _upsert_external(session, company_id, "customer", c["Id"], c.get("FullyQualifiedName") or c.get("DisplayName") or "",
                         c.get("Active", True))
    paid = pull_paid_statuses(session, company_id, api)
    session.flush()
    return {"accounts": len(accts), "vendors": len(vendors), "customers": len(customers), **paid}


def pull_paid_statuses(session: Session, company_id: int, api: QboApi) -> dict:
    """Two-way: QBO Bill / Invoice balance 0 -> paid here (sub draws move approved -> paid)."""
    from .contracts import set_draw_status
    out = {"bills_checked": 0, "invoices_checked": 0, "marked_paid": 0}
    links = list(session.scalars(select(m.QboEntityLink).where(
        m.QboEntityLink.company_id == company_id, m.QboEntityLink.status == "synced",
        m.QboEntityLink.qbo_entity_type.in_(("Bill", "Invoice")), m.QboEntityLink.qbo_id.is_not(None))))
    for etype, fetch, key in (("Bill", api.bills_by_ids, "bills_checked"), ("Invoice", api.invoices_by_ids, "invoices_checked")):
        group = {ln.qbo_id: ln for ln in links if ln.qbo_entity_type == etype}
        if not group:
            continue
        rows = fetch(list(group))
        out[key] += len(rows)
        for row in rows:
            ln = group.get(str(row.get("Id")))
            if ln is None:
                continue
            if row.get("SyncToken") is not None:
                ln.qbo_sync_token = str(row.get("SyncToken"))
            if Decimal(str(row.get("Balance", 1))) != 0:
                continue
            if ln.local_type == "sub_draw":
                d = session.get(m.SubcontractorDraw, ln.local_id)
                if d is not None and d.status == "approved":
                    set_draw_status(session, company_id, d.id, "paid", "QuickBooks Online", "Paid in QuickBooks Online", "api")
                    out["marked_paid"] += 1
            if ln.local_type == "invoice":
                inv = session.get(m.CustomerInvoice, ln.local_id)
                if inv is not None and inv.status == "sent":
                    inv.status = "paid"
                    inv.paid_date = inv.paid_date or utcnow().date()
                    audit(session, company_id, "invoice.paid", "customer_invoice", inv.id, "QuickBooks Online", "api",
                          {"qbo_id": ln.qbo_id})
                    out["marked_paid"] += 1
            if not (ln.detail or "").startswith("Paid in QuickBooks"):
                ln.detail = "Paid in QuickBooks Online"
                ln.direction = "pull"
                ln.last_synced_at = utcnow()
    session.flush()
    return out


# ----------------------------------------------------------------------------- push (Contractor Ops -> QBO)
class Ctx:
    """Per-run lookups so one sync doesn't re-query QBO for every line."""

    def __init__(self, api: QboApi):
        self.api = api
        self._vendors: Optional[dict[str, dict]] = None
        self._customers: Optional[list[dict]] = None
        self._employees: Optional[dict[str, dict]] = None

    def vendors(self) -> dict[str, dict]:
        if self._vendors is None:
            self._vendors = {(v.get("DisplayName") or "").strip().lower(): v for v in self.api.vendors()}
        return self._vendors

    def customers(self) -> list[dict]:
        if self._customers is None:
            self._customers = list(self.api.customers())
        return self._customers

    def service_item(self) -> Optional[str]:
        """QBO Item for progress-billing lines: 'Services' (QBO's default) or the first Service item; None = QBO default."""
        if not hasattr(self, "_item"):
            self._item = None
            try:
                items = [i for i in self.api.query("select * from Item") if i.get("Active", True)]
                hit = next((i for i in items if (i.get("Name") or "").strip().lower() == "services"), None) or                     next((i for i in items if i.get("Type") == "Service"), None)
                self._item = str(hit["Id"]) if hit else None
            except QboAuthError:
                raise
            except Exception:                                     # noqa: BLE001 - fall back to QBO's default item
                self._item = None
        return self._item

    def employees(self) -> dict[str, dict]:
        if self._employees is None:
            self._employees = {(e.get("DisplayName") or "").strip().lower(): e for e in self.api.employees()}
        return self._employees


class MissingMapping(Exception):
    pass


def _acct(maps: dict, key: str, *fallbacks: str) -> dict:
    for k in (key, *fallbacks):
        if maps.get(k):
            return {"value": maps[k]}
    raise MissingMapping(f"Map the QuickBooks '{MAPPING_LABELS[key]}' account in Setup > Integrations > QuickBooks Online")


def ensure_vendor(session: Session, company_id: int, ctx: Ctx, name: str) -> str:
    name = (name or "Unknown vendor").strip()[:100]
    hit = ctx.vendors().get(name.lower())
    if hit is None:
        hit = ctx.api.create_vendor({"DisplayName": name})
        ctx.vendors()[name.lower()] = hit
    ext = _upsert_external(session, company_id, "vendor", hit["Id"], hit.get("DisplayName") or name)
    _set_link(session, company_id, "vendor", ext.id, "synced", "Vendor", hit)
    return str(hit["Id"])


def job_display_name(job: m.Job) -> str:
    return f"{job.job_number} {job.name}".strip()[:100]


def ensure_customer(session: Session, company_id: int, ctx: Ctx, job: m.Job) -> str:
    ln = get_link(session, company_id, "job", job.id)
    if ln is not None and ln.status == "synced" and ln.qbo_id:
        return ln.qbo_id
    cands = {job.name.strip().lower(), job_display_name(job).lower()}
    custs = ctx.customers()
    hit = next((c for c in custs if (c.get("DisplayName") or "").strip().lower() in cands), None)
    if hit is None and job.job_number:                    # e.g. JobTread's own QBO sync already made the project
        hit = next((c for c in custs if c.get("Job") and job.job_number in (c.get("DisplayName") or "")), None)
    if hit is None:
        body: dict[str, Any] = {"DisplayName": job_display_name(job)}
        client = (job.client_name or "").strip()[:100]
        if client and client.lower() not in cands:
            parent = next((c for c in custs if (c.get("DisplayName") or "").strip().lower() == client.lower()), None)
            if parent is None:
                parent = ctx.api.create_customer({"DisplayName": client, "CompanyName": client})
                custs.append(parent)
                _upsert_external(session, company_id, "customer", parent["Id"], client)
            body.update({"Job": True, "ParentRef": {"value": str(parent["Id"])}, "BillWithParent": True})
        hit = ctx.api.create_customer(body)
        custs.append(hit)
    _upsert_external(session, company_id, "customer", hit["Id"], hit.get("FullyQualifiedName") or hit.get("DisplayName") or "")
    _set_link(session, company_id, "job", job.id, "synced", "Customer", hit)
    return str(hit["Id"])


def ensure_employee(ctx: Ctx, name: str) -> str:
    name = (name or "Crew member").strip()[:100]
    hit = ctx.employees().get(name.lower())
    if hit is None:
        parts = name.split()
        body = {"DisplayName": name, "GivenName": parts[0][:100] if parts else name}
        if len(parts) > 1:
            body["FamilyName"] = " ".join(parts[1:])[:100]
        hit = ctx.api.create_employee(body)
        ctx.employees()[name.lower()] = hit
    return str(hit["Id"])


def _memo(prefix: str, local_id: int, text: str = "") -> str:
    return f"Contractor Ops {prefix} #{local_id}" + (f" - {text}" if text else "")


def build_receipt_txn(r: m.Receipt, maps: dict, vendor_id: str, customer_id: str) -> tuple[str, dict]:
    entity, ptype, pay_key = PAYMENT_ROUTE.get(r.payment_method, PAYMENT_ROUTE["other"])
    csi = f"{r.csi_code} {ALL_CSI_TITLES.get(r.csi_code, '')}".strip()
    line = {"Amount": _money(r.amount), "DetailType": "AccountBasedExpenseLineDetail",
            "Description": (f"{csi} - {r.description}" if r.description else csi)[:4000],
            "AccountBasedExpenseLineDetail": {"AccountRef": _acct(maps, "materials", "other_expense"),
                                              "CustomerRef": {"value": customer_id}, "BillableStatus": "NotBillable"}}
    memo = _memo("receipt", r.id, f"submitted by {r.submitted_by}" if r.submitted_by else "")
    if entity == "Purchase":
        return "Purchase", {"PaymentType": ptype, "AccountRef": _acct(maps, pay_key), "TxnDate": r.receipt_date.isoformat(),
                            "EntityRef": {"value": vendor_id, "type": "Vendor"}, "PrivateNote": memo[:4000], "Line": [line]}
    body = {"VendorRef": {"value": vendor_id}, "TxnDate": r.receipt_date.isoformat(), "PrivateNote": memo[:4000], "Line": [line]}
    if maps.get("accounts_payable"):
        body["APAccountRef"] = {"value": maps["accounts_payable"]}
    return "Bill", body


def build_draw_bill(d: m.SubcontractorDraw, job: m.Job, maps: dict, vendor_id: str, customer_id: str) -> dict:
    csi = f"{d.csi_code} {ALL_CSI_TITLES.get(d.csi_code, '')}".strip()
    lines = [{"Amount": _money(d.gross_amount), "DetailType": "AccountBasedExpenseLineDetail",
              "Description": f"Pay app #{d.draw_number} gross - {csi}"[:4000],
              "AccountBasedExpenseLineDetail": {"AccountRef": _acct(maps, "subcontractors"),
                                                "CustomerRef": {"value": customer_id}, "BillableStatus": "NotBillable"}}]
    if Decimal(str(d.retainage_held or 0)) > 0:
        lines.append({"Amount": -_money(d.retainage_held), "DetailType": "AccountBasedExpenseLineDetail",
                      "Description": f"Retainage held - pay app #{d.draw_number}",
                      "AccountBasedExpenseLineDetail": {"AccountRef": _acct(maps, "retainage_payable"),
                                                        "CustomerRef": {"value": customer_id}, "BillableStatus": "NotBillable"}})
    body = {"VendorRef": {"value": vendor_id}, "TxnDate": d.invoice_date.isoformat(),
            "DocNumber": f"{job.job_number}-{d.csi_code}-D{d.draw_number}"[:21], "Line": lines,
            "PrivateNote": _memo("sub draw", d.id, "net payable " + _usd(d.net_payable))[:4000]}
    if maps.get("accounts_payable"):
        body["APAccountRef"] = {"value": maps["accounts_payable"]}
    return body


def build_time_activity(t: m.TimesheetEntry, employee_id: str, customer_id: str) -> dict:
    hours = Decimal(str(t.regular_hours or 0)) + Decimal(str(t.overtime_hours or 0))
    whole = int(hours)
    minutes = int(((hours - whole) * 60).quantize(Decimal("1")))
    csi = f"{t.csi_code} {ALL_CSI_TITLES.get(t.csi_code, '')}".strip()
    body = {"NameOf": "Employee", "EmployeeRef": {"value": employee_id}, "CustomerRef": {"value": customer_id},
            "TxnDate": t.work_date.isoformat(), "Hours": whole, "Minutes": minutes, "BillableStatus": "NotBillable",
            "Description": (f"{csi} - Reg {float(t.regular_hours):g}h / OT {float(t.overtime_hours):g}h - labor "
                            + _usd(t.labor_cost) + " - " + _memo("timesheet", t.id))[:4000]}
    if hours > 0:
        body["CostRate"] = _money(Decimal(str(t.labor_cost or 0)) / hours)
    return body


def build_customer_invoice(inv: m.CustomerInvoice, job: m.Job, customer_id: str, item_id: Optional[str]) -> dict:
    """Progress billing draw -> QBO Invoice: gross work billed + NEGATIVE retainage-withheld line (total = net due)."""
    def line(amount: float, desc: str) -> dict:
        det: dict[str, Any] = {"Qty": 1, "UnitPrice": amount}
        if item_id:
            det["ItemRef"] = {"value": item_id}
        return {"Amount": amount, "DetailType": "SalesItemLineDetail", "Description": desc[:4000], "SalesItemLineDetail": det}
    period = ""
    if inv.period_start or inv.period_end:
        period = f" ({inv.period_start.isoformat() if inv.period_start else ''} to {inv.period_end.isoformat() if inv.period_end else ''})"
    lines = [line(_money(inv.gross_amount), f"Draw #{inv.draw_number}{period} - {inv.description or 'Work completed this period'}")]
    if Decimal(str(inv.retainage_amount or 0)) > 0:
        lines.append(line(-_money(inv.retainage_amount), f"Less retainage withheld ({float(inv.retainage_pct or 0):g}%) - draw #{inv.draw_number}"))
    body: dict[str, Any] = {"CustomerRef": {"value": customer_id}, "Line": lines,
                            "DocNumber": (inv.invoice_number or f"{job.job_number}-{inv.draw_number:02d}")[:21],
                            "PrivateNote": _memo("customer invoice", inv.id, "net due " + _usd(inv.net_amount))[:4000]}
    if inv.issued_date:
        body["TxnDate"] = inv.issued_date.isoformat()
    if inv.due_date:
        body["DueDate"] = inv.due_date.isoformat()
    return body


def _item_label(local_type: str, obj: Any) -> tuple[str, float]:
    if local_type == "invoice":
        return f"Invoice {obj.invoice_number} (draw #{obj.draw_number})", _money(obj.net_amount)
    if local_type == "receipt":
        return f"{obj.vendor} - {obj.receipt_date.isoformat()}", _money(obj.amount)
    if local_type == "sub_draw":
        return f"{obj.subcontract.subcontractor_name if obj.subcontract else 'Sub'} pay app #{obj.draw_number}", _money(obj.gross_amount)
    if local_type == "timesheet":
        return f"{obj.employee.name if obj.employee else 'Crew'} - {obj.work_date.isoformat()}", _money(obj.labor_cost)
    if local_type == "job":
        return f"{obj.job_number} {obj.name}", _money(obj.total_contract_amount)
    return str(getattr(obj, "id", "")), 0.0


ENTITY_FOR = {"receipt": None, "sub_draw": "Bill", "timesheet": "TimeActivity", "job": "Customer", "invoice": "Invoice"}


def candidates(session: Session, company_id: int) -> list[tuple[str, Any]]:
    """Everything that should exist in QBO: active/completed jobs, approved receipts, approved/paid draws, approved time."""
    out: list[tuple[str, Any]] = []
    out += [("job", j) for j in session.scalars(select(m.Job).where(m.Job.company_id == company_id,
                                                                      m.Job.status.in_(("active", "completed"))).order_by(m.Job.id))]
    out += [("receipt", r) for r in session.scalars(select(m.Receipt).where(
        m.Receipt.company_id == company_id, m.Receipt.status == "approved").order_by(m.Receipt.id))]
    out += [("sub_draw", d) for d in session.scalars(select(m.SubcontractorDraw).where(
        m.SubcontractorDraw.company_id == company_id, m.SubcontractorDraw.status.in_(("approved", "paid"))).order_by(m.SubcontractorDraw.id))]
    out += [("timesheet", t) for t in session.scalars(select(m.TimesheetEntry).where(
        m.TimesheetEntry.company_id == company_id, m.TimesheetEntry.status == "approved").order_by(m.TimesheetEntry.id))]
    out += [("invoice", i) for i in session.scalars(select(m.CustomerInvoice).where(
        m.CustomerInvoice.company_id == company_id, m.CustomerInvoice.status.in_(("sent", "paid"))).order_by(m.CustomerInvoice.id))]
    return out


def _check_maps(maps: dict, local_type: str, obj: Any) -> None:
    if local_type == "receipt":
        _acct(maps, "materials", "other_expense")
        _acct(maps, PAYMENT_ROUTE.get(obj.payment_method, PAYMENT_ROUTE["other"])[2])
    elif local_type == "sub_draw":
        _acct(maps, "subcontractors")
        if Decimal(str(obj.retainage_held or 0)) > 0:
            _acct(maps, "retainage_payable")


def plan_action(session: Session, company_id: int, conn: Optional[m.QboConnection], local_type: str, obj: Any) -> dict:
    label, amount = _item_label(local_type, obj)
    skip = conn.skip_jobtread_bills if conn else True
    ln = get_link(session, company_id, local_type, obj.id)
    entity = ENTITY_FOR.get(local_type) or (PAYMENT_ROUTE.get(obj.payment_method, PAYMENT_ROUTE["other"])[0]
                                            if local_type == "receipt" else None)
    item = {"local_type": local_type, "local_id": obj.id, "label": label, "amount": amount, "qbo_entity_type": entity,
            "action": "create", "detail": None}
    if is_jobtread_historical(session, company_id, local_type, obj.id):
        item.update(action="skipped_jobtread", detail=HISTORICAL_DETAIL)
    elif local_type == "receipt" and skip and is_jobtread_receipt(obj):
        item.update(action="skipped_jobtread", detail="Imported from JobTread - JobTread already posts it to QuickBooks")
    elif ln is not None and ln.status == "synced":
        item.update(action="already_synced", detail=f"QBO {ln.qbo_entity_type} {ln.qbo_id}")
    elif ln is not None and ln.status == "error":
        item.update(action="retry", detail=ln.detail)
    if item["action"] in ("create", "retry"):
        try:
            _check_maps(mappings(conn), local_type, obj)
        except MissingMapping as exc:
            item.update(action="missing_mapping", detail=str(exc))
    return item


def preview(session: Session, company_id: int) -> dict:
    conn = get_connection(session, company_id)
    items = [plan_action(session, company_id, conn, t, o) for t, o in candidates(session, company_id)]
    counts: dict[str, int] = {}
    for it in items:
        counts[it["action"]] = counts.get(it["action"], 0) + 1
    return {"preview": True, "connected": conn is not None, "skip_jobtread_bills": conn.skip_jobtread_bills if conn else True,
            "auto_sync": conn.auto_sync if conn else True, "counts": counts, "total": len(items), "items": items[:500]}


def push_one(session: Session, company_id: int, conn: m.QboConnection, ctx: Ctx, local_type: str, obj: Any) -> m.QboEntityLink:
    """Push ONE record. Never raises for QBO/API problems (except a dead connection): the outcome is stored on its
    qbo_entity_links row."""
    if is_jobtread_historical(session, company_id, local_type, obj.id):
        ln = get_link(session, company_id, local_type, obj.id)
        if ln is not None and ln.status == "synced":
            return ln                                             # already in QBO before the import - leave it
        return _set_link(session, company_id, local_type, obj.id, "skipped_jobtread", None, None, HISTORICAL_DETAIL)
    if local_type == "receipt" and conn.skip_jobtread_bills and is_jobtread_receipt(obj):
        return _set_link(session, company_id, "receipt", obj.id, "skipped_jobtread", None, None,
                         "Imported from JobTread - JobTread already posts it to QuickBooks (double-entry guard)")
    ln = get_link(session, company_id, local_type, obj.id)
    if ln is not None and ln.status == "synced":
        return ln
    maps = mappings(conn)
    entity = ENTITY_FOR.get(local_type)
    try:
        _check_maps(maps, local_type, obj)                         # fail fast before creating anything in QBO
        if local_type == "job":
            ensure_customer(session, company_id, ctx, obj)
            return get_link(session, company_id, "job", obj.id)
        if local_type == "receipt":
            cust = ensure_customer(session, company_id, ctx, obj.job)
            vname = obj.vendor if obj.payment_method != "personal_reimbursable" else f"{obj.submitted_by or 'Employee'} (Reimbursable)"
            vendor = ensure_vendor(session, company_id, ctx, vname)
            entity, body = build_receipt_txn(obj, maps, vendor, cust)
            res = ctx.api.create(entity, body)
        elif local_type == "sub_draw":
            sub = obj.subcontract
            job = session.get(m.Job, obj.job_id)
            cust = ensure_customer(session, company_id, ctx, job)
            vendor = ensure_vendor(session, company_id, ctx, sub.subcontractor_name if sub else "Subcontractor")
            res = ctx.api.create_bill(build_draw_bill(obj, job, maps, vendor, cust))
        elif local_type == "timesheet":
            cust = ensure_customer(session, company_id, ctx, obj.job)
            emp = ensure_employee(ctx, obj.employee.name if obj.employee else "Crew member")
            res = ctx.api.create_time_activity(build_time_activity(obj, emp, cust))
        elif local_type == "invoice":
            job = session.get(m.Job, obj.job_id)
            cust = ensure_customer(session, company_id, ctx, job)
            res = ctx.api.create_invoice(build_customer_invoice(obj, job, cust, ctx.service_item()))
            obj.qbo_invoice_id = str(res.get("Id")) if res.get("Id") is not None else None
        else:
            raise ValidationError(f"Unsupported QuickBooks sync type: {local_type}")
        return _set_link(session, company_id, local_type, obj.id, "synced", entity, res, f"Created QBO {entity} {res.get('Id')}")
    except QboAuthError:
        raise                                                     # the whole connection is broken - stop the run
    except (QboError, MissingMapping, ValidationError) as exc:
        return _set_link(session, company_id, local_type, obj.id, "error", entity, None, str(exc))
    except Exception as exc:                                      # noqa: BLE001 - never let one record break a run
        log.exception("QBO push failed for %s %s", local_type, obj.id)
        return _set_link(session, company_id, local_type, obj.id, "error", entity, None, f"Unexpected error: {type(exc).__name__}")


def sync(session: Session, company_id: int, actor: str = "QuickBooks sync", channel: str = "web",
         api: Optional[QboApi] = None) -> dict:
    conn = require_connection(session, company_id)
    api = api or api_for(session, conn)
    try:
        pulled = pull(session, company_id, api, conn)
        ctx = Ctx(api)
        results = []
        for local_type, obj in candidates(session, company_id):
            before = get_link(session, company_id, local_type, obj.id)
            was_synced = before is not None and before.status == "synced"
            ln = push_one(session, company_id, conn, ctx, local_type, obj)
            results.append({**link_json(ln), "label": _item_label(local_type, obj)[0],
                            "result": "already_synced" if was_synced else ln.status})
    except QboAuthError as exc:
        conn.last_error = str(exc)
        session.flush()
        raise
    counts: dict[str, int] = {}
    for r in results:
        counts[r["result"]] = counts.get(r["result"], 0) + 1
    errs = [r for r in results if r["result"] == "error"]
    conn.last_synced_at = utcnow()
    conn.last_error = errs[0]["detail"] if errs else None
    session.flush()
    summary = {"pulled": pulled, "counts": counts}
    audit(session, company_id, "qbo.sync", "qbo_connection", conn.id, actor, channel, summary)
    return {"synced": True, **summary, "items": [r for r in results if r["result"] != "already_synced"][:500]}


# ----------------------------------------------------------------------------- auto-sync on approval (fail-open)
_PENDING_KEY = "qbo_auto_sync_pending"


def auto_sync_inline() -> bool:
    return (os.environ.get("QBO_AUTO_SYNC_INLINE") or "").strip().lower() in ("1", "true", "yes", "on")


def queue_auto_sync(session: Session, company_id: int, local_type: str, local_id: int) -> None:
    """Called by the approval services. Remembers the record; the push happens only AFTER the approval commits."""
    try:
        on = session.scalar(select(m.QboConnection.auto_sync).where(m.QboConnection.company_id == company_id))
        if not on:
            return
        session.info.setdefault(_PENDING_KEY, set()).add((int(company_id), local_type, int(local_id)))
    except Exception as exc:                                      # noqa: BLE001 - never break an approval
        log.warning("QBO auto-sync could not be queued: %s", type(exc).__name__)


def _detach(session: Session) -> set:
    return session.info.pop(_PENDING_KEY, None) or set()


def _after_rollback(session: Session, previous_transaction=None) -> None:
    if previous_transaction is not None and getattr(previous_transaction, "nested", False):
        return                                                    # a SAVEPOINT rollback keeps the outer approval
    _detach(session)


def _after_commit(session: Session) -> None:
    items = _detach(session)
    if not items:
        return
    if auto_sync_inline():
        run_auto_sync(items)
    else:
        threading.Thread(target=run_auto_sync, args=(items,), name="qbo-auto-sync", daemon=True).start()


# Registered once on the Session CLASS (never per instance - mutating listeners during dispatch is unsafe);
# they do nothing unless queue_auto_sync stashed records in session.info.
event.listen(Session, "after_commit", _after_commit)
event.listen(Session, "after_soft_rollback", _after_rollback)


_LOADERS: dict[str, Callable[[Session, int], Any]] = {
    "receipt": lambda s, i: s.get(m.Receipt, i), "timesheet": lambda s, i: s.get(m.TimesheetEntry, i),
    "sub_draw": lambda s, i: s.get(m.SubcontractorDraw, i), "job": lambda s, i: s.get(m.Job, i),
    "invoice": lambda s, i: s.get(m.CustomerInvoice, i)}


def run_auto_sync(items, session_factory=None) -> list[dict]:
    """Push the just-approved records in a fresh session. Swallows EVERYTHING (logged on the link / connection)."""
    out: list[dict] = []
    try:
        if session_factory is None:
            from ..database import SessionLocal as session_factory   # noqa: N813
        with session_factory() as s:
            by_company: dict[int, list] = {}
            for cid, lt, lid in sorted(items):
                by_company.setdefault(cid, []).append((lt, lid))
            for cid, recs in by_company.items():
                conn = get_connection(s, cid)
                if conn is None or not conn.auto_sync:
                    continue
                try:
                    ctx = Ctx(api_for(s, conn))
                    for lt, lid in recs:
                        obj = _LOADERS[lt](s, lid)
                        if obj is None or obj.company_id != cid:
                            continue
                        out.append(link_json(push_one(s, cid, conn, ctx, lt, obj)))
                    conn.last_synced_at = utcnow()
                    s.commit()
                except Exception as exc:                          # noqa: BLE001 - auth / network / config: log, move on
                    s.rollback()
                    msg = str(exc) if isinstance(exc, QboError) else f"Auto-sync failed: {type(exc).__name__}"
                    conn = get_connection(s, cid)
                    if conn is not None:
                        conn.last_error = msg[:1000]
                    for lt, lid in recs:
                        ln = get_link(s, cid, lt, lid)
                        if ln is None or ln.status != "synced":
                            out.append(link_json(_set_link(s, cid, lt, lid, "error", None, None, msg)))
                    s.commit()
    except Exception as exc:                                      # noqa: BLE001
        log.warning("QBO auto-sync crashed: %s", type(exc).__name__)
    return out


__all__ = ["status", "save_connection", "disconnect", "update_settings", "pull", "pull_paid_statuses", "preview", "sync",
           "push_one", "is_jobtread_historical", "queue_auto_sync", "run_auto_sync", "logs", "is_jobtread_receipt", "MAPPING_KEYS", "api_for"]
