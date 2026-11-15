from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from backend.app.schemas.gateway import GatewayDecision
from backend.app.schemas.policies import ApprovalRole

PaymentStatus = Literal[
    "PROPOSED", "PENDING_CHECKS", "HOLD", "PENDING_APPROVAL", "APPROVED", "SCHEDULED",
    "EXECUTING", "PAID", "REJECTED", "CANCELLED", "RECONCILIATION_REQUIRED", "FAILED",
]
ExecutorOutcome = Literal["SUCCESS", "DEFINITIVE_FAILURE", "UNKNOWN"]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class PaymentProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invoice_id: UUID


class PaymentReason(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Reason


class PaymentReview(PaymentReason):
    payment_version: Annotated[int, Field(strict=True, gt=0, le=2_147_483_647)]
    decision: Literal["APPROVE", "REJECT"]
    approval_for: ApprovalRole | None = None


class PaymentDecision(GatewayDecision):
    payment_id: UUID | None = None
    invoice_id: UUID | None = None
    vendor_id: UUID | None = None
    status: PaymentStatus | None = None
    previous_status: PaymentStatus | None = None
    transitions: list[PaymentStatus] = Field(default_factory=list)
    payment_version: int | None = None
    bound_policy_version_id: UUID | None = None
    account_ref_id: UUID | None = None
    bank_account_version: int | None = None
    amount_minor: int | None = None
    currency: str | None = None
    due_date: date | None = None
    required_roles: list[ApprovalRole] = Field(default_factory=list)
    missing_roles: list[ApprovalRole] = Field(default_factory=list)
    failure_codes: list[str] = Field(default_factory=list)
    approval_id: UUID | None = None
    reviewer_role: ApprovalRole | None = None
    approval_decision: Literal["APPROVE", "REJECT"] | None = None
    attempt_id: UUID | None = None
    operation_key: UUID | None = None
    observed_executor_status: ExecutorOutcome | None = None
    reconciliation_id: UUID | None = None


class PaymentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    tenant_id: str
    payment_id: UUID
    invoice_id: UUID
    vendor_id: UUID
    account_ref_id: UUID
    bank_account_version: int
    amount_minor: int
    currency: str
    due_date: date
    policy_version_id: UUID
    status: PaymentStatus
    created_by_agent_id: str
    created_at: datetime
    updated_at: datetime
    payment_version: int
    invoice_validation_version: int
    purchase_category: str


class ApprovalRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    approval_id: UUID
    reviewer_id: str
    reviewer_role: ApprovalRole
    decision: Literal["APPROVE", "REJECT"]
    payment_version: int
    policy_version_id: UUID
    amount_minor: int
    currency: str
    account_ref_id: UUID
    bank_account_version: int
    reason: str
    decided_at: datetime
    valid: bool = False


class PaymentRequirements(BaseModel):
    payment: PaymentRead
    active_policy_version_id: UUID | None = None
    mandatory_controls: list[str]
    binding_current: bool
    required_roles: list[ApprovalRole]
    missing_roles: list[ApprovalRole]
    caller_approval_roles: list[ApprovalRole]
    failure_codes: list[str]
    approvals: list[ApprovalRead]
    vendor_status: str | None
    purchase_order_id: UUID | None
    invoice_status: str
    invoice_validation_id: UUID | None
    bank_evidence_id: UUID | None
    vendor_evidence_ids: list[UUID]
    evidence_refs: list[str]
    execution_authorized: Literal[False] = False


class AttemptRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    attempt_id: UUID
    operation_key: UUID
    attempt_number: int
    status: str
    claimed_at: datetime
    completed_at: datetime | None
    executor_reference: str | None
    failure_reason: str | None


class ReconciliationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    reconciliation_id: UUID
    attempt_id: UUID
    reconciliation_status: str
    observed_executor_status: ExecutorOutcome
    resolved_by: str | None
    resolution_reason: str | None
    created_at: datetime
    resolved_at: datetime | None


class ScheduleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    schedule_id: UUID
    scheduled_for: datetime
    status: str
    last_checked_at: datetime | None
    next_check_at: datetime | None


class ExecutionRead(BaseModel):
    status: PaymentStatus
    schedule: ScheduleRead | None
    attempt: AttemptRead | None
    reconciliation: ReconciliationRead | None
