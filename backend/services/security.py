"""Phase 27 (v8.11.0): Sage 100 Contractor-style security.

Modelled on Sage 100 Contractor's own security (sources: Sage 100 Contractor help - About security groups, Setting up
security groups, Setting up user names and passwords, About access rights regarding window and menu-level security,
Setting up window-level and menu-level security, About command-level security, Security features of Sage 100 Contractor):

* 7-2-1 Security Groups - Group#, Group Name and the rights Save / Delete / Void / Chg Period / Print Checks, plus
  GL Transaction Source Security (which GL sources the group may see) and Notes. A group with every right set to No is
  read only (it can open the windows it is permitted, but cannot save anything).
* 7-2-2 User List - each login is put in up to five groups (Group 1 - Group 5).
* Window / menu / command-level security (F7 'Permit Access to') - for each window, menu command or command button,
  choose the groups that may use it. If no group is selected, every group has access (Sage's rule). When a user is in
  several groups, the rights used in a window are those of the user's groups that are permitted to that window.
* Company administrators (owners here) always keep Users and Security, so the last owner can never be locked out.

How it maps onto the app: every app permission is one securable item (a window to open, or a command inside it) with
the Sage right it needs (None = opening the window is enough; 'save' = enter / edit / approve; 'delete'; 'void';
'chg_period'; 'print_checks'). A permission is granted when one of the user's groups is permitted to the item AND
that group has the item's right. Default groups 1-6 are made from the app roles with exactly the rights and window
access each role had before, so existing users keep exactly the access they had.
"""
from __future__ import annotations

from typing import Any, Iterable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as m
from .operations import ConflictError, NotFoundError, ValidationError, audit

RIGHTS = ("save", "delete", "void", "chg_period", "print_checks", "print")
RIGHT_COL = {"save": "can_save", "delete": "can_delete", "void": "can_void", "chg_period": "can_change_period",
             "print_checks": "can_print_checks", "print": "can_print_reports"}
RIGHT_LABEL = {None: "Open", "save": "Save", "delete": "Delete", "void": "Void", "chg_period": "Chg Period",
               "print_checks": "Print Checks", "print": "Print"}
MAX_USER_GROUPS = 5
ROLE_GROUPS = (  # group#, Sage-style group name, app role it reproduces
    (1, "Owners / Administrators", "owner"), (2, "Project Managers", "pm"), (3, "Bookkeeping / Accounting", "bookkeeper"),
    (4, "Superintendents", "superintendent"), (5, "Field Crew", "field"), (6, "Subcontractor Portal", "subcontractor"))
ROLE_GROUP_NOTES = {"owner": "Full access. Made from the Owner role.", "pm": "Made from the Project Manager role.",
                    "bookkeeper": "Made from the Bookkeeper role.", "superintendent": "Made from the Superintendent role.",
                    "field": "Made from the Field role. Field App Only: crews only see the Calhoun Field app.", "subcontractor": "Outside subcontractor portal logins only."}
# GL Transaction Source Security: the journal sources this app posts (Sage lets a group see only chosen sources)
GL_SOURCES = {"JE": "Journal transactions", "AR": "Receivable invoices (progress billing)", "CR": "Cash receipts",
              "AP": "Payables (receipts, vendor bills, cost entries)", "CD": "Cash disbursements (bills / draws paid)",
              "SC": "Subcontract pay apps", "PR": "Payroll / labor"}
GL_SOURCES["CD"] = "Cash disbursements (checks, EFTs, bills / draws paid)"
ADMIN_ALWAYS = ("users.manage", "security.manage")
# Phase 28 (v8.12.0): the only things a Field App Only login can ever hold. Whatever its groups say, the server trims
# the login to these, and api/main.py refuses every route outside the field app (see FIELD_ONLY_ROUTES).
FIELD_APP_PERMS = frozenset({"timeclock.use", "receipts.submit", "photos.upload", "photos.view", "dailylogs.write"})

# (menu / area, item key, Sage-style label, right needed). Order = how the Security screen lists them.
ITEMS: tuple[tuple[str, str, str, Optional[str]], ...] = (
    ("Jobs & Job Costing", "jobs.view", "Jobs list (names / numbers)", None),
    ("Jobs & Job Costing", "jobs.manage", "Jobs - create / edit jobs, budget lines, import estimates", "save"),
    ("Jobs & Job Costing", "costing.budget", "Job Costing - budgets, actuals and hours by division", None),
    ("Jobs & Job Costing", "costing.full", "Job Costing - contract values, change orders and margins", None),
    ("Jobs & Job Costing", "approvals.view", "Approval queue", None),
    ("Jobs & Job Costing", "audit.view", "Audit log", None),
    ("Jobs & Job Costing", "exports", "Exports (JobTread / QuickBooks files)", None),
    ("Crew & Employees", "crew.view", "Crew list (names / roles, no pay rates)", None),
    ("Crew & Employees", "employees.rates", "Employees with burdened pay rates", None),
    ("Crew & Employees", "employees.manage", "Employees - add / edit crew and rates", "save"),
    ("Receipts", "receipts.submit", "Receipts - submit", "save"),
    ("Receipts", "receipts.view_all", "Receipts - everyone's receipts", None),
    ("Receipts", "receipts.approve", "Receipts - approve / flag", "save"),
    ("Timesheets & Time Clock", "timesheets.submit", "Timesheets - log own hours", "save"),
    ("Timesheets & Time Clock", "timesheets.submit_any", "Timesheets - log hours for any crew member", "save"),
    ("Timesheets & Time Clock", "timesheets.view_all", "Timesheets - all crew time entries", None),
    ("Timesheets & Time Clock", "timesheets.approve", "Timesheets - approve / flag", "save"),
    ("Timesheets & Time Clock", "labor_cost.view", "Labor $ and rate snapshots on entries", None),
    ("Timesheets & Time Clock", "timeclock.use", "Time Clock - clock in / out", "save"),
    ("Timesheets & Time Clock", "timeclock.view_all", "Time Clock - everyone's punches and GPS", None),
    ("Change Orders & Subcontracts", "change_orders.view", "Change Orders", None),
    ("Change Orders & Subcontracts", "change_orders.manage", "Change Orders - create / edit / submit", "save"),
    ("Change Orders & Subcontracts", "change_orders.approve", "Change Orders - approve / reject", "save"),
    ("Change Orders & Subcontracts", "subs.view", "Subcontracts and draws", None),
    ("Change Orders & Subcontracts", "subs.manage", "Subcontracts - create / edit", "save"),
    ("Change Orders & Subcontracts", "draws.submit", "Subcontractor draws - log pay apps", "save"),
    ("Change Orders & Subcontracts", "draws.approve", "Subcontractor draws - approve / flag / mark paid", "save"),
    ("Accounting", "accounting.manage", "Accounting tab - job cost ledger, cost entries, sub-codes, WIP", "save"),
    ("Accounting", "ap.view", "Accounts Payable - commitments (POs / subcontracts)", None),
    ("Accounting", "ap.enter", "Accounts Payable - enter / edit commitments", "save"),
    ("Accounting", "ar.view", "Accounts Receivable - progress billing", None),
    ("Accounting", "ar.enter", "Accounts Receivable - enter / edit progress billing", "save"),
    ("Accounting", "quickbooks.manage", "QuickBooks Online - connect, map and sync", "save"),
    ("General Ledger", "gl.view", "General Ledger - chart of accounts, inquiry, trial balance, journal list", None),
    ("General Ledger", "gl.journal", "1-3 Journal Transactions - enter / post", "save"),
    ("General Ledger", "gl.accounts", "1-7 Ledger Accounts / 1-8 General Ledger Setup - edit", "save"),
    ("General Ledger", "gl.periods", "1-6 Period / Fiscal Year Management - close / reopen periods", "chg_period"),
    ("General Ledger", "gl.void", "Journal Transactions - void (reverse)", "void"),
    ("Cash & Checks", "checks.view", "Check register, vendor payments, bank reconciliations, 1099 report", None),
    ("Cash & Checks", "checks.print", "4-3 Vendor Payments / 1-1 Checks - write, print, reprint", "print_checks"),
    ("Cash & Checks", "checks.void", "Checks - void (reverse)", "void"),
    ("Cash & Checks", "bankrec.manage", "1-5 Bank Reconciliation - clear, finish, reopen", "save"),
    ("Payroll", "payroll.view", "5-1 Payroll Records - view, reports", None),
    ("Payroll", "payroll.enter", "5-1 Payroll Records - start, change and finish payrolls", "save"),
    ("Payroll", "payroll.setup", "5-6 Payroll Setup - employee pay, withholding, direct deposit, tax tables", "save"),
    ("Estimating & Plan Room", "estimates.manage", "Estimating - estimates and proposals", "save"),
    ("Estimating & Plan Room", "estimates.convert", "Estimating - convert estimate to job budget", "save"),
    ("Estimating & Plan Room", "estimates.import", "Estimate Import - CSV / JSON / DXF takeoffs", "save"),
    ("Estimating & Plan Room", "plans.view", "Plan Room - drawing sheets", None),
    ("Estimating & Plan Room", "plans.manage", "Plan Room - upload / revise / stamp status / delete", "save"),
    ("Field: Logs & Schedule", "dailylogs.view", "Daily Field Logs", None),
    ("Field: Logs & Schedule", "dailylogs.write", "Daily Field Logs - add / edit", "save"),
    ("Field: Logs & Schedule", "dailylogs.delete", "Daily Field Logs - delete", "delete"),
    ("Field: Logs & Schedule", "schedule.view", "Job Schedule", None),
    ("Field: Logs & Schedule", "schedule.manage", "Job Schedule - add / edit / delete tasks", "save"),
    ("RFIs, Submittals & Punch", "rfis.view", "RFIs", None),
    ("RFIs, Submittals & Punch", "rfis.manage", "RFIs - add / edit / answer / delete", "save"),
    ("RFIs, Submittals & Punch", "submittals.view", "Submittals", None),
    ("RFIs, Submittals & Punch", "submittals.manage", "Submittals - add / edit / review / delete", "save"),
    ("RFIs, Submittals & Punch", "punch.view", "Punch Lists", None),
    ("RFIs, Submittals & Punch", "punch.write", "Punch Lists - add / edit up to Ready for Review", "save"),
    ("RFIs, Submittals & Punch", "punch.manage", "Punch Lists - sign off / reopen / delete", "save"),
    ("Photos & Chat", "photos.upload", "Job Photos - send in photos", "save"),
    ("Photos & Chat", "photos.view", "Job Photos - see photos", None),
    ("Photos & Chat", "photos.view_all", "Job Photos - every company photo", None),
    ("Photos & Chat", "chat.use", "Team Chat", None),
    ("Renderings", "renders.view", "Rendering tab - see renderings, the render log and downloads", None),
    ("Renderings", "renders.create", "Rendering tab - Make Draft / Approve & make Final", "save"),
    ("Takeoff", "takeoff.view", "On-Screen Takeoff - open plans, see takeoff totals and exports", None),
    ("Takeoff", "takeoff.edit", "On-Screen Takeoff - draw / edit, scales, assemblies, Send to Estimate", "save"),
    ("Company Setup", "users.manage", "User logins (Users & Roles)", "save"),
    ("Company Setup", "security.manage", "7-2-1 Security Groups / User List groups / window access", "save"),
    ("Company Setup", "integrations.manage", "JobTread connection and sync", "save"),
    # Phase 32 (v8.16.0): Reports menu windows. Numbers are this app's labels (not checked against Sage's report numbers).
    ("Reports", "reports.financial", "Reports - 1 General Ledger: balance sheet, income statement, trial balance, GL detail", None),
    ("Reports", "reports.vendor", "Reports - 2 / 3 Receivables & Payables: AR / AP aging, vendor payments, 1099 summary", None),
    ("Reports", "reports.jobcost", "Reports - 4 Job Cost: budget / actual / committed by job and CSI division, WIP schedule", None),
    ("Reports", "reports.print", "Reports - print and export PDF / CSV", "print"),
    ("Subcontractor Portal", "subportal.use", "Subcontractor portal (own jobs, COI / W-9 / invoices / photos)", None),
)
ITEM_RIGHT = {k: r for _, k, _, r in ITEMS}


def catalog() -> list[dict]:
    return [{"area": a, "key": k, "label": lbl, "right": r, "right_label": RIGHT_LABEL[r]} for a, k, lbl, r in ITEMS]


def has_right(g: m.SecurityGroup, right: str) -> bool:
    """A group's right. Phase 32's Print right is NULL on groups made before v8.16.0 - they keep printing reports."""
    v = getattr(g, RIGHT_COL[right], None)
    if v is None and right == "print":
        return True
    return bool(v)


def _role_perms(role: str) -> set[str]:
    from ..auth import ROLE_PERMISSIONS
    return set(ROLE_PERMISSIONS.get(role, set()))


def _role_rights(role: str) -> dict[str, bool]:
    """A default group gets exactly the rights its role's permissions need (owners and bookkeepers: everything)."""
    need = {ITEM_RIGHT.get(p) for p in _role_perms(role)} - {None}
    if role in ("owner", "bookkeeper"):
        need = set(RIGHTS)
    return {RIGHT_COL[r]: (r in need) for r in RIGHTS}


# ----------------------------------------------------------------------------- setup (idempotent, safe on live data)
def ensure_security(session: Session, company_id: int) -> dict[str, m.SecurityGroup]:
    """Create the six default groups the first time (one per app role). Returns {role: group}."""
    rows = list(session.scalars(select(m.SecurityGroup).where(m.SecurityGroup.company_id == company_id)))
    by_role = {g.role_template: g for g in rows if g.role_template}
    if all(role in by_role for _, _, role in ROLE_GROUPS):
        return by_role
    from sqlalchemy.exc import IntegrityError
    try:
        with session.begin_nested():                     # two first requests at once: the loser re-reads
            return _make_defaults(session, company_id, rows, by_role)
    except IntegrityError:
        rows = list(session.scalars(select(m.SecurityGroup).where(m.SecurityGroup.company_id == company_id)))
        return {g.role_template: g for g in rows if g.role_template}


def _make_defaults(session: Session, company_id: int, rows: list, by_role: dict) -> dict:
    used = {g.group_number for g in rows}
    made = False
    for num, name, role in ROLE_GROUPS:
        if role in by_role:
            continue
        n = num
        while n in used:
            n += 10
        g = m.SecurityGroup(company_id=company_id, group_number=n, name=name, role_template=role, notes=ROLE_GROUP_NOTES[role],
                            gl_sources=None, field_app_only=(role == "field"), **_role_rights(role))
        session.add(g)
        used.add(n)
        by_role[role] = g
        made = True
    if made:
        session.flush()
    return by_role


def _menu_rows(session: Session, company_id: int) -> dict[str, list[int]]:
    return {r.item_key: list(r.group_ids or []) for r in session.scalars(
        select(m.MenuSecurity).where(m.MenuSecurity.company_id == company_id))}


def permitted_groups(session: Session, company_id: int, by_role: Optional[dict] = None,
                     rows: Optional[dict] = None) -> dict[str, Optional[list[int]]]:
    """item -> group ids permitted (None = every group, Sage's 'no group selected')."""
    by_role = by_role if by_role is not None else ensure_security(session, company_id)
    rows = rows if rows is not None else _menu_rows(session, company_id)
    out: dict[str, Optional[list[int]]] = {}
    from ..auth import ROLE_PERMISSIONS
    for _, key, _, _ in ITEMS:
        if key in rows:
            out[key] = rows[key] or None
        else:
            out[key] = [g.id for role, g in by_role.items() if key in ROLE_PERMISSIONS.get(role, set())]
    return out


def user_group_ids(u: m.UserAccount, by_role: dict[str, m.SecurityGroup]) -> list[int]:
    if u.security_group_ids:
        return [int(x) for x in u.security_group_ids][:MAX_USER_GROUPS]
    g = by_role.get(u.role)
    return [g.id] if g else []


def effective_permissions(session: Session, u: m.UserAccount) -> set[str]:
    with session.no_autoflush:
        by_role = ensure_security(session, u.company_id)
        groups = {g.id: g for g in session.scalars(select(m.SecurityGroup).where(m.SecurityGroup.company_id == u.company_id))}
        mine = [groups[i] for i in user_group_ids(u, by_role) if i in groups]
        allowed = permitted_groups(session, u.company_id, by_role)
    perms: set[str] = set()
    for _, key, _, right in ITEMS:
        if key == "subportal.use" and u.role != "subcontractor":
            continue                                    # the portal is only for subcontractor logins
        ok_groups = mine if allowed[key] is None else [g for g in mine if g.id in allowed[key]]
        if any(right is None or has_right(g, right) for g in ok_groups):
            perms.add(key)
    if u.role == "subcontractor":                        # outside logins can never get internal screens
        perms &= {"subportal.use", "chat.use"}
    if u.role == "tester":                               # v8.30.0: tester logins only ever hold the rendering rights
        perms = {"renders.view", "renders.create"}
    if u.role == "owner":                                # company administrator: never locked out of users / security
        perms |= set(ADMIN_ALWAYS)
    else:
        perms.discard("security.manage")                  # only company administrators (owners) change security
    if _field_only(u, mine):                              # Phase 28: Field App Only logins hold only the field-app rights
        perms &= FIELD_APP_PERMS
    return perms


def group_field_only(g: m.SecurityGroup) -> bool:
    """Field App Only for a group: the stored choice, else ON for the Field Crew group and OFF for every other group."""
    return bool(g.field_app_only) if g.field_app_only is not None else g.role_template == "field"


def _field_only(u: m.UserAccount, mine: list) -> bool:
    if u.role in ("owner", "subcontractor", "tester"):   # owners are never locked into the field app; subs / testers have their own screens
        return False
    if u.field_app_only is not None:                      # the per-login override beats the groups
        return bool(u.field_app_only)
    return bool(mine) and all(group_field_only(g) for g in mine)


def is_field_only(session: Session, u: m.UserAccount) -> bool:
    with session.no_autoflush:
        by_role = ensure_security(session, u.company_id)
        groups = {g.id: g for g in session.scalars(select(m.SecurityGroup).where(m.SecurityGroup.company_id == u.company_id))}
        mine = [groups[i] for i in user_group_ids(u, by_role) if i in groups]
    return _field_only(u, mine)


def gl_sources_for(session: Session, u: m.UserAccount) -> Optional[set[str]]:
    by_role = ensure_security(session, u.company_id)
    ids = user_group_ids(u, by_role)
    srcs: set[str] = set()
    for g in session.scalars(select(m.SecurityGroup).where(m.SecurityGroup.id.in_(ids or [0]))):
        if g.gl_sources is None:
            return None
        srcs |= set(g.gl_sources)
    return srcs


# ----------------------------------------------------------------------------- 7-2-1 Security Groups
def serialize_group(g: m.SecurityGroup, members: int = 0) -> dict:
    return {"id": g.id, "group_number": g.group_number, "name": g.name, "save": g.can_save, "delete": g.can_delete,
            "void": g.can_void, "chg_period": g.can_change_period, "print_checks": g.can_print_checks, "print": has_right(g, "print"),
            "gl_sources": g.gl_sources, "notes": g.notes or "", "role_template": g.role_template, "members": members,
            "field_app_only": group_field_only(g)}


def _members(session: Session, company_id: int, by_role: dict) -> dict[int, int]:
    cnt: dict[int, int] = {}
    for u in session.scalars(select(m.UserAccount).where(m.UserAccount.company_id == company_id, m.UserAccount.active.is_(True))):
        for gid in user_group_ids(u, by_role):
            cnt[gid] = cnt.get(gid, 0) + 1
    return cnt


def list_groups(session: Session, company_id: int) -> list[dict]:
    by_role = ensure_security(session, company_id)
    cnt = _members(session, company_id, by_role)
    rows = session.scalars(select(m.SecurityGroup).where(m.SecurityGroup.company_id == company_id).order_by(m.SecurityGroup.group_number))
    return [serialize_group(g, cnt.get(g.id, 0)) for g in rows]


def _get_group(session: Session, company_id: int, group_id: int) -> m.SecurityGroup:
    g = session.get(m.SecurityGroup, int(group_id))
    if g is None or g.company_id != company_id:
        raise NotFoundError(f"Security group {group_id} not found")
    return g


def _apply_group(g: m.SecurityGroup, data: dict) -> None:
    if "name" in data and data["name"] is not None:
        name = str(data["name"]).strip()[:60]
        if not name:
            raise ValidationError("Group Name is required")
        g.name = name
    for r in RIGHTS:
        if r in data and data[r] is not None:
            setattr(g, RIGHT_COL[r], bool(data[r]))
    if "gl_sources" in data:
        v = data["gl_sources"]
        if v is None:
            g.gl_sources = None
        else:
            bad = [s for s in v if s not in GL_SOURCES]
            if bad:
                raise ValidationError(f"Unknown GL source(s): {', '.join(bad)}")
            g.gl_sources = sorted(set(v))
    if "notes" in data and data["notes"] is not None:
        g.notes = str(data["notes"])[:2000]
    if "field_app_only" in data and data["field_app_only"] is not None:
        g.field_app_only = bool(data["field_app_only"])


def create_group(session: Session, company_id: int, data: dict, actor: str, channel: str = "api") -> dict:
    ensure_security(session, company_id)
    num = data.get("group_number")
    if num is None:
        num = (session.scalar(select(m.SecurityGroup.group_number).where(m.SecurityGroup.company_id == company_id)
                              .order_by(m.SecurityGroup.group_number.desc()).limit(1)) or 0) + 1
    num = int(num)
    if num < 1 or num > 999:
        raise ValidationError("Group# must be 1-999")
    if session.scalar(select(m.SecurityGroup.id).where(m.SecurityGroup.company_id == company_id, m.SecurityGroup.group_number == num)):
        raise ConflictError(f"Group# {num} already exists")
    g = m.SecurityGroup(company_id=company_id, group_number=num, name="", gl_sources=None,
                        can_save=False, can_delete=False, can_void=False, can_change_period=False, can_print_checks=False,
                        can_print_reports=False)
    _apply_group(g, {"name": data.get("name") or f"Group {num}", **{k: v for k, v in data.items() if k != "name"}})
    session.add(g)
    session.flush()
    audit(session, company_id, "security.group_create", "security_group", g.id, actor, channel, serialize_group(g))
    return serialize_group(g)


def update_group(session: Session, company_id: int, group_id: int, data: dict, actor: str, channel: str = "api") -> dict:
    g = _get_group(session, company_id, group_id)
    if "group_number" in data and data["group_number"] is not None and int(data["group_number"]) != g.group_number:
        num = int(data["group_number"])
        if session.scalar(select(m.SecurityGroup.id).where(m.SecurityGroup.company_id == company_id, m.SecurityGroup.group_number == num)):
            raise ConflictError(f"Group# {num} already exists")
        g.group_number = num
    _apply_group(g, data)
    session.flush()
    audit(session, company_id, "security.group_update", "security_group", g.id, actor, channel,
          {k: v for k, v in data.items()})
    return serialize_group(g)


def delete_group(session: Session, company_id: int, group_id: int, actor: str, channel: str = "api") -> dict:
    g = _get_group(session, company_id, group_id)
    by_role = ensure_security(session, company_id)
    if g.role_template:
        raise ValidationError("Default role groups cannot be deleted (rename them or change their rights instead)")
    if _members(session, company_id, by_role).get(g.id):
        raise ValidationError("Take every user out of this group before deleting it")
    for r in session.scalars(select(m.MenuSecurity).where(m.MenuSecurity.company_id == company_id)):
        if g.id in (r.group_ids or []):
            r.group_ids = [x for x in r.group_ids if x != g.id]
            if not r.group_ids:                         # don't let deleting a group open an item to everyone
                session.delete(r)
    session.delete(g)
    session.flush()
    audit(session, company_id, "security.group_delete", "security_group", group_id, actor, channel, {"name": g.name})
    return {"deleted": True, "id": group_id}


# ----------------------------------------------------------------------------- window / menu / command access (F7)
def menu_access(session: Session, company_id: int) -> dict:
    by_role = ensure_security(session, company_id)
    allowed = permitted_groups(session, company_id, by_role)
    return {"items": [{**c, "groups": allowed[c["key"]], "everyone": allowed[c["key"]] is None} for c in catalog()],
            "groups": list_groups(session, company_id)}


def set_menu_access(session: Session, company_id: int, item_key: str, group_ids: Optional[list[int]], actor: str,
                    channel: str = "api") -> dict:
    if item_key not in ITEM_RIGHT:
        raise NotFoundError(f"Unknown window / menu item {item_key}")
    valid = {g.id for g in session.scalars(select(m.SecurityGroup).where(m.SecurityGroup.company_id == company_id))}
    ids = sorted({int(x) for x in (group_ids or [])})
    bad = [x for x in ids if x not in valid]
    if bad:
        raise ValidationError(f"Unknown security group id(s): {bad}")
    row = session.scalar(select(m.MenuSecurity).where(m.MenuSecurity.company_id == company_id, m.MenuSecurity.item_key == item_key))
    if row is None:
        row = m.MenuSecurity(company_id=company_id, item_key=item_key, group_ids=ids, updated_by=actor)
        session.add(row)
    else:
        row.group_ids = ids
        row.updated_by = actor
    session.flush()
    audit(session, company_id, "security.menu_access", "menu_security", row.id, actor, channel,
          {"item": item_key, "group_ids": ids, "everyone": not ids})
    return {"key": item_key, "groups": ids or None, "everyone": not ids}


# ----------------------------------------------------------------------------- 7-2-2 User List (Group 1-5)
def set_user_groups(session: Session, company_id: int, user_id: int, group_ids: Optional[list[int]], by_user_id: Optional[int],
                    actor: str, channel: str = "api") -> dict:
    u = session.get(m.UserAccount, int(user_id))
    if u is None or u.company_id != company_id:
        raise NotFoundError(f"User {user_id} not found")
    by_role = ensure_security(session, company_id)
    if group_ids is None:                                # back to the default group for the role
        u.security_group_ids = None
    else:
        ids: list[int] = []
        for x in group_ids:
            if int(x) not in ids:
                ids.append(int(x))
        if not ids:
            raise ValidationError("A user must be in at least one security group (Group 1)")
        if len(ids) > MAX_USER_GROUPS:
            raise ValidationError(f"A user can be in at most {MAX_USER_GROUPS} security groups (Group 1 - Group 5)")
        valid = {g.id for g in session.scalars(select(m.SecurityGroup).where(m.SecurityGroup.company_id == company_id))}
        bad = [x for x in ids if x not in valid]
        if bad:
            raise ValidationError(f"Unknown security group id(s): {bad}")
        u.security_group_ids = ids
    session.flush()
    audit(session, company_id, "security.user_groups", "user_account", u.id, actor, channel,
          {"username": u.username, "group_ids": u.security_group_ids})
    return user_security(session, company_id, u.id)


def set_user_field_app(session: Session, company_id: int, user_id: int, value: Optional[bool], actor: str,
                       channel: str = "api") -> dict:
    """Per-login Field App Only: True = always the field app, False = always the full app, None = follow the groups."""
    u = session.get(m.UserAccount, int(user_id))
    if u is None or u.company_id != company_id:
        raise NotFoundError(f"User {user_id} not found")
    if value and u.role == "owner":
        raise ValidationError("Owners always keep the full app - they can't be set to Field App Only")
    if value and u.role == "subcontractor":
        raise ValidationError("Subcontractor portal logins have their own portal and don't use the field app")
    u.field_app_only = None if value is None else bool(value)
    session.flush()
    audit(session, company_id, "security.user_field_app", "user_account", u.id, actor, channel,
          {"username": u.username, "field_app_only": u.field_app_only})
    return user_security(session, company_id, u.id)


def user_security(session: Session, company_id: int, user_id: int) -> dict:
    u = session.get(m.UserAccount, int(user_id))
    if u is None or u.company_id != company_id:
        raise NotFoundError(f"User {user_id} not found")
    by_role = ensure_security(session, company_id)
    perms = effective_permissions(session, u)
    return {"user_id": u.id, "username": u.username, "display_name": u.display_name, "role": u.role,
            "is_company_admin": u.role == "owner", "uses_role_default": not u.security_group_ids,
            "field_app_only": is_field_only(session, u), "field_app_override": u.field_app_only,
            "group_ids": user_group_ids(u, by_role), "permissions": sorted(perms),
            "gl_sources": (sorted(s) if (s := gl_sources_for(session, u)) is not None else None),
            "areas": _areas(perms)}


def _areas(perms: Iterable[str]) -> list[dict]:
    have = set(perms)
    out: dict[str, list] = {}
    for c in catalog():
        out.setdefault(c["area"], []).append({**c, "granted": c["key"] in have})
    return [{"area": a, "items": items} for a, items in out.items()]


def user_list(session: Session, company_id: int) -> list[dict]:
    by_role = ensure_security(session, company_id)
    rows = session.scalars(select(m.UserAccount).where(m.UserAccount.company_id == company_id).order_by(m.UserAccount.username))
    return [{"id": u.id, "username": u.username, "display_name": u.display_name, "role": u.role, "active": u.active,
             "is_company_admin": u.role == "owner", "uses_role_default": not u.security_group_ids,
             "group_ids": user_group_ids(u, by_role), "field_app_only": is_field_only(session, u),
             "field_app_override": u.field_app_only} for u in rows]


def reset_groups_for_role_change(u: m.UserAccount) -> None:
    """The role is the starting template: changing it puts the login back in the new role's default group."""
    u.security_group_ids = None


def overview(session: Session, company_id: int) -> dict:
    return {"rights": [{"key": r, "label": RIGHT_LABEL[r]} for r in RIGHTS], "gl_sources": GL_SOURCES,
            "max_user_groups": MAX_USER_GROUPS, **menu_access(session, company_id), "users": user_list(session, company_id)}
