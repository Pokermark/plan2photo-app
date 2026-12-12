"""Demo-data seeder.

  python -m backend.seed                 # wipe DB and load SAMPLE data (2 Gulf Coast jobs)
  python -m backend.seed --reset-empty   # wipe DB and start fresh: one empty company + CSI divisions only
  python -m backend.seed --reset-empty --company-name "Your Company LLC" --owner-email you@company.com
        (prints a generated owner password if --owner-password is not given)

Everything created by the sample loader is SAMPLE data (company name, job numbers 'SAMPLE-...',
descriptions). Rates and amounts are illustrative only - not market pricing.
Safety: refuses to wipe a database that holds non-sample jobs unless --force is given.
"""
from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta
from decimal import Decimal
from typing import Optional

from sqlalchemy import select

from . import models as m
from .database import Base, SessionLocal, get_engine, init_engine
from .services import operations as ops

SAMPLE_COMPANY = "SAMPLE - Gulf Coast Builders (demo data)"
SAMPLE_TAG = "SAMPLE"

EMPLOYEES = [  # name, role, burdened rate (illustrative)
    ("Dana Whitfield", "owner", "68.00"),
    ("Mike Broussard", "pm", "52.00"),
    ("Ray Thibodeaux", "superintendent", "46.00"),
    ("Luis Ortega", "field", "38.50"),
    ("Jamal Carter", "field", "34.00"),
    ("Tyler Nguyen", "field", "27.50"),
    ("Karen Pierce", "bookkeeper", "32.00"),
]

# Demo logins (SAMPLE data only - shown on the sign-in screen while unchanged; never use for real data).
DEMO_USERS = [  # email, password, role, linked employee
    ("owner@demo.local", "Demo-Owner-2026", "owner", "Dana Whitfield"),
    ("pm@demo.local", "Demo-PM-2026", "pm", "Mike Broussard"),
    ("bookkeeper@demo.local", "Demo-Books-2026", "bookkeeper", "Karen Pierce"),
    ("super@demo.local", "Demo-Super-2026", "superintendent", "Ray Thibodeaux"),
    ("field@demo.local", "Demo-Field-2026", "field", "Luis Ortega"),
]
DEMO_PASSWORDS = {u: pw for u, pw, _r, _e in DEMO_USERS}

BILOXI_BUDGET = [
    ("01", "General conditions, supervision, temp facilities", "38000"),
    ("02", "Selective demolition of existing tenant space", "9500"),
    ("03", "Slab patching & trench infill", "18500"),
    ("05", "Misc. metals, lintels & storefront support steel", "12000"),
    ("06", "Wood blocking, framing & millwork", "22000"),
    ("07", "Sealants, insulation & roof penetrations", "14500"),
    ("08", "Aluminum storefront, doors & hardware", "41000"),
    ("09", "Drywall, ACT ceilings, flooring & paint", "68000"),
    ("10", "Signage, toilet accessories & partitions", "6500"),
    ("21", "Fire sprinkler modifications", "16500"),
    ("22", "Plumbing - restrooms & break room", "28000"),
    ("23", "HVAC - RTU replacement & ductwork", "46000"),
    ("26", "Electrical - lighting, power & panels", "52000"),
]
OCEAN_SPRINGS_BUDGET = [
    ("01", "General conditions, permits, supervision", "24000"),
    ("03", "Pier footings, grade beams & piers", "31000"),
    ("06", "Raised floor & wall framing, sheathing, trim", "92000"),
    ("07", "Metal roof, wrap, insulation & flashing", "38000"),
    ("08", "Impact windows & exterior doors", "27000"),
    ("09", "Drywall, flooring, tile & paint", "54000"),
    ("22", "Plumbing rough & finish", "21000"),
    ("23", "HVAC system", "18500"),
    ("26", "Electrical rough & finish", "19500"),
    ("31", "Site clearing, fill & grading", "12000"),
    ("32", "Driveway & landscaping allowance", "9000"),
]


def _safe_to_wipe(force: bool) -> None:
    init_engine()
    with SessionLocal() as s:
        real = s.scalars(select(m.Job.job_number).where(~m.Job.job_number.startswith(SAMPLE_TAG))).all()
    if real and not force:
        raise SystemExit(f"Refusing to wipe: database has {len(real)} non-sample job(s) "
                         f"(e.g. {real[0]}). Re-run with --force if you really mean it.")


def database_is_empty() -> bool:
    """True only for a brand-new database: no logins and no jobs (Phase 13: safe start-up seeding on PostgreSQL)."""
    init_engine()
    with SessionLocal() as s:
        return s.scalar(select(m.UserAccount.id).limit(1)) is None and s.scalar(select(m.Job.id).limit(1)) is None


def reset_database(url: Optional[str] = None) -> None:
    engine = init_engine(url, create_tables=False) if url else get_engine()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)


def _week(start: date, days: int) -> list[date]:
    return [start + timedelta(days=i) for i in range(days)]


def load_sample_data(url: Optional[str] = None) -> dict:
    """Wipe and load sample data. Returns ids for convenience (tests/MCP demos)."""
    reset_database(url)
    A, C = "seed (sample data)", "seed"
    with SessionLocal() as s:
        co = ops.create_company(s, SAMPLE_COMPANY, "MS", actor=A, channel=C)
        cid = co.id
        emp = {n: ops.create_employee(s, cid, {"name": n, "role": r, "burdened_hourly_rate": rate}, A, C)
               for n, r, rate in EMPLOYEES}
        biloxi = ops.create_job(s, cid, {
            "job_number": "SAMPLE-2601", "name": "Biloxi Coastal Retail Build-Out",
            "client_name": "SAMPLE Coastal Retail Partners", "city_state": "Biloxi, MS", "project_type": "commercial",
            "pre_tax_contract_amount": "486500.00", "status": "active"}, A, C)
        ocean = ops.create_job(s, cid, {
            "job_number": "SAMPLE-2602", "name": "Ocean Springs Raised Coastal Residence",
            "client_name": "SAMPLE Homeowner", "city_state": "Ocean Springs, MS", "project_type": "residential",
            "pre_tax_contract_amount": "412000.00", "status": "active"}, A, C)
        for job, lines in ((biloxi, BILOXI_BUDGET), (ocean, OCEAN_SPRINGS_BUDGET)):
            ops.import_estimate(s, cid, job.id, [{"csi_code": c, "description": f"{d} ({SAMPLE_TAG})", "amount": Decimal(a)}
                                                 for c, d, a in lines], mode="replace", source="sample_seed",
                                actor=A, channel=C)

        def rc(job, code, vendor, amount, d, who, desc, status="approved", pm="company_card"):
            r = ops.create_receipt(s, cid, job_id=job.id, csi_code=code, vendor=vendor, amount=amount, receipt_date=d,
                                   submitted_by=who, payment_method=pm, description=f"{desc} ({SAMPLE_TAG})",
                                   actor=A, channel=C)
            if status != "pending":
                ops.set_receipt_status(s, cid, r.id, status, "Karen Pierce",
                                       "Job unclear - which job was this fuel for?" if status == "flagged" else None,
                                       channel=C)

        def ts(job, code, name, start, reg, ot=0, notes="", status="approved"):
            """Spread a week's hours into daily entries: 8 reg hrs/day from 'start', OT split evenly."""
            reg, ot = Decimal(str(reg)), Decimal(str(ot))
            days = max(1, int((reg + 7) // 8))
            ot_day = (ot / days).quantize(Decimal("0.01"))
            left_reg, left_ot = reg, ot
            for i in range(days):
                r_h = min(Decimal("8"), left_reg)
                o_h = left_ot if i == days - 1 else ot_day
                left_reg -= r_h
                left_ot -= o_h
                t = ops.create_timesheet(s, cid, job_id=job.id, csi_code=code, employee_id=emp[name].id,
                                         work_date=start + timedelta(days=i), regular_hours=r_h, overtime_hours=o_h,
                                         notes=f"{notes} ({SAMPLE_TAG})", actor=A, channel=C)
                if status != "pending":
                    ops.set_timesheet_status(s, cid, t.id, status, "Mike Broussard", channel=C)

        # ---------------- Biloxi (commercial): 02 goes OVER budget, 06 in WARNING
        d = date(2026, 11, 2)
        rc(biloxi, "02", "Gulf Coast Roll-Off & Dumpster (sample vendor)", "2850.00", d, "Ray Thibodeaux", "3 x 30-yd roll-offs, demo debris")
        rc(biloxi, "02", "Coastal Environmental Testing (sample vendor)", "1650.00", d + timedelta(days=1), "Ray Thibodeaux", "Pre-demo hazardous materials survey")
        ts(biloxi, "02", "Tyler Nguyen", d, 40, 6, "Week of 11/2 demo")
        ts(biloxi, "02", "Jamal Carter", d, 40, 6, "Week of 11/2 demo")
        ts(biloxi, "02", "Luis Ortega", d + timedelta(days=7), 32, 0, "Demo cleanup / haul-off")
        ts(biloxi, "02", "Tyler Nguyen", d + timedelta(days=7), 40, 4, "Hidden debris above ceiling", status="pending")
        rc(biloxi, "01", "Coast Portable Toilets (sample vendor)", "385.00", d, "Ray Thibodeaux", "Monthly portable restroom")
        rc(biloxi, "01", "Temporary fence rental (sample vendor)", "1240.00", d, "Ray Thibodeaux", "Construction fence & screen")
        rc(biloxi, "01", "Fuel stop - Hwy 90 (sample vendor)", "86.40", d + timedelta(days=9), "Tyler Nguyen", "Fuel - no job noted", status="flagged", pm="personal_reimbursable")
        ts(biloxi, "01", "Ray Thibodeaux", d, 40, 0, "Supervision week 1")
        ts(biloxi, "01", "Ray Thibodeaux", d + timedelta(days=7), 40, 0, "Supervision week 2")
        f = date(2026, 11, 16)
        rc(biloxi, "06", "Gulf Coast Lumber & Supply (sample vendor)", "7840.22", f, "Luis Ortega", "Framing lumber & treated blocking")
        rc(biloxi, "06", "Gulf Coast Lumber & Supply (sample vendor)", "3215.67", f + timedelta(days=5), "Luis Ortega", "Plywood backing & millwork blanks")
        rc(biloxi, "06", "Coast Fastener Depot (sample vendor)", "612.40", f + timedelta(days=12), "Jamal Carter", "Fasteners & anchors", status="pending")
        ts(biloxi, "06", "Luis Ortega", f, 40, 8, "Framing week 1")
        ts(biloxi, "06", "Jamal Carter", f, 40, 8, "Framing week 1")
        ts(biloxi, "06", "Luis Ortega", f + timedelta(days=7), 40, 4, "Framing week 2")
        ts(biloxi, "06", "Jamal Carter", f + timedelta(days=7), 40, 0, "Framing week 2")
        ts(biloxi, "06", "Tyler Nguyen", f + timedelta(days=14), 24, 0, "Blocking for casework", status="pending")
        rc(biloxi, "08", "Gulf Glass & Aluminum (sample vendor)", "12300.00", f, "Mike Broussard", "Storefront deposit (30%)", pm="check")
        rc(biloxi, "26", "Coast Electric Supply (sample vendor)", "3412.80", f + timedelta(days=10), "Ray Thibodeaux", "Panels, breakers & wire", pm="vendor_account")
        rc(biloxi, "09", "Coastal Drywall Supply (sample vendor)", "4980.55", date(2026, 12, 7), "Luis Ortega", "Drywall, metal studs & ACT grid", status="pending", pm="vendor_account")

        # ---------------- Ocean Springs (residential): all divisions healthy
        o = date(2026, 11, 9)
        rc(ocean, "31", "Jackson County Sitework (sample vendor)", "6800.00", o, "Ray Thibodeaux", "Clearing, fill & rough grade", pm="check")
        rc(ocean, "03", "Coastal Ready-Mix (sample vendor)", "9860.00", o + timedelta(days=7), "Ray Thibodeaux", "Pier footing concrete")
        rc(ocean, "03", "Coastal Steel & Rebar (sample vendor)", "3145.30", o + timedelta(days=6), "Luis Ortega", "Rebar & pier cages")
        ts(ocean, "03", "Luis Ortega", o + timedelta(days=7), 32, 0, "Pier forms & pour")
        ts(ocean, "03", "Tyler Nguyen", o + timedelta(days=7), 32, 2, "Pier forms & pour")
        rc(ocean, "06", "Gulf Coast Lumber & Supply (sample vendor)", "18450.75", date(2026, 11, 30), "Luis Ortega", "Floor system & wall framing package", pm="vendor_account")
        rc(ocean, "06", "Gulf Coast Lumber & Supply (sample vendor)", "2975.10", date(2026, 12, 8), "Jamal Carter", "Roof sheathing & hurricane straps", status="pending", pm="vendor_account")
        ts(ocean, "06", "Luis Ortega", date(2026, 11, 30), 40, 5, "Floor framing")
        ts(ocean, "06", "Jamal Carter", date(2026, 11, 30), 40, 5, "Floor framing")
        ts(ocean, "06", "Luis Ortega", date(2026, 12, 7), 24, 0, "Wall framing", status="pending")
        ts(ocean, "01", "Ray Thibodeaux", date(2026, 11, 30), 20, 0, "Supervision")

        # ---------------- Phase 3: logins, change orders, subcontracts + draws
        from . import auth
        from .services import contracts as k
        for email, pw, role, ename in DEMO_USERS:
            auth.create_user(s, cid, username=email, password=pw, role=role, employee_id=emp[ename].id,
                             is_demo=True, actor=A, channel=C)

        def co(job, title, amt, code, badj, status, desc):
            c = k.create_change_order(s, cid, job_id=job.id, title=title, pre_tax_amount=amt, csi_code=code,
                                      budget_adjustment=badj, description=f"{desc} ({SAMPLE_TAG})", actor="Mike Broussard",
                                      channel=C, status="submitted" if status != "draft" else "draft")
            if status in ("approved", "rejected"):
                k.set_change_order_status(s, cid, c.id, status, "Dana Whitfield", channel=C)
            return c

        co(biloxi, "Owner-requested second storefront entry", "18500.00", "08", "14200.00", "approved",
           "Add 2nd aluminum storefront entry & hardware per owner RFI-07")
        co(biloxi, "Delete break-room LVT (owner-furnished)", "-4200.00", "09", "-3100.00", "approved",
           "Deductive: owner will furnish break-room flooring")
        co(biloxi, "Add ductless split for IT closet", "9800.00", "23", "7600.00", "submitted",
           "1.5-ton ductless split + condensate for IT room")
        co(ocean, "Screened porch addition", "24000.00", "06", "17500.00", "approved",
           "12x16 screened porch framing, roof tie-in & trim")

        def sub(job, code, name, trade, amt, pct=None):
            return k.create_subcontract(s, cid, job_id=job.id, csi_code=code, subcontractor_name=name,
                                        trade_description=trade, contract_amount=amt, retainage_pct=pct, actor=A, channel=C)

        def draw(sc, gross, d, status="pending"):
            dr = k.create_draw(s, cid, subcontract_id=sc.id, gross_amount=gross, invoice_date=d,
                               notes=f"Pay app ({SAMPLE_TAG})", actor=A, channel=C)
            if status in ("approved", "paid"):
                k.set_draw_status(s, cid, dr.id, "approved", "Karen Pierce", channel=C)
            if status == "paid":
                k.set_draw_status(s, cid, dr.id, "paid", "Karen Pierce", channel=C)
            return dr

        fire = sub(biloxi, "21", "Coastal Fire Protection (sample sub)", "Sprinkler head relocation & hydraulic calcs", "15800.00")
        draw(fire, "6320.00", date(2026, 11, 25), "approved")
        draw(fire, "4740.00", date(2026, 12, 9), "pending")
        mech = sub(biloxi, "23", "Gulf South Mechanical (sample sub)", "RTU replacement, ductwork & controls", "44500.00")
        draw(mech, "13350.00", date(2026, 11, 30), "paid")
        sub(biloxi, "26", "Bayou Electric (sample sub)", "Lighting, power & panel replacement", "44800.00")
        plumb = sub(ocean, "22", "Coastal Plumbing (sample sub)", "Plumbing rough & finish", "19800.00")
        draw(plumb, "7920.00", date(2026, 12, 4), "approved")
        s.commit()
        return {"company_id": cid, "biloxi_job_id": biloxi.id, "ocean_springs_job_id": ocean.id,
                "employee_ids": {n: e.id for n, e in emp.items()}}


def reset_empty(company_name: str = "My Company", state: str = "MS", url: Optional[str] = None,
                owner_email: Optional[str] = None, owner_password: Optional[str] = None) -> int:
    """Fresh start. With owner_email, also creates the first owner login (returns its password via stdout in main)."""
    reset_database(url)
    with SessionLocal() as s:
        c = ops.create_company(s, company_name, state, actor="seed --reset-empty", channel="seed")
        if owner_email:
            from . import auth
            auth.create_user(s, c.id, username=owner_email, password=owner_password, role="owner",
                             display_name="Owner", actor="seed --reset-empty", channel="seed")
        s.commit()
        return c.id


def main(argv: Optional[list[str]] = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--reset-empty", action="store_true", help="Wipe everything; create one empty company (no sample data)")
    ap.add_argument("--company-name", default="My Company")
    ap.add_argument("--state", default="MS")
    ap.add_argument("--database-url", default=None)
    ap.add_argument("--force", action="store_true", help="Allow wiping a database that contains non-sample jobs")
    ap.add_argument("--if-empty", action="store_true",
                    help="Container start-up: load sample data ONLY into a brand-new empty database; never wipes anything")
    ap.add_argument("--owner-email", default=None, help="With --reset-empty: create the first owner login")
    ap.add_argument("--owner-password", default=None, help="Min 10 chars; generated and printed if omitted")
    a = ap.parse_args(argv)
    if a.database_url:
        init_engine(a.database_url)
    if a.if_empty:
        if not database_is_empty():
            print("Database already has data - skipping the demo seed (nothing wiped).")
            return
    _safe_to_wipe(a.force)
    if a.reset_empty:
        pw = a.owner_password
        if a.owner_email and not pw:
            import secrets
            pw = secrets.token_urlsafe(12)
        cid = reset_empty(a.company_name, a.state, owner_email=a.owner_email, owner_password=pw)
        print(f"Fresh start: company #{cid} '{a.company_name}' with CSI MasterFormat divisions 01-33. No jobs yet.")
        if a.owner_email:
            print(f"Owner login: {a.owner_email}" + ("" if a.owner_password else f"  password: {pw}  (change it after first sign-in)"))
        else:
            print("No logins yet: create one with  python -m backend.auth create-user --email you@company.com --role owner")
    else:
        ids = load_sample_data()
        print(f"Loaded SAMPLE data: company #{ids['company_id']}, jobs #{ids['biloxi_job_id']} (Biloxi, commercial) "
              f"and #{ids['ocean_springs_job_id']} (Ocean Springs, residential).")


if __name__ == "__main__":
    main(sys.argv[1:])
