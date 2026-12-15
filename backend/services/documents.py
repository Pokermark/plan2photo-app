"""v8.27.0: printable Calhoun & Co documents for the field and the owner - Change Order (for the owner to sign), Purchase
Order and Subcontract (for the vendor / sub to sign). Same letterhead as the proposal PDF. Read only: nothing is saved.

Change order contract math is the same as the COs & Subs tab (services/contracts.py):
  contract sum before this CO = original pre-tax + every change order approved BEFORE this one
  new contract sum = before + this CO; MS contractor's tax on the new sum only for commercial contracts over $10,000
  (pre-tax x 1.0362694). Residential: never taxed.
"""
from __future__ import annotations

import io
import re
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from .csi import CSI_TITLES
from .estimating import IVORY, LETTERHEAD_CONTACT, NAVY, TAUPE, _fmt_date, _today_local, _usd, _xml
from .tax import calculate_ms_contractors_tax, money

CO_NAME = "Calhoun & Co"
ZERO = Decimal("0")


def _kit():
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_RIGHT
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import KeepTogether, Paragraph, Spacer, Table, TableStyle
    navy, ivory, taupe = colors.HexColor(NAVY), colors.HexColor(IVORY), colors.HexColor(TAUPE)
    ink = colors.HexColor("#1F2430")
    ss = getSampleStyleSheet()
    base = ParagraphStyle("b", parent=ss["Normal"], fontName="Helvetica", fontSize=9.5, leading=13, textColor=ink)
    st = {"base": base,
          "small": ParagraphStyle("s", parent=base, fontSize=8, leading=10.5, textColor=colors.HexColor("#555B66")),
          "h2": ParagraphStyle("h2", parent=base, fontName="Times-Bold", fontSize=13, leading=16, textColor=navy, spaceBefore=10, spaceAfter=4),
          "right": ParagraphStyle("r", parent=base, alignment=TA_RIGHT),
          "cell": ParagraphStyle("c", parent=base, fontSize=9, leading=12),
          "cellb": ParagraphStyle("cb", parent=base, fontSize=9, leading=12, fontName="Helvetica-Bold", textColor=navy),
          "cellr": ParagraphStyle("cr", parent=base, fontSize=9, leading=12, alignment=TA_RIGHT),
          "cellrb": ParagraphStyle("crb", parent=base, fontSize=9, leading=12, alignment=TA_RIGHT, fontName="Helvetica-Bold", textColor=navy),
          "title": ParagraphStyle("tt", parent=base, fontName="Times-Bold", fontSize=15, leading=19, textColor=navy),
          "center": ParagraphStyle("ctr", parent=base, alignment=TA_CENTER)}
    return {"colors": colors, "inch": inch, "Paragraph": Paragraph, "Spacer": Spacer, "Table": Table, "TableStyle": TableStyle,
            "KeepTogether": KeepTogether, "navy": navy, "ivory": ivory, "taupe": taupe, "st": st, "TA_CENTER": TA_CENTER}


def _P(k, text: Any, style: str = "base"):
    return k["Paragraph"](_xml(str(text if text is not None else "")).replace("\n", "<br/>"), k["st"][style])


def _plaque(k, kind: str, W: float):
    Paragraph, PS = k["Paragraph"], k["st"]["center"]
    from reportlab.lib.styles import ParagraphStyle
    t = k["Table"]([[Paragraph("<font name='Times-Bold' size='24' color='%s'>CALHOUN &amp; CO</font>" % IVORY,
                               ParagraphStyle("t", parent=PS, leading=28))],
                    [Paragraph("<font name='Helvetica-Bold' size='10' color='%s'>%s</font> <font name='Helvetica' size='9' color='%s'>"
                               "&nbsp;&#183;&nbsp; MISSISSIPPI GULF COAST</font>" % (IVORY, _xml(kind), IVORY),
                               ParagraphStyle("t2", parent=PS, leading=13))],
                    [Paragraph("<font name='Helvetica' size='8.5' color='%s'>%s</font>" % (IVORY, _xml(LETTERHEAD_CONTACT)),
                               ParagraphStyle("t3", parent=PS, leading=11))]], colWidths=[W])
    t.setStyle(k["TableStyle"]([("BACKGROUND", (0, 0), (-1, -1), k["navy"]), ("TOPPADDING", (0, 0), (-1, 0), 14),
                                ("BOTTOMPADDING", (0, -1), (-1, -1), 12), ("LINEBELOW", (0, -1), (-1, -1), 3, k["taupe"])]))
    return t


def _meta(k, left: list, right: list, W: float):
    t = k["Table"]([[left, right]], colWidths=[W * 0.6, W * 0.4])
    t.setStyle(k["TableStyle"]([("VALIGN", (0, 0), (-1, -1), "TOP"), ("BACKGROUND", (0, 0), (-1, -1), k["ivory"]),
                                ("BOX", (0, 0), (-1, -1), 0.6, k["taupe"]), ("LEFTPADDING", (0, 0), (-1, -1), 10),
                                ("RIGHTPADDING", (0, 0), (-1, -1), 10), ("TOPPADDING", (0, 0), (-1, -1), 8),
                                ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]))
    return t


def _money_table(k, rows: list[tuple[str, str, bool]], W: float):
    """rows: (label, amount, bold). The last bold row is shaded navy."""
    data, style = [], [("BOX", (0, 0), (-1, -1), 0.6, k["taupe"]), ("TOPPADDING", (0, 0), (-1, -1), 5),
                       ("BOTTOMPADDING", (0, 0), (-1, -1), 5), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]
    for i, (a, b, bold) in enumerate(rows):
        data.append([_P(k, a, "cellb" if bold else "cell"), _P(k, b, "cellrb" if bold else "cellr")])
        style.append(("LINEBELOW", (0, i), (-1, i), 0.3, k["colors"].HexColor("#D9D2C3")))
        if bold:
            style.append(("BACKGROUND", (0, i), (-1, i), k["ivory"]))
    t = k["Table"](data, colWidths=[W * 0.68, W * 0.32])
    t.setStyle(k["TableStyle"](style))
    return t


def _signatures(k, left_title: str, right_title: str, W: float):
    c = lambda s: _P(k, s, "cell")
    t = k["Table"]([[_P(k, left_title, "cellb"), "", _P(k, right_title, "cellb")],
                    [c("Signature: ____________________________"), "", c("Signature: ____________________________")],
                    [c("Name / Title: _________________________"), "", c("Name / Title: _________________________")],
                    [c("Date: ________________"), "", c("Date: ________________")]], colWidths=[W * 0.47, W * 0.06, W * 0.47])
    t.setStyle(k["TableStyle"]([("TOPPADDING", (0, 0), (-1, -1), 9), ("LINEABOVE", (0, 0), (0, 0), 1.5, k["navy"]),
                                ("LINEABOVE", (2, 0), (2, 0), 1.5, k["navy"])]))
    return t


def _build(k, story: list, title: str, footer: str) -> bytes:
    from reportlab.lib.pagesizes import letter
    from reportlab.platypus import SimpleDocTemplate
    inch, colors = k["inch"], k["colors"]

    def frame(canvas, doc):
        canvas.saveState()
        canvas.setStrokeColor(k["taupe"])
        canvas.setLineWidth(0.6)
        canvas.line(0.6 * inch, 0.55 * inch, 7.9 * inch, 0.55 * inch)
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(colors.HexColor("#555B66"))
        canvas.drawString(0.6 * inch, 0.4 * inch, footer[:110])
        canvas.drawRightString(7.9 * inch, 0.4 * inch, f"Page {doc.page}")
        canvas.restoreState()

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=letter, leftMargin=0.6 * inch, rightMargin=0.6 * inch, topMargin=0.5 * inch,
                            bottomMargin=0.75 * inch, title=title, author=CO_NAME, creator=CO_NAME)
    doc.build(story, onFirstPage=frame, onLaterPages=frame)
    return buf.getvalue()


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-") + ".pdf"


def _signed(v: Decimal) -> str:
    return ("+" if v > 0 else "") + _usd(v)


def _aware(dt):
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# ----------------------------------------------------------------------------- change order
def change_order_numbers(session: Session, co: m.ChangeOrder) -> dict:
    job = co.job
    q = select(m.ChangeOrder).where(m.ChangeOrder.company_id == co.company_id, m.ChangeOrder.job_id == co.job_id,
                                    m.ChangeOrder.status == "approved", m.ChangeOrder.id != co.id)
    prev = ZERO
    mine_at = _aware(co.approved_at)
    for o in session.scalars(q):
        if co.status == "approved":
            oa = _aware(o.approved_at)
            earlier = (oa < mine_at) if (oa and mine_at) else (o.co_number < co.co_number)
            if not earlier:
                continue
        prev += Decimal(o.pre_tax_amount or 0)
    orig = money(Decimal(job.pre_tax_contract_amount or 0))
    before = money(orig + prev)
    this = money(Decimal(co.pre_tax_amount or 0))
    after = money(before + this)
    t_before = calculate_ms_contractors_tax(max(before, ZERO), job.project_type)
    t_after = calculate_ms_contractors_tax(max(after, ZERO), job.project_type)
    return {"original": orig, "previous": money(prev), "before": before, "this": this, "after": after,
            "tax_before": t_before.ms_contractors_tax, "tax_after": t_after.ms_contractors_tax,
            "tax_delta": money(t_after.ms_contractors_tax - t_before.ms_contractors_tax), "taxable": t_after.taxable,
            "total_after": t_after.total_with_tax, "tax_reason": t_after.reason}


def change_order_pdf(session: Session, company_id: int, co_id: int) -> tuple[bytes, str]:
    from . import contracts
    co = contracts.get_change_order(session, company_id, co_id)
    job = co.job
    n = change_order_numbers(session, co)
    k = _kit()
    W = 7.3 * k["inch"]
    st_label = {"draft": "DRAFT", "submitted": "SUBMITTED FOR APPROVAL", "approved": "APPROVED", "rejected": "REJECTED"}[co.status]
    when = _aware(co.approved_at) if co.status == "approved" and co.approved_at else None
    left = [_P(k, f"{co.co_number}  {co.title}", "title"), k["Spacer"](1, 4),
            k["Paragraph"]("<b>Project:</b> " + _xml(f"{job.job_number} - {job.name}"), k["st"]["base"]),
            k["Paragraph"]("<b>Owner:</b> " + _xml(job.client_name or "-"), k["st"]["base"]),
            k["Paragraph"]("<b>Location:</b> " + _xml(job.city_state or "-"), k["st"]["base"])]
    right = [k["Paragraph"]("<b>Change Order #</b> " + _xml(co.co_number), k["st"]["right"]),
             k["Paragraph"]("<b>Date:</b> " + _fmt_date((when.date() if when else _today_local()).isoformat()), k["st"]["right"]),
             k["Paragraph"]("<b>Status:</b> " + st_label, k["st"]["right"]),
             k["Paragraph"]("<b>Type:</b> " + ("Commercial" if job.project_type == "commercial" else "Residential"), k["st"]["right"])]
    story = [_plaque(k, "CHANGE ORDER", W), k["Spacer"](1, 10), _meta(k, left, right, W)]
    if co.status == "rejected":
        story += [k["Spacer"](1, 6), _P(k, "This change order was REJECTED. It does not change the contract.", "cellb")]
    story += [_P(k, "Description of the Change", "h2"), _P(k, co.description or co.title)]
    if co.csi_code:
        story.append(_P(k, f"Cost code: Division {co.csi_code} - {CSI_TITLES.get(co.csi_code, '')}", "small"))
    rows = [("Original contract sum (pre-tax)", _usd(n["original"]), False),
            ("Net change by previously approved change orders", _signed(n["previous"]), False),
            ("Contract sum before this change order", _usd(n["before"]), True),
            ("This change order (pre-tax)" + (" - deduct" if n["this"] < 0 else ""), _signed(n["this"]), False),
            ("New contract sum (pre-tax)", _usd(n["after"]), True)]
    if n["taxable"] or n["tax_before"]:
        rows += [("Mississippi contractor's tax change (3.62694%)", _signed(n["tax_delta"]), False),
                 ("Mississippi contractor's tax on the new contract sum", _usd(n["tax_after"]), False)]
    else:
        rows.append(("Mississippi contractor's tax (not applicable)", _usd(0), False))
    rows += [("This change order including tax", _signed(n["this"] + n["tax_delta"]), True),
             ("NEW CONTRACT TOTAL", _usd(n["total_after"]), True)]
    story += [_P(k, "Contract Sum", "h2"), _money_table(k, rows, W), k["Spacer"](1, 3), _P(k, n["tax_reason"], "small")]
    if co.status in ("draft", "submitted"):
        story.append(_P(k, "Not yet approved: the tax is figured as if this change order were approved today.", "small"))
    story += [_P(k, "Contract Time", "h2"),
              _P(k, "The contract time is unchanged unless the description above states a change in days."),
              _P(k, "Agreement", "h2"),
              _P(k, f"The work described above is added to (or deducted from) the contract at the price shown. All other terms "
                    f"of the contract stay the same. {CO_NAME} will proceed with this change once it is signed by the owner.")]
    story.append(k["KeepTogether"]([k["Spacer"](1, 16), _signatures(k, CO_NAME, "Owner: " + (job.client_name or ""), W)]))
    pdf = _build(k, story, f"{CO_NAME} Change Order {co.co_number}", f"{CO_NAME}  |  Change Order {co.co_number}  |  {job.job_number} {job.name}")
    return pdf, _safe(f"Calhoun-Co-Change-Order-{job.job_number}-{co.co_number}")


# ----------------------------------------------------------------------------- purchase orders / subcontracts
def _terms(kind: str, retainage_pct: Decimal) -> list[str]:
    if kind == "po":
        return ["Deliver to the job site above unless noted. Put this PO number on every invoice, delivery ticket and packing slip.",
                "Prices on this order are firm. Any price change, substitution or back-order needs written approval before it ships.",
                "Invoices without this PO number, or over the amount above, are held until they are matched."]
    t = ["Work is per the scope above, the plans and the specifications. Extra work needs a written change order signed before "
         "the work starts; no change order, no payment for extra work.",
         "Before any payment: current certificates of insurance (general liability, workers' comp, auto), a W-9, and a "
         "Mississippi contractor license where the work requires one. An expired document puts payments on hold.",
         "Each pay application covers work in place through its date and comes with a lien waiver for the previous payment."]
    if retainage_pct > 0:
        t.append(f"Retainage of {float(retainage_pct):g}% is held from each payment and released at completion, after the punch list "
                 "is signed off and a final lien waiver is received.")
    return t


def _commit_doc(k, *, kind: str, number: str, vendor: str, job: m.Job, csi: str, cost_type: str, issued, description: str,
                original: Decimal, changes: Decimal, retainage_pct: Decimal, billed: Decimal, status: str) -> list:
    W = 7.3 * k["inch"]
    label = "PURCHASE ORDER" if kind == "po" else "SUBCONTRACT"
    left = [_P(k, vendor or "-", "title"), k["Spacer"](1, 4),
            k["Paragraph"]("<b>Project:</b> " + _xml(f"{job.job_number} - {job.name}"), k["st"]["base"]),
            k["Paragraph"]("<b>Location:</b> " + _xml(job.city_state or "-"), k["st"]["base"]),
            k["Paragraph"]("<b>Cost code:</b> " + _xml(f"Division {csi} - {CSI_TITLES.get(csi, '')}"
                                                       + (f" ({cost_type})" if cost_type else "")), k["st"]["base"])]
    right = [k["Paragraph"](("<b>PO #</b> " if kind == "po" else "<b>Subcontract #</b> ") + _xml(number), k["st"]["right"]),
             k["Paragraph"]("<b>Date:</b> " + _fmt_date((issued or _today_local()).isoformat()), k["st"]["right"]),
             k["Paragraph"]("<b>Status:</b> " + _xml(status.replace("_", " ").title()), k["st"]["right"])]
    revised = money(original + changes)
    rows = [("Original amount", _usd(original), False), ("Approved changes", _signed(changes), False),
            ("Revised amount", _usd(revised), True)]
    if retainage_pct > 0:
        rows.append(("Retainage held on each payment", f"{float(retainage_pct):g}%", False))
    if billed:
        rows += [("Billed to date", _usd(billed), False), ("Balance to finish", _usd(money(revised - billed)), True)]
    story = [_plaque(k, label, W), k["Spacer"](1, 10), _meta(k, left, right, W),
             _P(k, "Scope / Items" if kind == "po" else "Scope of Work", "h2"), _P(k, description or "-"),
             _P(k, "Amount", "h2"), _money_table(k, rows, W), _P(k, "Key Terms", "h2")]
    for i, t in enumerate(_terms(kind, retainage_pct), 1):
        story.append(_P(k, f"{i}. {t}"))
    story.append(k["KeepTogether"]([k["Spacer"](1, 16), _signatures(k, CO_NAME, ("Vendor: " if kind == "po" else "Subcontractor: ") + (vendor or ""), W)]))
    return story


def commitment_pdf(session: Session, company_id: int, commitment_id: int) -> tuple[bytes, str]:
    from . import accounting
    c = accounting.get_commitment(session, company_id, commitment_id)
    job = session.get(m.Job, c.job_id)
    kind = "subcontract" if c.kind == "subcontract" else "po"
    number = c.number or (("PO-" if kind == "po" else "SC-") + str(c.id))
    k = _kit()
    story = _commit_doc(k, kind=kind, number=number, vendor=c.vendor_name, job=job, csi=c.csi_division,
                        cost_type=(c.cost_type or "").title(), issued=c.issued_date, description=c.description or "",
                        original=Decimal(c.original_amount or 0), changes=Decimal(c.approved_co_amount or 0),
                        retainage_pct=Decimal(c.retainage_pct or 0), billed=Decimal(c.billed_to_date or 0), status=c.status)
    label = "Purchase Order" if kind == "po" else "Subcontract"
    pdf = _build(k, story, f"{CO_NAME} {label} {number}", f"{CO_NAME}  |  {label} {number}  |  {job.job_number} {job.name}")
    return pdf, _safe(f"Calhoun-Co-{label.replace(' ', '-')}-{job.job_number}-{number}")


def subcontract_pdf(session: Session, company_id: int, sub_id: int) -> tuple[bytes, str]:
    from . import contracts
    s = contracts.get_subcontract(session, company_id, sub_id)
    d = contracts.serialize_subcontract(session, s)
    job = s.job
    number = f"SC-{job.job_number}-{s.id}"
    k = _kit()
    created = s.created_at.date() if s.created_at else None
    story = _commit_doc(k, kind="subcontract", number=number, vendor=s.subcontractor_name, job=job, csi=s.csi_code,
                        cost_type="Subcontract", issued=created, description=s.trade_description or "",
                        original=Decimal(str(d["original_amount"])), changes=Decimal(str(d["approved_changes"])),
                        retainage_pct=Decimal(s.retainage_pct or 0),
                        billed=Decimal(str(d["billed_to_date"] or 0)), status=s.status)
    pdf = _build(k, story, f"{CO_NAME} Subcontract {number}", f"{CO_NAME}  |  Subcontract {number}  |  {job.job_number} {job.name}")
    return pdf, _safe(f"Calhoun-Co-Subcontract-{number}")
