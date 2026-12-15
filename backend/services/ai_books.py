"""Phase 34 (v8.18.0): Ask AI for the bookkeeper - receipt / bill reader with a review list, reports on request,
AP lookups and draft-only accounting actions.

Rules (same as the rest of Ask AI - the model is never trusted):
- Every tool re-checks the login's real permissions (Security Group rights are already folded into them: Save, Void,
  Print checks, Print reports). Reports go through reports.check(), so window access, GL source security and the Print
  right are the same as the Reports menu.
- The reader only fills a review list (AiDocument rows). Nothing becomes a receipt or AP bill until a person approves
  the row in the app (POST /v1/ai/documents/post). Payments, checks and journal entries are drafted as pending actions
  and only run when the same person taps Confirm.
- Every AI action (each tool call, each document read / edit / post / discard, each proposal / confirm / cancel) is
  written to the audit log with channel "ai".
- The reader uses Grok (the only AI provider since v8.26.1). With no key it says so plainly and saves
  nothing.
"""
from __future__ import annotations

import base64
import difflib
import email
import email.policy
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from ..auth import Principal
from . import ai_assistant as ai
from . import operations as ops
from .csi import classify_text

MAX_FILES = 10
MAX_BYTES = 15 * 1024 * 1024
LOW = 0.7                      # a field the AI is less sure of than this is flagged for review
READER_ORDER = ("grok",)   # v8.26.1: Grok is the only AI provider; it gets PDF text when it can
COST_TYPES = ("material", "labor", "equipment", "subcontract", "other")
CT_KEY = {"material": "direct_material", "labor": "direct_labor", "equipment": "direct_equipment",
          "subcontract": "direct_subcontract", "other": "direct_other"}
NO_KEY = ("The receipt reader needs the Grok AI key. In Railway open contractor-ops-app > Variables and add XAI_API_KEY (Grok). "
          "Nothing was saved. You can still enter receipts by hand "
          "or use Scan Receipt on the Receipts tab.")


def _d(v: Any) -> Optional[Decimal]:
    if v in (None, ""):
        return None
    try:
        return Decimal(str(v).replace(",", "").replace("$", "").strip()).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None


def _f(v: Optional[Decimal]) -> Optional[float]:
    return float(v) if v is not None else None


def _iso(v: Any) -> Optional[str]:
    try:
        return date.fromisoformat(str(v)[:10]).isoformat() if v else None
    except ValueError:
        return None


def _key(s: Any) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", str(s or "").lower()).split())


def _usd(v) -> str:
    return "$" + format(float(v), ",.2f")


def actor(p: Principal) -> str:
    return f"{p.display_name or p.role} via Ask AI"[:120]


# ============================================================================= reading documents
EXTRACT_PROMPT = (
    "You read purchase receipts and vendor bills / invoices for a construction company. Reply with ONLY one JSON object, "
    "no commentary, with these keys: document_type (\"receipt\" if it was paid at purchase, \"bill\" if it is an invoice "
    "to be paid later, \"other\" if it is neither), vendor (the seller's business name), vendor_address, date (YYYY-MM-DD), "
    "due_date (YYYY-MM-DD or null), invoice_number (invoice / receipt / transaction number or null), po_or_job (any job "
    "name, job number, PO, ship-to or project written on it, or null), line_items (array of {description, quantity, "
    "unit_price, amount}), subtotal, tax, total (the final amount, numbers only), payment (\"card\", \"cash\", \"check\", "
    "\"on_account\" or \"unknown\"), confidence (object with numbers 0 to 1 for vendor, date, invoice_number, total, "
    "line_items). Copy numbers exactly as printed; use null when something is not on the document - never guess."
)


def reader_provider(requested: Optional[str]) -> Optional[str]:
    if requested in ai.PROVIDERS and ai.provider_key(requested):
        return requested
    for pid in READER_ORDER:
        if ai.provider_key(pid):
            return pid
    return None


def _pdf_first_page_png(data: bytes) -> bytes:
    """First page of a PDF as a PNG (poppler's pdftoppm), or b'' when that isn't possible."""
    exe = shutil.which("pdftoppm")
    if not exe:
        return b""
    with tempfile.TemporaryDirectory() as d:
        src = os.path.join(d, "doc.pdf")
        with open(src, "wb") as fh:
            fh.write(data)
        try:
            out = subprocess.run([exe, "-png", "-r", "110", "-f", "1", "-l", "1", "-scale-to", "2200", src, os.path.join(d, "page")],
                                 capture_output=True, timeout=60)
        except (subprocess.SubprocessError, OSError):
            return b""
        import glob
        pages = sorted(glob.glob(os.path.join(d, "page*.png")))
        if out.returncode != 0 or not pages:
            return b""
        with open(pages[0], "rb") as fh:
            return fh.read()


def _pdf_text(data: bytes) -> str:
    """Text layer of a PDF via poppler's pdftotext when the server has it ('' when it doesn't or the PDF is a scan)."""
    exe = shutil.which("pdftotext")
    if not exe:
        return ""
    with tempfile.NamedTemporaryFile(suffix=".pdf") as fh:
        fh.write(data)
        fh.flush()
        try:
            out = subprocess.run([exe, "-layout", fh.name, "-"], capture_output=True, timeout=30)
        except (subprocess.SubprocessError, OSError):
            return ""
    return out.stdout.decode("utf-8", "replace")[:20000] if out.returncode == 0 else ""


def _content_parts(pid: str, mime: str, data: bytes, text: str) -> list:
    """Provider-specific message content for one document (image, PDF or plain text)."""
    fmt = ai.PROVIDERS[pid]["format"]
    b64 = base64.b64encode(data).decode() if data else ""
    if text:
        return [{"type": "text", "text": "Document text:\n" + text[:20000]}, {"type": "text", "text": EXTRACT_PROMPT}]
    if mime == "application/pdf":
        pdf_text = _pdf_text(data)
        if not pdf_text.strip():
            png = _pdf_first_page_png(data)                  # v8.26.1: a scanned PDF - Grok reads the page as a picture
            if not png:
                raise ai.AIError(f"{ai.PROVIDERS[pid]['label']} can't read this PDF here (no text layer). Upload a photo or screenshot of the page.", 422)
            return [{"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}},
                    {"type": "text", "text": EXTRACT_PROMPT}]
        return [{"type": "text", "text": "Document text:\n" + pdf_text}, {"type": "text", "text": EXTRACT_PROMPT}]
    return [{"type": "image_url", "image_url": {"url": "data:" + mime + ";base64," + b64}}, {"type": "text", "text": EXTRACT_PROMPT}]


def extract(pid: str, mime: str, data: bytes, text: str = "") -> dict:
    """Ask the provider to read one document. Uses ai_assistant._http_post (the module's only network call)."""
    cfg = ai.PROVIDERS[pid]
    parts = _content_parts(pid, mime, data, text)
    r = ai._http_post(cfg["url"], {"Authorization": f"Bearer {ai.provider_key(pid)}"},
                      {"model": ai.provider_model(pid), "temperature": 0,
                       "messages": [{"role": "user", "content": parts}]})
    try:
        raw = r["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        raise ai.AIError("The AI provider sent an unexpected reply")
    mt = re.search(r"\{.*\}", raw, re.S)
    if not mt:
        raise ai.AIError("The AI could not read this document (no data came back). Try a clearer photo.", 422)
    try:
        out = json.loads(mt.group(0))
    except ValueError:
        raise ai.AIError("The AI sent back data that could not be read. Try again or use a clearer photo.", 422)
    if not isinstance(out, dict):
        raise ai.AIError("The AI sent back data that could not be read.", 422)
    return out


def _sniff(name: str, mime: str, data: bytes) -> str:
    n = (name or "").lower()
    mime = (mime or "").split(";")[0].strip().lower()
    if data[:4] == b"%PDF" or n.endswith(".pdf"):
        return "application/pdf"
    if n.endswith(".eml") or mime == "message/rfc822":
        return "message/rfc822"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:12] in (b"ftypheic", b"ftypheix", b"ftypmif1"):
        return "image/heic"
    if mime.startswith("image/") or mime == "application/pdf":
        return mime
    return mime or "application/octet-stream"


def expand_email(name: str, data: bytes) -> list[dict]:
    """A forwarded email saved as .eml: each image / PDF attachment becomes a document; with none, the body text does."""
    msg = email.message_from_bytes(data, policy=email.policy.default)
    subject = str(msg.get("subject") or "")[:300]
    docs = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        fn = part.get_filename() or ""
        ct = part.get_content_type()
        if part.get_content_disposition() in ("attachment", "inline") and (ct.startswith("image/") or ct == "application/pdf"
                                                                         or fn.lower().endswith(".pdf")):
            payload = part.get_payload(decode=True) or b""
            if payload:
                docs.append({"name": fn or f"{name}-attachment", "mime": _sniff(fn, ct, payload), "data": payload,
                             "source": "email", "subject": subject, "text": ""})
    if not docs:
        body = msg.get_body(preferencelist=("plain", "html"))
        text = body.get_content() if body is not None else ""
        if body is not None and body.get_content_type() == "text/html":
            text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"[ \t]+", " ", text or "").strip()
        if text:
            docs.append({"name": name, "mime": "text/plain", "data": data, "source": "email", "subject": subject,
                         "text": f"Email subject: {subject}\n{text}"})
    return docs


# ============================================================================= suggestions + flags
def _vendors(db: Session, cid: int) -> list[m.Vendor]:
    return list(db.scalars(select(m.Vendor).where(m.Vendor.company_id == cid, m.Vendor.active.is_(True))))


def match_vendor(db: Session, cid: int, raw: str) -> dict:
    k = _key(raw)
    if not k:
        return {"vendor": "", "vendor_id": None, "vendor_match": "none"}
    vs = _vendors(db, cid)
    for v in vs:
        if _key(v.name) == k:
            return {"vendor": v.name, "vendor_id": v.id, "vendor_match": "exact"}
    best, score = None, 0.0
    for v in vs:
        vk = _key(v.name)
        s = difflib.SequenceMatcher(None, k, vk).ratio()
        if vk and (k.startswith(vk + " ") or vk.startswith(k + " ")):
            s = max(s, 0.9)
        if s > score:
            best, score = v, s
    if best is not None and score >= 0.82:
        return {"vendor": best.name, "vendor_id": best.id, "vendor_match": "close", "vendor_read": raw.strip()}
    for name in db.scalars(select(m.Receipt.vendor).where(m.Receipt.company_id == cid).distinct()):
        if _key(name) == k:
            return {"vendor": name, "vendor_id": None, "vendor_match": "receipts"}
    return {"vendor": " ".join(str(raw).split())[:200], "vendor_id": None, "vendor_match": "new"}


def _jobs(db: Session, cid: int) -> list[m.Job]:
    return list(db.scalars(select(m.Job).where(m.Job.company_id == cid).order_by(m.Job.id)))


def suggest_job(db: Session, cid: int, hint: str, vendor: str) -> tuple[Optional[int], str]:
    jobs = _jobs(db, cid)
    hk = _key(hint)
    if hk:
        for j in jobs:
            jn = _key(j.job_number)
            if jn and re.search(r"\b" + re.escape(jn) + r"\b", hk):
                return j.id, "job number on the document"
        for j in jobs:
            nk = _key(j.name)
            if nk and (nk in hk or difflib.SequenceMatcher(None, hk, nk).ratio() >= 0.75):
                return j.id, "job name on the document"
    if vendor:
        last = db.scalars(select(m.Receipt).where(m.Receipt.company_id == cid, m.Receipt.vendor == vendor)
                          .order_by(m.Receipt.receipt_date.desc(), m.Receipt.id.desc()).limit(10)).all()
        active = {j.id for j in jobs if j.status == "active"}
        for r in last:
            if r.job_id in active:
                return r.job_id, "last active job this vendor was charged to"
    return None, ""


def budget_divisions(db: Session, cid: int, job_id: Optional[int]) -> list[str]:
    if not job_id:
        return []
    return sorted({b.csi_code for b in db.scalars(select(m.JobBudgetLine).where(m.JobBudgetLine.company_id == cid,
                                                                                 m.JobBudgetLine.job_id == job_id))})


def suggest_csi(db: Session, cid: int, job_id: Optional[int], vendor: str, items: list[str]) -> tuple[str, str, str]:
    """(division, confidence, reason): Auto-CSI rules on the items + vendor, kept inside the job budget when it can be."""
    from .ocr import VENDOR_HINTS
    text = " ".join(items)[:2000]
    res = classify_text(f"{text} {vendor}".strip(), use_ai=False)
    code, conf, why = res["csi_division"], res["confidence"], "Auto-CSI from the line items"
    if conf == "low" and vendor:
        for pat, c in VENDOR_HINTS:
            if re.search(pat, vendor, re.I):
                code, conf, why = c, "medium", "Auto-CSI from the vendor name"
                break
    budget = budget_divisions(db, cid, job_id)
    if budget and code not in budget:
        prev = db.scalars(select(m.Receipt.csi_code).where(m.Receipt.company_id == cid, m.Receipt.job_id == job_id,
                                                           m.Receipt.vendor == vendor)
                          .order_by(m.Receipt.id.desc()).limit(5)).all()
        inb = [c for c in prev if c in budget]
        if inb:
            return inb[0], "medium", "division this vendor was last charged to on this job's budget"
        return code, "low", why + " (not on this job's budget)"
    return code, conf, why + (" (on this job's budget)" if budget else "")


def _ct_account(db: Session, cid: int, ct: str) -> int:
    from . import gl
    st = gl.ensure_gl(db, cid)
    key = CT_KEY.get(ct or "material", "direct_material")
    return int((st.posting_accounts or {}).get(key, gl.POSTING_KEYS[key][1]))


def gl_for_cost_type(db: Session, cid: int, cost_type: str) -> Optional[int]:
    return _ct_account(db, cid, cost_type)


def gl_choices(db: Session, cid: int) -> list[dict]:
    out = []
    for ct in COST_TYPES:
        num = _ct_account(db, cid, ct)
        a = db.scalar(select(m.GlAccount).where(m.GlAccount.company_id == cid, m.GlAccount.number == num))
        out.append({"cost_type": ct, "account": num, "label": f"{num} {a.short_name if a else ''}".strip()})
    return out


def _pay_method(doc_type: str, payment: str) -> tuple[str, str]:
    payment = (payment or "unknown").lower()
    if doc_type == "bill" or payment == "on_account":
        return "bill", "vendor_account"
    return "receipt", {"card": "company_card", "cash": "cash", "check": "check"}.get(payment, "company_card")


def initial_fields(db: Session, cid: int, ex: dict) -> dict:
    items_raw = ex.get("line_items") if isinstance(ex.get("line_items"), list) else []
    items = []
    for it in items_raw[:60]:
        if isinstance(it, dict):
            items.append({"description": str(it.get("description") or "")[:200], "quantity": it.get("quantity"),
                          "unit_price": _f(_d(it.get("unit_price"))), "amount": _f(_d(it.get("amount")))})
        elif str(it).strip():
            items.append({"description": str(it)[:200], "quantity": None, "unit_price": None, "amount": None})
    v = match_vendor(db, cid, str(ex.get("vendor") or ""))
    kind, pm = _pay_method(str(ex.get("document_type") or ""), str(ex.get("payment") or ""))
    job_id, job_reason = suggest_job(db, cid, str(ex.get("po_or_job") or ""), v["vendor"])
    descs = [i["description"] for i in items if i["description"]]
    csi, csi_conf, csi_reason = suggest_csi(db, cid, job_id, v["vendor"], descs)
    desc = ", ".join(descs[:4]) + (f" (+{len(descs) - 4} more)" if len(descs) > 4 else "")
    conf = ex.get("confidence") if isinstance(ex.get("confidence"), dict) else {}
    return {**v, "kind": kind, "payment_method": pm, "date": _iso(ex.get("date")), "due_date": _iso(ex.get("due_date")),
            "invoice_number": (str(ex.get("invoice_number")).strip()[:80] if ex.get("invoice_number") not in (None, "") else ""),
            "job_id": job_id, "job_reason": job_reason, "po_or_job": str(ex.get("po_or_job") or "")[:200],
            "csi_code": csi, "csi_confidence": csi_conf, "csi_reason": csi_reason, "cost_type": "material",
            "gl_account": gl_for_cost_type(db, cid, "material"),
            "subtotal": _f(_d(ex.get("subtotal"))), "tax": _f(_d(ex.get("tax"))), "total": _f(_d(ex.get("total"))),
            "line_items": items, "description": desc[:300], "document_type": str(ex.get("document_type") or ""),
            "confidence": {k: c for k, c in conf.items() if isinstance(c, (int, float))}, "allow_duplicate": False}


def find_duplicates(db: Session, cid: int, f: dict, doc_id: Optional[int] = None) -> list[dict]:
    """Same vendor + invoice number + amount, in posted receipts / bills or on the review list."""
    inv, total, vk = (f.get("invoice_number") or "").strip(), _d(f.get("total")), _key(f.get("vendor"))
    if not inv or total is None or not vk:
        return []
    out = []
    for r in db.scalars(select(m.Receipt).where(m.Receipt.company_id == cid, m.Receipt.invoice_number == inv)):
        if _key(r.vendor) == vk and _d(r.amount) == total:
            out.append({"type": "receipt", "id": r.id, "status": r.status, "label": f"receipt / bill #{r.id} ({r.status})"})
    for d in db.scalars(select(m.AiDocument).where(m.AiDocument.company_id == cid, m.AiDocument.status == "review")):
        if d.id == doc_id or (doc_id is not None and d.id > doc_id):
            continue  # only the later copy is flagged, so the first one can still post
        g = d.fields or {}
        if (g.get("invoice_number") or "").strip() == inv and _key(g.get("vendor")) == vk and _d(g.get("total")) == total:
            out.append({"type": "review", "id": d.id, "status": "review", "label": f"review row #{d.id} ({d.file_name})"})
    return out


def compute_flags(db: Session, cid: int, f: dict, doc_id: Optional[int] = None) -> list[dict]:
    flags = []
    conf = f.get("confidence") or {}

    def add(field, level, msg):
        flags.append({"field": field, "level": level, "message": msg})
    for field, label in (("vendor", "Vendor"), ("date", "Date"), ("total", "Total"), ("invoice_number", "Invoice number")):
        val = f.get(field)
        if val in (None, ""):
            if field != "invoice_number" or f.get("kind") == "bill":
                add(field, "warn", f"{label} is missing - check the document")
        elif isinstance(conf.get(field), (int, float)) and conf[field] < LOW:
            add(field, "warn", f"{label}: the AI is not sure ({int(conf[field] * 100)}%) - check it")
    sub, tax, total = _d(f.get("subtotal")), _d(f.get("tax")), _d(f.get("total"))
    if sub is not None and total is not None and abs(sub + (tax or 0) - total) > Decimal("0.02"):
        add("total", "warn", f"Subtotal {sub} + tax {tax or 0} does not equal the total {total}")
    amts = [_d(i.get("amount")) for i in (f.get("line_items") or [])]
    if amts and all(a is not None for a in amts) and sub is not None and abs(sum(amts) - sub) > Decimal("0.02"):
        add("line_items", "warn", f"Line items add up to {sum(amts)}, not the subtotal {sub}")
    if total is not None and total == 0:
        add("total", "warn", "Total is zero")
    if f.get("vendor") and f.get("vendor_match") == "new":
        add("vendor", "info", "New vendor - not in the vendor list yet" + (" (added when the bill posts)" if f.get("kind") == "bill" else ""))
    elif f.get("vendor_match") == "close":
        add("vendor", "info", f"Matched to vendor '{f.get('vendor')}' (the document says '{f.get('vendor_read', '')}')")
    if not f.get("job_id"):
        add("job_id", "warn", "Pick a job - none was found on the document")
    if f.get("csi_confidence") == "low":
        add("csi_code", "warn", "Cost code is a weak guess" + (" - not on this job's budget" if "budget" in (f.get("csi_reason") or "") else ""))
    d = _iso(f.get("date"))
    if d:
        dd = date.fromisoformat(d)
        if dd > date.today() + timedelta(days=1):
            add("date", "warn", "Date is in the future")
        elif dd < date.today() - timedelta(days=400):
            add("date", "warn", "Date is more than a year old")
    if (f.get("document_type") or "") == "other":
        add("document_type", "warn", "This may not be a receipt or bill")
    for dup in find_duplicates(db, cid, f, doc_id):
        add("duplicate", "dup", f"Possible duplicate of {dup['label']}: same vendor, invoice number and amount")
    return flags


# ============================================================================= review list (AiDocument)
def _can_see_all(p: Principal) -> bool:
    return p.can("receipts.view_all")


def serialize_doc(d: m.AiDocument) -> dict:
    return {"id": d.id, "status": d.status, "source": d.source, "file_name": d.file_name, "mime": d.mime,
            "email_subject": d.email_subject, "provider": d.provider, "model": d.model, "uploaded_by": d.uploaded_by,
            "fields": d.fields or {}, "flags": d.flags or [], "receipt_id": d.receipt_id, "posted_by": d.posted_by,
            "posted_at": d.posted_at.isoformat() if d.posted_at else None,
            "created_at": d.created_at.isoformat() if d.created_at else None,
            "file_url": f"/v1/ai/documents/{d.id}/file", "has_duplicate": any(x.get("level") == "dup" for x in (d.flags or [])),
            "needs_review": [x["field"] for x in (d.flags or []) if x.get("level") in ("warn", "dup")]}


def get_doc(db: Session, p: Principal, doc_id: int) -> m.AiDocument:
    d = db.get(m.AiDocument, int(doc_id))
    if d is None or d.company_id != p.company_id or (not _can_see_all(p) and d.user_id != p.user_id):
        raise ops.NotFoundError(f"Review row {doc_id} not found")
    return d


def options(db: Session, p: Principal) -> dict:
    from .csi import CSI_TITLES
    jobs = [{"id": j.id, "label": f"{j.job_number} {j.name}".strip(), "status": j.status} for j in _jobs(db, p.company_id)]
    codes = []
    for c in ops.list_cost_codes(db, p.company_id):
        code = c.get("code") or c.get("csi_code")
        codes.append({"code": code, "title": c.get("title") or c.get("name") or CSI_TITLES.get(code, "")})
    return {"jobs": jobs, "csi": codes, "gl": gl_choices(db, p.company_id), "payment_methods": list(m.PAYMENT_METHODS),
            "can_post_bills": p.can("ap.enter"), "can_approve": p.can("receipts.approve"),
            "provider": reader_provider(None), "reader_ready": reader_provider(None) is not None}


def list_docs(db: Session, p: Principal, status: str = "review") -> dict:
    q = select(m.AiDocument).where(m.AiDocument.company_id == p.company_id)
    if status and status != "all":
        q = q.where(m.AiDocument.status == status)
    if not _can_see_all(p):
        q = q.where(m.AiDocument.user_id == p.user_id)
    rows = db.scalars(q.order_by(m.AiDocument.id.desc()).limit(200)).all()
    return {"documents": [serialize_doc(d) for d in rows], "options": options(db, p)}


def read_documents(db: Session, p: Principal, files: list[tuple[str, str, bytes]], provider: Optional[str] = None) -> dict:
    pid = reader_provider(provider)
    if pid is None:
        raise ai.AIError(NO_KEY, 400)
    if not files:
        raise ai.AIError("Pick at least one photo, PDF or saved email (.eml)", 422)
    docs: list[dict] = []
    errors: list[dict] = []
    for name, mime, data in files:
        if not data:
            errors.append({"file": name, "error": "The file is empty"})
            continue
        if len(data) > MAX_BYTES:
            errors.append({"file": name, "error": "The file is bigger than 15 MB"})
            continue
        kind = _sniff(name, mime, data)
        if kind == "message/rfc822":
            sub = expand_email(name, data)
            if not sub:
                errors.append({"file": name, "error": "The email has no receipt, bill or text in it"})
            docs.extend(sub)
        elif kind.startswith("image/") or kind == "application/pdf":
            docs.append({"name": name, "mime": kind, "data": data, "source": "upload", "subject": "", "text": ""})
        else:
            errors.append({"file": name, "error": "Use a photo (JPG / PNG / HEIC), a PDF or a saved email (.eml)"})
    if len(docs) > MAX_FILES:
        errors.append({"file": "", "error": f"Only the first {MAX_FILES} documents were read - send the rest in another batch"})
        docs = docs[:MAX_FILES]
    if docs:
        ai.check_rate(p)
    out = []
    for dct in docs:
        try:
            ex = extract(pid, dct["mime"], dct["data"], dct["text"])
        except ai.AIError as exc:
            errors.append({"file": dct["name"], "error": str(exc)})
            continue
        f = initial_fields(db, p.company_id, ex)
        row = m.AiDocument(company_id=p.company_id, user_id=p.user_id, uploaded_by=(p.display_name or p.role)[:120],
                           status="review", source=dct["source"], file_name=str(dct["name"])[:200], mime=dct["mime"][:80],
                           file_bytes=dct["data"], email_subject=dct["subject"], provider=pid,
                           model=ai.provider_model(pid)[:80], extracted=ex, fields=f, flags=[])
        db.add(row)
        db.flush()
        row.flags = compute_flags(db, p.company_id, f, row.id)
        ops.audit(db, p.company_id, "ai.doc_read", "ai_document", row.id, actor(p), "ai",
                  {"file": row.file_name, "provider": pid, "vendor": f.get("vendor"), "total": f.get("total"),
                   "flags": len(row.flags)})
        out.append(serialize_doc(row))
    db.commit()
    return {"documents": out, "errors": errors, "provider": pid, "provider_label": ai.PROVIDERS[pid]["label"]}


EDITABLE = ("vendor", "date", "due_date", "invoice_number", "job_id", "csi_code", "cost_type", "gl_account", "subtotal", "tax",
            "total", "payment_method", "kind", "description", "allow_duplicate")


def update_doc(db: Session, p: Principal, doc_id: int, changes: dict) -> dict:
    d = get_doc(db, p, doc_id)
    if d.status != "review":
        raise ops.ConflictError(f"That row was already {d.status}")
    f = dict(d.fields or {})
    changed = {}
    who = p.display_name or p.role
    for k in EDITABLE:
        if k not in changes:
            continue
        v = changes[k]
        if k in ("date", "due_date"):
            v = _iso(v)
        elif k in ("subtotal", "tax", "total"):
            v = _f(_d(v))
        elif k == "job_id":
            v = int(v) if v not in (None, "", 0, "0") else None
            if v is not None:
                ops.get_job(db, p.company_id, v)
        elif k == "csi_code":
            v = ops.require_cost_code(db, p.company_id, v) if v not in (None, "") else ""
        elif k == "cost_type":
            if v not in COST_TYPES:
                raise ops.ValidationError("cost_type must be material, labor, equipment, subcontract or other")
            f["gl_account"] = gl_for_cost_type(db, p.company_id, v)
        elif k == "gl_account":
            ct = next((c["cost_type"] for c in gl_choices(db, p.company_id) if c["account"] == int(v or 0)), None)
            if ct is None:
                raise ops.ValidationError("Pick one of the job cost accounts shown in the list")
            v, f["cost_type"] = int(v), ct
        elif k == "payment_method":
            if v not in m.PAYMENT_METHODS:
                raise ops.ValidationError(f"payment_method must be one of {', '.join(m.PAYMENT_METHODS)}")
            f["kind"] = "bill" if v == "vendor_account" else "receipt"
        elif k == "kind":
            if v not in ("receipt", "bill"):
                raise ops.ValidationError("kind must be receipt or bill")
            if v == "bill":
                f["payment_method"] = "vendor_account"
            elif f.get("payment_method") == "vendor_account":
                f["payment_method"] = "company_card"
        elif k == "allow_duplicate":
            v = bool(v)
        else:
            v = str(v or "").strip()[:300 if k == "description" else 200]
        if f.get(k) != v:
            changed[k] = {"from": f.get(k), "to": v}
        f[k] = v
        if k == "vendor":
            mv = match_vendor(db, p.company_id, v)
            f.update({"vendor_match": mv["vendor_match"], "vendor_id": mv.get("vendor_id")})
        if k == "csi_code":
            f["csi_confidence"], f["csi_reason"] = "high", "picked by " + who
        if k == "job_id":
            f["job_reason"] = "picked by " + who
        if k in ("vendor", "date", "total", "invoice_number"):
            f.setdefault("confidence", {})[k] = 1.0          # a person typed / checked it
    d.fields = f
    d.flags = compute_flags(db, p.company_id, f, d.id)
    if changed:
        ops.audit(db, p.company_id, "ai.doc_edit", "ai_document", d.id, who, "ai", {"changes": changed})
    db.commit()
    return serialize_doc(d)


def discard_doc(db: Session, p: Principal, doc_id: int) -> dict:
    d = get_doc(db, p, doc_id)
    if d.status != "review":
        raise ops.ConflictError(f"That row was already {d.status}")
    d.status = "discarded"
    ops.audit(db, p.company_id, "ai.doc_discard", "ai_document", d.id, p.display_name or p.role, "ai",
              {"file": d.file_name, "vendor": (d.fields or {}).get("vendor")})
    db.commit()
    return serialize_doc(d)


def post_documents(db: Session, p: Principal, ids: list[int]) -> dict:
    """The person's approval: each review row becomes a receipt or AP bill. Approved at once when the login holds
    receipts.approve (then it posts to job cost / GL / AP), otherwise it waits in the approval queue."""
    if not ids:
        raise ops.ValidationError("Pick at least one row to approve")
    who = p.display_name or p.role
    results = []
    for i in ids:
        try:
            d = get_doc(db, p, int(i))
            if d.status != "review":
                raise ops.ConflictError(f"Row #{d.id} was already {d.status}")
            f = dict(d.fields or {})
            d.flags = compute_flags(db, p.company_id, f, d.id)
            if any(x["level"] == "dup" for x in d.flags) and not f.get("allow_duplicate"):
                raise ops.ConflictError(f"Row #{d.id} looks like a duplicate - check it, then tick 'Post anyway' to post it")
            missing = [lbl for k, lbl in (("vendor", "vendor"), ("date", "date"), ("total", "total"), ("job_id", "job"))
                       if f.get(k) in (None, "")]
            if missing:
                raise ops.ValidationError(f"Row #{d.id} needs: {', '.join(missing)}")
            bill = f.get("kind") == "bill" or f.get("payment_method") == "vendor_account"
            if bill and not p.can("ap.enter"):
                raise PermissionError("Posting AP bills needs the 'Accounts Payable - enter' right")
            with db.begin_nested():
                inv = f.get("invoice_number") or ""
                r = ops.create_receipt(db, p.company_id, job_id=int(f["job_id"]), csi_code=f.get("csi_code") or None,
                                       vendor=f["vendor"], amount=f["total"], receipt_date=f["date"], submitted_by=who,
                                       payment_method="vendor_account" if bill else (f.get("payment_method") or "company_card"),
                                       description=((f.get("description") or "")[:280] + (f" (inv {inv})" if inv else "")).strip(),
                                       file_bytes=d.file_bytes if d.mime != "text/plain" else None, file_name=d.file_name,
                                       content_type=d.mime, actor=f"{who} (approved AI review row #{d.id})", channel="ai",
                                       submitted_by_user_id=p.user_id)
                r.invoice_number = inv or None
                r.due_date = date.fromisoformat(f["due_date"]) if f.get("due_date") else None
                r.cost_type = f.get("cost_type") or "material"
                r.ai_document_id = d.id
                approved = False
                if p.can("receipts.approve"):
                    ops.set_receipt_status(db, p.company_id, r.id, "approved", who,
                                           f"Approved from the AI review list (row #{d.id})", "ai")
                    approved = True
                if bill:
                    from . import payables
                    payables.vendor_by_name(db, p.company_id, f["vendor"], create=True, actor=who)
                d.status, d.receipt_id, d.posted_by, d.posted_at = "posted", r.id, who[:120], datetime.now(timezone.utc)
                ops.audit(db, p.company_id, "ai.doc_post", "ai_document", d.id, who, "ai",
                          {"receipt_id": r.id, "kind": "bill" if bill else "receipt", "vendor": f["vendor"], "total": f["total"],
                           "approved": approved, "duplicate_override": bool(f.get("allow_duplicate"))})
            results.append({"id": d.id, "ok": True, "receipt_id": r.id, "kind": "bill" if bill else "receipt",
                            "status": "approved" if approved else "pending"})
        except (ops.ServiceError, PermissionError, ValueError, KeyError) as exc:
            results.append({"id": int(i), "ok": False, "error": str(exc)[:300]})
    db.commit()
    return {"results": results, "posted": sum(1 for r in results if r["ok"]), "failed": sum(1 for r in results if not r["ok"])}


# ============================================================================= chat tools: reports, AP lookups, drafts
def _job_by_text(db: Session, cid: int, text: str) -> Optional[m.Job]:
    hk = _key(text)
    if not hk:
        return None
    best, score = None, 0.0
    for j in _jobs(db, cid):
        if _key(j.job_number) == hk:
            return j
        nk = _key(j.name)
        s = 1.0 if nk and (hk in nk or nk in hk) else difflib.SequenceMatcher(None, hk, nk).ratio()
        if s > score:
            best, score = j, s
    return best if score >= 0.6 else None


def _resolve_vendor_name(db: Session, cid: int, text: str) -> str:
    """Best payee name for 'Home Depot' style text among vendors, open AP payees and receipt vendors."""
    from . import payables
    k = _key(text)
    names = {v.name for v in _vendors(db, cid)} | {it["payee"] for it in payables.open_items(db, cid)}
    for n in names:
        if _key(n) == k:
            return n
    cands = [n for n in names if k and (k in _key(n) or _key(n) in k)]
    if cands:
        return sorted(cands, key=len)[0]
    keyed = {_key(n): n for n in names}
    best = difflib.get_close_matches(k, list(keyed), n=1, cutoff=0.7)
    return keyed[best[0]] if best else text


def _due(it: dict, db: Session) -> tuple[Optional[str], bool]:
    """Due date of an open AP item: the bill's due date when entered, else invoice date + 30 days (same as AP aging)."""
    if it["item_type"] == "receipt":
        r = db.get(m.Receipt, it["item_id"])
        if r is not None and r.due_date:
            return r.due_date.isoformat(), True
    if it.get("item_type") == "retainage":
        return None, False
    d = it.get("date")
    return ((date.fromisoformat(d) + timedelta(days=30)).isoformat() if d else None), False


def t_list_reports(db, p, a):
    from . import reports
    menu = reports.menu(p)
    return {"reports": [{"key": i["key"], "number": i["number"], "title": i["title"], "filters": i.get("filters", [])}
                        for g in menu["groups"] for i in g["items"] if i["kind"] == "report"],
            "can_print": menu["can_print"]}


REPORT_FILTERS = ("as_of", "compare_as_of", "include_zero", "start", "end", "compare", "account", "job_id", "csi_code",
                  "cost_type", "source", "vendor", "include_void", "year", "status")


def t_run_report(db, p, a):
    from . import reports
    key = str(a.get("report") or "").strip()
    reports.check(p, key)
    q = {k: str(a[k]) for k in REPORT_FILTERS if a.get(k) not in (None, "")}
    if a.get("job") and not q.get("job_id"):
        j = _job_by_text(db, p.company_id, str(a["job"]))
        if j is None:
            raise ops.ValidationError(f"No job matches '{a['job']}' - use list_jobs to pick one")
        q["job_id"] = str(j.id)
    if q.get("vendor"):
        q["vendor"] = _resolve_vendor_name(db, p.company_id, q["vendor"])
    ai._main()._gl_sync(db, p.company_id)
    doc = reports.run(db, p.company_id, p, key, q)
    can_print = p.can("reports.print")
    card = {"key": key, "number": doc["number"], "title": doc["title"], "subtitle": doc["subtitle"], "params": doc["params"],
            "summary": doc["summary"], "columns": doc["columns"], "rows": doc["rows"][:80], "row_count": len(doc["rows"]),
            "can_print": can_print}
    cols = [c["key"] for c in doc["columns"]]
    rows = []
    for r in doc["rows"][:60]:
        cells = {k: r.get("c", {}).get(k) for k in cols if r.get("c", {}).get(k) not in (None, "")}
        if r.get("label"):
            cells["_label"] = r["label"]
        rows.append({"type": r.get("t"), **cells})
    return {"_card": card, "report": doc["title"], "number": doc["number"], "subtitle": doc["subtitle"], "params": doc["params"],
            "summary": doc["summary"], "columns": [{"key": c["key"], "label": c["label"]} for c in doc["columns"]],
            "rows": rows, "rows_total": len(doc["rows"]),
            "shown_to_user": "The full report is shown on a card in the app" + (" with Print, PDF and CSV buttons." if can_print
                                                                               else ". This login has no Print right, so no print / PDF / CSV.")}


def t_find_vendors(db, p, a):
    from . import payables
    q = str(a.get("q") or "").strip()
    vs = payables.list_vendors(db, p.company_id, q or None, include_inactive=False)[:40]
    owed: dict[str, float] = {}
    for it in payables.open_items(db, p.company_id):
        owed[_key(it["payee"])] = owed.get(_key(it["payee"]), 0) + it["open"]
    return [{"id": v["id"], "name": v["name"], "city": v["city"], "is_1099": v["is_1099"],
             "open_balance": round(owed.get(_key(v["name"]), 0.0), 2)} for v in vs]


def _open(db, p, vendor: Optional[str] = None, job_id: Optional[int] = None) -> list[dict]:
    from . import payables
    payee = _resolve_vendor_name(db, p.company_id, vendor) if vendor else None
    rows = payables.open_items(db, p.company_id, payee=payee)
    if job_id:
        rows = [r for r in rows if r["job_id"] == int(job_id)]
    for r in rows:
        r["due_date"], r["due_date_entered"] = _due(r, db)
    return rows


DUE_NOTE = ("Due date = the bill's due date when entered, otherwise invoice date + 30 days (same rule as AP Aging).")


def t_vendor_balance(db, p, a):
    vendor = str(a.get("vendor") or "").strip()
    if not vendor:
        raise ops.ValidationError("Which vendor?")
    rows = _open(db, p, vendor)
    name = rows[0]["payee"] if rows else _resolve_vendor_name(db, p.company_id, vendor)
    today = date.today().isoformat()
    return {"vendor": name, "open_total": round(sum(r["open"] for r in rows), 2),
            "past_due": round(sum(r["open"] for r in rows if r["due_date"] and r["due_date"] < today), 2), "count": len(rows),
            "items": [{k: r.get(k) for k in ("item_type", "item_id", "reference", "job", "csi_code", "date", "due_date",
                                             "due_date_entered", "amount", "paid", "open")} for r in rows[:50]],
            "note": "Open = approved bills, on-account and reimbursable receipts, sub pay apps (net) and retainage not yet paid. "
                    + DUE_NOTE}


def t_list_open_bills(db, p, a):
    rows = _open(db, p, (a.get("vendor") or None), a.get("job_id"))
    lo, hi = _iso(a.get("due_from")), _iso(a.get("due_to"))
    if lo or hi:
        rows = [r for r in rows if r["due_date"] and (not lo or r["due_date"] >= lo) and (not hi or r["due_date"] <= hi)]
    if not a.get("include_retainage"):
        rows = [r for r in rows if r["item_type"] != "retainage"]
    rows.sort(key=lambda r: (r["due_date"] or "9999", r["payee"]))
    return {"count": len(rows), "open_total": round(sum(r["open"] for r in rows), 2),
            "bills": [{k: r.get(k) for k in ("item_type", "item_id", "payee", "reference", "job", "date", "due_date",
                                             "due_date_entered", "open")} for r in rows[:80]],
            "note": DUE_NOTE + " Retainage is left out unless include_retainage is true."}


def t_find_gl_accounts(db, p, a):
    from . import gl
    q = _key(a.get("q"))
    accts = gl.chart_of_accounts(db, p.company_id, include_inactive=False)["accounts"]
    out = [x for x in accts if not q or q == str(x["number"])
           or q in _key(f"{x['number']} {x.get('short_name', '')} {x.get('name', '')}")]
    return [{k: x.get(k) for k in ("number", "short_name", "account_type", "balance", "dedicated", "cost_type")} for x in out[:60]]


def t_find_bills(db, p, a):
    q = select(m.Receipt).where(m.Receipt.company_id == p.company_id)
    if a.get("vendor"):
        q = q.where(m.Receipt.vendor == _resolve_vendor_name(db, p.company_id, str(a["vendor"])))
    if a.get("invoice_number"):
        q = q.where(m.Receipt.invoice_number == str(a["invoice_number"]).strip())
    if a.get("job_id"):
        q = q.where(m.Receipt.job_id == int(a["job_id"]))
    rows = db.scalars(q.order_by(m.Receipt.receipt_date.desc(), m.Receipt.id.desc()).limit(40)).all()
    return [{"id": r.id, "vendor": r.vendor, "date": r.receipt_date.isoformat(), "invoice_number": r.invoice_number,
             "due_date": r.due_date.isoformat() if r.due_date else None, "amount": float(r.amount), "status": r.status,
             "payment_method": r.payment_method, "paid_date": r.paid_date.isoformat() if r.paid_date else None,
             "job_number": r.job.job_number if r.job else None, "csi_code": r.csi_code} for r in rows]


# ---- draft-only actions (pending until the same person taps Confirm)
def d_vendor_payment(db, p, a):
    from . import payables
    items = a.get("items") or []
    if not items and a.get("vendor"):
        items = [{"item_type": r["item_type"], "item_id": r["item_id"]} for r in _open(db, p, str(a["vendor"]))
                 if r["item_type"] != "retainage"]
    if not items:
        raise ops.ValidationError("Name the bills to pay (items) or a vendor with open bills")
    clean, total, payee, refs = [], Decimal("0"), None, []
    for it in items[:50]:
        t, i = str(it.get("item_type") or "receipt"), int(it.get("item_id"))
        row = payables._item(db, p.company_id, t, i)
        openv = Decimal(str(row["open"]))
        amt = _d(it.get("amount")) if it.get("amount") not in (None, "") else openv
        if amt is None or amt <= 0 or amt > openv:
            raise ops.ValidationError(f"{row['reference']}: amount must be more than 0 and at most {openv} open")
        if payee and _key(row["payee"]) != _key(payee):
            raise ops.ValidationError("One payee per check - these bills are owed to different payees")
        payee = row["payee"]
        clean.append({"item_type": t, "item_id": i, "amount": str(amt)})
        total += amt
        refs.append(row["reference"])
    acct = int(a.get("cash_account") or 1000)
    payables.get_setup(db, p.company_id, acct)
    cdate = _iso(a.get("check_date")) or date.today().isoformat()
    summary = (f"Draft vendor check to {payee} for {_usd(total)} from cash account {acct}, dated {cdate}, paying "
               f"{', '.join(refs[:6])}{' ...' if len(refs) > 6 else ''}. It goes to the check register as 'to be printed' "
               "- nothing is printed or mailed.")
    return summary, {"applications": clean, "cash_account": acct, "check_date": cdate, "method": "check",
                     "memo": str(a.get("memo") or "")[:300]}


def x_payment(db, p, provider, a):
    from . import payables
    return payables.create_payment(db, p.company_id, dict(a), ai.actor_name(p, provider), "ai")


def d_check(db, p, a):
    from . import payables
    payee = " ".join(str(a.get("payee") or "").split())
    if not payee:
        raise ops.ValidationError("Payee is required")
    lines = payables._gl_lines(db, p.company_id, a.get("lines") or [])
    if not lines:
        raise ops.ValidationError("Enter at least one check line (account and amount)")
    total = sum((Decimal(str(x["amount"])) for x in lines), Decimal("0"))
    acct = int(a.get("cash_account") or 1000)
    payables.get_setup(db, p.company_id, acct)
    cdate = _iso(a.get("check_date")) or date.today().isoformat()
    desc = "; ".join(f"account {x.get('account')} {_usd(x['amount'])}" for x in (a.get("lines") or [])[:6])
    return (f"Draft check to {payee} for {_usd(total)} from cash account {acct}, dated {cdate} ({desc}). It goes to the "
            "check register as 'to be printed' - nothing is printed or mailed.",
            {"payee": payee, "gl_lines": a.get("lines"), "cash_account": acct, "check_date": cdate, "method": "check",
             "memo": str(a.get("memo") or "")[:300]})


def d_journal(db, p, a):
    lines = a.get("lines") or []
    if len(lines) < 2:
        raise ops.ValidationError("A journal entry needs at least two lines")
    accts = {x.number: x for x in db.scalars(select(m.GlAccount).where(m.GlAccount.company_id == p.company_id))}
    dr = cr = Decimal("0")
    parts = []
    for i, ln in enumerate(lines, 1):
        acc = accts.get(int(ln.get("account") or 0))
        if acc is None:
            raise ops.ValidationError(f"Line {i}: account {ln.get('account')} does not exist")
        de, ce = _d(ln.get("debit")) or Decimal("0"), _d(ln.get("credit")) or Decimal("0")
        dr, cr = dr + de, cr + ce
        parts.append(f"{acc.number} {acc.short_name} " + (f"Dr {_usd(de)}" if de else f"Cr {_usd(ce)}"))
    if dr != cr:
        raise ops.ValidationError(f"Out of balance: debits {dr} vs credits {cr}")
    d = _iso(a.get("entry_date")) or date.today().isoformat()
    clean = {"entry_date": d, "description": str(a.get("description") or "Journal transaction")[:300],
             "reference": str(a.get("reference") or "")[:60],
             "lines": [{k: ln.get(k) for k in ("account", "debit", "credit", "job_id", "csi_code", "cost_type", "memo")
                        if ln.get(k) not in (None, "")} for ln in lines]}
    return (f"Journal entry dated {d}: \"{clean['description']}\" - {'; '.join(parts[:8])} (total {_usd(dr)}). "
            "It posts to the General Ledger only when you confirm.", clean)


def x_journal(db, p, provider, a):
    from . import gl
    return gl.create_journal_entry(db, p.company_id, dict(a), ai.actor_name(p, provider), "ai")


_O, _I, _S, _N = ai._OBJ, ai._INT, ai._STR, ai._NUM
_LINE = {"type": "object", "properties": {"account": _I("GL account number"), "amount": _N("Amount"), "job_id": _I("Job id"),
                                          "csi_code": _S("CSI division"), "memo": _S("Memo")}, "required": ["account", "amount"]}
_JLINE = {"type": "object", "properties": {"account": _I("GL account number"), "debit": _N("Debit (or 0)"),
                                           "credit": _N("Credit (or 0)"), "job_id": _I("Job id (needed on direct expense accounts)"),
                                           "csi_code": _S("CSI division"), "memo": _S("Memo")}, "required": ["account"]}
_ITEM = {"type": "object", "properties": {"item_type": _S("receipt, draw or retainage", enum=["receipt", "draw", "retainage"]),
                                          "item_id": _I("Item id from list_open_bills"), "amount": _N("Optional partial amount")},
         "required": ["item_type", "item_id"]}
REPORT_KEYS = ["trial-balance", "balance-sheet", "income-statement", "gl-detail", "ar-aging", "ap-aging", "vendor-payments",
               "1099-summary", "job-cost-summary", "job-cost-division", "wip-schedule", "payroll-register"]
REPORT_PERMS = ("reports.financial", "reports.vendor", "reports.jobcost", "payroll.view")
AP_READ = ("ap.view", "checks.view")
BOOK_ROLES = ("owner", "pm", "bookkeeper")

TOOLS = {
    "list_reports": {"perms": REPORT_PERMS, "desc": "The reports this login may run (Reports menu) and whether it may print.",
                     "params": _O({}), "fn": t_list_reports},
    "run_report": {"perms": REPORT_PERMS, "fn": t_run_report,
                   "desc": "Run a Reports-menu report with filters and show it to the user on a card (with Print / PDF / CSV "
                           "when the login has the Print right). Dates are YYYY-MM-DD. income-statement: start, end, compare "
                           "(prior_year | prior_period | none). balance-sheet: as_of, compare_as_of. ap-aging / ar-aging: as_of. "
                           "job-cost-division: job_id or job (name / number), start, end. job-cost-summary: start, end, status. "
                           "vendor-payments: start, end, vendor. 1099-summary: year. gl-detail: start, end, account, job_id, csi_code.",
                   "params": _O({"report": _S("Report key", enum=REPORT_KEYS), "as_of": _S("YYYY-MM-DD"),
                                 "compare_as_of": _S("YYYY-MM-DD"), "start": _S("YYYY-MM-DD"), "end": _S("YYYY-MM-DD"),
                                 "compare": _S("prior_year, prior_period or none"), "job_id": _I("Job id"),
                                 "job": _S("Job name or number when the id is not known"), "vendor": _S("Vendor name"),
                                 "year": _I("Tax year"), "status": _S("Job status filter"), "account": _I("GL account"),
                                 "csi_code": _S("CSI division"), "include_zero": {"type": "boolean"}}, ["report"])},
    "find_vendors": {"perms": AP_READ + ("receipts.view_all",), "fn": t_find_vendors,
                     "desc": "Look up vendors by name (with what we owe each).", "params": _O({"q": _S("Part of the name")})},
    "vendor_balance": {"perms": AP_READ, "fn": t_vendor_balance,
                       "desc": "What we owe one vendor: open bills, receipts on account, sub pay apps and retainage, with due dates.",
                       "params": _O({"vendor": _S("Vendor name, e.g. Home Depot")}, ["vendor"])},
    "list_open_bills": {"perms": AP_READ, "fn": t_list_open_bills,
                        "desc": "Open AP items (what we owe), optionally by vendor, job or due-date range - e.g. due this week.",
                        "params": _O({"vendor": _S("Vendor"), "job_id": _I("Job id"), "due_from": _S("YYYY-MM-DD"),
                                      "due_to": _S("YYYY-MM-DD"), "include_retainage": {"type": "boolean"}})},
    "find_bills": {"perms": AP_READ + ("receipts.view_all",), "fn": t_find_bills,
                   "desc": "Find receipts / vendor bills (paid or not) by vendor, invoice number or job.",
                   "params": _O({"vendor": _S("Vendor"), "invoice_number": _S("Invoice number"), "job_id": _I("Job id")})},
    "find_gl_accounts": {"perms": ("gl.view",), "fn": t_find_gl_accounts,
                         "desc": "Look up General Ledger accounts by number or name, with balances.",
                         "params": _O({"q": _S("Number or part of the name, e.g. 'fuel' or '5100'")})},
    "draft_vendor_payment": {"perms": ("checks.print",), "confirm": True, "describe": d_vendor_payment, "execute": x_payment,
                             "desc": "DRAFT a vendor check paying open bills (from list_open_bills / vendor_balance). The user "
                                     "must tap Confirm; it then sits in the check register to be printed.",
                             "params": _O({"vendor": _S("Pay all open bills of this vendor (if items not given)"),
                                           "items": {"type": "array", "items": _ITEM}, "cash_account": _I("Cash account (default 1000)"),
                                           "check_date": _S("YYYY-MM-DD"), "memo": _S("Memo")})},
    "draft_check": {"perms": ("checks.print",), "confirm": True, "describe": d_check, "execute": x_payment,
                    "desc": "DRAFT a GL check (1-1 style: payee + account lines, no bill). The user must tap Confirm.",
                    "params": _O({"payee": _S("Payee"), "lines": {"type": "array", "items": _LINE},
                                  "cash_account": _I("Cash account (default 1000)"), "check_date": _S("YYYY-MM-DD"),
                                  "memo": _S("Memo")}, ["payee", "lines"])},
    "draft_journal_entry": {"perms": ("gl.journal",), "confirm": True, "describe": d_journal, "execute": x_journal,
                            "desc": "DRAFT a balanced journal entry (debits = credits). The user must tap Confirm before it posts.",
                            "params": _O({"entry_date": _S("YYYY-MM-DD"), "description": _S("Description"),
                                          "reference": _S("Reference"), "lines": {"type": "array", "items": _JLINE}},
                                         ["lines"])},
}

for _name, _spec in TOOLS.items():
    ai.register_tool(_name, _spec, roles=BOOK_ROLES)
