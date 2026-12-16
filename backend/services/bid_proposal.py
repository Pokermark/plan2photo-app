"""v8.64.0: Bid proposal - the owner-facing price built from a leveled bid.

Starts from the picked sub's quote for each CSI division / scope (the low quote where none is picked yet), plus
self-performed line items and general conditions. Markup, overhead and fee percentages are applied in turn
(overhead on cost, markup on cost + overhead, fee on cost + overhead + markup); optional contingency is a percentage of
cost. Mississippi contractor's tax = pre-tax total x 3.62694% (x 1.0362694) only when the bid is commercial and the
pre-tax total is over $10,000. Residential: no contractor's tax. No contract type chosen: no tax figured, shown as such.
Alternates are listed separately and are not in the total."""
from __future__ import annotations

import io
import json
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from . import bid_leveling as lvl
from . import bids as bids_svc
from .estimating import MS_TAX_RATE, MS_TAX_THRESHOLD
from .operations import ValidationError, audit

TAX_LABEL = "MS contractor's tax (3.5%, incl. tax on tax)"
PCTS = ("overhead_pct", "markup_pct", "fee_pct", "contingency_pct")
DEFAULTS = {"overhead_pct": 10.0, "markup_pct": 0.0, "fee_pct": 0.0, "contingency_pct": 0.0, "general_conditions": 0.0,
            "validity_days": 30, "cover_letter": "", "self_items": [], "alternates": [], "exclusions_extra": "",
            "inclusions_extra": ""}


def _d(v: Any, name: str) -> Decimal:
    try:
        d = Decimal(str(v if v not in (None, "") else 0).replace("$", "").replace(",", ""))
    except InvalidOperation:
        raise ValidationError(f"{name} must be a number")
    if d < 0:
        raise ValidationError(f"{name} can't be negative")
    return d


def _amt(v: Any, name: str, allow_negative: bool) -> Decimal:
    # v8.64.0: deduct alternates may be negative
    if v in (None, ""):
        return Decimal("0")
    try:
        d = Decimal(str(v).replace("$", "").replace(",", "").strip())
    except Exception:
        raise ValidationError(f"{name} must be a number")
    if not d.is_finite() or (d < 0 and not allow_negative):
        raise ValidationError(f"{name} can't be negative")
    return d


def r2(v: Decimal) -> Decimal:
    from decimal import ROUND_HALF_UP
    return Decimal(v).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def get_settings(b: m.Bid) -> dict:
    out = dict(DEFAULTS)
    try:
        saved = json.loads(b.proposal_json) if b.proposal_json else {}
    except (TypeError, ValueError):
        saved = {}
    out.update({k: v for k, v in saved.items() if k in DEFAULTS})
    return out


def _clean_items(v: Any, name: str) -> list[dict]:
    if v in (None, ""):
        return []
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            raise ValidationError(f"{name} must be a list")
    if not isinstance(v, list):
        raise ValidationError(f"{name} must be a list")
    out = []
    for it in v[:100]:
        if not isinstance(it, dict):
            raise ValidationError(f"{name} entries must be objects")
        desc = " ".join(str(it.get("description") or "").split())[:300]
        if not desc:
            continue
        out.append({"description": desc, "csi_division": str(it.get("csi_division") or "").strip()[:20],
                    "amount": float(r2(_amt(it.get("amount"), f"{name} amount", name == "alternates")))})
    return out


def save_settings(session: Session, cid: int, bid_id: int, data: dict, actor: str = "unknown", channel: str = "api") -> dict:
    b = bids_svc.get_bid(session, cid, bid_id)
    cur = get_settings(b)
    changed = {}
    for k in PCTS:
        if k in data and data[k] is not None:
            v = _d(data[k], k)
            if v > 100:
                raise ValidationError(f"{k} can't be over 100%")
            cur[k] = float(v); changed[k] = cur[k]
    if "general_conditions" in data and data["general_conditions"] is not None:
        cur["general_conditions"] = float(r2(_d(data["general_conditions"], "general_conditions")))
        changed["general_conditions"] = cur["general_conditions"]
    if "validity_days" in data and data["validity_days"] is not None:
        try:
            n = int(data["validity_days"])
        except (TypeError, ValueError):
            raise ValidationError("validity_days must be a whole number")
        if not 1 <= n <= 365:
            raise ValidationError("validity_days must be between 1 and 365")
        cur["validity_days"] = n; changed["validity_days"] = n
    for k in ("cover_letter", "exclusions_extra", "inclusions_extra"):
        if k in data and data[k] is not None:
            cur[k] = str(data[k]).strip()[:4000]; changed[k] = cur[k][:80]
    for k in ("self_items", "alternates"):
        if k in data and data[k] is not None:
            cur[k] = _clean_items(data[k], k); changed[k] = len(cur[k])
    if not changed:
        raise ValidationError("Nothing to change on the proposal")
    b.proposal_json = json.dumps(cur)
    session.flush()
    audit(session, cid, "bid.proposal_update", "bid", b.id, actor, channel, {k: str(v) for k, v in changed.items()})
    return proposal(session, cid, bid_id)


def _div(v: Any) -> str:
    s = "".join(ch for ch in str(v or "") if ch.isdigit())
    return s[:2].zfill(2) if s else ""


def proposal(session: Session, cid: int, bid_id: int) -> dict:
    b = bids_svc.get_bid(session, cid, bid_id)
    L = lvl.leveling(session, cid, bid_id)
    st = get_settings(b)
    divs: dict[str, dict] = {}

    def bucket(dv: str) -> dict:
        if dv not in divs:
            divs[dv] = {"csi_division": dv or None,
                        "label": ("CSI " + dv + (" - " + lvl.CSI_NAMES[dv] if dv in lvl.CSI_NAMES else "")) if dv else "No CSI division",
                        "subs": [], "subs_total": Decimal("0"), "self_items": [], "self_total": Decimal("0")}
        return divs[dv]

    inclusions, exclusions, unpicked = [], [], []
    for g in L["groups"]:
        pick = next((s for s in g["subs"] if s["selected"]), None)
        basis = "picked"
        if pick is None or pick["quote_amount"] is None:
            pick = next((s for s in g["subs"] if s["is_low"]), None)
            basis = "low quote (none picked)"
            unpicked.append(g["label"])
        if pick is None:
            continue
        bk = bucket(g["csi_division"] or "")
        amt = r2(Decimal(str(pick["quote_amount"])))
        bk["subs"].append({"scope": g["scope"], "group": g["label"], "sub_name": pick["sub_name"], "amount": float(amt),
                           "basis": basis, "inclusions": pick["inclusions"], "exclusions": pick["exclusions"]})
        bk["subs_total"] += amt
        who = f"{g['label']} ({pick['sub_name']})"
        if pick["inclusions"]:
            inclusions.append(f"{who}: {pick['inclusions']}")
        if pick["exclusions"]:
            exclusions.append(f"{who}: {pick['exclusions']}")
    for it in st["self_items"]:
        bk = bucket(_div(it.get("csi_division")))
        bk["self_items"].append(it)
        bk["self_total"] += Decimal(str(it["amount"]))
    rows = []
    for dv in sorted(divs, key=lambda x: (x == "", x)):
        bk = divs[dv]
        rows.append({**bk, "subs_total": float(bk["subs_total"]), "self_total": float(bk["self_total"]),
                     "total": float(bk["subs_total"] + bk["self_total"])})
    subs_total = sum((Decimal(str(r["subs_total"])) for r in rows), Decimal("0"))
    self_total = sum((Decimal(str(r["self_total"])) for r in rows), Decimal("0"))
    gc = r2(_d(st["general_conditions"], "general_conditions"))
    cost = r2(subs_total + self_total + gc)
    oh_p, mk_p, fee_p, ct_p = (Decimal(str(st[k] or 0)) for k in PCTS)
    overhead = r2(cost * oh_p / 100)
    markup = r2((cost + overhead) * mk_p / 100)
    fee = r2((cost + overhead + markup) * fee_p / 100)
    contingency = r2(cost * ct_p / 100)
    pre_tax = r2(cost + overhead + markup + fee + contingency)
    ctype = b.project_type or ""
    chosen = ctype in ("commercial", "residential")
    applies = chosen and ctype == "commercial" and pre_tax > MS_TAX_THRESHOLD
    tax = r2(pre_tax * MS_TAX_RATE) if applies else Decimal("0.00")
    total = r2(pre_tax + tax)
    if not chosen:
        reason = "Choose commercial or residential on the bid - no contractor's tax figured yet"
    elif applies:
        reason = "Commercial contract over $10,000: pre-tax total x 3.62694% (x 1.0362694)"
    elif ctype == "residential":
        reason = "Residential contract: no Mississippi contractor's tax"
    else:
        reason = "Commercial contract of $10,000 or less: no Mississippi contractor's tax"
    if st["inclusions_extra"]:
        inclusions.append(st["inclusions_extra"])
    if st["exclusions_extra"]:
        exclusions.append(st["exclusions_extra"])
    f = float
    return {"bid_id": b.id, "project_name": b.project_name, "owner_gc": b.owner_gc, "location": b.location,
            "project_type": ctype, "due_local": bids_svc.serialize_bid(session, b)["due_local"],
            "divisions": rows, "subs_total": f(subs_total), "self_performed_total": f(self_total),
            "general_conditions": f(gc), "cost_subtotal": f(cost),
            "overhead_pct": f(oh_p), "overhead_amount": f(overhead), "markup_pct": f(mk_p), "markup_amount": f(markup),
            "fee_pct": f(fee_p), "fee_amount": f(fee), "contingency_pct": f(ct_p), "contingency_amount": f(contingency),
            "pre_tax_total": f(pre_tax), "ms_tax_applies": applies, "ms_contractor_tax": f(tax), "ms_tax_label": TAX_LABEL,
            "ms_tax_reason": reason, "contract_type_missing": not chosen, "total": f(total),
            "alternates": st["alternates"], "validity_days": st["validity_days"], "cover_letter": st["cover_letter"],
            "inclusions": inclusions, "exclusions": exclusions, "scopes_using_low_quote": unpicked,
            "settings": st}


def _usd(v: Any) -> str:
    d = r2(Decimal(str(v or 0)))
    return ("-$" if d < 0 else "$") + f"{abs(d):,.2f}"


def proposal_pdf(session: Session, cid: int, bid_id: int) -> tuple[bytes, str]:
    from xml.sax.saxutils import escape as _xml
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_RIGHT
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import KeepTogether, ListFlowable, ListItem, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from .estimating import NAVY, IVORY, TAUPE, LETTERHEAD_CONTACT, _today_local, _fmt_date

    P0 = proposal(session, cid, bid_id)
    navy, ivory, taupe = colors.HexColor(NAVY), colors.HexColor(IVORY), colors.HexColor(TAUPE)
    ink = colors.HexColor("#1F2430")
    ss = getSampleStyleSheet()
    base = ParagraphStyle("b", parent=ss["Normal"], fontName="Helvetica", fontSize=9.5, leading=13, textColor=ink)
    small = ParagraphStyle("s", parent=base, fontSize=8, leading=10.5, textColor=colors.HexColor("#555B66"))
    h2 = ParagraphStyle("h2", parent=base, fontName="Times-Bold", fontSize=13, leading=16, textColor=navy, spaceBefore=6, spaceAfter=3)
    right = ParagraphStyle("r", parent=base, alignment=TA_RIGHT)
    cell = ParagraphStyle("c", parent=base, fontSize=9, leading=12)
    cellb = ParagraphStyle("cb", parent=cell, fontName="Helvetica-Bold", textColor=navy)
    cellr = ParagraphStyle("cr", parent=cell, alignment=TA_RIGHT)
    cellrb = ParagraphStyle("crb", parent=cellr, fontName="Helvetica-Bold", textColor=navy)

    def P(t: Any, st=base) -> Paragraph:
        return Paragraph(_xml(str(t if t is not None else "")).replace("\n", "<br/>"), st)

    W = 7.3 * inch
    story: list = []
    plaque = Table([[Paragraph("<font name='Times-Bold' size='24' color='%s'>CALHOUN &amp; CO</font>" % IVORY,
                               ParagraphStyle("t", alignment=TA_CENTER, leading=28))],
                    [Paragraph("<font name='Helvetica' size='9' color='%s'>CONSTRUCTION PROPOSAL &nbsp;&#183;&nbsp; "
                               "MISSISSIPPI GULF COAST</font>" % IVORY, ParagraphStyle("t2", alignment=TA_CENTER, leading=12))],
                    [Paragraph("<font name='Helvetica' size='8.5' color='%s'>%s</font>" % (IVORY, _xml(LETTERHEAD_CONTACT)),
                               ParagraphStyle("t3", alignment=TA_CENTER, leading=11))]], colWidths=[W])
    plaque.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), navy), ("TOPPADDING", (0, 0), (-1, 0), 16),
                                ("BOTTOMPADDING", (0, -1), (-1, -1), 14), ("LINEBELOW", (0, -1), (-1, -1), 3, taupe)]))
    story += [plaque, Spacer(1, 12)]
    today = _fmt_date(_today_local().isoformat())
    story += [P(today), Spacer(1, 6), P(P0["owner_gc"] or "Owner / General Contractor"), Spacer(1, 8),
              P("Re: Proposal - " + P0["project_name"] + ((" - " + P0["location"]) if P0["location"] else ""), cellb), Spacer(1, 8)]
    letter_txt = P0["cover_letter"] or (
        "Thank you for the opportunity to propose on " + P0["project_name"] + ". Our price is based on the subcontractor "
        "quotes we leveled for each scope of work, together with the work Calhoun & Co will perform ourselves. "
        "The division summary, inclusions, exclusions and any alternates follow. We look forward to working with you.")
    story += [P("Dear " + (P0["owner_gc"] or "Owner / General Contractor") + ","), Spacer(1, 4), P(letter_txt), Spacer(1, 6)]
    story += [P("Proposed contract price: " + _usd(P0["total"]) + (" (includes Mississippi contractor's tax)" if P0["ms_tax_applies"] else ""), cellb),
              P(f"This proposal is valid for {P0['validity_days']} days from the date above.", small), Spacer(1, 6),
              P("Sincerely,"), P("Calhoun & Co"), PageBreak()]

    story += [P("Division Summary", h2)]
    rows = [[P("CSI division", cellb), P("Scope / description", cellb), P("Amount", cellrb)]]
    for d in P0["divisions"]:
        first = True
        for s in d["subs"]:
            desc = (s["scope"] + " - " if s["scope"] else "") + s["sub_name"] + ("" if s["basis"] == "picked" else " *")
            rows.append([P(d["label"] if first else ""), P(desc, cell), P(_usd(s["amount"]), cellr)])
            first = False
        for it in d["self_items"]:
            rows.append([P(d["label"] if first else ""), P(it["description"] + ("" if "self-performed" in it["description"].lower() else " (self-performed)"), cell), P(_usd(it["amount"]), cellr)])
            first = False
        rows.append([P(""), P("Division total", cellb), P(_usd(d["total"]), cellrb)])
    if P0["general_conditions"]:
        rows.append([P("General conditions", cellb), P(""), P(_usd(P0["general_conditions"]), cellr)])
    rows.append([P("Cost subtotal", cellb), P(""), P(_usd(P0["cost_subtotal"]), cellrb)])
    for lbl, pct, amt in (("Overhead", P0["overhead_pct"], P0["overhead_amount"]), ("Markup", P0["markup_pct"], P0["markup_amount"]),
                          ("Fee", P0["fee_pct"], P0["fee_amount"]), ("Contingency", P0["contingency_pct"], P0["contingency_amount"])):
        if pct or amt:
            rows.append([P(f"{lbl} ({pct:g}%)"), P(""), P(_usd(amt), cellr)])
    rows.append([P("Pre-tax total", cellb), P(""), P(_usd(P0["pre_tax_total"]), cellrb)])
    if P0["ms_tax_applies"]:
        rows.append([P(TAX_LABEL), P(""), P(_usd(P0["ms_contractor_tax"]), cellr)])
    rows.append([P("Total proposal price", cellb), P(""), P(_usd(P0["total"]), cellrb)])
    t = Table(rows, colWidths=[W * 0.36, W * 0.44, W * 0.20], repeatRows=1)
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), ivory), ("LINEBELOW", (0, 0), (-1, 0), 1.2, navy),
                           ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
                           ("LINEABOVE", (0, -1), (-1, -1), 1.0, navy),
                           ("BACKGROUND", (0, -1), (-1, -1), ivory)]))
    story += [t]
    if P0["scopes_using_low_quote"]:
        story.append(P("* No sub picked yet for this scope; the low quote is used.", small))
    if not P0["ms_tax_applies"]:
        story.append(P(P0["ms_tax_reason"] + ".", small))

    def bullets(title, items, empty):
        story.append(P(title, h2))
        if items:
            story.append(ListFlowable([ListItem(P(x), leftIndent=12) for x in items], bulletType="bullet", start="•"))
        else:
            story.append(P(empty, small))
    bullets("Inclusions", P0["inclusions"], "Per the plans and specifications.")
    bullets("Exclusions", P0["exclusions"], "None noted.")
    alt_at = len(story)
    story.append(P("Alternates", h2))
    if P0["alternates"]:
        ar = [[P("Alternate", cellb), P("Add / deduct", cellrb)]]
        for a in P0["alternates"]:
            ar.append([P(a["description"]), P(_usd(a["amount"]), cellr)])
        at = Table(ar, colWidths=[W * 0.75, W * 0.25])
        at.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), ivory), ("LINEBELOW", (0, 0), (-1, 0), 1.0, navy)]))
        story += [at, P("Alternates are not included in the total proposal price.", small)]
    else:
        story.append(P("None.", small))
    story += [P("Validity", h2), P(f"This proposal is valid for {P0['validity_days']} days from {today}.")]
    sig = Table([[P("Respectfully submitted,"), P("Accepted by,")],
                 [Spacer(1, 10), Spacer(1, 10)],
                 [P("________________________________"), P("________________________________")],
                 [P("Calhoun & Co - authorized signature / date", small), P((P0["owner_gc"] or "Owner") + " - signature / date", small)]],
                colWidths=[W * 0.5, W * 0.5])
    sig.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 1), ("BOTTOMPADDING", (0, 0), (-1, -1), 1)]))
    story += [Spacer(1, 6), KeepTogether(sig)]
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=letter, leftMargin=0.6 * inch, rightMargin=0.6 * inch, topMargin=0.5 * inch,
                            bottomMargin=0.4 * inch, title="Proposal - " + P0["project_name"], author="Calhoun & Co")
    import copy
    fresh_story = copy.deepcopy(story)
    doc.build(story)
    # v8.64.0: never leave the signature lines alone on the last page - start that page with Alternates instead
    try:
        from pypdf import PdfReader
        pages = [pg.extract_text() or "" for pg in PdfReader(io.BytesIO(buf.getvalue())).pages]
        if len(pages) > 2 and "signature" in pages[-1] and "Alternates" not in pages[-1] and "Validity" not in pages[-1]:
            story = fresh_story
            story.insert(alt_at, PageBreak())
            buf = io.BytesIO()
            doc = SimpleDocTemplate(buf, pagesize=letter, leftMargin=0.6 * inch, rightMargin=0.6 * inch, topMargin=0.5 * inch,
                                    bottomMargin=0.4 * inch, title="Proposal - " + P0["project_name"], author="Calhoun & Co")
            doc.build(story)
    except Exception:
        pass
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in P0["project_name"])[:60].strip("-") or "bid"
    return buf.getvalue(), f"bid-proposal-{P0['bid_id']}-{safe}.pdf"
