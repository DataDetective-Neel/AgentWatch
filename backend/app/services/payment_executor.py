from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from backend.app.models.payments import PaymentAttempt, SimulatedPaymentOperation
from backend.app.schemas.payments import ExecutorOutcome


def simulate_payment(db: Session, attempt: PaymentAttempt, outcome: ExecutorOutcome,
                     now: datetime, unknown_confirmation: ExecutorOutcome = "SUCCESS") -> SimulatedPaymentOperation:
    # Called under the gateway's tenant lock with a committed execution claim.
    result = db.get(SimulatedPaymentOperation, (attempt.tenant_id, attempt.operation_key))
    if result is None:
        if attempt.status != "CLAIMED":
            raise ValueError("Simulator requires a claimed attempt")
        confirms = outcome == "UNKNOWN" and unknown_confirmation != "UNKNOWN"
        result = SimulatedPaymentOperation(
            tenant_id=attempt.tenant_id, operation_key=attempt.operation_key, outcome=outcome,
            executor_reference=f"sim_{attempt.operation_key.hex}", recorded_at=now,
            confirmation_at=now + timedelta(minutes=1) if confirms else None,
            confirmation_outcome=unknown_confirmation if confirms else None,
        )
        db.add(result)
        db.flush()
    return result


def observe_operation(db: Session, attempt: PaymentAttempt, now: datetime) -> ExecutorOutcome:
    result = db.get(SimulatedPaymentOperation, (attempt.tenant_id, attempt.operation_key))
    if result is None:
        return "UNKNOWN"
    if result.confirmation_at is not None and result.confirmation_at <= now:
        return result.confirmation_outcome
    return result.outcome
