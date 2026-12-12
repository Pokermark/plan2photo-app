"""ORM models. Every core table carries company_id so one database can serve many
companies with fully separated data (in-house first, multi-company later)."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import (JSON, Boolean, CheckConstraint, Date, DateTime, ForeignKey, Numeric, String, Text,
                        UniqueConstraint)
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
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class JobBudgetLine(Base):
    __tablename__ = "job_budget_lines"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    csi_code: Mapped[str] = mapped_column(String(2), index=True)
    description: Mapped[str] = mapped_column(String(300), default="")
    budget_amount: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    source: Mapped[str] = mapped_column(String(40), default="manual")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Receipt(Base):
    __tablename__ = "receipts"
    __table_args__ = (_check_in("receipts", "status", REVIEW_STATUSES),)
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
    status: Mapped[str] = mapped_column(String(10), default="pending", index=True)
    approved_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    reviewed_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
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
