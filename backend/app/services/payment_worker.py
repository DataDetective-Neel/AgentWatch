from logging import getLogger
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from backend.app.core.security import AGENT_SERVICE, Identity
from backend.app.models import AgentIdentity
from backend.app.models.payments import PaymentRequest, PaymentSchedule
from backend.app.schemas.payments import ExecutorOutcome, PaymentDecision
from backend.app.services.gateway import Gateway, Operation
from backend.app.services.payments import PAYMENT_AGENT, run_payment_action

logger = getLogger(__name__)


def process_payment(
    sessions: sessionmaker[Session], tenant: str, payment_id: UUID, outcome: ExecutorOutcome = "SUCCESS",
    *, unknown_confirmation: ExecutorOutcome = "SUCCESS",
) -> PaymentDecision | None:
    trace = uuid4().hex
    with sessions() as db:
        payment = db.get(PaymentRequest, (tenant, payment_id))
        if payment is None:
            return None
        status = payment.status
        agent = db.get(AgentIdentity, (tenant, payment.created_by_agent_id))
        if agent is None or agent.kind != "payment":
            logger.error("Payment worker has no valid proposing agent (%s)", payment_id)
            return None
        caller = Identity(tenant, agent.id, "agent", frozenset({AGENT_SERVICE}), agent.kind)
    if status == "SCHEDULED":
        with sessions() as db:
            _, claim = run_payment_action(
                Gateway(db, caller, tenant, trace), Operation("payment", "PAYMENT_CLAIM", PAYMENT_AGENT),
                lambda workflow: workflow.claim(), payment_id=payment_id,
            )
        status = claim.status
    if status != "EXECUTING":
        return None

    with sessions() as db:
        _, result = run_payment_action(
            Gateway(db, caller, tenant, trace), Operation("payment", "PAYMENT_SIMULATE", PAYMENT_AGENT),
            lambda workflow: workflow.execute_claim(outcome, unknown_confirmation), payment_id=payment_id,
        )
        return result


def poll_payments(sessions: sessionmaker[Session], outcome: ExecutorOutcome = "SUCCESS",
                  *, unknown_confirmation: ExecutorOutcome = "SUCCESS") -> bool:
    with sessions() as db:
        jobs = db.execute(select(PaymentSchedule.tenant_id, PaymentSchedule.payment_id).where(
            PaymentSchedule.next_check_at <= func.clock_timestamp(),
        ).order_by(PaymentSchedule.next_check_at, PaymentSchedule.schedule_id)).all()
    succeeded = True
    for tenant, payment_id in jobs:
        try:
            process_payment(sessions, tenant, payment_id, outcome, unknown_confirmation=unknown_confirmation)
        except SQLAlchemyError as exc:
            logger.error("Payment job %s could not commit (%s)", payment_id, type(exc).__name__)
            succeeded = False
    return succeeded
