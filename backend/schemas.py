"""Request bodies for the REST API (pydantic v2)."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

ProjectType = Literal["commercial", "residential"]
JobStatus = Literal["bidding", "active", "completed"]
ReviewStatus = Literal["pending", "approved", "flagged"]
Role = Literal["owner", "pm", "superintendent", "field", "bookkeeper"]
UserRole = Literal["owner", "pm", "superintendent", "field", "bookkeeper", "subcontractor"]


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CompanyCreate(_Base):
    name: str = Field(min_length=1, max_length=200)
    state: str = "MS"


class CompanyUpdate(_Base):
    """v8.3.0: Owner renames the company (e.g. the demo company -> "Calhoun & Co")."""
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    state: Optional[str] = Field(default=None, min_length=2, max_length=2)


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
    site_lat: Optional[float] = Field(default=None, ge=-90, le=90, description="Jobsite latitude (geofence center)")
    site_lng: Optional[float] = Field(default=None, ge=-180, le=180, description="Jobsite longitude (geofence center)")
    geofence_radius_ft: Optional[int] = Field(default=None, ge=50, le=52800, description="Geofence radius in feet (default 500)")


class JobUpdate(_Base):
    job_number: Optional[str] = None
    name: Optional[str] = None
    client_name: Optional[str] = None
    city_state: Optional[str] = None
    project_type: Optional[ProjectType] = None
    pre_tax_contract_amount: Optional[Decimal] = Field(default=None, ge=0)
    status: Optional[JobStatus] = None
    jobtread_job_id: Optional[str] = None
    site_lat: Optional[float] = Field(default=None, ge=-90, le=90, description="send null for BOTH lat and lng to remove the geofence")
    site_lng: Optional[float] = Field(default=None, ge=-180, le=180)
    geofence_radius_ft: Optional[int] = Field(default=None, ge=50, le=52800)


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
    csi_code: Optional[str] = Field(default=None, description="Optional: leave out and notes are auto-classified")
    csi_division: Optional[str] = Field(default=None, description="Alias of csi_code")
    employee_id: int
    work_date: date
    regular_hours: Decimal = Field(default=Decimal("0"), ge=0, le=24)
    overtime_hours: Decimal = Field(default=Decimal("0"), ge=0, le=24)
    notes: str = ""

    @model_validator(mode="after")
    def _csi_alias(self):
        if not self.csi_code and self.csi_division:
            self.csi_code = self.csi_division
        return self


class StatusUpdate(_Base):
    status: ReviewStatus
    reviewed_by: Optional[str] = Field(default=None, description="Name of the approver (defaults to 'Office')")
    approved_by: Optional[str] = Field(default=None, description="Alias of reviewed_by")
    note: Optional[str] = None
    csi_code: Optional[str] = Field(default=None, description="Office override of the CSI division while reviewing")
    csi_division: Optional[str] = Field(default=None, description="Alias of csi_code")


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
    password: Optional[str] = Field(default=None, max_length=200,
                                    description="Omit or leave blank to use the shared temporary login (must change on first sign-in)")
    role: UserRole
    display_name: str = ""
    employee_id: Optional[int] = None


class UserUpdate(_Base):
    role: Optional[UserRole] = None
    display_name: Optional[str] = None
    employee_id: Optional[int] = None
    active: Optional[bool] = None
    password: Optional[str] = Field(default=None, min_length=8, max_length=200)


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
    # Phase 18 (v8.3.0): Owner-only override of a compliance payment hold (written to the audit log)
    override_hold: bool = False
    override_reason: Optional[str] = Field(default=None, max_length=500)


class AiMessage(_Base):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=8000)


class AiChatRequest(_Base):
    provider: Literal["grok", "claude", "chatgpt"] = "grok"   # v8.26.1: Grok only; the old names are accepted and treated as Grok
    messages: list[AiMessage] = Field(min_length=1, max_length=60)
    job_id: Optional[int] = None
    lang: Optional[Literal["en", "es"]] = None          # v8.24.0: the app's English | Español setting
    attachment: Optional["AiAttachment"] = None          # v8.28.0: a file the user dropped in the chat (read as text in the browser)


class AiAttachment(_Base):
    filename: str = Field(default="", max_length=200)
    text: str = Field(default="", max_length=400_000)    # CSV / OFX / QFX / QBO / estimate CSV or JSON, as text
    kind: Optional[Literal["bank_statement", "estimate", "other"]] = None


class AiConfirmRequest(_Base):
    action_id: str = Field(min_length=4, max_length=80)
    approve: bool
    lang: Optional[Literal["en", "es"]] = None          # v8.28.0: the card language for a second confirmation


AiChatRequest.model_rebuild()


# ============================================================================= Phase 5
class CsiClassifyRequest(_Base):
    text: str = Field(min_length=1, max_length=1000, description="Plain English / Spanish / Spanglish work description")
    use_ai: bool = Field(default=True, description="Allow the optional AI fallback when the rules are unsure")


class _Gps(_Base):
    lat: Optional[float] = Field(default=None, ge=-90, le=90)
    lng: Optional[float] = Field(default=None, ge=-180, le=180)
    accuracy_m: Optional[float] = Field(default=None, ge=0, le=1_000_000)

    @model_validator(mode="after")
    def _both_or_neither(self):
        if (self.lat is None) != (self.lng is None):
            raise ValueError("lat and lng must be sent together")
        return self


class ClockInRequest(_Gps):
    job_id: int
    work_description: str = Field(default="", max_length=300)
    csi_division: Optional[str] = None
    crew_member_id: Optional[int] = None
    clock_in_at: Optional[datetime] = Field(default=None, description="ISO timestamp from the device (offline sync)")
    outside_note: Optional[str] = Field(default=None, max_length=500, description="Field app: why the punch is outside the job geofence")


class ClockOutRequest(_Gps):
    punch_id: Optional[int] = None
    crew_member_id: Optional[int] = None
    work_description: Optional[str] = Field(default=None, max_length=300)
    break_minutes: int = Field(default=0, ge=0, le=720)
    clock_out_at: Optional[datetime] = Field(default=None, description="ISO timestamp from the device (offline sync)")
    outside_note: Optional[str] = Field(default=None, max_length=500, description="Field app: why the punch is outside the job geofence")


# ----------------------------------------------------------------------------- Phase 6: Team Chat
class ChatDmRequest(_Base):
    target_user_id: int


class ChatMessageCreate(_Base):
    body: str = Field(default="", max_length=4000)


class ChatTranslateRequest(_Base):
    target_lang: Literal["en", "es"]


# ----------------------------------------------------------------------------- Phase 8: invite links + subcontractor portal
class InviteCreate(_Base):
    email: Optional[str] = Field(default=None, max_length=200)
    display_name: str = Field(default="", max_length=120)
    role: Optional[UserRole] = None
    employee_id: Optional[int] = None
    job_ids: list[int] = Field(default_factory=list, max_length=200)
    vendor_name: str = Field(default="", max_length=200)
    kind: Literal["invite", "reset"] = "invite"
    user_id: Optional[int] = Field(default=None, description="For kind='reset' (or to re-invite an existing login)")


class AcceptInviteRequest(_Base):
    token: str = Field(min_length=10, max_length=200)
    password: str = Field(min_length=1, max_length=200)
    issue_token: bool = False


class SubJobAssign(_Base):
    job_ids: list[int] = Field(min_length=1, max_length=200)
    vendor_name: str = Field(default="", max_length=200)


class QboSettingsUpdate(BaseModel):
    auto_sync: Optional[bool] = None                   # push approved items to QuickBooks automatically
    skip_jobtread_bills: Optional[bool] = None         # double-entry guard: JobTread already posts its bills to QBO
    account_mappings: Optional[dict[str, Optional[str]]] = None   # mapping key -> QBO Account Id ("" / null clears)


class JobTreadSyncRequest(BaseModel):
    skip_test_records: bool = True       # skip "Template" / "Jason test" style jobs and customers
    sync_team: bool = True               # False = leave existing logins / display names exactly as they are


# ============================================================================= Phase 15 (v8.0.0) accounting
CostTypeLit = Literal["material", "labor", "subcontract", "equipment", "other"]


class SubcodeCreate(_Base):
    csi_division: str = Field(min_length=1, max_length=20, description="CSI division 01-33, e.g. '03'")
    code: Optional[str] = Field(default=None, max_length=20, description="e.g. '03-100' (auto-numbered when blank)")
    name: str = Field(min_length=1, max_length=200)
    cost_type: CostTypeLit = "material"
    budget_amount: Decimal = Field(default=Decimal("0"), ge=0)
    notes: Optional[str] = None
    company_template: bool = Field(default=False, description="true = company-wide template (job_id NULL)")


class SubcodeUpdate(_Base):
    csi_division: Optional[str] = None
    code: Optional[str] = Field(default=None, max_length=20)
    name: Optional[str] = Field(default=None, max_length=200)
    cost_type: Optional[CostTypeLit] = None
    budget_amount: Optional[Decimal] = Field(default=None, ge=0)
    notes: Optional[str] = None


class CommitmentCreate(_Base):
    kind: Literal["po", "subcontract"] = "po"
    number: Optional[str] = Field(default=None, max_length=40)
    vendor_name: str = Field(min_length=1, max_length=200)
    csi_division: str = Field(min_length=1, max_length=20)
    subcode_id: Optional[int] = None
    cost_type: Optional[Literal["material", "subcontract", "equipment", "other", "labor"]] = None
    description: str = ""
    original_amount: Decimal = Field(ge=0)
    approved_co_amount: Decimal = Decimal("0")
    retainage_pct: Optional[Decimal] = Field(default=None, ge=0, le=100)
    billed_to_date: Decimal = Field(default=Decimal("0"), ge=0)
    paid_to_date: Decimal = Field(default=Decimal("0"), ge=0)
    retainage_held: Optional[Decimal] = Field(default=None, ge=0)
    status: Literal["draft", "open", "closed", "void"] = "open"
    issued_date: Optional[date] = None
    notes: Optional[str] = None


class CommitmentUpdate(_Base):
    kind: Optional[Literal["po", "subcontract"]] = None
    number: Optional[str] = Field(default=None, max_length=40)
    vendor_name: Optional[str] = Field(default=None, max_length=200)
    csi_division: Optional[str] = None
    subcode_id: Optional[int] = None
    cost_type: Optional[Literal["material", "subcontract", "equipment", "other", "labor"]] = None
    description: Optional[str] = None
    original_amount: Optional[Decimal] = Field(default=None, ge=0)
    approved_co_amount: Optional[Decimal] = None
    retainage_pct: Optional[Decimal] = Field(default=None, ge=0, le=100)
    billed_to_date: Optional[Decimal] = Field(default=None, ge=0)
    paid_to_date: Optional[Decimal] = Field(default=None, ge=0)
    retainage_held: Optional[Decimal] = Field(default=None, ge=0)
    status: Optional[Literal["draft", "open", "closed", "void"]] = None
    issued_date: Optional[date] = None
    notes: Optional[str] = None


class InvoiceCreate(_Base):
    invoice_number: Optional[str] = Field(default=None, max_length=40)
    draw_number: Optional[int] = Field(default=None, ge=1)
    period_start: Optional[date] = None
    period_end: Optional[date] = None
    description: Optional[str] = None
    gross_amount: Decimal = Field(gt=0)
    retainage_pct: Optional[Decimal] = Field(default=None, ge=0, le=100)
    retainage_amount: Optional[Decimal] = Field(default=None, ge=0)
    status: Literal["draft", "sent", "paid", "void"] = "draft"
    issued_date: Optional[date] = None
    due_date: Optional[date] = None
    paid_date: Optional[date] = None
    notes: Optional[str] = None


class InvoiceUpdate(_Base):
    invoice_number: Optional[str] = Field(default=None, max_length=40)
    draw_number: Optional[int] = Field(default=None, ge=1)
    period_start: Optional[date] = None
    period_end: Optional[date] = None
    description: Optional[str] = None
    gross_amount: Optional[Decimal] = Field(default=None, gt=0)
    retainage_pct: Optional[Decimal] = Field(default=None, ge=0, le=100)
    retainage_amount: Optional[Decimal] = Field(default=None, ge=0)
    status: Optional[Literal["draft", "sent", "paid", "void"]] = None
    issued_date: Optional[date] = None
    due_date: Optional[date] = None
    paid_date: Optional[date] = None
    notes: Optional[str] = None


# ============================================================================= Phase 16 (v8.1.0) cost-code entries
class CostEntryCreate(_Base):
    division_code: Optional[str] = Field(default=None, max_length=20, description="CSI division 01-33 (optional when sub_code_id is given)")
    sub_code_id: Optional[int] = None
    entry_kind: Literal["actual", "budget"] = "actual"
    cost_type: CostTypeLit = "material"
    description: str = Field(min_length=1, max_length=300)
    quantity: Optional[float] = Field(default=None, ge=0)
    unit: Optional[str] = Field(default=None, max_length=12)
    unit_cost: Optional[float] = Field(default=None, ge=0)
    total_cost: Optional[float] = Field(default=None, ge=0, description="lump sum: used only when unit_cost is not given")
    vendor_name: Optional[str] = Field(default=None, max_length=200)
    invoice_number: Optional[str] = Field(default=None, max_length=80)
    entry_date: Optional[date] = None
    notes: Optional[str] = None


class CostEntryUpdate(_Base):
    division_code: Optional[str] = Field(default=None, max_length=20)
    sub_code_id: Optional[int] = None
    entry_kind: Optional[Literal["actual", "budget"]] = None
    cost_type: Optional[CostTypeLit] = None
    description: Optional[str] = Field(default=None, max_length=300)
    quantity: Optional[float] = Field(default=None, ge=0)
    unit: Optional[str] = Field(default=None, max_length=12)
    unit_cost: Optional[float] = Field(default=None, ge=0)
    total_cost: Optional[float] = Field(default=None, ge=0)
    vendor_name: Optional[str] = Field(default=None, max_length=200)
    invoice_number: Optional[str] = Field(default=None, max_length=80)
    entry_date: Optional[date] = None
    notes: Optional[str] = None

# ============================================================================= Phase 17 (v8.2.0) estimating & proposals
EstimateStatusLit = Literal["draft", "sent", "approved", "declined", "converted"]
EstimateCostTypeLit = Literal["material", "labor", "subcontract", "equipment", "allowance", "other"]


class EstimateCreate(_Base):
    title: str = Field(min_length=1, max_length=200)
    job_id: Optional[int] = None
    seed_from_job_id: Optional[int] = Field(default=None, description="Import that job's budget / takeoff lines")
    estimate_number: Optional[str] = Field(default=None, max_length=40)
    client_name: Optional[str] = Field(default=None, max_length=200)
    client_email: Optional[str] = Field(default=None, max_length=200)
    client_phone: Optional[str] = Field(default=None, max_length=60)
    project_address: Optional[str] = Field(default=None, max_length=300)
    contract_type: Optional[Literal["commercial", "residential"]] = Field(default=None, description="Required (v8.55.0): commercial or residential - never assumed")
    status: Optional[EstimateStatusLit] = None
    overhead_pct: float = Field(default=10.0, ge=0, le=100)
    profit_pct: float = Field(default=10.0, ge=0, le=100)
    contingency_pct: float = Field(default=0.0, ge=0, le=100)
    ms_tax_enabled: bool = True
    valid_until: Optional[date] = None
    scope_summary: Optional[str] = None
    exclusions: Optional[str] = None
    payment_terms: Optional[str] = None
    notes: Optional[str] = None


class EstimateUpdate(_Base):
    title: Optional[str] = Field(default=None, max_length=200)
    job_id: Optional[int] = None
    estimate_number: Optional[str] = Field(default=None, max_length=40)
    client_name: Optional[str] = Field(default=None, max_length=200)
    client_email: Optional[str] = Field(default=None, max_length=200)
    client_phone: Optional[str] = Field(default=None, max_length=60)
    project_address: Optional[str] = Field(default=None, max_length=300)
    contract_type: Optional[Literal["commercial", "residential"]] = None
    status: Optional[EstimateStatusLit] = None
    overhead_pct: Optional[float] = Field(default=None, ge=0, le=100)
    profit_pct: Optional[float] = Field(default=None, ge=0, le=100)
    contingency_pct: Optional[float] = Field(default=None, ge=0, le=100)
    ms_tax_enabled: Optional[bool] = None
    valid_until: Optional[date] = None
    scope_summary: Optional[str] = None
    exclusions: Optional[str] = None
    payment_terms: Optional[str] = None
    notes: Optional[str] = None


class EstimateLineCreate(_Base):
    csi_division: str = Field(min_length=1, max_length=20)
    subcode_id: Optional[int] = None
    cost_type: EstimateCostTypeLit = "material"
    description: str = Field(min_length=1, max_length=300)
    quantity: Optional[float] = Field(default=None, ge=0)
    unit: Optional[str] = Field(default=None, max_length=12)
    unit_cost: Optional[float] = Field(default=None, ge=0)
    line_cost: Optional[float] = Field(default=None, ge=0, description="lump sum: used only when unit_cost is not given")
    is_allowance: Optional[bool] = None
    vendor_name: Optional[str] = Field(default=None, max_length=200)
    notes: Optional[str] = None
    sort_order: Optional[int] = None


class EstimateLineUpdate(_Base):
    csi_division: Optional[str] = Field(default=None, max_length=20)
    subcode_id: Optional[int] = None
    cost_type: Optional[EstimateCostTypeLit] = None
    description: Optional[str] = Field(default=None, max_length=300)
    quantity: Optional[float] = Field(default=None, ge=0)
    unit: Optional[str] = Field(default=None, max_length=12)
    unit_cost: Optional[float] = Field(default=None, ge=0)
    line_cost: Optional[float] = Field(default=None, ge=0)
    is_allowance: Optional[bool] = None
    vendor_name: Optional[str] = Field(default=None, max_length=200)
    notes: Optional[str] = None
    sort_order: Optional[int] = None


class EstimateConvert(_Base):
    job_number: Optional[str] = Field(default=None, max_length=40)
    job_status: Literal["bidding", "active", "completed"] = "active"


# ============================================================================= Phase 18 (v8.3.0): compliance & lien waivers
ComplianceDocType = Literal["coi_gl", "coi_wc", "coi_auto", "w9", "ms_license", "other"]
WaiverType = Literal["conditional_progress", "unconditional_progress", "conditional_final", "unconditional_final"]
WaiverStatus = Literal["requested", "received", "verified"]
_DATE = r"^\d{4}-\d{2}-\d{2}$"


class ComplianceSettingsUpdate(_Base):
    enforce_payment_holds: Optional[bool] = None
    require_coi_gl: Optional[bool] = None
    require_coi_wc: Optional[bool] = None
    require_w9: Optional[bool] = None
    require_ms_license: Optional[bool] = None
    require_lien_waiver: Optional[bool] = None
    expiring_warning_days: Optional[int] = Field(default=None, ge=0, le=365)


class ComplianceDocCreate(_Base):
    subcontractor_name: str = Field(min_length=1, max_length=200)
    subcontractor_id: Optional[int] = None
    doc_type: ComplianceDocType
    policy_number: Optional[str] = Field(default=None, max_length=120)
    carrier_name: Optional[str] = Field(default=None, max_length=200)
    coverage_amount: Optional[float] = Field(default=None, ge=0)
    effective_date: Optional[str] = Field(default=None, pattern=_DATE)
    expiration_date: Optional[str] = Field(default=None, pattern=_DATE)
    verified: bool = True
    notes: Optional[str] = Field(default=None, max_length=4000)
    file_name: Optional[str] = Field(default=None, max_length=255)


class ComplianceDocUpdate(_Base):
    subcontractor_name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    subcontractor_id: Optional[int] = None
    doc_type: Optional[ComplianceDocType] = None
    policy_number: Optional[str] = Field(default=None, max_length=120)
    carrier_name: Optional[str] = Field(default=None, max_length=200)
    coverage_amount: Optional[float] = Field(default=None, ge=0)
    effective_date: Optional[str] = Field(default=None, pattern=_DATE)
    expiration_date: Optional[str] = Field(default=None, pattern=_DATE)
    verified: Optional[bool] = None
    notes: Optional[str] = Field(default=None, max_length=4000)
    file_name: Optional[str] = Field(default=None, max_length=255)


class LienWaiverCreate(_Base):
    job_id: Optional[int] = Field(default=None, description="Required unless draw_id / subcontract_id is given")
    subcontract_id: Optional[int] = None
    draw_id: Optional[int] = None
    subcontractor_name: Optional[str] = Field(default=None, max_length=200)
    waiver_type: WaiverType = "conditional_progress"
    through_date: Optional[str] = Field(default=None, pattern=_DATE)
    amount: Optional[float] = Field(default=None, ge=0)
    status: WaiverStatus = "requested"
    signed_by: Optional[str] = Field(default=None, max_length=200)
    signed_date: Optional[str] = Field(default=None, pattern=_DATE)
    check_or_ref: Optional[str] = Field(default=None, max_length=120)
    notes: Optional[str] = Field(default=None, max_length=4000)


class LienWaiverUpdate(_Base):
    job_id: Optional[int] = None
    subcontract_id: Optional[int] = None
    draw_id: Optional[int] = None
    subcontractor_name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    waiver_type: Optional[WaiverType] = None
    through_date: Optional[str] = Field(default=None, pattern=_DATE)
    amount: Optional[float] = Field(default=None, ge=0)
    status: Optional[WaiverStatus] = None
    signed_by: Optional[str] = Field(default=None, max_length=200)
    signed_date: Optional[str] = Field(default=None, pattern=_DATE)
    check_or_ref: Optional[str] = Field(default=None, max_length=120)
    notes: Optional[str] = Field(default=None, max_length=4000)


# ============================================================================= Phase 19 (v8.4.0): AIA pay apps, aging, labor burden
AiaStatus = Literal["draft", "submitted", "approved", "paid"]
_PCT = dict(ge=0, le=100)


class LaborBurdenUpdate(_Base):
    fica_pct: Optional[float] = Field(default=None, **_PCT)
    futa_suta_pct: Optional[float] = Field(default=None, **_PCT)
    workers_comp_pct: Optional[float] = Field(default=None, **_PCT)
    gl_insurance_pct: Optional[float] = Field(default=None, **_PCT)
    benefits_pct: Optional[float] = Field(default=None, **_PCT)


class AiaLineIn(_Base):
    id: Optional[int] = None
    csi_division: Optional[str] = Field(default=None, max_length=20)
    description: Optional[str] = Field(default=None, max_length=300)
    scheduled_value: Optional[float] = Field(default=None, ge=0)
    work_previous: Optional[float] = Field(default=None, ge=0)
    work_this_period: Optional[float] = None
    this_period_pct: Optional[float] = Field(default=None, ge=-100, le=100,
                                             description="Bill this % of the scheduled value this period (sets work_this_period)")
    materials_stored: Optional[float] = Field(default=None, ge=0)
    retainage_pct: Optional[float] = Field(default=None, **_PCT)
    sort_order: Optional[int] = None
    delete: bool = False


class AiaPayAppCreate(_Base):
    period_to: Optional[str] = Field(default=None, pattern=_DATE)
    status: Optional[AiaStatus] = None
    owner_name: Optional[str] = Field(default=None, max_length=200)
    architect_name: Optional[str] = Field(default=None, max_length=200)
    contract_date: Optional[str] = Field(default=None, pattern=_DATE)
    original_contract_sum: Optional[float] = Field(default=None, ge=0)
    net_change_orders: Optional[float] = None
    retainage_work_pct: Optional[float] = Field(default=None, **_PCT)
    retainage_stored_pct: Optional[float] = Field(default=None, **_PCT)
    less_previous_certificates: Optional[float] = Field(default=None, ge=0)
    notes: Optional[str] = Field(default=None, max_length=4000)
    seed_from_budget: bool = Field(default=False, description="Auto-fill the G703 SOV from the job's CSI budgets "
                                   "(or carry forward the prior application's SOV with column D = prior G)")
    lines: Optional[list[AiaLineIn]] = None


class AiaPayAppUpdate(_Base):
    period_to: Optional[str] = Field(default=None, pattern=_DATE)
    status: Optional[AiaStatus] = None
    owner_name: Optional[str] = Field(default=None, max_length=200)
    architect_name: Optional[str] = Field(default=None, max_length=200)
    contract_date: Optional[str] = Field(default=None, pattern=_DATE)
    original_contract_sum: Optional[float] = Field(default=None, ge=0)
    net_change_orders: Optional[float] = None
    retainage_work_pct: Optional[float] = Field(default=None, **_PCT)
    retainage_stored_pct: Optional[float] = Field(default=None, **_PCT)
    less_previous_certificates: Optional[float] = Field(default=None, ge=0, description="null = auto from prior app")
    notes: Optional[str] = Field(default=None, max_length=4000)
    lines: Optional[list[AiaLineIn]] = None
    replace_lines: bool = Field(default=False, description="Delete lines not included in 'lines'")


class ReceiptPaidUpdate(_Base):
    paid_date: Optional[str] = Field(default=None, pattern=_DATE, description="null = mark unpaid (back into AP aging)")



# ============================================================================= Phase 20 (v8.5.0): daily field logs & job schedules
ScheduleStatus = Literal["not_started", "in_progress", "completed", "delayed"]


class DailyLogCreate(_Base):
    log_date: Optional[str] = Field(default=None, pattern=_DATE, description="YYYY-MM-DD (default today, Central time)")
    weather: Optional[str] = Field(default="Clear", max_length=40, description="Clear, Partly Cloudy, Rain, Storm / Wind, Extreme Heat ...")
    temp_high_f: Optional[int] = Field(default=None, ge=-40, le=140)
    weather_delay: bool = False
    crew_count: int = Field(default=0, ge=0, le=1000)
    sub_count: int = Field(default=0, ge=0, le=1000)
    work_completed: str = Field(min_length=1, max_length=8000)
    materials_delivered: Optional[str] = Field(default=None, max_length=4000)
    delays_issues: Optional[str] = Field(default=None, max_length=4000)
    safety_notes: Optional[str] = Field(default=None, max_length=4000)
    visitors: Optional[str] = Field(default=None, max_length=2000)


class DailyLogUpdate(_Base):
    log_date: Optional[str] = Field(default=None, pattern=_DATE)
    weather: Optional[str] = Field(default=None, max_length=40)
    temp_high_f: Optional[int] = Field(default=None, ge=-40, le=140)
    weather_delay: Optional[bool] = None
    crew_count: Optional[int] = Field(default=None, ge=0, le=1000)
    sub_count: Optional[int] = Field(default=None, ge=0, le=1000)
    work_completed: Optional[str] = Field(default=None, min_length=1, max_length=8000)
    materials_delivered: Optional[str] = Field(default=None, max_length=4000)
    delays_issues: Optional[str] = Field(default=None, max_length=4000)
    safety_notes: Optional[str] = Field(default=None, max_length=4000)
    visitors: Optional[str] = Field(default=None, max_length=2000)


class ScheduleTaskCreate(_Base):
    title: str = Field(min_length=1, max_length=200)
    csi_division: Optional[str] = Field(default=None, max_length=20, description="2-digit CSI MasterFormat division")
    assigned_trade: Optional[str] = Field(default=None, max_length=200)
    start_date: str = Field(pattern=_DATE)
    end_date: Optional[str] = Field(default=None, pattern=_DATE, description="Default = start_date")
    status: Optional[ScheduleStatus] = Field(default=None, description="default not_started")
    percent_complete: Optional[int] = Field(default=None, ge=0, le=100)
    is_milestone: bool = False
    predecessor_id: Optional[int] = None
    notes: Optional[str] = Field(default=None, max_length=4000)
    sort_order: Optional[int] = None


class ScheduleTaskUpdate(_Base):
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    csi_division: Optional[str] = Field(default=None, max_length=20)
    assigned_trade: Optional[str] = Field(default=None, max_length=200)
    start_date: Optional[str] = Field(default=None, pattern=_DATE)
    end_date: Optional[str] = Field(default=None, pattern=_DATE)
    status: Optional[ScheduleStatus] = None
    percent_complete: Optional[int] = Field(default=None, ge=0, le=100)
    is_milestone: Optional[bool] = None
    predecessor_id: Optional[int] = Field(default=None, description="null = no predecessor")
    notes: Optional[str] = Field(default=None, max_length=4000)
    sort_order: Optional[int] = None



# ============================================================================= Phase 21 (v8.6.0): RFIs, submittals & punch lists
RfiStatus = Literal["open", "answered", "closed", "void"]
SubmittalStatus = Literal["pending", "submitted", "approved", "approved_as_noted", "revise_resubmit", "rejected"]
PunchPriority = Literal["low", "normal", "high", "critical"]
PunchStatus = Literal["open", "in_progress", "ready_for_review", "signed_off"]


class RfiCreate(_Base):
    subject: str = Field(min_length=1, max_length=200)
    question: str = Field(min_length=1, max_length=8000)
    csi_division: Optional[str] = Field(default=None, max_length=20, description="2-digit CSI MasterFormat division")
    spec_section: Optional[str] = Field(default=None, max_length=40, description="e.g. 08 71 00")
    assigned_to: Optional[str] = Field(default=None, max_length=200, description="Architect / engineer / consultant name or email")
    submitted_by: Optional[str] = Field(default=None, max_length=120, description="Default: the signed-in user")
    date_submitted: Optional[str] = Field(default=None, pattern=_DATE, description="Default today (Central time)")
    due_date: Optional[str] = Field(default=None, pattern=_DATE, description="Default date_submitted + 7 days")
    status: Optional[RfiStatus] = None
    official_response: Optional[str] = Field(default=None, max_length=8000)
    responded_by: Optional[str] = Field(default=None, max_length=200)
    responded_date: Optional[str] = Field(default=None, pattern=_DATE)
    cost_impact: bool = False
    cost_impact_amount: Optional[float] = Field(default=None, ge=-100000000, le=100000000)
    schedule_impact: bool = False
    schedule_impact_days: Optional[int] = Field(default=None, ge=0, le=3650)
    notes: Optional[str] = Field(default=None, max_length=4000)


class RfiUpdate(_Base):
    subject: Optional[str] = Field(default=None, min_length=1, max_length=200)
    question: Optional[str] = Field(default=None, min_length=1, max_length=8000)
    csi_division: Optional[str] = Field(default=None, max_length=20)
    spec_section: Optional[str] = Field(default=None, max_length=40)
    assigned_to: Optional[str] = Field(default=None, max_length=200)
    submitted_by: Optional[str] = Field(default=None, max_length=120)
    date_submitted: Optional[str] = Field(default=None, pattern=_DATE)
    due_date: Optional[str] = Field(default=None, pattern=_DATE)
    status: Optional[RfiStatus] = None
    official_response: Optional[str] = Field(default=None, max_length=8000)
    responded_by: Optional[str] = Field(default=None, max_length=200)
    responded_date: Optional[str] = Field(default=None, pattern=_DATE)
    cost_impact: Optional[bool] = None
    cost_impact_amount: Optional[float] = Field(default=None, ge=-100000000, le=100000000)
    schedule_impact: Optional[bool] = None
    schedule_impact_days: Optional[int] = Field(default=None, ge=0, le=3650)
    notes: Optional[str] = Field(default=None, max_length=4000)


class SubmittalCreate(_Base):
    title: str = Field(min_length=1, max_length=200)
    csi_division: Optional[str] = Field(default=None, max_length=20, description="2-digit CSI MasterFormat division")
    spec_section: Optional[str] = Field(default=None, max_length=40)
    vendor_or_sub: Optional[str] = Field(default=None, max_length=200)
    revision: Optional[int] = Field(default=None, ge=0, le=99)
    submitted_date: Optional[str] = Field(default=None, pattern=_DATE)
    due_date: Optional[str] = Field(default=None, pattern=_DATE)
    reviewed_date: Optional[str] = Field(default=None, pattern=_DATE)
    reviewed_by: Optional[str] = Field(default=None, max_length=200)
    status: Optional[SubmittalStatus] = None
    reviewer_notes: Optional[str] = Field(default=None, max_length=8000)
    lead_time_days: Optional[int] = Field(default=None, ge=0, le=730)
    required_on_site_date: Optional[str] = Field(default=None, pattern=_DATE)
    notes: Optional[str] = Field(default=None, max_length=4000)


class SubmittalUpdate(_Base):
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    csi_division: Optional[str] = Field(default=None, max_length=20)
    spec_section: Optional[str] = Field(default=None, max_length=40)
    vendor_or_sub: Optional[str] = Field(default=None, max_length=200)
    revision: Optional[int] = Field(default=None, ge=0, le=99)
    submitted_date: Optional[str] = Field(default=None, pattern=_DATE)
    due_date: Optional[str] = Field(default=None, pattern=_DATE)
    reviewed_date: Optional[str] = Field(default=None, pattern=_DATE)
    reviewed_by: Optional[str] = Field(default=None, max_length=200)
    status: Optional[SubmittalStatus] = None
    reviewer_notes: Optional[str] = Field(default=None, max_length=8000)
    lead_time_days: Optional[int] = Field(default=None, ge=0, le=730)
    required_on_site_date: Optional[str] = Field(default=None, pattern=_DATE)
    notes: Optional[str] = Field(default=None, max_length=4000)


class SubmittalResubmit(_Base):
    submitted_date: Optional[str] = Field(default=None, pattern=_DATE, description="Default today")
    due_date: Optional[str] = Field(default=None, pattern=_DATE)
    notes: Optional[str] = Field(default=None, max_length=4000)


class PunchItemCreate(_Base):
    description: str = Field(min_length=1, max_length=4000)
    room_location: Optional[str] = Field(default=None, max_length=120)
    trade: Optional[str] = Field(default=None, max_length=120)
    csi_division: Optional[str] = Field(default=None, max_length=20)
    assigned_sub_id: Optional[int] = Field(default=None, description="Subcontractor login (user id) assigned to the job")
    assigned_sub_name: Optional[str] = Field(default=None, max_length=200)
    priority: Optional[PunchPriority] = None
    status: Optional[PunchStatus] = None
    due_date: Optional[str] = Field(default=None, pattern=_DATE)
    photo_id: Optional[int] = None
    signoff_photo_id: Optional[int] = None
    notes: Optional[str] = Field(default=None, max_length=4000)


class PunchItemUpdate(_Base):
    description: Optional[str] = Field(default=None, min_length=1, max_length=4000)
    room_location: Optional[str] = Field(default=None, max_length=120)
    trade: Optional[str] = Field(default=None, max_length=120)
    csi_division: Optional[str] = Field(default=None, max_length=20)
    assigned_sub_id: Optional[int] = None
    assigned_sub_name: Optional[str] = Field(default=None, max_length=200)
    priority: Optional[PunchPriority] = None
    status: Optional[PunchStatus] = None
    due_date: Optional[str] = Field(default=None, pattern=_DATE)
    photo_id: Optional[int] = None
    signoff_photo_id: Optional[int] = None
    notes: Optional[str] = Field(default=None, max_length=4000)


class PunchSignOff(_Base):
    signoff_photo_id: Optional[int] = Field(default=None, description="Optional job photo of the finished work")
    signed_off_by: Optional[str] = Field(default=None, max_length=120, description="Default: the signed-in user")
    notes: Optional[str] = Field(default=None, max_length=4000)


class SubPunchUpdate(_Base):
    status: Literal["in_progress", "ready_for_review"] = Field(description="Subs can start an item or mark it ready for review - never sign off")


# ----------------------------------------------------------------------------- Phase 22 (v8.7.0): Plan Room
PlanDiscipline = Literal["architectural", "structural", "mechanical", "electrical", "plumbing", "fire_life_safety", "civil",
                         "interior", "other"]
PlanStampStatus = Literal["draft", "out_for_pe_stamp", "stamped_ifc", "as_built", "superseded"]


class PlanSheetUpdate(_Base):
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    discipline: Optional[PlanDiscipline] = None
    stamp_status: Optional[PlanStampStatus] = None
    engineer_name: Optional[str] = Field(default=None, max_length=200)
    stamped_date: Optional[str] = Field(default=None, pattern=_DATE)
    revision_label: Optional[str] = Field(default=None, max_length=120)
    notes: Optional[str] = Field(default=None, max_length=4000)
