"""v8.62.0: Bid leveling - for one bid, compare the invited subs' quotes side by side, grouped by CSI MasterFormat
division and scope. Each group shows every invited sub (status, quote), the low quote, the spread (high - low), inclusions /
exclusions notes, and the sub picked (selected) for that scope. The Bid leveling sheet PDF carries Calhoun & Co branding."""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Optional

from sqlalchemy.orm import Session

from .. import models as m
from . import bids as bids_svc
from .operations import ValidationError, audit

CSI_NAMES = {
    "00": "Procurement and Contracting", "01": "General Requirements", "02": "Existing Conditions", "03": "Concrete",
    "04": "Masonry", "05": "Metals", "06": "Wood, Plastics, and Composites", "07": "Thermal and Moisture Protection",
    "08": "Openings", "09": "Finishes", "10": "Specialties", "11": "Equipment", "12": "Furnishings",
    "13": "Special Construction", "14": "Conveying Equipment", "21": "Fire Suppression", "22": "Plumbing",
    "23": "Heating, Ventilating, and Air Conditioning (HVAC)", "25": "Integrated Automation", "26": "Electrical",
    "27": "Communications", "28": "Electronic Safety and Security", "31": "Earthwork", "32": "Exterior Improvements",
    "33": "Utilities",
}


def _div(v: Optional[str]) -> str:
    s = "".join(ch for ch in str(v or "") if ch.isdigit())
    return s[:2].zfill(2) if s else ""


def group_key(i: m.BidInvite) -> tuple[str, str]:
    return _div(i.csi_division), " ".join(str(i.scope or "").split()).lower()


def group_label(div: str, scope: str) -> str:
    base = ("CSI " + div + (" - " + CSI_NAMES[div] if div in CSI_NAMES else "")) if div else "No CSI division"
    return base + (" / " + scope if scope else "")


def _f(v: Any) -> Optional[float]:
    return float(v) if v is not None else None


def leveling(session: Session, cid: int, bid_id: int) -> dict:
    b = bids_svc.get_bid(session, cid, bid_id)
    inv = bids_svc._invites(session, b.id)
    groups: dict[tuple[str, str], list[m.BidInvite]] = {}
    names: dict[tuple[str, str], str] = {}
    for i in inv:
        k = group_key(i)
        groups.setdefault(k, []).append(i)
        if k not in names:
            names[k] = " ".join(str(i.scope or "").split())
    out = []
    sel_total = Decimal("0")
    low_total = Decimal("0")
    for k in sorted(groups, key=lambda k: (k[0] == "", k[0], k[1])):
        rows = groups[k]
        quotes = [i for i in rows if i.status == "quote_received" and i.quote_amount is not None]
        low = min((Decimal(str(i.quote_amount)) for i in quotes), default=None)
        high = max((Decimal(str(i.quote_amount)) for i in quotes), default=None)
        sel = next((i for i in rows if i.selected), None)
        if low is not None:
            low_total += low
        if sel is not None and sel.quote_amount is not None:
            sel_total += Decimal(str(sel.quote_amount))
        elif low is not None:
            sel_total += low
        subs = []
        for i in sorted(rows, key=lambda i: (i.quote_amount is None or i.status != "quote_received",
                                             Decimal(str(i.quote_amount or 0)), i.sub_name.lower())):
            q = Decimal(str(i.quote_amount)) if (i.status == "quote_received" and i.quote_amount is not None) else None
            subs.append({"invite_id": i.id, "sub_name": i.sub_name, "contact": i.contact, "status": i.status,
                         "quote_amount": _f(q), "is_low": q is not None and low is not None and q == low,
                         "over_low": _f(q - low) if (q is not None and low is not None) else None,
                         "inclusions": i.inclusions, "exclusions": i.exclusions, "notes": i.notes,
                         "selected": bool(i.selected), "csi_division": i.csi_division, "scope": i.scope})
        out.append({"key": k[0] + "|" + k[1], "csi_division": k[0] or None, "scope": names[k] or None,
                    "label": group_label(k[0], names[k]), "subs": subs, "quote_count": len(quotes),
                    "low_quote": _f(low), "low_subs": [i.sub_name for i in quotes if Decimal(str(i.quote_amount)) == low],
                    "high_quote": _f(high), "spread": _f(high - low) if low is not None else None,
                    "selected_invite_id": sel.id if sel else None, "selected_sub": sel.sub_name if sel else None,
                    "selected_amount": _f(sel.quote_amount) if sel is not None else None})
    bid = bids_svc.serialize_bid(session, b)
    return {"bid_id": b.id, "project_name": b.project_name, "owner_gc": b.owner_gc, "due_local": bid["due_local"],
            "amount": bid["amount"], "outcome": b.outcome, "groups": out,
            "low_total": float(low_total), "selected_total": float(sel_total),
            "groups_without_selection": [g["label"] for g in out if not g["selected_invite_id"]]}


def _txt(v: Any, mx: int) -> Optional[str]:
    if v is None:
        return None
    s = str(v).strip()
    return s[:mx] or None


def update_leveling(session: Session, cid: int, invite_id: int, data: dict, actor: str = "unknown",
                    channel: str = "api") -> dict:
    """Set scope / inclusions / exclusions, and pick (or unpick) this sub for its scope. Picking one sub unpicks the others
    in the same CSI division + scope group."""
    i = bids_svc.get_invite(session, cid, invite_id)
    changed: dict = {}
    if "scope" in data:
        i.scope = _txt(data["scope"], 120); changed["scope"] = i.scope
    if "csi_division" in data:
        i.csi_division = _txt(data["csi_division"], 20); changed["csi_division"] = i.csi_division
    for f in ("inclusions", "exclusions"):
        if f in data:
            setattr(i, f, _txt(data[f], 2000)); changed[f] = getattr(i, f)
    if "selected" in data and data["selected"] is not None:
        want = data["selected"] in (True, "true", "True", 1, "1", "yes")
        if want:
            k = group_key(i)
            for o in bids_svc._invites(session, i.bid_id):
                if o.id != i.id and group_key(o) == k and o.selected:
                    o.selected = False
        i.selected = want
        changed["selected"] = want
    if not changed:
        raise ValidationError("Nothing to change: send scope, inclusions, exclusions or selected")
    session.flush()
    audit(session, cid, "bid.leveling_update", "bid", i.bid_id, actor, channel,
          {"invite_id": i.id, "sub_name": i.sub_name, **{k: str(v) for k, v in changed.items()}})
    return leveling(session, cid, i.bid_id)


def _usd(v: Any) -> str:
    if v is None:
        return "-"
    d = Decimal(str(v))
    return ("-$" if d < 0 else "$") + f"{abs(d):,.2f}"


def leveling_pdf(session: Session, cid: int, bid_id: int) -> tuple[bytes, str]:
    from xml.sax.saxutils import escape as _xml
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_RIGHT
    from reportlab.lib.pagesizes import letter, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from .estimating import NAVY, IVORY, TAUPE, LETTERHEAD_CONTACT, _today_local, _fmt_date
    import io

    L = leveling(session, cid, bid_id)
    navy, ivory, taupe = colors.HexColor(NAVY), colors.HexColor(IVORY), colors.HexColor(TAUPE)
    ink = colors.HexColor("#1F2430")
    ss = getSampleStyleSheet()
    base = ParagraphStyle("b", parent=ss["Normal"], fontName="Helvetica", fontSize=8.6, leading=11, textColor=ink)
    small = ParagraphStyle("s", parent=base, fontSize=7.6, leading=9.6, textColor=colors.HexColor("#555B66"))
    h2 = ParagraphStyle("h2", parent=base, fontName="Times-Bold", fontSize=12, leading=15, textColor=navy, spaceBefore=8, spaceAfter=3)
    cellb = ParagraphStyle("cb", parent=base, fontName="Helvetica-Bold", textColor=navy)
    right = ParagraphStyle("r", parent=base, alignment=TA_RIGHT)
    rblue = ParagraphStyle("rb", parent=right, fontName="Helvetica-Bold", textColor=navy)

    def P(t: Any, st=base) -> Paragraph:
        return Paragraph(_xml(str(t if t is not None else "")).replace("\n", "<br/>"), st)

    W = 10.0 * inch
    story: list = []
    plaque = Table([[Paragraph("<font name='Times-Bold' size='22' color='%s'>CALHOUN &amp; CO</font>" % IVORY,
                               ParagraphStyle("t", alignment=TA_CENTER, leading=26))],
                    [Paragraph("<font name='Helvetica' size='9' color='%s'>BID LEVELING SHEET &nbsp;&#183;&nbsp; "
                               "MISSISSIPPI GULF COAST</font>" % IVORY, ParagraphStyle("t2", alignment=TA_CENTER, leading=12))],
                    [Paragraph("<font name='Helvetica' size='8.5' color='%s'>%s</font>" % (IVORY, _xml(LETTERHEAD_CONTACT)),
                               ParagraphStyle("t3", alignment=TA_CENTER, leading=11))]], colWidths=[W])
    plaque.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), navy), ("TOPPADDING", (0, 0), (-1, 0), 12),
                                ("BOTTOMPADDING", (0, -1), (-1, -1), 10), ("LINEBELOW", (0, -1), (-1, -1), 3, taupe)]))
    story += [plaque, Spacer(1, 8)]
    meta = Table([[
        [P(L["project_name"], ParagraphStyle("tt", parent=base, fontName="Times-Bold", fontSize=14, leading=18, textColor=navy)),
         Paragraph("<b>Owner / GC:</b> " + _xml(L["owner_gc"] or "-"), base),
         Paragraph("<b>Due:</b> " + _xml(L["due_local"] or "-"), base)],
        [Paragraph(f"<b>Bid #</b> {L['bid_id']}", right),
         Paragraph(f"<b>Date:</b> {_fmt_date(_today_local().isoformat())}", right),
         Paragraph(f"<b>Our bid amount:</b> {_usd(L['amount'])}", right),
         Paragraph(f"<b>Outcome:</b> {_xml(str(L['outcome']).replace('_', '-'))}", right)],
    ]], colWidths=[W * 0.62, W * 0.38])
    meta.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("BACKGROUND", (0, 0), (-1, -1), ivory),
                              ("BOX", (0, 0), (-1, -1), 0.6, taupe), ("LEFTPADDING", (0, 0), (-1, -1), 10),
                              ("RIGHTPADDING", (0, 0), (-1, -1), 10), ("TOPPADDING", (0, 0), (-1, -1), 6),
                              ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    story += [meta]
    if not L["groups"]:
        story += [Spacer(1, 10), P("No subs have been invited on this bid yet.")]
    for g in L["groups"]:
        rows = [[P("Sub / supplier", cellb), P("Status", cellb), P("Quote", rblue), P("Over low", right),
                 P("Inclusions", cellb), P("Exclusions", cellb), P("Picked", cellb)]]
        style = [("BACKGROUND", (0, 0), (-1, 0), ivory), ("LINEBELOW", (0, 0), (-1, 0), 1.0, navy),
                 ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 1), (-1, -1), 0.3, taupe),
                 ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]
        for n, s in enumerate(g["subs"], start=1):
            st = bids_svc_status(s["status"])
            rows.append([P(s["sub_name"] + (" (low)" if s["is_low"] else "")), P(st),
                         P(_usd(s["quote_amount"]), right), P(_usd(s["over_low"]) if s["over_low"] else "-", right),
                         P(s["inclusions"] or "-", small), P(s["exclusions"] or s["notes"] or "-", small),
                         P("YES" if s["selected"] else "", cellb)])
            if s["selected"]:
                style.append(("BACKGROUND", (0, n), (-1, n), colors.HexColor("#E8F0E4")))
        t = Table(rows, colWidths=[W * 0.20, W * 0.12, W * 0.12, W * 0.10, W * 0.21, W * 0.19, W * 0.06], repeatRows=1)
        t.setStyle(TableStyle(style))
        summ = (f"Low quote {_usd(g['low_quote'])}" + (f" ({', '.join(g['low_subs'])})" if g["low_subs"] else "")
                + f"  |  Spread {_usd(g['spread'])}  |  Quotes {g['quote_count']}"
                + f"  |  Picked: {g['selected_sub'] or 'none yet'}")
        story.append(KeepTogether([P(g["label"], h2), t, Spacer(1, 2), P(summ, small)]))
    story += [Spacer(1, 10),
              P(f"Total of low quotes: {_usd(L['low_total'])}    |    Total with picked subs (low quote where none picked): "
                f"{_usd(L['selected_total'])}", cellb)]
    if L["groups_without_selection"]:
        story.append(P("No sub picked yet for: " + ", ".join(L["groups_without_selection"]), small))
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(letter), leftMargin=0.5 * inch, rightMargin=0.5 * inch,
                            topMargin=0.45 * inch, bottomMargin=0.45 * inch, title="Bid leveling sheet - " + L["project_name"],
                            author="Calhoun & Co")
    doc.build(story)
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in L["project_name"])[:60].strip("-") or "bid"
    return buf.getvalue(), f"bid-leveling-{L['bid_id']}-{safe}.pdf"


def bids_svc_status(s: str) -> str:
    return {"invited": "Invited", "bidding": "Bidding", "declined": "Declined", "quote_received": "Quote received"}.get(s, s)
