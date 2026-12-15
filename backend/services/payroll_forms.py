"""v8.28.0: printable payroll WORKSHEETS filled from final paychecks: Form 941 (quarterly), W-2 (one block per employee)
and the Mississippi annual reconciliation (MS DOR Form 89-140). These are worksheets to transcribe or to check a payroll
service's filing - NOT official forms (the official layouts were not verified), and nothing is e-filed.
Numbers come from services/payroll.py (report_941 / _w2_rows / report_ms_withholding), the same as the Payroll tab exports."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy.orm import Session

from . import payroll as pr
from .documents import CO_NAME, _build, _kit, _meta, _money_table, _P, _plaque, _safe

WORKSHEET_NOTE = ("WORKSHEET ONLY - NOT AN OFFICIAL FORM. Prepared from final paychecks in Contractor Ops so you can copy the "
                  "figures onto the official form or check what your payroll service filed. The official layout was not "
                  "verified; line numbers are given for reference. Nothing here is filed for you.")
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]


def _usd(v) -> str:
    return "$" + f"{Decimal(str(v or 0)):,.2f}"


def _head(k, W, title: str, period: str, s: dict):
    left = [_P(k, title, "title"), _P(k, period), _P(k, s.get("company_legal_name") or CO_NAME)]
    right = [_P(k, "EIN: " + (s.get("employer_ein") or "(enter in Payroll Setup)"), "right"),
             _P(k, "MS withholding #: " + (s.get("ms_withholding_id") or "(enter in Payroll Setup)"), "right")]
    return [_plaque(k, "PAYROLL WORKSHEET", W), k["Spacer"](1, 8), _meta(k, left, right, W), k["Spacer"](1, 6),
            _P(k, WORKSHEET_NOTE, "small"), k["Spacer"](1, 6)]


def f941_pdf(session: Session, cid: int, year: int, quarter: int) -> tuple[bytes, str]:
    s = pr.get_settings(session, cid)
    d = pr.report_941(session, cid, year, quarter)
    k = _kit(); W = 7.3 * k["inch"]
    story = _head(k, W, "Form 941 worksheet", f"Quarter {quarter}, {year} (Employer's Quarterly Federal Tax Return)", s)
    rows = [("Line 1 - Employees paid this quarter", str(d["employees_paid"]), False),
            ("Line 2 - Wages, tips and other compensation", _usd(d["line2_wages"]), False),
            ("Line 3 - Federal income tax withheld", _usd(d["line3_fit"]), False),
            ("Line 5a - Taxable social security wages", _usd(d["line5a_ss_wages"]), False),
            ("Line 5a - Social security tax (x 12.4%)", _usd(d["line5a_ss_tax"]), False),
            ("Line 5c - Taxable Medicare wages", _usd(d["line5c_medicare_wages"]), False),
            ("Line 5c - Medicare tax (x 2.9%)", _usd(d["line5c_medicare_tax"]), False),
            ("Line 5d - Wages subject to Additional Medicare", _usd(d["line5d_addl_medicare_wages"]), False),
            ("Line 5d - Additional Medicare tax (x 0.9%)", _usd(d["line5d_addl_medicare_tax"]), False),
            ("Line 6 - Total taxes before adjustments", _usd(d["line6_total_taxes_before_adjustments"]), True)]
    story += [_P(k, "Part 1", "h2"), _money_table(k, rows, W), _P(k, "Monthly tax liability (Line 16 / Schedule B check)", "h2")]
    mrows = [(MONTHS[int(mo) - 1], _usd(v), False) for mo, v in d["monthly_liability"].items()]
    mrows.append(("Total liability for the quarter", _usd(sum(d["monthly_liability"].values())), True))
    story += [_money_table(k, mrows, W), k["Spacer"](1, 6), _P(k, d.get("note", ""), "small"),
              _P(k, "Lines 7-15 (adjustments, credits, deposits, balance due) come from your deposits and your payroll service.", "small")]
    return _build(k, story, f"941 worksheet Q{quarter} {year}", f"{CO_NAME} | 941 worksheet Q{quarter} {year} | not an official form"), \
        _safe(f"941-worksheet-{year}-Q{quarter}")


def w2_pdf(session: Session, cid: int, year: int, reveal: bool = False) -> tuple[bytes, str]:
    s = pr.get_settings(session, cid)
    rows = pr._w2_rows(session, cid, year, reveal)
    k = _kit(); W = 7.3 * k["inch"]
    story = _head(k, W, "W-2 worksheet", f"Tax year {year} - one block per employee (Wage and Tax Statement)", s)
    if not rows:
        story.append(_P(k, f"No final paychecks in {year}."))
    keys = ("box1_wages", "box2_fit", "box3_ss_wages", "box4_ss_tax", "box5_medicare_wages", "box6_medicare_tax",
            "box16_state_wages", "box17_state_tax")
    tot = {x: Decimal("0") for x in keys}
    for r in rows:
        for x in keys:
            tot[x] += Decimal(str(r[x] or 0))
        addr = ", ".join(v for v in (r.get("address"), r.get("city"), r.get("state"), r.get("zip")) if v)
        t = [(f"{r['name']}  -  SSN {r.get('ssn') or '(not on file)'}", addr or "(address not on file)", True),
             ("Box 1 Wages, tips, other comp.", _usd(r["box1_wages"]), False), ("Box 2 Federal income tax withheld", _usd(r["box2_fit"]), False),
             ("Box 3 Social security wages", _usd(r["box3_ss_wages"]), False), ("Box 4 Social security tax withheld", _usd(r["box4_ss_tax"]), False),
             ("Box 5 Medicare wages and tips", _usd(r["box5_medicare_wages"]), False), ("Box 6 Medicare tax withheld", _usd(r["box6_medicare_tax"]), False),
             (f"Box 15 State / ID: {r['box15_state']} {r.get('box15_state_id') or ''}", "", False),
             ("Box 16 State wages", _usd(r["box16_state_wages"]), False), ("Box 17 State income tax", _usd(r["box17_state_tax"]), False)]
        story += [k["KeepTogether"]([k["Spacer"](1, 6), _money_table(k, t, W)])]
    labels = {"box1_wages": "Box 1 wages", "box2_fit": "Box 2 federal tax", "box3_ss_wages": "Box 3 SS wages", "box4_ss_tax": "Box 4 SS tax",
              "box5_medicare_wages": "Box 5 Medicare wages", "box6_medicare_tax": "Box 6 Medicare tax",
              "box16_state_wages": "Box 16 MS wages", "box17_state_tax": "Box 17 MS tax"}
    story += [_P(k, "Totals (W-3 check)", "h2"),
              _money_table(k, [(labels[x], _usd(v), False) for x, v in tot.items()] + [("Number of W-2s", str(len(rows)), True)], W),
              _P(k, "No pre-tax deductions are tracked, so boxes 1, 3 and 5 are gross pay (box 3 capped at the wage base). "
                    "SSNs are masked unless printed by someone with Payroll Setup rights.", "small")]
    return _build(k, story, f"W-2 worksheet {year}", f"{CO_NAME} | W-2 worksheet {year} | not an official form"), _safe(f"W-2-worksheet-{year}")


def ms_89140_data(session: Session, cid: int, year: int) -> dict:
    rows = pr._w2_rows(session, cid, year, False)
    wh = pr.report_ms_withholding(session, cid, year, None)
    w2_wages = sum((Decimal(str(r["box16_state_wages"] or 0)) for r in rows), Decimal("0"))
    w2_tax = sum((Decimal(str(r["box17_state_tax"] or 0)) for r in rows), Decimal("0"))
    period_tax = Decimal(str(wh["total_withheld"] or 0))
    return {"form": "Mississippi annual reconciliation worksheet (89-140 data, not a filed return)", "year": year,
            "w2_count": len(rows), "w2_state_wages": float(w2_wages), "w2_state_tax": float(w2_tax),
            "rows": wh["rows"], "period_total_withheld": float(period_tax), "difference": float(w2_tax - period_tax)}


def ms_89140_pdf(session: Session, cid: int, year: int) -> tuple[bytes, str]:
    s = pr.get_settings(session, cid)
    d = ms_89140_data(session, cid, year)
    k = _kit(); W = 7.3 * k["inch"]
    story = _head(k, W, "Mississippi annual reconciliation worksheet (Form 89-140)",
                  f"Tax year {year} - W-2 totals vs. Mississippi withholding by period", s)
    story += [_P(k, "W-2 totals", "h2"),
              _money_table(k, [("Number of W-2s", str(d["w2_count"]), False), ("Total Mississippi wages (W-2 box 16)", _usd(d["w2_state_wages"]), False),
                               ("Total Mississippi tax withheld (W-2 box 17)", _usd(d["w2_state_tax"]), True)], W),
              _P(k, "Mississippi tax withheld by month (what the withholding returns / deposits should show)", "h2")]
    mrows = [(MONTHS[int(r["month"]) - 1], _usd(r["ms_withheld"]), False) for r in d["rows"]]
    mrows.append(("Total withheld for the year (all periods)", _usd(d["period_total_withheld"]), True))
    story += [_money_table(k, mrows, W), _P(k, "Reconciliation", "h2"),
              _money_table(k, [("W-2 total tax withheld", _usd(d["w2_state_tax"]), False),
                               ("Withheld per periods", _usd(d["period_total_withheld"]), False),
                               ("Difference (should be $0.00)", _usd(d["difference"]), True)], W), k["Spacer"](1, 6),
              _P(k, "Compare 'Withheld per periods' with what was actually paid to the Mississippi Department of Revenue for "
                    "the year; any difference is a balance due or an overpayment on the official return. Check the current "
                    "year's MS DOR instructions for the due date and filing method.", "small")]
    return _build(k, story, f"MS 89-140 worksheet {year}", f"{CO_NAME} | MS 89-140 worksheet {year} | not an official form"), \
        _safe(f"MS-89-140-worksheet-{year}")
