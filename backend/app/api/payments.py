from itertools import islice
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from backend.app.api.vendors import IdempotencyKey, Limit, Offset
from backend.app.core.database import Database
from backend.app.core.security import COMPANY_ADMIN, Caller
from backend.app.models.payments import PaymentAttempt, PaymentReconciliation, PaymentRequest, PaymentSchedule
from backend.app.schemas.payments import (
    AttemptRead, ExecutionRead, PaymentDecision, PaymentProposal, PaymentRead, PaymentReason,
    PaymentRequirements, PaymentReview, PaymentStatus, ReconciliationRead, ScheduleRead,
)
from backend.app.schemas.policies import Identifier
from backend.app.services.gateway import Gateway, Operation, Permission
from backend.app.services.payments import (
    PAYMENT_AGENT, RECONCILER, REVIEWER, current_requirements, payment_rows, read_payment,
    run_payment_action, visible_payments,
)


router = APIRouter(tags=["payments"])
WRITE_ERRORS = dict.fromkeys((403, 404, 409, 503), {"model": PaymentDecision})


class PaymentGateway:
    def __init__(self, tenant_id: Identifier, caller: Caller, db: Database, request: Request, response: Response):
        self.gateway = Gateway(db, caller, tenant_id, request.state.trace_id)
        self.response = response

    def run(self, action: str, permission: Permission, handler, *, requires_policy=True, **kwargs) -> PaymentDecision:
        status, decision = run_payment_action(
            self.gateway, Operation("payment", action, permission, requires_policy), handler, **kwargs,
        )
        self.response.status_code = status
        return decision


Write = Annotated[PaymentGateway, Depends()]


@router.post("/payments", status_code=201, responses=WRITE_ERRORS)
def propose_payment(body: PaymentProposal, key: IdempotencyKey, gateway: Write) -> PaymentDecision:
    return gateway.run("PAYMENT_PROPOSE", PAYMENT_AGENT, lambda workflow: workflow.propose(body.invoice_id, key),
                       idempotency_key=key, payload=body.model_dump(mode="json"), success_status=201,
                       invoice_id=body.invoice_id)


@router.get("/payments")
def list_payments(tenant_id: Identifier, caller: Caller, db: Database, status: PaymentStatus | None = None,
                  limit: Limit = 100, offset: Offset = 0) -> list[PaymentRead]:
    query = visible_payments(caller, tenant_id)
    if status is not None:
        query = query.where(PaymentRequest.status == status)
    rows = db.scalars(query.order_by(PaymentRequest.created_at.desc(), PaymentRequest.payment_id)
                      .limit(limit).offset(offset))
    return [PaymentRead.model_validate(row) for row in rows]


@router.get("/payment-approval-tasks")
def pending_payments(tenant_id: Identifier, caller: Caller, db: Database, limit: Limit = 100,
                     offset: Offset = 0) -> list[PaymentRequirements]:
    caller.require_tenant(tenant_id)
    if not REVIEWER.allows(caller):
        raise HTTPException(403, "Payment reviewer required")
    query = visible_payments(caller, tenant_id).where(PaymentRequest.status == "PENDING_APPROVAL")
    rows = db.scalars(query.order_by(PaymentRequest.created_at, PaymentRequest.payment_id))
    requirements = (current_requirements(db, row, caller) for row in rows)
    return list(islice((task for task in requirements if task.caller_approval_roles), offset, offset + limit))


@router.get("/payments/{payment_id}")
def payment_detail(tenant_id: Identifier, payment_id: UUID, caller: Caller, db: Database) -> PaymentRead:
    return PaymentRead.model_validate(read_payment(db, caller, tenant_id, payment_id))


@router.get("/payments/{payment_id}/approval-requirements")
def payment_requirements(tenant_id: Identifier, payment_id: UUID, caller: Caller, db: Database) -> PaymentRequirements:
    return current_requirements(db, read_payment(db, caller, tenant_id, payment_id), caller)


@router.post("/payments/{payment_id}/approval", responses=WRITE_ERRORS)
def decide_approval(payment_id: UUID, body: PaymentReview, gateway: Write) -> PaymentDecision:
    return gateway.run("PAYMENT_REVIEW", REVIEWER, lambda workflow: workflow.review(body),
                       payment_id=payment_id, audit_note=body.reason)


@router.post("/payments/{payment_id}/cancellation", responses=WRITE_ERRORS)
def cancel_payment(payment_id: UUID, body: PaymentReason, gateway: Write) -> PaymentDecision:
    return gateway.run("PAYMENT_CANCEL", Permission(human_role=COMPANY_ADMIN), lambda workflow: workflow.cancel(),
                       payment_id=payment_id, audit_note=body.reason, requires_policy=False)


@router.post("/payments/{payment_id}/schedule", responses=WRITE_ERRORS)
def schedule_payment(payment_id: UUID, gateway: Write) -> PaymentDecision:
    return gateway.run("PAYMENT_SCHEDULE_REQUEST", PAYMENT_AGENT, lambda workflow: workflow.schedule(),
                       payment_id=payment_id)


@router.get("/payments/{payment_id}/execution")
def execution_status(tenant_id: Identifier, payment_id: UUID, caller: Caller, db: Database) -> ExecutionRead:
    row = read_payment(db, caller, tenant_id, payment_id)
    job = db.scalar(payment_rows(PaymentSchedule, row))
    attempt = db.scalar(payment_rows(PaymentAttempt, row))
    case = db.scalar(payment_rows(PaymentReconciliation, row))
    return ExecutionRead(
        status=row.status, schedule=ScheduleRead.model_validate(job) if job else None,
        attempt=AttemptRead.model_validate(attempt) if attempt else None,
        reconciliation=ReconciliationRead.model_validate(case) if case else None,
    )


@router.get("/payments/{payment_id}/attempts")
def payment_attempts(tenant_id: Identifier, payment_id: UUID, caller: Caller, db: Database) -> list[AttemptRead]:
    row = read_payment(db, caller, tenant_id, payment_id)
    return [AttemptRead.model_validate(attempt) for attempt in db.scalars(payment_rows(PaymentAttempt, row))]


@router.get("/payments/{payment_id}/reconciliation")
def reconciliation_status(tenant_id: Identifier, payment_id: UUID, caller: Caller,
                          db: Database) -> ReconciliationRead | None:
    row = read_payment(db, caller, tenant_id, payment_id)
    case = db.scalar(payment_rows(PaymentReconciliation, row))
    return ReconciliationRead.model_validate(case) if case else None


@router.post("/payments/{payment_id}/reconciliation", responses=WRITE_ERRORS)
def reconcile_payment(payment_id: UUID, body: PaymentReason, gateway: Write) -> PaymentDecision:
    return gateway.run("PAYMENT_RECONCILE", RECONCILER, lambda workflow: workflow.reconcile(body.reason),
                       payment_id=payment_id, audit_note=body.reason, requires_policy=False)
