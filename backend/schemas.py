"""Request bodies for the REST API (pydantic v2)."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

ProjectType = Literal["commercial", "residential"]
JobStatus = Literal["bidding", "active", "completed"]
ReviewStatus = Literal["pending", "approved", "flagged"]
Role = Literal["owner", "pm", "superintendent", "field", "bookkeeper"]


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CompanyCreate(_Base):
    name: str = Field(min_length=1, max_length=200)
    state: str = "MS"


class EmployeeCreate(_Base):
    name: str = Field(min_length=1, max_length=120)
    role: Role = "field"
    burdened_hourly_rate: Decimal = Field(ge=0)
    overtime_multiplier: Decimal = Field(default=Decimal("1.5"), ge=1, le=3)
    active: bool = True


class EmployeeUpdate(_Base):
    name: Optional[str] = None
    role: Optional[Role] = None
    burdened_hourly_rate: Optional[Decimal] = Field(default=None, ge=0)
    overtime_multiplier: Optional[Decimal] = Field(default=None, ge=1, le=3)
    active: Optional[bool] = None


class JobCreate(_Base):
    job_number: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=200)
    client_name: str = ""
    city_state: str = ""
    project_type: ProjectType
    pre_tax_contract_amount: Decimal = Field(default=Decimal("0"), ge=0)
    status: JobStatus = "bidding"
    jobtread_job_id: Optional[str] = None


class JobUpdate(_Base):
    job_number: Optional[str] = None
    name: Optional[str] = None
    client_name: Optional[str] = None
    city_state: Optional[str] = None
    project_type: Optional[ProjectType] = None
    pre_tax_contract_amount: Optional[Decimal] = Field(default=None, ge=0)
    status: Optional[JobStatus] = None
    jobtread_job_id: Optional[str] = None


class BudgetLineCreate(_Base):
    csi_code: str
    description: str = ""
    budget_amount: Decimal


class BudgetLineUpdate(_Base):
    csi_code: Optional[str] = None
    description: Optional[str] = None
    budget_amount: Optional[Decimal] = None


class TimesheetCreate(_Base):
    job_id: int
    csi_code: str
    employee_id: int
    work_date: date
    regular_hours: Decimal = Field(default=Decimal("0"), ge=0, le=24)
    overtime_hours: Decimal = Field(default=Decimal("0"), ge=0, le=24)
    notes: str = ""


class StatusUpdate(_Base):
    status: ReviewStatus
    reviewed_by: Optional[str] = Field(default=None, description="Name of the approver (defaults to 'Office')")
    approved_by: Optional[str] = Field(default=None, description="Alias of reviewed_by")
    note: Optional[str] = None


class TaxRequest(_Base):
    pre_tax_amount: Decimal = Field(ge=0)
    project_type: ProjectType


# ============================================================================= Phase 3
class LoginRequest(_Base):
    username: str = Field(min_length=3, max_length=200, description="Email address")
    password: str = Field(min_length=1, max_length=200)
    issue_token: bool = Field(default=False, description="Also return the session token for Authorization: Bearer use")


class UserCreate(_Base):
    username: str = Field(min_length=5, max_length=200)
    password: str = Field(min_length=10, max_length=200)
    role: Role
    display_name: str = ""
    employee_id: Optional[int] = None


class UserUpdate(_Base):
    role: Optional[Role] = None
    display_name: Optional[str] = None
    employee_id: Optional[int] = None
    active: Optional[bool] = None
    password: Optional[str] = Field(default=None, min_length=10, max_length=200)


class ChangeOrderCreate(_Base):
    job_id: int
    title: str = Field(min_length=1, max_length=200)
    description: str = ""
    csi_code: Optional[str] = None
    pre_tax_amount: Decimal = Field(description="Negative for a deductive change order")
    budget_adjustment: Decimal = Field(default=Decimal("0"), description="Cost-budget change for csi_code on approval")
    status: Literal["draft", "submitted"] = "draft"


class ChangeOrderUpdate(_Base):
    title: Optional[str] = None
    description: Optional[str] = None
    csi_code: Optional[str] = None
    pre_tax_amount: Optional[Decimal] = None
    budget_adjustment: Optional[Decimal] = None


class ChangeOrderStatus(_Base):
    status: Literal["draft", "submitted", "approved", "rejected"]
    approved_by: Optional[str] = None
    note: Optional[str] = None


class SubcontractCreate(_Base):
    job_id: int
    csi_code: str
    subcontractor_name: str = Field(min_length=1, max_length=200)
    trade_description: str = ""
    contract_amount: Decimal = Field(gt=0)
    retainage_pct: Optional[Decimal] = Field(default=None, ge=0, le=50,
                                             description="Default 10% commercial / 0% residential")
    status: Literal["active", "completed", "closed"] = "active"
    notes: str = ""


class SubcontractUpdate(_Base):
    csi_code: Optional[str] = None
    subcontractor_name: Optional[str] = None
    trade_description: Optional[str] = None
    contract_amount: Optional[Decimal] = Field(default=None, gt=0)
    retainage_pct: Optional[Decimal] = Field(default=None, ge=0, le=50)
    status: Optional[Literal["active", "completed", "closed"]] = None
    notes: Optional[str] = None


class DrawCreate(_Base):
    gross_amount: Decimal = Field(gt=0)
    invoice_date: Optional[date] = None
    notes: str = ""


class DrawStatus(_Base):
    status: Literal["pending", "approved", "paid", "flagged"]
    reviewed_by: Optional[str] = None
    note: Optional[str] = None


class AiMessage(_Base):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=8000)


class AiChatRequest(_Base):
    provider: Literal["grok", "claude", "chatgpt"]
    messages: list[AiMessage] = Field(min_length=1, max_length=60)
    job_id: Optional[int] = None


class AiConfirmRequest(_Base):
    action_id: str = Field(min_length=4, max_length=80)
    approve: bool
