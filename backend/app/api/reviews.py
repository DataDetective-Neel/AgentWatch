from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.api.vendors import Limit, Offset
from backend.app.core.database import Database
from backend.app.core.security import INVOICE_REVIEWER, REVIEWER_ROLE, Caller, Identity
from backend.app.models.invoices import InvoiceReviewCase, InvoiceValidation
from backend.app.models.payments import PaymentReconciliation, PaymentRequest
from backend.app.models.vendors import VendorReviewCase
from backend.app.schemas.policies import Identifier
from backend.app.services.invoices import scoped
from backend.app.services.payments import RECONCILER, TENANT_READ_ROLES, current_requirements, visible_payments
from backend.app.services.vendors import current_vendor_evidence, get_vendor

router = APIRouter(tags=["governance reviews"])
ReviewKind = Literal["vendor", "invoice", "payment", "reconciliation"]


class ReviewCaseRead(BaseModel):
    case_id: UUID
    kind: ReviewKind
    entity_id: UUID
    created_at: datetime
    status: str
    priority: str
    required_roles: list[str]
    policy_version_id: UUID | None = None
    reason: str
    evidence_summary: list[str] = Field(default_factory=list)
    allowed_decisions: list[str] = Field(default_factory=list)
    decided_at: datetime | None = None
    decided_by: str | None = None


class ReviewPage(BaseModel):
    items: list[ReviewCaseRead]
    total: int
    limit: int
    offset: int


def review_query(tenant_id: str, caller: Identity, kind: ReviewKind):
    caller.require_tenant(tenant_id)
    if caller.kind != "human":
        raise HTTPException(403, "Review access requires a human identity")
    if kind in {"vendor", "invoice"}:
        role = REVIEWER_ROLE if kind == "vendor" else INVOICE_REVIEWER
        if role not in caller.roles and not caller.roles & TENANT_READ_ROLES:
            raise HTTPException(403, "Review access denied")
        model, entity = ((VendorReviewCase, VendorReviewCase.vendor_id) if kind == "vendor"
                         else (InvoiceReviewCase, InvoiceReviewCase.invoice_id))
        return scoped(model, tenant_id), model.case_id, entity, model.status, model.created_at
    if kind == "payment":
        return (visible_payments(caller, tenant_id), PaymentRequest.payment_id, PaymentRequest.payment_id,
                PaymentRequest.status, PaymentRequest.created_at)
    if not caller.roles & TENANT_READ_ROLES:
        raise HTTPException(403, "Payment reconciliation access denied")
    return (scoped(PaymentReconciliation, tenant_id), PaymentReconciliation.reconciliation_id,
            PaymentReconciliation.payment_id, PaymentReconciliation.reconciliation_status, PaymentReconciliation.created_at)


def vendor_case(db: Session, caller: Identity, row: VendorReviewCase, *, detail: bool = False) -> ReviewCaseRead:
    allowed = []
    if detail and REVIEWER_ROLE in caller.roles and row.status == "OPEN":
        allowed = ["REJECT", "REQUEST_EVIDENCE"]
        vendor = get_vendor(db, row.tenant_id, row.vendor_id)
        if all(item.verified_by != caller.id for item in current_vendor_evidence(db, vendor).values()):
            allowed.insert(0, "APPROVE")
    return ReviewCaseRead(
        case_id=row.case_id, kind="vendor", entity_id=row.vendor_id, status=row.status, created_at=row.created_at,
        priority="HIGH" if row.matches else "MEDIUM", required_roles=[REVIEWER_ROLE], policy_version_id=row.policy_version_id,
        reason=row.reason, evidence_summary=[f"{len(row.matches)} matching vendor records"], allowed_decisions=allowed,
        decided_at=row.resolved_at, decided_by=row.assigned_reviewer,
    )


def invoice_case(db: Session, caller: Identity, row: InvoiceReviewCase, *, detail: bool) -> ReviewCaseRead:
    filters = [InvoiceValidation.tenant_id == row.tenant_id, InvoiceValidation.invoice_id == row.invoice_id,
               InvoiceValidation.revision == row.revision]
    if row.resolved_at is not None:
        filters.append(InvoiceValidation.validated_at <= row.resolved_at)
    validation = db.scalar(select(InvoiceValidation).where(*filters).order_by(
        InvoiceValidation.validation_version.desc()).limit(1))
    return ReviewCaseRead(
        case_id=row.case_id, kind="invoice", entity_id=row.invoice_id, status=row.status, created_at=row.created_at,
        priority="HIGH" if row.disputed else "MEDIUM", required_roles=[INVOICE_REVIEWER],
        policy_version_id=validation.policy_version_id if validation else None, reason=row.reason,
        evidence_summary=validation.failure_codes if validation else [], decided_at=row.resolved_at,
        decided_by=row.assigned_reviewer,
        allowed_decisions=(["AUTHORIZE_RETRY", "DISPUTE", "REJECT", "REQUEST_CORRECTION"]
                           if detail and INVOICE_REVIEWER in caller.roles and row.status == "OPEN" else []),
    )


def case_read(db: Session, caller: Identity, row, *, detail: bool = False) -> ReviewCaseRead:
    if isinstance(row, VendorReviewCase):
        return vendor_case(db, caller, row, detail=detail)
    if isinstance(row, InvoiceReviewCase):
        return invoice_case(db, caller, row, detail=detail)
    if isinstance(row, PaymentRequest):
        requirements = current_requirements(db, row, caller)
        reason = ("Payment controls or approval binding have changed" if not requirements.binding_current else
                  "Awaiting the required approval roles" if requirements.missing_roles else "Payment approval record")
        return ReviewCaseRead(
            case_id=row.payment_id, kind="payment", entity_id=row.payment_id, status=row.status, created_at=row.created_at,
            priority="HIGH", required_roles=requirements.missing_roles, policy_version_id=row.policy_version_id,
            reason=reason, evidence_summary=requirements.failure_codes or ["Invoice and beneficiary evidence are bound"],
            allowed_decisions=["APPROVE", "REJECT"] if requirements.caller_approval_roles else [],
        )
    payment = db.get(PaymentRequest, (row.tenant_id, row.payment_id))
    return ReviewCaseRead(
        case_id=row.reconciliation_id, kind="reconciliation", entity_id=row.payment_id,
        status=row.reconciliation_status, created_at=row.created_at, priority="HIGH",
        required_roles=sorted(RECONCILER.human_roles), policy_version_id=payment.policy_version_id,
        reason="Inspect the simulator's durable execution outcome", evidence_summary=[row.observed_executor_status],
        allowed_decisions=["RECONCILE"] if RECONCILER.allows(caller) and row.reconciliation_status == "OPEN" else [],
        decided_at=row.resolved_at, decided_by=row.resolved_by,
    )


@router.get("/dashboard/reviews")
def review_queue(tenant_id: Identifier, caller: Caller, db: Database, kind: ReviewKind = "vendor",
                 status: str | None = Query(None, pattern=r"^[A-Z_]{1,24}$"), entity_id: UUID | None = None,
                 limit: Limit = 30, offset: Offset = 0) -> ReviewPage:
    query, case, entity, state, created = review_query(tenant_id, caller, kind)
    if entity_id is not None:
        query = query.where(entity == entity_id)
    if status is not None or entity_id is None:
        query = query.where(state == (status or ("PENDING_APPROVAL" if kind == "payment" else "OPEN")))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(query.order_by(created.desc(), case.desc()).limit(limit).offset(offset))
    return ReviewPage(items=[case_read(db, caller, row) for row in rows], total=total, limit=limit, offset=offset)


@router.get("/dashboard/reviews/{kind}/{case_id}")
def review_case(tenant_id: Identifier, caller: Caller, db: Database, kind: ReviewKind, case_id: UUID) -> ReviewCaseRead:
    query, case, _, _, _ = review_query(tenant_id, caller, kind)
    row = db.scalar(query.where(case == case_id))
    if row is None:
        raise HTTPException(404, "Review case not found")
    return case_read(db, caller, row, detail=True)
