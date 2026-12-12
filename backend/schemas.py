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
