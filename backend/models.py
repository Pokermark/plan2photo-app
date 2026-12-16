"""ORM models. Every core table carries company_id so one database can serve many
companies with fully separated data (in-house first, multi-company later)."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import (JSON, Boolean, CheckConstraint, Date, DateTime, Float, ForeignKey, Index, Integer, LargeBinary, Numeric, String,
                        Text, UniqueConstraint, text)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base

MONEY = Numeric(14, 2)
HOURS = Numeric(6, 2)

PROJECT_TYPES = ("commercial", "residential")
JOB_STATUSES = ("bidding", "active", "completed")
REVIEW_STATUSES = ("pending", "approved", "flagged")
EMPLOYEE_ROLES = ("owner", "pm", "superintendent", "field", "bookkeeper")
PAYMENT_METHODS = ("company_card", "cash", "check", "vendor_account", "personal_reimbursable", "other")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _check_in(table: str, column: str, values: tuple[str, ...]) -> CheckConstraint:
    allowed = ", ".join(f"'{v}'" for v in values)
    return CheckConstraint(f"{column} IN ({allowed})", name=f"ck_{table}_{column}")


class Company(Base):
    __tablename__ = "companies"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    state: Mapped[str] = mapped_column(String(2), default="MS")
    settings: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Employee(Base):
    __tablename__ = "employees"
    __table_args__ = (_check_in("employees", "role", EMPLOYEE_ROLES),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(20), default="field")
    burdened_hourly_rate: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    overtime_multiplier: Mapped[Decimal] = mapped_column(Numeric(5, 3), default=Decimal("1.5"))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CostCode(Base):
    """CSI MasterFormat division (01-33). Seeded per company; no custom code system."""
    __tablename__ = "cost_codes"
    __table_args__ = (UniqueConstraint("company_id", "code", name="uq_cost_codes_company_code"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    code: Mapped[str] = mapped_column(String(2))
    title: Mapped[str] = mapped_column(String(120))
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        UniqueConstraint("company_id", "job_number", name="uq_jobs_company_number"),
        _check_in("jobs", "project_type", PROJECT_TYPES),
        _check_in("jobs", "status", JOB_STATUSES),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_number: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(200))
    client_name: Mapped[str] = mapped_column(String(200), default="")
    city_state: Mapped[str] = mapped_column(String(120), default="")
    project_type: Mapped[str] = mapped_column(String(12))
    pre_tax_contract_amount: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    ms_contractors_tax: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    total_contract_amount: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    status: Mapped[str] = mapped_column(String(12), default="bidding")
    jobtread_job_id: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    # Phase 7 geofence (all optional; no coordinates = no geofence)
    site_lat: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    site_lng: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    geofence_radius_ft: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, default=500, server_default=text("500"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    # v8.30.0: a tester's own private render project (the tester login that owns it); NULL = a company job
    tester_user_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)


class JobBudgetLine(Base):
    __tablename__ = "job_budget_lines"
    __table_args__ = (Index("uq_job_budget_lines_company_external_ref", "company_id", "external_ref", unique=True),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    csi_code: Mapped[str] = mapped_column(String(2), index=True)
    description: Mapped[str] = mapped_column(String(300), default="")
    budget_amount: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    source: Mapped[str] = mapped_column(String(40), default="manual")
    external_ref: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)   # Phase 9: jobtread:<job>:<div>:<type>
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Receipt(Base):
    __tablename__ = "receipts"
    __table_args__ = (_check_in("receipts", "status", REVIEW_STATUSES),
                      Index("uq_receipts_company_external_ref", "company_id", "external_ref", unique=True))
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    csi_code: Mapped[str] = mapped_column(String(2), index=True)
    submitted_by: Mapped[str] = mapped_column(String(120), default="")
    vendor: Mapped[str] = mapped_column(String(200))
    receipt_date: Mapped[date] = mapped_column(Date)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    payment_method: Mapped[str] = mapped_column(String(30), default="company_card")
    description: Mapped[str] = mapped_column(Text, default="")
    file_path: Mapped[Optional[str]] = mapped_column(String(400), nullable=True)
    submitted_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("user_accounts.id"), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(10), default="pending", index=True)
    approved_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    reviewed_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    csi_auto_confidence: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)   # set when the division was auto-assigned
    # Phase 9: approved JobTread vendor bills imported as approved actuals (one row per bill x CSI division)
    jobtread_document_id: Mapped[Optional[str]] = mapped_column(String(80), nullable=True, index=True)
    external_ref: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    # Phase 15 (v8.0.0): optional line-item sub-code + cost type (NULL = division only / material by default)
    subcode_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    cost_type: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    # Phase 19 (v8.4.0): AP aging - when an on-account / reimbursable receipt or vendor bill was paid (NULL = open)
    paid_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    # Phase 34 (v8.18.0): vendor invoice number + due date (AI bill reader / AP), and the AI review row it came from
    invoice_number: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    due_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    ai_document_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    job: Mapped[Job] = relationship()


class TimesheetEntry(Base):
    __tablename__ = "timesheet_entries"
    __table_args__ = (_check_in("timesheet_entries", "status", REVIEW_STATUSES),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    csi_code: Mapped[str] = mapped_column(String(2), index=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    work_date: Mapped[date] = mapped_column(Date)
    regular_hours: Mapped[Decimal] = mapped_column(HOURS, default=Decimal("0"))
    overtime_hours: Mapped[Decimal] = mapped_column(HOURS, default=Decimal("0"))
    hourly_rate_snapshot: Mapped[Decimal] = mapped_column(MONEY)
    overtime_multiplier_snapshot: Mapped[Decimal] = mapped_column(Numeric(5, 3), default=Decimal("1.5"))
    labor_cost: Mapped[Decimal] = mapped_column(MONEY)
    notes: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(10), default="pending", index=True)
    approved_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    reviewed_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("user_accounts.id"), nullable=True)
    csi_auto_confidence: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)   # set when the division was auto-assigned
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    job: Mapped[Job] = relationship()
    employee: Mapped[Employee] = relationship()


class AuditLog(Base):
    """Who did what, from where (web UI, REST API, MCP/AI assistant, seed)."""
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    actor: Mapped[str] = mapped_column(String(120), default="system")
    channel: Mapped[str] = mapped_column(String(20), default="api")
    action: Mapped[str] = mapped_column(String(60))
    entity_type: Mapped[str] = mapped_column(String(40))
    entity_id: Mapped[Optional[int]] = mapped_column(nullable=True)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ============================================================================= Phase 3
USER_ROLES = EMPLOYEE_ROLES + ("subcontractor", "tester")        # subcontractor = outside portal login (Phase 8); tester = outside rendering tester (v8.30.0)
CO_STATUSES = ("draft", "submitted", "approved", "rejected")
SUB_STATUSES = ("active", "completed", "closed")
DRAW_STATUSES = ("pending", "approved", "paid", "flagged")


class UserAccount(Base):
    """A login. Scoped to one company; optionally linked to an Employee (required for field users)."""
    __tablename__ = "user_accounts"
    __table_args__ = (_check_in("user_accounts", "role", USER_ROLES),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    username: Mapped[str] = mapped_column(String(200), unique=True, index=True)   # lower-case email
    display_name: Mapped[str] = mapped_column(String(120), default="")
    password_hash: Mapped[str] = mapped_column(String(300))
    role: Mapped[str] = mapped_column(String(20))
    employee_id: Mapped[Optional[int]] = mapped_column(ForeignKey("employees.id"), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    # Phase 10: 4-digit time-clock PIN (salted PBKDF2-SHA256, never plaintext, never returned - only has_clock_pin)
    clock_pin_hash: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    # Phase 11 (v7.3.0): JobTread user id (read-only employee sync links logins to JobTread team members by it)
    jobtread_user_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # Phase 27 (v8.11.0): Sage 7-2-2 User List Group 1-5 (security_groups ids). NULL = the default group for the role.
    security_group_ids: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    # Phase 28 (v8.12.0): Field App Only override for this login. NULL = follow the security groups; True = always sent to
    # the /field app; False = keeps the full app even when its group says field-only.
    field_app_only: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_login_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # v8.23.0: temporary login (Calhoun1 / PIN 1111) - the user must set their own password AND PIN on first sign-in
    must_change_credentials: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    employee: Mapped[Optional[Employee]] = relationship()


class UserSession(Base):
    """Server-side session: only a SHA-256 of the token is stored, so a DB leak does not leak live sessions."""
    __tablename__ = "user_sessions"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user_accounts.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    user_agent: Mapped[str] = mapped_column(String(200), default="")
    user: Mapped[UserAccount] = relationship()


class ChangeOrder(Base):
    __tablename__ = "change_orders"
    __table_args__ = (UniqueConstraint("company_id", "job_id", "co_number", name="uq_change_orders_job_number"),
                      _check_in("change_orders", "status", CO_STATUSES))
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    co_number: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    csi_code: Mapped[Optional[str]] = mapped_column(String(2), nullable=True)
    pre_tax_amount: Mapped[Decimal] = mapped_column(MONEY)                   # negative = deductive CO
    budget_adjustment: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))   # cost-budget impact
    ms_contractors_tax: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))  # tax delta (frozen at approval)
    total_amount: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    status: Mapped[str] = mapped_column(String(10), default="draft", index=True)
    submitted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    budget_line_id: Mapped[Optional[int]] = mapped_column(nullable=True)
    created_by: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    job: Mapped[Job] = relationship()


class Subcontract(Base):
    __tablename__ = "subcontracts"
    __table_args__ = (_check_in("subcontracts", "status", SUB_STATUSES),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    csi_code: Mapped[str] = mapped_column(String(2), index=True)
    subcontractor_name: Mapped[str] = mapped_column(String(200))
    trade_description: Mapped[str] = mapped_column(String(300), default="")
    contract_amount: Mapped[Decimal] = mapped_column(MONEY)
    retainage_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal("0"))
    status: Mapped[str] = mapped_column(String(10), default="active")
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    job: Mapped[Job] = relationship()


class SubcontractorDraw(Base):
    __tablename__ = "subcontractor_draws"
    __table_args__ = (UniqueConstraint("subcontract_id", "draw_number", name="uq_draws_sub_number"),
                      _check_in("subcontractor_draws", "status", DRAW_STATUSES))
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    subcontract_id: Mapped[int] = mapped_column(ForeignKey("subcontracts.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    csi_code: Mapped[str] = mapped_column(String(2), index=True)
    draw_number: Mapped[int] = mapped_column()
    invoice_date: Mapped[date] = mapped_column(Date)
    gross_amount: Mapped[Decimal] = mapped_column(MONEY)
    retainage_held: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    net_payable: Mapped[Decimal] = mapped_column(MONEY)
    status: Mapped[str] = mapped_column(String(10), default="pending", index=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    approved_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    paid_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    subcontract: Mapped[Subcontract] = relationship()


# ============================================================================= Phase 4 (Ask AI)
class AiPendingAction(Base):
    """A money / approval change the AI assistant proposed. Nothing runs until the same signed-in user taps Confirm."""
    __tablename__ = "ai_pending_actions"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[Optional[int]] = mapped_column(nullable=True, index=True)       # None = API-key service caller
    provider: Mapped[str] = mapped_column(String(20))
    tool: Mapped[str] = mapped_column(String(40))
    params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    summary: Mapped[str] = mapped_column(String(500), default="")
    detail: Mapped[Optional[str]] = mapped_column(Text, nullable=True)     # v8.24.0: full card text when longer than the summary
    status: Mapped[str] = mapped_column(String(12), default="pending")    # pending | executed | cancelled | expired
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


# ============================================================================= Phase 5 (field time clock)
PUNCH_STATUSES = ("active", "completed", "cancelled")


class TimePunch(Base):
    """One clock-in / clock-out for a crew member on a job, with optional GPS. Clock-out creates a pending TimesheetEntry."""
    __tablename__ = "time_punches"
    __table_args__ = (
        _check_in("time_punches", "status", PUNCH_STATUSES),
        # a crew member can have only ONE active punch (enforced by the database on SQLite and PostgreSQL)
        Index("uq_time_punches_one_active", "crew_member_id", unique=True,
              sqlite_where=text("status = 'active'"), postgresql_where=text("status = 'active'")),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    crew_member_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)     # the Employee being clocked
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("user_accounts.id"), nullable=True)   # who tapped the button
    work_description: Mapped[str] = mapped_column(String(300), default="")
    csi_division: Mapped[str] = mapped_column(String(2))
    csi_confidence: Mapped[str] = mapped_column(String(10), default="low")        # high | medium | low | manual
    clock_in_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    clock_out_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    break_minutes: Mapped[int] = mapped_column(default=0)
    clock_in_lat: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    clock_in_lng: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    clock_in_accuracy_m: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    clock_out_lat: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    clock_out_lng: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    clock_out_accuracy_m: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(10), default="active", index=True)
    timesheet_id: Mapped[Optional[int]] = mapped_column(ForeignKey("timesheet_entries.id"), nullable=True, index=True)
    # Phase 7: distance from the job's site circle, recorded (never enforced) at clock-in / clock-out
    clock_in_distance_ft: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    clock_in_geofence_status: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    clock_out_distance_ft: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    clock_out_geofence_status: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    # Phase 10: required photo on clock-in AND clock-out, stored in the database (survives Railway redeploys)
    clock_in_photo_bytes: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True, deferred=True)
    clock_in_photo_mime: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    clock_out_photo_bytes: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True, deferred=True)
    clock_out_photo_mime: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Phase 31 (v8.15.0): field-app punches that were outside the geofence carry the worker's excuse and are flagged for the office
    clock_in_excuse: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    clock_out_excuse: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    needs_review: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True, default=False)
    review_reason: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    reviewed_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    job: Mapped[Job] = relationship()
    crew_member: Mapped[Employee] = relationship()


# ============================================================================= Phase 6 (Team Chat)
CHAT_KINDS = ("company", "job", "dm")


class ChatChannel(Base):
    """A chat room: one company-wide channel, one per active job, and private 1:1 direct messages."""
    __tablename__ = "chat_channels"
    __table_args__ = (_check_in("chat_channels", "kind", CHAT_KINDS),
                      UniqueConstraint("company_id", "job_id", name="uq_chat_channels_company_job"))
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(10), index=True)
    job_id: Mapped[Optional[int]] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), nullable=True, index=True)
    dm_key: Mapped[Optional[str]] = mapped_column(String(60), unique=True, nullable=True)     # "dm:{min_uid}:{max_uid}"
    created_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("user_accounts.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ChatMessage(Base):
    """One chat message. Jobsite photos are stored in the database itself (attachment_bytes) so they survive
    Railway redeploys (the container disk is wiped on every deploy)."""
    __tablename__ = "chat_messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    channel_id: Mapped[int] = mapped_column(ForeignKey("chat_channels.id", ondelete="CASCADE"), index=True)
    sender_user_id: Mapped[int] = mapped_column(ForeignKey("user_accounts.id"), index=True)
    sender_name: Mapped[str] = mapped_column(String(120))
    sender_role: Mapped[str] = mapped_column(String(20), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    translated_en: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    translated_es: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    attachment_bytes: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True, deferred=True)
    attachment_mime: Mapped[Optional[str]] = mapped_column(String(60), nullable=True)
    attachment_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ChatReadState(Base):
    """How far each person has read in each channel (drives unread badges)."""
    __tablename__ = "chat_read_states"
    __table_args__ = (UniqueConstraint("channel_id", "user_id", name="uq_chat_read_channel_user"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    channel_id: Mapped[int] = mapped_column(ForeignKey("chat_channels.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user_accounts.id", ondelete="CASCADE"), index=True)
    last_read_message_id: Mapped[int] = mapped_column(default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


# ============================================================================= Phase 8 (invite links + subcontractor portal)
INVITE_KINDS = ("invite", "reset")
SUB_DOC_TYPES = ("coi", "w9", "invoice", "photo", "other")


def _in_7_days() -> datetime:
    from datetime import timedelta
    return utcnow() + timedelta(days=7)


class UserInvite(Base):
    """One-time sign-up / password-reset link. Only the SHA-256 of the token is stored (the link is shown once)."""
    __tablename__ = "user_invites"
    __table_args__ = (_check_in("user_invites", "kind", INVITE_KINDS),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=True, index=True)
    email: Mapped[str] = mapped_column(String(200), index=True)
    display_name: Mapped[str] = mapped_column(String(120), default="")
    role: Mapped[str] = mapped_column(String(20))
    kind: Mapped[str] = mapped_column(String(10), default="invite")
    employee_id: Mapped[Optional[int]] = mapped_column(ForeignKey("employees.id", ondelete="SET NULL"), nullable=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    assigned_job_ids_json: Mapped[str] = mapped_column(Text, default="[]")
    vendor_name: Mapped[str] = mapped_column(String(200), default="")
    created_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("user_accounts.id", ondelete="SET NULL"), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_in_7_days)
    used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SubcontractorJobAccess(Base):
    """Which jobs a subcontractor login may see (portal, uploads, job chat). No row = no access."""
    __tablename__ = "subcontractor_job_access"
    __table_args__ = (UniqueConstraint("user_id", "job_id", name="uq_sub_access_user_job"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user_accounts.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    vendor_name: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    job: Mapped[Job] = relationship()


class SubcontractorDocument(Base):
    """COI / W-9 / invoice / progress photo uploaded by a sub. Bytes live in the database (survive Railway redeploys)."""
    __tablename__ = "subcontractor_documents"
    __table_args__ = (_check_in("subcontractor_documents", "doc_type", SUB_DOC_TYPES),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    uploaded_by_user_id: Mapped[int] = mapped_column(ForeignKey("user_accounts.id"), index=True)
    uploader_name: Mapped[str] = mapped_column(String(120), default="")
    doc_type: Mapped[str] = mapped_column(String(10))
    title: Mapped[str] = mapped_column(String(200), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    file_name: Mapped[str] = mapped_column(String(200))
    file_mime: Mapped[str] = mapped_column(String(60))
    file_bytes: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    file_size: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    job: Mapped[Job] = relationship()


# ============================================================================= Phase 9 (JobTread read-only sync)
class ExternalAccount(Base):
    """Vendors and customers imported from an outside system (JobTread). Unique per (company, source, external id)."""
    __tablename__ = "external_accounts"
    __table_args__ = (UniqueConstraint("company_id", "source", "external_id", name="uq_external_accounts_source_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    source: Mapped[str] = mapped_column(String(20), default="jobtread")
    external_id: Mapped[str] = mapped_column(String(80))
    account_type: Mapped[str] = mapped_column(String(20), default="vendor")      # vendor | customer | other
    name: Mapped[str] = mapped_column(String(200))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ============================================================================= Phase 12 (Job Photos)
PHOTO_CATEGORIES = ("progress", "issue", "delivery", "inspection", "safety", "before_after", "other")


class JobPhoto(Base):
    """A jobsite photo sent in from the field. Bytes live in the database (survive Railway redeploys); the API only
    ever returns metadata + image_url, and serves the bytes from an authenticated endpoint."""
    __tablename__ = "job_photos"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    uploaded_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("user_accounts.id", ondelete="SET NULL"), nullable=True, index=True)
    uploaded_by_name: Mapped[str] = mapped_column(String(120), default="")
    category: Mapped[str] = mapped_column(String(20), default="progress", index=True)
    caption: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    photo_bytes: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    photo_mime: Mapped[str] = mapped_column(String(64))
    lat: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    lng: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    job: Mapped[Job] = relationship()


# ============================================================================= Phase 13 (v7.5.0: two-way QuickBooks Online sync)
QBO_ENVIRONMENTS = ("production", "sandbox")
QBO_LOCAL_TYPES = ("job", "receipt", "timesheet", "sub_draw", "invoice", "vendor", "customer")  # invoice = customer_invoices (Phase 15)
QBO_LINK_STATUSES = ("synced", "skipped_jobtread", "error")


class QboConnection(Base):
    """One QuickBooks Online company connected per Contractor Ops company. OAuth tokens are stored ENCRYPTED
    (integrations/qbo_client.encrypt_token); the API never returns them."""
    __tablename__ = "qbo_connections"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), unique=True, index=True)
    realm_id: Mapped[str] = mapped_column(String(40))
    company_name: Mapped[str] = mapped_column(String(200), default="")
    environment: Mapped[str] = mapped_column(String(12), default="production")
    access_token_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    refresh_token_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    token_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    auto_sync: Mapped[bool] = mapped_column(Boolean, default=True)
    skip_jobtread_bills: Mapped[bool] = mapped_column(Boolean, default=True)
    account_mappings_json: Mapped[str] = mapped_column(Text, default="{}")
    accounts_cache_json: Mapped[str] = mapped_column(Text, default="[]")
    last_synced_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    connected_by: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class QboEntityLink(Base):
    """Idempotency + two-way tracking: which Contractor Ops record became which QuickBooks entity (or why it was
    skipped / failed). One row per (company, local_type, local_id), so re-syncing never double-posts."""
    __tablename__ = "qbo_entity_links"
    __table_args__ = (Index("uq_qbo_entity_links_local", "company_id", "local_type", "local_id", unique=True),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    local_type: Mapped[str] = mapped_column(String(20))
    local_id: Mapped[int] = mapped_column(Integer)
    qbo_entity_type: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    qbo_id: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    qbo_sync_token: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    direction: Mapped[str] = mapped_column(String(8), default="push")
    status: Mapped[str] = mapped_column(String(20), default="synced", index=True)
    detail: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    last_synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


# ============================================================================= Phase 15 (v8.0.0: deep job costing + construction accounting)
COST_TYPES = ("material", "labor", "subcontract", "equipment", "other")
COMMITMENT_KINDS = ("po", "subcontract")
COMMITMENT_STATUSES = ("draft", "open", "closed", "void")
INVOICE_STATUSES = ("draft", "sent", "paid", "void")


class CostSubcode(Base):
    """Line-item sub-code under a CSI division (e.g. 03-100 Footings). job_id NULL = company-wide template."""
    __tablename__ = "cost_subcodes"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[Optional[int]] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), nullable=True, index=True)
    csi_division: Mapped[str] = mapped_column(String(2), index=True)
    code: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(200))
    cost_type: Mapped[str] = mapped_column(String(20), default="material")
    budget_amount: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


SUB_CO_STATUSES = ("pending", "approved", "void")


class SubcontractChangeOrder(Base):
    """v8.27.0: a change order to a subcontract (sub CO). Approving it adds its amount to the subcontract's contract amount
    (the amount before is kept in contract_before); voiding an approved one takes it back out. Nothing is ever deleted."""
    __tablename__ = "subcontract_change_orders"
    __table_args__ = (UniqueConstraint("subcontract_id", "sco_number", name="uq_sub_co_number"),
                      _check_in("subcontract_change_orders", "status", SUB_CO_STATUSES))
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    subcontract_id: Mapped[int] = mapped_column(ForeignKey("subcontracts.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    sco_number: Mapped[int] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(Text, default="")
    amount: Mapped[Decimal] = mapped_column(MONEY)                        # negative = deduct
    status: Mapped[str] = mapped_column(String(10), default="pending", index=True)
    contract_before: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)
    approved_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    void_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    voided_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    voided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    subcontract: Mapped[Subcontract] = relationship()


class Commitment(Base):
    """Purchase order or subcontract committed against a job (contracted vs. billed vs. paid vs. retainage)."""
    __tablename__ = "commitments"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(12), default="po")
    number: Mapped[str] = mapped_column(String(40), default="")
    vendor_name: Mapped[str] = mapped_column(String(200), default="")
    csi_division: Mapped[str] = mapped_column(String(2), index=True)
    subcode_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    cost_type: Mapped[str] = mapped_column(String(20), default="material")
    description: Mapped[str] = mapped_column(Text, default="")
    original_amount: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    approved_co_amount: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    retainage_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal("0"))
    billed_to_date: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    paid_to_date: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    retainage_held: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    status: Mapped[str] = mapped_column(String(10), default="open", index=True)
    issued_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CustomerInvoice(Base):
    """Owner progress billing (AIA-style draw): gross work billed, retainage withheld, net due."""
    __tablename__ = "customer_invoices"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    invoice_number: Mapped[str] = mapped_column(String(40), default="")
    draw_number: Mapped[int] = mapped_column(Integer, default=1)
    period_start: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    period_end: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    description: Mapped[str] = mapped_column(Text, default="")
    gross_amount: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    retainage_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal("10"))
    retainage_amount: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    net_amount: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    status: Mapped[str] = mapped_column(String(10), default="draft", index=True)
    issued_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    due_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    paid_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    qbo_invoice_id: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    job: Mapped[Job] = relationship()


# ============================================================================= Phase 16 (v8.1.0: interactive cost code entries)
ENTRY_KINDS = ("actual", "budget")
ENTRY_UNITS = ("EA", "SF", "LF", "CY", "TON", "HR", "DAY", "LS", "BF", "GAL", "BOX", "LOAD")


class CostCodeEntry(Base):
    """A line item Hobbs adds by hand under a CSI division / sub-code: his own materials, quantities, unit costs,
    vendors and invoices. entry_kind 'budget' = takeoff / estimate line (adds to the division budget); 'actual' = real
    purchased material or cost (rolls into actual cost, variance, WIP and the ledger CSV)."""
    __tablename__ = "cost_code_entries"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    division_code: Mapped[str] = mapped_column(String(2), index=True)
    sub_code_id: Mapped[Optional[int]] = mapped_column(ForeignKey("cost_subcodes.id", ondelete="SET NULL"), nullable=True, index=True)
    entry_kind: Mapped[str] = mapped_column(String(10), default="actual", index=True)
    cost_type: Mapped[str] = mapped_column(String(20), default="material")
    description: Mapped[str] = mapped_column(String(300))
    quantity: Mapped[float] = mapped_column(Float, default=1.0)
    unit: Mapped[str] = mapped_column(String(12), default="EA")
    unit_cost: Mapped[float] = mapped_column(Float, default=0.0)
    total_cost: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    vendor_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    invoice_number: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    entry_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

# ============================================================================= Phase 17 (v8.2.0: estimating & branded proposals)
ESTIMATE_STATUSES = ("draft", "sent", "approved", "declined", "converted")
ESTIMATE_COST_TYPES = ("material", "labor", "subcontract", "equipment", "allowance", "other")


class Estimate(Base):
    """A bid / estimate (standalone prospect or tied to an existing job) priced by CSI division with overhead, profit,
    contingency and the Mississippi contractor's tax (commercial > $10,000 only). Converts into a live job budget."""
    __tablename__ = "estimates"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[Optional[int]] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True, index=True)
    estimate_number: Mapped[str] = mapped_column(String(40), default="")
    title: Mapped[str] = mapped_column(String(200))
    client_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    client_email: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    client_phone: Mapped[Optional[str]] = mapped_column(String(60), nullable=True)
    project_address: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    contract_type: Mapped[str] = mapped_column(String(12), default="commercial")
    status: Mapped[str] = mapped_column(String(12), default="draft", index=True)
    overhead_pct: Mapped[float] = mapped_column(Float, default=10.0)
    profit_pct: Mapped[float] = mapped_column(Float, default=10.0)
    contingency_pct: Mapped[float] = mapped_column(Float, default=0.0)
    ms_tax_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    valid_until: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    scope_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    exclusions: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    payment_terms: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    converted_job_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class EstimateLine(Base):
    """One takeoff line on an estimate: CSI division, cost type, qty x unit cost (or lump sum), allowance flag."""
    __tablename__ = "estimate_lines"
    id: Mapped[int] = mapped_column(primary_key=True)
    estimate_id: Mapped[int] = mapped_column(ForeignKey("estimates.id", ondelete="CASCADE"), index=True)
    csi_division: Mapped[str] = mapped_column(String(2), index=True)
    subcode_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    cost_type: Mapped[str] = mapped_column(String(20), default="material")
    description: Mapped[str] = mapped_column(String(300))
    quantity: Mapped[float] = mapped_column(Float, default=1.0)
    unit: Mapped[str] = mapped_column(String(12), default="EA")
    unit_cost: Mapped[float] = mapped_column(Float, default=0.0)
    line_cost: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    is_allowance: Mapped[bool] = mapped_column(Boolean, default=False)
    vendor_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    takeoff_key: Mapped[Optional[str]] = mapped_column(String(80), nullable=True, index=True)   # Phase 36: line sent by On-Screen Takeoff
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

# ============================================================================= Phase 18 (v8.3.0: sub compliance holds & lien waivers)
COMPLIANCE_DOC_TYPES = ("coi_gl", "coi_wc", "coi_auto", "w9", "ms_license", "other")
WAIVER_TYPES = ("conditional_progress", "unconditional_progress", "conditional_final", "unconditional_final")
WAIVER_STATUSES = ("requested", "received", "verified")


class SubComplianceDoc(Base):
    """A subcontractor's insurance certificate (GL / WC / Auto COI), W-9, Mississippi contractor license or other
    compliance paper. Matched to subcontracts / commitments / draws by subcontractor name (case-insensitive)."""
    __tablename__ = "sub_compliance_docs"
    __table_args__ = (_check_in("sub_compliance_docs", "doc_type", COMPLIANCE_DOC_TYPES),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    subcontractor_name: Mapped[str] = mapped_column(String(200), index=True)
    subcontractor_id: Mapped[Optional[int]] = mapped_column(ForeignKey("user_accounts.id", ondelete="SET NULL"), nullable=True)
    doc_type: Mapped[str] = mapped_column(String(20), index=True)
    policy_number: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    carrier_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    coverage_amount: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    effective_date: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    expiration_date: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    verified: Mapped[bool] = mapped_column(Boolean, default=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    file_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class LienWaiver(Base):
    """Conditional / unconditional, progress / final lien waiver from a subcontractor for a job (optionally a draw)."""
    __tablename__ = "lien_waivers"
    __table_args__ = (_check_in("lien_waivers", "waiver_type", WAIVER_TYPES),
                      _check_in("lien_waivers", "status", WAIVER_STATUSES))
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    subcontract_id: Mapped[Optional[int]] = mapped_column(ForeignKey("subcontracts.id", ondelete="SET NULL"), nullable=True, index=True)
    draw_id: Mapped[Optional[int]] = mapped_column(ForeignKey("subcontractor_draws.id", ondelete="SET NULL"), nullable=True, index=True)
    subcontractor_name: Mapped[str] = mapped_column(String(200), index=True)
    waiver_type: Mapped[str] = mapped_column(String(30), default="conditional_progress")
    through_date: Mapped[str] = mapped_column(String(10))
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(10), default="requested", index=True)
    signed_by: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    signed_date: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    check_or_ref: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    job: Mapped[Job] = relationship()


class ComplianceSettings(Base):
    """Per-company payment hold rules (one row per company, created on first read)."""
    __tablename__ = "compliance_settings"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), unique=True, index=True)
    enforce_payment_holds: Mapped[bool] = mapped_column(Boolean, default=False)
    require_coi_gl: Mapped[bool] = mapped_column(Boolean, default=True)
    require_coi_wc: Mapped[bool] = mapped_column(Boolean, default=True)
    require_w9: Mapped[bool] = mapped_column(Boolean, default=True)
    require_ms_license: Mapped[bool] = mapped_column(Boolean, default=False)
    require_lien_waiver: Mapped[bool] = mapped_column(Boolean, default=True)
    expiring_warning_days: Mapped[int] = mapped_column(Integer, default=30)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


# ============================================================================= Phase 19 (v8.4.0: AIA pay apps, aging, cash flow, labor burden)
AIA_STATUSES = ("draft", "submitted", "approved", "paid")


class LaborBurdenSettings(Base):
    """Per-company payroll burden percentages (one row per company, created on first read with 0% everywhere, so
    job costs are unchanged until the office sets them). total = FICA + FUTA/SUTA + WC + GL + benefits."""
    __tablename__ = "labor_burden_settings"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), unique=True, index=True)
    fica_pct: Mapped[float] = mapped_column(Float, default=0.0)
    futa_suta_pct: Mapped[float] = mapped_column(Float, default=0.0)
    workers_comp_pct: Mapped[float] = mapped_column(Float, default=0.0)
    gl_insurance_pct: Mapped[float] = mapped_column(Float, default=0.0)
    benefits_pct: Mapped[float] = mapped_column(Float, default=0.0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    @property
    def total_burden_pct(self) -> float:
        return round(sum(float(getattr(self, f) or 0) for f in
                         ("fica_pct", "futa_suta_pct", "workers_comp_pct", "gl_insurance_pct", "benefits_pct")), 2)


class AiaPayApp(Base):
    """AIA-style G702 Application and Certificate for Payment (one per job per billing period)."""
    __tablename__ = "aia_pay_apps"
    __table_args__ = (UniqueConstraint("job_id", "application_number", name="uq_aia_pay_apps_job_number"),
                      _check_in("aia_pay_apps", "status", AIA_STATUSES))
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    application_number: Mapped[int] = mapped_column(Integer, default=1)
    period_to: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(10), default="draft", index=True)
    owner_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    architect_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    contract_date: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    original_contract_sum: Mapped[float] = mapped_column(Float, default=0.0)
    net_change_orders: Mapped[float] = mapped_column(Float, default=0.0)
    retainage_work_pct: Mapped[float] = mapped_column(Float, default=10.0)
    retainage_stored_pct: Mapped[float] = mapped_column(Float, default=10.0)
    less_previous_certificates: Mapped[Optional[float]] = mapped_column(Float, nullable=True)   # NULL = auto from prior app
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    job: Mapped[Job] = relationship()


class AiaPayAppLine(Base):
    """G703 Continuation Sheet (Schedule of Values) line."""
    __tablename__ = "aia_pay_app_lines"
    id: Mapped[int] = mapped_column(primary_key=True)
    pay_app_id: Mapped[int] = mapped_column(ForeignKey("aia_pay_apps.id", ondelete="CASCADE"), index=True)
    csi_division: Mapped[str] = mapped_column(String(2), default="01")
    description: Mapped[str] = mapped_column(String(300), default="")
    scheduled_value: Mapped[float] = mapped_column(Float, default=0.0)
    work_previous: Mapped[float] = mapped_column(Float, default=0.0)
    work_this_period: Mapped[float] = mapped_column(Float, default=0.0)
    materials_stored: Mapped[float] = mapped_column(Float, default=0.0)
    retainage_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)


# ============================================================================= Phase 20 (v8.5.0): daily field logs & job schedules
WEATHER_CONDITIONS = ("Clear", "Partly Cloudy", "Cloudy", "Rain", "Storm / Wind", "Fog", "Extreme Heat", "Cold")
SCHEDULE_STATUSES = ("not_started", "in_progress", "completed", "delayed")


class DailyLog(Base):
    """Superintendent / field daily log for one job on one day (weather, crew, work done, deliveries, delays, safety)."""
    __tablename__ = "daily_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    log_date: Mapped[str] = mapped_column(String(10), index=True)
    weather: Mapped[str] = mapped_column(String(40), default="Clear")
    temp_high_f: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    weather_delay: Mapped[bool] = mapped_column(Boolean, default=False)
    crew_count: Mapped[int] = mapped_column(Integer, default=0)
    sub_count: Mapped[int] = mapped_column(Integer, default=0)
    work_completed: Mapped[str] = mapped_column(Text, default="")
    materials_delivered: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    delays_issues: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    safety_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    visitors: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    job: Mapped[Job] = relationship()


class ScheduleTask(Base):
    """Job schedule task or milestone (lightweight Gantt row) with an optional finish-to-start predecessor."""
    __tablename__ = "schedule_tasks"
    __table_args__ = (_check_in("schedule_tasks", "status", SCHEDULE_STATUSES),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    csi_division: Mapped[Optional[str]] = mapped_column(String(2), nullable=True)
    title: Mapped[str] = mapped_column(String(200))
    assigned_trade: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    start_date: Mapped[str] = mapped_column(String(10))
    end_date: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(12), default="not_started", index=True)
    percent_complete: Mapped[int] = mapped_column(Integer, default=0)
    is_milestone: Mapped[bool] = mapped_column(Boolean, default=False)
    predecessor_id: Mapped[Optional[int]] = mapped_column(ForeignKey("schedule_tasks.id", ondelete="SET NULL"), nullable=True, index=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    job: Mapped[Job] = relationship()



# ============================================================================= Phase 21 (v8.6.0): RFIs, submittals & punch lists
RFI_STATUSES = ("open", "answered", "closed", "void")
SUBMITTAL_STATUSES = ("pending", "submitted", "approved", "approved_as_noted", "revise_resubmit", "rejected")
PUNCH_PRIORITIES = ("low", "normal", "high", "critical")
PUNCH_STATUSES = ("open", "in_progress", "ready_for_review", "signed_off")


class Rfi(Base):
    """Commercial Request for Information to the architect / engineer / consultant (numbered RFI-001.. per job)."""
    __tablename__ = "rfis"
    __table_args__ = (_check_in("rfis", "status", RFI_STATUSES), UniqueConstraint("job_id", "rfi_number", name="uq_rfis_job_number"))
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    rfi_number: Mapped[str] = mapped_column(String(20))
    subject: Mapped[str] = mapped_column(String(200))
    csi_division: Mapped[Optional[str]] = mapped_column(String(2), nullable=True)
    spec_section: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    question: Mapped[str] = mapped_column(Text)
    assigned_to: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    submitted_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    date_submitted: Mapped[str] = mapped_column(String(10))
    due_date: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    status: Mapped[str] = mapped_column(String(12), default="open", index=True)
    official_response: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    responded_by: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    responded_date: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    cost_impact: Mapped[bool] = mapped_column(Boolean, default=False)
    cost_impact_amount: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    schedule_impact: Mapped[bool] = mapped_column(Boolean, default=False)
    schedule_impact_days: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    job: Mapped[Job] = relationship()


class Submittal(Base):
    """Material / shop-drawing submittal (numbered SUB-001.. per job) with revision tracking and procurement dates."""
    __tablename__ = "submittals"
    __table_args__ = (_check_in("submittals", "status", SUBMITTAL_STATUSES),
                      UniqueConstraint("job_id", "submittal_number", name="uq_submittals_job_number"))
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    submittal_number: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(200))
    csi_division: Mapped[Optional[str]] = mapped_column(String(2), nullable=True, index=True)
    spec_section: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    vendor_or_sub: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    submitted_date: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    due_date: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    reviewed_date: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    reviewed_by: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    reviewer_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    lead_time_days: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    required_on_site_date: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    job: Mapped[Job] = relationship()


class PunchItem(Base):
    """Closeout punch-list item (numbered PL-001.. per job). Every item signed off = final retainage can be released."""
    __tablename__ = "punch_items"
    __table_args__ = (_check_in("punch_items", "status", PUNCH_STATUSES), _check_in("punch_items", "priority", PUNCH_PRIORITIES),
                      UniqueConstraint("job_id", "item_number", name="uq_punch_items_job_number"))
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    item_number: Mapped[str] = mapped_column(String(20))
    room_location: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    trade: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    csi_division: Mapped[Optional[str]] = mapped_column(String(2), nullable=True)
    # Subcontractors are subcontractor-role logins (user_accounts) in this app - there is no separate subcontractors table
    assigned_sub_id: Mapped[Optional[int]] = mapped_column(ForeignKey("user_accounts.id", ondelete="SET NULL"), nullable=True, index=True)
    assigned_sub_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    description: Mapped[str] = mapped_column(Text)
    priority: Mapped[str] = mapped_column(String(10), default="normal")
    status: Mapped[str] = mapped_column(String(20), default="open", index=True)
    due_date: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    photo_id: Mapped[Optional[int]] = mapped_column(ForeignKey("job_photos.id", ondelete="SET NULL"), nullable=True)
    signoff_photo_id: Mapped[Optional[int]] = mapped_column(ForeignKey("job_photos.id", ondelete="SET NULL"), nullable=True)
    signed_off_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    signed_off_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    job: Mapped[Job] = relationship()

# ============================================================================= Phase 22 (v8.7.0: Plan Room & estimate import)
PLAN_DISCIPLINES = ("architectural", "structural", "mechanical", "electrical", "plumbing", "fire_life_safety", "civil",
                    "interior", "other")
PLAN_STAMP_STATUSES = ("draft", "out_for_pe_stamp", "stamped_ifc", "as_built", "superseded")


class PlanSheet(Base):
    """One revision of one drawing sheet (A-101, E-202, LS-100 ...) on a job. Uploading the same sheet number again
    adds Rev N+1, flips older revisions to is_current=False / superseded and keeps the full history."""
    __tablename__ = "plan_sheets"
    __table_args__ = (_check_in("plan_sheets", "discipline", PLAN_DISCIPLINES),
                      _check_in("plan_sheets", "stamp_status", PLAN_STAMP_STATUSES),
                      Index("ix_plan_sheets_job_sheet", "job_id", "sheet_number"))
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    sheet_number: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(200), default="")
    discipline: Mapped[str] = mapped_column(String(20), default="other")
    revision_number: Mapped[int] = mapped_column(Integer, default=0)
    revision_label: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    stamp_status: Mapped[str] = mapped_column(String(20), default="draft", index=True)
    prior_stamp_status: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)   # restored if re-promoted
    engineer_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    stamped_date: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    file_name: Mapped[str] = mapped_column(String(255), default="")
    file_path: Mapped[str] = mapped_column(String(400), default="")
    mime_type: Mapped[str] = mapped_column(String(100), default="application/octet-stream")
    file_size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    file_bytes: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True, deferred=True)  # survives redeploys
    is_current: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    uploaded_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    job: Mapped[Job] = relationship()


# ============================================================================= Phase 23 (v8.8.0): full JobTread import
class ExternalRecord(Base):
    """Which local row came from which outside record (JobTread time entry, invoice, task, ...).

    * idempotency: re-running the JobTread import finds the row it made last time instead of creating a duplicate;
    * QuickBooks duplicate guard: a row registered here with block_qbo=True is NEVER pushed to QuickBooks Online by
      services/qbo_sync.py, no matter how the 'Skip JobTread bills' setting is set (JobTread already posts its own
      records to QBO)."""
    __tablename__ = "external_records"
    __table_args__ = (Index("uq_external_records_local", "company_id", "source", "local_type", "local_id", unique=True),
                      Index("ix_external_records_ext", "company_id", "source", "external_type", "external_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    source: Mapped[str] = mapped_column(String(20), default="jobtread")
    external_type: Mapped[str] = mapped_column(String(30))
    external_id: Mapped[str] = mapped_column(String(160))
    local_type: Mapped[str] = mapped_column(String(30))
    local_id: Mapped[int] = mapped_column(Integer)
    block_qbo: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ExternalPayment(Base):
    """A payment recorded in JobTread (debit = paid to a vendor, credit = received from a customer) and the bills /
    invoices it was applied to. Reference only - payments are never pushed to QuickBooks from here."""
    __tablename__ = "external_payments"
    __table_args__ = (Index("uq_external_payments_ext", "company_id", "source", "external_id", unique=True),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[Optional[int]] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True, index=True)
    source: Mapped[str] = mapped_column(String(20), default="jobtread")
    external_id: Mapped[str] = mapped_column(String(80))
    payment_type: Mapped[str] = mapped_column(String(10))
    amount: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    paid_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    account_name: Mapped[str] = mapped_column(String(200), default="")
    account_type: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    description: Mapped[str] = mapped_column(Text, default="")
    applications: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


STORED_FILE_STATUSES = ("pending", "stored", "photo", "too_large", "error")


class StoredFile(Base):
    """A document imported from JobTread (bill / invoice PDFs, spreadsheets). Bytes live in the database so they
    survive Railway redeploys; JobTread photos become job_photos (photo_id) instead of being stored twice."""
    __tablename__ = "stored_files"
    __table_args__ = (Index("uq_stored_files_ext", "company_id", "source", "external_id", unique=True),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[Optional[int]] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), nullable=True, index=True)
    source: Mapped[str] = mapped_column(String(20), default="jobtread")
    external_id: Mapped[str] = mapped_column(String(80))
    name: Mapped[str] = mapped_column(String(300), default="")
    mime: Mapped[str] = mapped_column(String(160), default="application/octet-stream")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    folder: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    linked_type: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)       # vendor_bill / customer_invoice
    linked_external_id: Mapped[Optional[str]] = mapped_column(String(80), nullable=True, index=True)
    invoice_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    photo_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    file_bytes: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True, deferred=True)
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    external_created_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ============================================================================= Phase 27 (v8.11.0): Sage 100 Contractor-style
# security (7-2-1 Security Groups, 7-2-2 User List group assignment, F7 window / menu / command "Permit Access to") and a
# Sage-style numbered general ledger (chart of accounts with account ranges, double-entry journal, posting periods 0-12).
class SecurityGroup(Base):
    """Sage 7-2-1 Security Groups row: Group#, Group Name, Save / Delete / Void / Chg Period / Print Checks rights,
    GL Transaction Source Security (NULL = every source) and Notes. role_template marks the default group made for an app role."""
    __tablename__ = "security_groups"
    __table_args__ = (UniqueConstraint("company_id", "group_number", name="uq_security_groups_company_number"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    group_number: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(60))
    can_save: Mapped[bool] = mapped_column(Boolean, default=False)
    can_delete: Mapped[bool] = mapped_column(Boolean, default=False)
    can_void: Mapped[bool] = mapped_column(Boolean, default=False)
    can_change_period: Mapped[bool] = mapped_column(Boolean, default=False)
    can_print_checks: Mapped[bool] = mapped_column(Boolean, default=False)
    # Phase 32 (v8.16.0): Print right for the Reports menu (print / PDF / CSV). NULL on older groups = allowed.
    can_print_reports: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    gl_sources: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    role_template: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    # Phase 28 (v8.12.0): Field App Only - members whose groups are ALL field-app-only only ever see the /field app.
    # NULL = the default (ON for the Field Crew group, OFF for every other group).
    field_app_only: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FieldNote(Base):
    """Phase 28 (v8.12.0): a short note sent in from the Calhoun Field app. Also appended to that day's daily log so the
    office sees it there; this table lets each crew member read back their own notes and de-duplicates offline re-sends."""
    __tablename__ = "field_notes"
    __table_args__ = (UniqueConstraint("company_id", "user_id", "client_id", name="uq_field_notes_client"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("user_accounts.id"), nullable=True, index=True)
    author: Mapped[str] = mapped_column(String(120), default="")
    body: Mapped[str] = mapped_column(Text)
    client_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    daily_log_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    job: Mapped[Job] = relationship()


class MenuSecurity(Base):
    """Sage F7 'Permit Access to' for one window / menu / command item: the security groups allowed to use it.
    No row = the default (the role groups that had it before v8.11.0). An explicit EMPTY list = every group (Sage rule)."""
    __tablename__ = "menu_security"
    __table_args__ = (UniqueConstraint("company_id", "item_key", name="uq_menu_security_company_item"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    item_key: Mapped[str] = mapped_column(String(60))
    group_ids: Mapped[list] = mapped_column(JSON, default=list)
    updated_by: Mapped[str] = mapped_column(String(120), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


GL_ACCOUNT_TYPES = ("cash", "current_asset", "wip_asset", "fixed_asset", "accum_depreciation", "other_asset",
                    "current_liability", "long_term_liability", "equity", "operating_income", "direct_expense",
                    "equipment_expense", "overhead_expense", "admin_expense", "other_income", "other_expense", "income_tax")


class GlAccountRange(Base):
    """Sage 1-8 General Ledger Setup > account ranges: every ledger account number must fall inside its type's range."""
    __tablename__ = "gl_account_ranges"
    __table_args__ = (UniqueConstraint("company_id", "account_type", name="uq_gl_ranges_company_type"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    account_type: Mapped[str] = mapped_column(String(30))
    low: Mapped[int] = mapped_column(Integer)
    high: Mapped[int] = mapped_column(Integer)


class GlAccount(Base):
    """Sage 1-7 General Ledger Accounts: whole-number account (no decimals, up to 10 digits), short / long name, type from
    its range, debit / credit normal balance, cost type for direct / equipment expense, subsidiary (job / vendor /
    employee), dedicated controlling accounts (AR / AP) that journal entries cannot post to directly, summary account."""
    __tablename__ = "gl_accounts"
    __table_args__ = (UniqueConstraint("company_id", "number", name="uq_gl_accounts_company_number"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    number: Mapped[int] = mapped_column(Integer, index=True)
    short_name: Mapped[str] = mapped_column(String(60))
    long_name: Mapped[str] = mapped_column(String(200), default="")
    account_type: Mapped[str] = mapped_column(String(30))
    normal_balance: Mapped[str] = mapped_column(String(6), default="debit")
    cost_type: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    subsidiary: Mapped[str] = mapped_column(String(10), default="none")
    dedicated: Mapped[bool] = mapped_column(Boolean, default=False)
    summary_account: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class GlSettings(Base):
    """Per-company GL setup: fiscal year-end month and the posting (controlling) accounts the app posts to automatically."""
    __tablename__ = "gl_settings"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), unique=True, index=True)
    fiscal_year_end_month: Mapped[int] = mapped_column(Integer, default=12)
    posting_accounts: Mapped[dict] = mapped_column(JSON, default=dict)
    auto_post: Mapped[bool] = mapped_column(Boolean, default=True)
    # Phase 29 (v8.13.0): posting options (burden, AIA, JobTread payments, contractor's tax) + one-time upgrade marks
    options: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class GlPeriod(Base):
    """A closed posting period (Sage 1-6 Period / Fiscal Year Management). No row = open."""
    __tablename__ = "gl_periods"
    __table_args__ = (UniqueConstraint("company_id", "fiscal_year", "period", name="uq_gl_periods"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    fiscal_year: Mapped[int] = mapped_column(Integer)
    period: Mapped[int] = mapped_column(Integer)
    closed: Mapped[bool] = mapped_column(Boolean, default=True)
    closed_by: Mapped[str] = mapped_column(String(120), default="")
    closed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class JournalEntry(Base):
    """Double-entry journal transaction (Sage 1-3 Journal Transactions). Auto entries carry source_type / source_id of the
    record that made them (receipt, invoice, draw, timesheet, ...) and a hash of their lines; a changed or deleted source
    gets a reversing entry plus a new entry, never an edit, so the audit trail stays intact."""
    __tablename__ = "journal_entries"
    __table_args__ = (UniqueConstraint("company_id", "entry_number", name="uq_journal_entries_company_number"),
                      Index("ix_journal_entries_src_doc", "company_id", "source_type", "source_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    entry_number: Mapped[int] = mapped_column(Integer)
    entry_date: Mapped[date] = mapped_column(Date, index=True)
    fiscal_year: Mapped[int] = mapped_column(Integer, index=True)
    period: Mapped[int] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(4), default="JE", index=True)
    source_type: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    source_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    source_ref: Mapped[str] = mapped_column(String(120), default="")
    job_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    description: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(10), default="posted")
    reverses_entry_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    reversed_by_entry_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    lines_hash: Mapped[str] = mapped_column(String(64), default="")
    created_by: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    lines: Mapped[list["JournalLine"]] = relationship(back_populates="entry", cascade="all, delete-orphan",
                                                      order_by="JournalLine.line_no")


class JournalLine(Base):
    __tablename__ = "journal_lines"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    entry_id: Mapped[int] = mapped_column(ForeignKey("journal_entries.id", ondelete="CASCADE"), index=True)
    line_no: Mapped[int] = mapped_column(Integer, default=1)
    account_id: Mapped[int] = mapped_column(ForeignKey("gl_accounts.id"), index=True)
    debit: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    credit: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    job_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    csi_code: Mapped[Optional[str]] = mapped_column(String(2), nullable=True)
    cost_type: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    subaccount: Mapped[str] = mapped_column(String(120), default="")
    memo: Mapped[str] = mapped_column(String(300), default="")
    entry: Mapped[JournalEntry] = relationship(back_populates="lines")
    account: Mapped[GlAccount] = relationship()




# ============================================================================= Phase 29 (v8.13.0): Sage-style AP payments,
# checks, bank reconciliation and 1099s. All new tables (create_all) - additive and safe on the live database.
class Vendor(Base):
    """Sage 4-4 Vendors: one record per payee; holds the 1099 setup (Federal Id#, 1099 status / box)."""
    __tablename__ = "vendors"
    __table_args__ = (UniqueConstraint("company_id", "name_key", name="uq_vendors_company_name"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    name_key: Mapped[str] = mapped_column(String(200))                # lower-case name, for matching receipts / subs
    legal_name: Mapped[str] = mapped_column(String(200), default="")  # owner's name for a sole proprietor (1099 'Payee')
    address1: Mapped[str] = mapped_column(String(200), default="")
    address2: Mapped[str] = mapped_column(String(200), default="")
    city: Mapped[str] = mapped_column(String(100), default="")
    state: Mapped[str] = mapped_column(String(2), default="")
    zip: Mapped[str] = mapped_column(String(10), default="")
    email: Mapped[str] = mapped_column(String(200), default="")
    phone: Mapped[str] = mapped_column(String(40), default="")
    tin: Mapped[str] = mapped_column(String(20), default="")          # Federal Id# (EIN or SSN); masked on screen
    tin_type: Mapped[str] = mapped_column(String(4), default="")      # ein | ssn
    is_1099: Mapped[bool] = mapped_column(Boolean, default=False)
    box_1099: Mapped[str] = mapped_column(String(10), default="NEC1")
    notes: Mapped[str] = mapped_column(Text, default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Vendor1099Adjustment(Base):
    """Sage '1099 Balance Startup and Adjustment': amounts paid outside this app (e.g. in QuickBooks earlier in the year)."""
    __tablename__ = "vendor_1099_adjustments"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id", ondelete="CASCADE"), index=True)
    tax_year: Mapped[int] = mapped_column(Integer)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    note: Mapped[str] = mapped_column(String(300), default="")
    created_by: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CashAccountSetup(Base):
    """Per cash account (1000-1099): bank name, next check number and the check form (Sage numbers checks per account)."""
    __tablename__ = "cash_account_setups"
    __table_args__ = (UniqueConstraint("company_id", "account_number", name="uq_cash_account_setups"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    account_number: Mapped[int] = mapped_column(Integer)
    bank_name: Mapped[str] = mapped_column(String(200), default="")
    next_check_number: Mapped[int] = mapped_column(Integer, default=1001)
    company_name: Mapped[str] = mapped_column(String(200), default="")    # printed top-left on the check
    company_address: Mapped[str] = mapped_column(Text, default="")
    stub_style: Mapped[str] = mapped_column(String(12), default="formatted")   # formatted (with job) | no_job
    print_check_number: Mapped[bool] = mapped_column(Boolean, default=True)
    offset_x_in: Mapped[float] = mapped_column(Float, default=0.0)            # printer alignment nudges (inches)
    offset_y_in: Mapped[float] = mapped_column(Float, default=0.0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Disbursement(Base):
    """A check / EFT / hand-written check out of a cash account: vendor payment (4-3), GL check (1-1) or paycheck."""
    __tablename__ = "disbursements"
    __table_args__ = (Index("ix_disbursements_acct_check", "company_id", "cash_account", "check_number"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(10), default="ap")          # ap | gl | payroll
    cash_account: Mapped[int] = mapped_column(Integer)
    check_number: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)   # NULL = to be printed (Sage '0000')
    method: Mapped[str] = mapped_column(String(10), default="check")     # check | eft | manual (hand-written)
    payee: Mapped[str] = mapped_column(String(200))
    payee_address: Mapped[str] = mapped_column(Text, default="")
    vendor_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    employee_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    paycheck_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    check_date: Mapped[date] = mapped_column(Date)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    memo: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(10), default="open", index=True)   # open | printed | void
    gl_lines: Mapped[list] = mapped_column(JSON, default=list)           # 1-1 style lines: account, amount, job, csi
    print_count: Mapped[int] = mapped_column(Integer, default=0)
    printed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    spoiled_numbers: Mapped[list] = mapped_column(JSON, default=list)    # numbers used by a reprint-with-new-number
    void_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    void_reason: Mapped[str] = mapped_column(String(300), default="")
    created_by: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DisbursementApplication(Base):
    """What a vendor payment paid: an approved receipt / vendor bill, a sub pay app (net) or released sub retainage."""
    __tablename__ = "disbursement_applications"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    disbursement_id: Mapped[int] = mapped_column(ForeignKey("disbursements.id", ondelete="CASCADE"), index=True)
    item_type: Mapped[str] = mapped_column(String(12))                   # receipt | draw | retainage
    item_id: Mapped[int] = mapped_column(Integer, index=True)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    marked_paid: Mapped[bool] = mapped_column(Boolean, default=False)    # this payment marked the item paid
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class BankReconciliation(Base):
    """Sage 1-5 Bank Reconciliation: one statement for one cash account (draft = trial reconciliation)."""
    __tablename__ = "bank_reconciliations"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    cash_account: Mapped[int] = mapped_column(Integer, index=True)
    statement_date: Mapped[date] = mapped_column(Date)
    statement_balance: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    beginning_balance: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    status: Mapped[str] = mapped_column(String(10), default="draft")     # draft | final
    notes: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(120), default="")
    finalized_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    finalized_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class BankCleared(Base):
    """A cash-account journal line cleared on a bank reconciliation."""
    __tablename__ = "bank_cleared"
    __table_args__ = (UniqueConstraint("company_id", "journal_line_id", name="uq_bank_cleared_line"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    reconciliation_id: Mapped[int] = mapped_column(ForeignKey("bank_reconciliations.id", ondelete="CASCADE"), index=True)
    journal_line_id: Mapped[int] = mapped_column(Integer, index=True)



# ============================================================================= Phase 30 (v8.14.0): payroll (Sage 5-x style)
class EmployeePayroll(Base):
    """Payroll setup for one employee (Sage 5-2 Employees, payroll tabs): pay rate, frequency, federal W-4 (2020+) and
    Mississippi 89-350 withholding, direct deposit. SSN / bank numbers are masked in every API response except exports."""
    __tablename__ = "employee_payroll"
    __table_args__ = (UniqueConstraint("company_id", "employee_id", name="uq_employee_payroll"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id", ondelete="CASCADE"), index=True)
    on_payroll: Mapped[bool] = mapped_column(Boolean, default=True)
    pay_type: Mapped[str] = mapped_column(String(10), default="hourly")          # hourly | salary
    hourly_rate: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)  # actual wage (not the burdened job-cost rate)
    salary_per_period: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    frequency: Mapped[str] = mapped_column(String(12), default="weekly")         # weekly | biweekly | semimonthly | monthly
    legal_name: Mapped[str] = mapped_column(String(200), default="")
    ssn: Mapped[str] = mapped_column(String(11), default="")
    address1: Mapped[str] = mapped_column(String(200), default="")
    city: Mapped[str] = mapped_column(String(100), default="")
    state: Mapped[str] = mapped_column(String(2), default="MS")
    zip: Mapped[str] = mapped_column(String(10), default="")
    hire_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    fed_filing_status: Mapped[str] = mapped_column(String(10), default="single")  # single | mfj | hoh
    fed_step2: Mapped[bool] = mapped_column(Boolean, default=False)
    fed_dependents: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))   # W-4 Step 3 (annual)
    fed_other_income: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))  # 4(a) annual
    fed_deductions: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))    # 4(b) annual
    fed_extra: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))         # 4(c) per pay period
    fed_exempt: Mapped[bool] = mapped_column(Boolean, default=False)
    ms_filing_status: Mapped[str] = mapped_column(String(10), default="single")   # single | married | hoh
    ms_exemption: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))      # 89-350 total exemption claimed ($)
    ms_extra: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    ms_exempt: Mapped[bool] = mapped_column(Boolean, default=False)
    other_deduction: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))   # after-tax, per paycheck
    other_deduction_label: Mapped[str] = mapped_column(String(60), default="")
    dd_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    dd_routing: Mapped[str] = mapped_column(String(9), default="")
    dd_account: Mapped[str] = mapped_column(String(17), default="")
    dd_account_type: Mapped[str] = mapped_column(String(8), default="checking")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class PayrollSettings(Base):
    """Company payroll setup (Sage 5-6 Payroll Setup): cash account, employer ids, SUTA rate, wage bases, NACHA ids."""
    __tablename__ = "payroll_settings"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), unique=True, index=True)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class PayrollTaxTable(Base):
    """Withholding tables by jurisdiction (fed | ms) and year, with their source; confirmed=False until checked."""
    __tablename__ = "payroll_tax_tables"
    __table_args__ = (UniqueConstraint("company_id", "jurisdiction", "tax_year", name="uq_payroll_tax_table"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    jurisdiction: Mapped[str] = mapped_column(String(10))
    tax_year: Mapped[int] = mapped_column(Integer)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    source: Mapped[str] = mapped_column(Text, default="")
    confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    entered_by: Mapped[str] = mapped_column(String(120), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class PayrollRun(Base):
    """One pay period's payroll (Sage 5-1 Payroll Records batch): draft -> final (posts PR) ; paychecks void one by one."""
    __tablename__ = "payroll_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    check_date: Mapped[date] = mapped_column(Date)
    frequency: Mapped[str] = mapped_column(String(12), default="weekly")
    cash_account: Mapped[int] = mapped_column(Integer, default=1002)
    status: Mapped[str] = mapped_column(String(10), default="draft", index=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(120), default="")
    finalized_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    finalized_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Paycheck(Base):
    __tablename__ = "paychecks"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("payroll_runs.id", ondelete="CASCADE"), index=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    regular_hours: Mapped[Decimal] = mapped_column(HOURS, default=Decimal("0"))
    overtime_hours: Mapped[Decimal] = mapped_column(HOURS, default=Decimal("0"))
    time_wages: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))       # hours x actual pay rate
    time_labor_cost: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))  # what the timesheets accrued (2180)
    salary: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    other_pay: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    other_pay_memo: Mapped[str] = mapped_column(String(120), default="")
    gross: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    fit: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    ss_ee: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    medicare_ee: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    ms_wh: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    other_deductions: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    net: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    ss_er: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    medicare_er: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    futa: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    suta: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    overrides: Mapped[dict] = mapped_column(JSON, default=dict)
    calc_notes: Mapped[list] = mapped_column(JSON, default=list)
    method: Mapped[str] = mapped_column(String(8), default="check")              # check | dd
    status: Mapped[str] = mapped_column(String(10), default="draft", index=True)  # draft | final | void
    void_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    void_reason: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PaycheckTime(Base):
    """Which approved timesheet lines a paycheck paid (each line is paid once; voiding the paycheck frees them)."""
    __tablename__ = "paycheck_time"
    __table_args__ = (UniqueConstraint("company_id", "timesheet_entry_id", name="uq_paycheck_time_entry"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    paycheck_id: Mapped[int] = mapped_column(ForeignKey("paychecks.id", ondelete="CASCADE"), index=True)
    timesheet_entry_id: Mapped[int] = mapped_column(ForeignKey("timesheet_entries.id", ondelete="CASCADE"))
    wages: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    labor_cost: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))


# ============================================================================= Phase 34 (v8.18.0): AI receipt / bill reader
AI_DOC_STATUSES = ("review", "posted", "discarded")


class AiDocument(Base):
    """One uploaded receipt / vendor bill (photo, PDF or forwarded email) read by the AI. It sits on the review list,
    editable, until a person approves it (then it becomes a Receipt / AP bill) or discards it. Nothing posts on its own."""
    __tablename__ = "ai_documents"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    uploaded_by: Mapped[str] = mapped_column(String(120), default="")
    status: Mapped[str] = mapped_column(String(10), default="review", index=True)
    source: Mapped[str] = mapped_column(String(10), default="upload")          # upload | email
    file_name: Mapped[str] = mapped_column(String(200), default="")
    mime: Mapped[str] = mapped_column(String(80), default="")
    file_bytes: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True, deferred=True)
    email_subject: Mapped[str] = mapped_column(String(300), default="")
    provider: Mapped[str] = mapped_column(String(20), default="")
    model: Mapped[str] = mapped_column(String(80), default="")
    extracted: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)     # what the AI read (kept as read)
    fields: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)        # the editable review row
    flags: Mapped[list] = mapped_column(JSON, default=list)
    receipt_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    posted_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    posted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ============================================================================= Phase 35 (v8.19.0): Rendering tab
class RenderJob(Base):
    """One rendering for a job from the company's render service (arch-render-plugin). stage = draft (fast, low resolution)
    or final (1920x1080), and a final always points at the approved draft it came from (draft_id). The finished picture is
    kept here (survives redeploys) and a final is also copied into the job's photos (photo_id)."""
    __tablename__ = "render_jobs"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    stage: Mapped[str] = mapped_column(String(10), default="draft")
    draft_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    scene_type: Mapped[str] = mapped_column(String(60))
    options: Mapped[dict] = mapped_column(JSON, default=dict)
    spec: Mapped[dict] = mapped_column(JSON, default=dict)
    note: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    service_job_id: Mapped[str] = mapped_column(String(80), default="")
    status: Mapped[str] = mapped_column(String(12), default="queued", index=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    width: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    height: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    render_seconds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    image_bytes: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True, deferred=True)
    image_mime: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    photo_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_by_user_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_by: Mapped[str] = mapped_column(String(120), default="")
    channel: Mapped[str] = mapped_column(String(10), default="web")
    approved_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # v8.29.1: plain-language edits - a revision is a NEW draft pointing at the draft it came from; edits = the plain list of
    # changes (None for a draft made from the dropdowns). A draft with edits keeps its full edited scene in spec.
    revision_of: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    edits: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    job: Mapped[Job] = relationship()


class CustomRenderRequest(Base):
    """v8.26.1 (Phase 38, Layer 3): a rendering the render service can't build (one-off feature, custom geometry), handed to
    Chief of Staff with a structured brief. requested -> in_progress -> delivered (picture saved into the job's photos) or cancelled."""
    __tablename__ = "custom_render_requests"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(12), default="requested", index=True)
    title: Mapped[str] = mapped_column(String(200), default="")
    view: Mapped[str] = mapped_column(String(120), default="")
    scene_type: Mapped[Optional[str]] = mapped_column(String(60), nullable=True)
    parameters: Mapped[dict] = mapped_column(JSON, default=dict)
    cannot_build: Mapped[list] = mapped_column(JSON, default=list)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    reference_photo_ids: Mapped[list] = mapped_column(JSON, default=list)
    brief: Mapped[dict] = mapped_column(JSON, default=dict)
    requested_by: Mapped[str] = mapped_column(String(120), default="")
    requested_by_user_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    channel: Mapped[str] = mapped_column(String(10), default="web")
    status_note: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    delivered_photo_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    delivered_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    job: Mapped[Job] = relationship()


# ============================================================================= Phase 36 (v8.20.0): On-Screen Takeoff
class TakeoffAssembly(Base):
    """Company library: one measurement (linear / area / count / wall) -> several estimate items with editable factors."""
    __tablename__ = "takeoff_assemblies"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    measure_kind: Mapped[str] = mapped_column(String(10))
    description: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    components: Mapped[list] = mapped_column(JSON, default=list)
    is_starter: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class TakeoffSheet(Base):
    """One PDF page (Plan Room sheet or job file) used for takeoff, with its scale (feet per PDF unit)."""
    __tablename__ = "takeoff_sheets"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    source_kind: Mapped[str] = mapped_column(String(10))
    source_id: Mapped[int] = mapped_column(Integer)
    page: Mapped[int] = mapped_column(Integer, default=1)
    name: Mapped[str] = mapped_column(String(200), default="")
    ft_per_unit: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    scale_label: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    scale_method: Mapped[Optional[str]] = mapped_column(String(12), nullable=True)
    page_w: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    page_h: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    updated_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class TakeoffItem(Base):
    """A takeoff item / layer: what is measured, its color, CSI division, unit, waste and (optional) assembly or unit cost."""
    __tablename__ = "takeoff_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(10))
    color: Mapped[str] = mapped_column(String(9), default="#e6194b")
    csi_division: Mapped[Optional[str]] = mapped_column(String(2), nullable=True)
    cost_code: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    unit: Mapped[str] = mapped_column(String(12), default="EA")
    waste_pct: Mapped[float] = mapped_column(Float, default=0.0)
    height_ft: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    unit_cost: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    price_source: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    assembly_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    visible: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    updated_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class TakeoffMeasure(Base):
    """One drawn measurement: points in PDF units (scale 1, origin top-left) and its real value (LF / SF / EA)."""
    __tablename__ = "takeoff_measures"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("takeoff_items.id", ondelete="CASCADE"), index=True)
    sheet_id: Mapped[int] = mapped_column(ForeignKey("takeoff_sheets.id", ondelete="CASCADE"), index=True)
    geometry: Mapped[dict] = mapped_column(JSON, default=dict)
    value: Mapped[float] = mapped_column(Float, default=0.0)
    created_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    item: Mapped[TakeoffItem] = relationship()
    sheet: Mapped[TakeoffSheet] = relationship()


class AppMeta(Base):
    """v8.23.0: small key/value table for one-time startup data steps (e.g. the temporary-login rollout ran once)."""
    __tablename__ = "app_meta"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)



# ============================================================================= v8.28.0 (all additive: three new tables, nothing else changes)
COMMIT_CO_STATUSES = ("pending", "approved", "void")


class CommitmentChangeOrder(Base):
    """v8.28.0: a numbered change order to a PO / commitment (PCO-001...). Approving adds its amount to the commitment's
    approved_co_amount (the amount before is kept); voiding an approved one takes it back out. Nothing is ever deleted.
    Committed cost on the job (original + approved changes) then comes from this log instead of a typed number."""
    __tablename__ = "commitment_change_orders"
    __table_args__ = (UniqueConstraint("commitment_id", "pco_number", name="uq_commit_co_number"),
                      _check_in("commitment_change_orders", "status", COMMIT_CO_STATUSES))
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    commitment_id: Mapped[int] = mapped_column(ForeignKey("commitments.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    pco_number: Mapped[int] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(Text, default="")
    amount: Mapped[Decimal] = mapped_column(MONEY)                        # negative = deduct
    status: Mapped[str] = mapped_column(String(10), default="pending", index=True)
    changes_before: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)   # approved_co_amount before this one
    approved_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    void_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    voided_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    voided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    commitment: Mapped[Commitment] = relationship()


class AiActionLog(Base):
    """v8.28.0: one row per Ask AI action (read, proposed, confirmed, cancelled, failed): who, when, what they asked,
    which tool, the plain summary and the record ids it touched. Owners see it on Setup > Assistant activity."""
    __tablename__ = "ai_action_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    user_name: Mapped[str] = mapped_column(String(120), default="")
    role: Mapped[str] = mapped_column(String(30), default="")
    prompt: Mapped[str] = mapped_column(Text, default="")
    tool: Mapped[str] = mapped_column(String(60), default="")
    kind: Mapped[str] = mapped_column(String(12), default="read")       # read | proposed | confirmed | cancelled | failed | denied
    summary: Mapped[str] = mapped_column(Text, default="")
    record_ids: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    action_id: Mapped[Optional[str]] = mapped_column(String(40), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class VendorCodeDefault(Base):
    """v8.28.0: cost-code memory - the CSI division a person confirmed for a vendor (learned from approvals and Ask AI
    confirmations). Used as a suggestion only; the person always confirms."""
    __tablename__ = "vendor_code_defaults"
    __table_args__ = (UniqueConstraint("company_id", "vendor_key", name="uq_vendor_code_default"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    vendor_key: Mapped[str] = mapped_column(String(200))
    vendor_name: Mapped[str] = mapped_column(String(200), default="")
    csi_code: Mapped[str] = mapped_column(String(2))
    confirmations: Mapped[int] = mapped_column(Integer, default=1)
    last_by: Mapped[str] = mapped_column(String(120), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


# v8.30.0: tester logins + render feedback loop
class TesterProfile(Base):
    """v8.30.0: settings for a 'tester' login (outside designer / realtor trying the rendering feature for free).
    monthly_cap = how many renders (drafts, revisions, finals, quick preview pictures) the tester may start per calendar
    month (America/Chicago). The owner sets it; default 30."""
    __tablename__ = "tester_profiles"
    user_id: Mapped[int] = mapped_column(ForeignKey("user_accounts.id", ondelete="CASCADE"), primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    monthly_cap: Mapped[int] = mapped_column(Integer, default=30)   # v8.65.0: kept, no longer enforced (daily caps below)
    window_final_cap: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, default=6)   # v8.65.0: finals per rolling window; None = 6
    window_draft_cap: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, default=30)  # v8.65.0: drafts, revisions, previews per window; None = 30
    window_hours: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, default=5)       # v8.65.0: rolling window length in hours; None = 5
    notes: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    created_by: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class TesterLimitRequest(Base):
    """v8.65.0: a tester tapped 'Need more?' and instantly got bonus renders (once per 24 hours). Shown to staff; nothing is emailed."""
    __tablename__ = "tester_limit_requests"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    limit_kind: Mapped[str] = mapped_column(String(10), default="draft")
    bonus_finals: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, default=0)   # v8.65.0: self-serve bonus granted
    bonus_drafts: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class RenderUsage(Base):
    """v8.30.0: one row per render a login started (draft, revision, final, quick preview) - used for the monthly tester cap."""
    __tablename__ = "render_usage"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(20), default="draft")
    render_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class RenderChangeLog(Base):
    """v8.30.0: every typed render change request: who, when, project, the exact words, how the app read them, before / after
    drafts, whether it was kept / cancelled / reverted, and whether the app said it couldn't do (part of) it."""
    __tablename__ = "render_change_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    user_name: Mapped[str] = mapped_column(String(120), default="")
    role: Mapped[str] = mapped_column(String(20), default="")
    job_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    project: Mapped[str] = mapped_column(String(260), default="")
    scene_type: Mapped[Optional[str]] = mapped_column(String(60), nullable=True)
    source: Mapped[str] = mapped_column(String(20), default="edit_preview")     # edit_preview | revise | ask_ai
    action_id: Mapped[Optional[str]] = mapped_column(String(40), nullable=True, index=True)
    instruction: Mapped[str] = mapped_column(Text, default="")
    interpreted: Mapped[str] = mapped_column(Text, default="")
    fixes: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)          # [{key, label, clause}]
    before_render_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    after_render_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    outcome: Mapped[str] = mapped_column(String(16), default="previewed", index=True)
    # previewed | kept | cancelled | reverted | not_possible | expired
    could_not: Mapped[bool] = mapped_column(Boolean, default=False)
    could_not_detail: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    prefs_applied: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class RenderUserPreference(Base):
    """v8.30.0: a fix one user kept asking for (same kind of fix kept at least twice). Applied automatically to THAT user's own
    future drafts only, and the user can turn it off. Never affects anyone else."""
    __tablename__ = "render_user_preferences"
    __table_args__ = (UniqueConstraint("company_id", "user_id", "fix_key", name="uq_render_user_pref"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    fix_key: Mapped[str] = mapped_column(String(200))
    label: Mapped[str] = mapped_column(String(300), default="")
    instruction: Mapped[str] = mapped_column(Text, default="")
    times_kept: Mapped[int] = mapped_column(Integer, default=0)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class RenderDefaultSuggestion(Base):
    """v8.30.0: owner approval queue. A fix asked for by 2+ different people becomes a suggested global default. It is only
    recorded as an approved default when the OWNER approves it (Mark's rule); approved items wait to be turned into engine
    defaults."""
    __tablename__ = "render_default_suggestions"
    __table_args__ = (UniqueConstraint("company_id", "fix_key", name="uq_render_default_suggestion"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    fix_key: Mapped[str] = mapped_column(String(200))
    label: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)    # pending | approved | rejected
    decided_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    decided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_note: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    engine_default_done: Mapped[bool] = mapped_column(Boolean, default=False)
    engine_default_note: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CustomerPayment(Base):
    """v8.55.0: a payment or deposit received on a progress invoice (partial payments allowed). Never deleted."""
    __tablename__ = "customer_payments"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("customer_invoices.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    amount: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    received_date: Mapped[date] = mapped_column(Date)
    method: Mapped[str] = mapped_column(String(12), default="check")
    reference: Mapped[Optional[str]] = mapped_column(String(60), nullable=True)
    deposit_account: Mapped[int] = mapped_column(Integer, default=1000)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    voided: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[str] = mapped_column(String(120), default="unknown")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)



class Bid(Base):
    """v8.56.0: a bid we are chasing - project, owner / GC, due date and time, linked estimate and amount, outcome."""
    __tablename__ = "bids"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    project_name: Mapped[str] = mapped_column(String(200))
    owner_gc: Mapped[str] = mapped_column(String(200), default="")
    project_type: Mapped[str] = mapped_column(String(12), default="")          # commercial | residential ("" = not chosen)
    location: Mapped[str] = mapped_column(String(200), default="")
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    estimate_id: Mapped[Optional[int]] = mapped_column(ForeignKey("estimates.id", ondelete="SET NULL"), nullable=True)
    amount: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)
    outcome: Mapped[str] = mapped_column(String(10), default="pending")        # pending | won | lost | no_bid
    outcome_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    job_id: Mapped[Optional[int]] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    proposal_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)   # v8.64.0: bid proposal settings (JSON)
    created_by: Mapped[str] = mapped_column(String(120), default="unknown")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class BidInvite(Base):
    """v8.56.0: a sub / supplier invited to price a bid, with their status and quote."""
    __tablename__ = "bid_invites"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    bid_id: Mapped[int] = mapped_column(ForeignKey("bids.id", ondelete="CASCADE"), index=True)
    sub_name: Mapped[str] = mapped_column(String(200))
    csi_division: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    contact: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="invited")         # invited | bidding | declined | quote_received
    quote_amount: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # v8.64.0: bid leveling - scope within the CSI division, inclusions / exclusions notes, and the sub picked for that scope
    scope: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    inclusions: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    exclusions: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    selected: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

