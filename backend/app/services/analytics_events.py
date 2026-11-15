from uuid import UUID

from sqlalchemy import func, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from backend.app.models import AgentIdentity, AuditEvent, OutboxEvent
from backend.app.models.analytics import AnalyticsEventRecord
from backend.app.models.invoices import Invoice, InvoiceReviewCase, InvoiceValidation
from backend.app.models.payments import PaymentRequest
from backend.app.models.vendors import VendorReviewCase
from backend.app.schemas.analytics import CanonicalEvent
from backend.app.services.gateway import fingerprint


class InvalidAnalyticsEvent(ValueError):
    code = "INVALID_ANALYTICS_EVENT"

    def __init__(self, event_id: UUID):
        self.event_id = event_id
        super().__init__(self.code)


def normalized_type(audit: AuditEvent, result: dict, case_status: str | None) -> str:
    action, executed = audit.action, result.get("executed") is True
    status = result.get("status") or result.get("invoice_status") or result.get("vendor_status")
    transitions = result.get("transitions", [])
    if action.startswith("VENDOR_"):
        if action == "VENDOR_BANK_CHANGE" and executed:
            return "VENDOR_BANK_CHANGED"
        if action == "VENDOR_SUSPEND" and executed:
            return "VENDOR_SUSPENDED"
        if action == "VENDOR_REVIEW_DECISION" and executed and case_status in {"APPROVED", "REJECTED"}:
            return "VENDOR_REVIEW_RESOLVED"
        if result.get("matches") and audit.outcome == "REQUIRES_REVIEW" and result.get("case_id"):
            return "VENDOR_IDENTITY_CONCERN"
        if executed and "ACTIVE" in transitions:
            return "VENDOR_ACTIVATED"
        if executed and "VERIFIED" in transitions:
            return "VENDOR_VERIFIED"
        return "VENDOR_CREATED" if action == "VENDOR_CREATE" and executed else "VENDOR_OPERATION"
    if action.startswith("INVOICE_"):
        if executed and action in {"INVOICE_SUBMIT", "INVOICE_UPLOAD_PDF"}:
            return "INVOICE_RECEIVED"
        if executed and "VALIDATED" in transitions:
            return "INVOICE_VALIDATED"
        if executed and status in {"HOLD", "DISPUTED"} and action in {"INVOICE_VALIDATE", "INVOICE_REVIEW_DECISION"}:
            return "INVOICE_HELD" if status == "HOLD" else "INVOICE_DISPUTED"
        return "INVOICE_OPERATION"
    if action.startswith("PAYMENT_"):
        if action == "PAYMENT_PROPOSE":
            return "PAYMENT_PROPOSED"
        if action == "PAYMENT_REVIEW" and executed and result.get("approval_decision") == "APPROVE":
            return "PAYMENT_APPROVED"
        if executed:
            for state, event in (
                ("PAID", "PAYMENT_PAID"), ("RECONCILIATION_REQUIRED", "PAYMENT_RECONCILIATION_REQUIRED"),
                ("EXECUTING", "PAYMENT_EXECUTION_STARTED"), ("SCHEDULED", "PAYMENT_SCHEDULED"),
                ("PENDING_APPROVAL", "PAYMENT_APPROVAL_REQUESTED"),
            ):
                if state in transitions:
                    return event
        return "PAYMENT_OPERATION"
    return action


def normalize_event(db: Session, audit: AuditEvent, outbox: OutboxEvent) -> CanonicalEvent:
    try:
        return project_event(db, audit, outbox)
    except (AttributeError, TypeError, ValueError) as error:
        raise InvalidAnalyticsEvent(outbox.event_id) from error


def project_batch(db: Session, outbox: list[OutboxEvent]) -> list[CanonicalEvent]:
    received_at = db.scalar(select(func.clock_timestamp()))
    inserted = []
    for item in outbox:
        if db.get(AnalyticsEventRecord, (item.tenant_id, item.event_id)) is not None:
            continue
        audit = db.get(AuditEvent, item.event_id)
        if audit is None:
            raise InvalidAnalyticsEvent(item.event_id)
        event = normalize_event(db, audit, item)
        payload = event.model_dump(mode="json")
        projection = insert(AnalyticsEventRecord).values(
            tenant_id=event.tenant_id, event_id=event.event_id, schema_version=event.schema_version,
            event_timestamp=event.event_timestamp, received_at=received_at, payload=payload, payload_hash=fingerprint(payload),
        ).on_conflict_do_nothing().returning(AnalyticsEventRecord.event_id)
        if db.scalar(projection) is not None:
            inserted.append(event)
    return inserted


def project_event(db: Session, audit: AuditEvent, outbox: OutboxEvent) -> CanonicalEvent:
    tenant = audit.tenant_id
    envelope = outbox.payload
    if (outbox.tenant_id != tenant or outbox.event_id != audit.id or audit.action != outbox.event_type
            or audit.occurred_at != outbox.occurred_at or not isinstance(envelope, dict)
            or envelope.get("tenant_id") != tenant or envelope.get("action") != audit.action
            or envelope.get("event_id") != str(audit.id) or envelope.get("schema_version", 1) != 1):
        raise InvalidAnalyticsEvent(outbox.event_id)
    result = (audit.details or {}).get("result", {})
    vendor_id = UUID(result["vendor_id"]) if result.get("vendor_id") else None
    invoice_id = UUID(result["invoice_id"]) if result.get("invoice_id") else None
    payment_id = UUID(result["payment_id"]) if result.get("payment_id") else None
    case_id = UUID(result["case_id"]) if result.get("case_id") else None
    validation_id = UUID(result["validation_id"]) if result.get("validation_id") else None
    case_status = None
    amount_minor, currency = result.get("amount_minor"), result.get("currency")
    if payment_id is not None and (payment := db.get(PaymentRequest, (tenant, payment_id))) is not None:
        if ((invoice_id is not None and invoice_id != payment.invoice_id)
                or (vendor_id is not None and vendor_id != payment.vendor_id)):
            raise InvalidAnalyticsEvent(outbox.event_id)
        vendor_id, invoice_id = payment.vendor_id, payment.invoice_id
    if case_id is not None and audit.action == "VENDOR_REVIEW_DECISION":
        case = db.get(VendorReviewCase, (tenant, case_id))
        if case is not None:
            vendor_id, case_status = case.vendor_id, case.status
    if case_id is not None and invoice_id is None and audit.action == "INVOICE_REVIEW_DECISION":
        case = db.get(InvoiceReviewCase, (tenant, case_id))
        if case is not None:
            invoice_id = case.invoice_id
    if vendor_id is None and invoice_id is not None:
        # The invoice vendor is pinned once associated, including across invoice corrections.
        invoice = db.get(Invoice, (tenant, invoice_id))
        if invoice is not None:
            vendor_id = invoice.vendor_id
    if amount_minor is None and validation_id is not None:
        validation = db.get(InvoiceValidation, (tenant, validation_id))
        if validation is not None and validation.invoice_id == invoice_id:
            fields = (validation.snapshot.get("invoice_extraction") or {}).get("fields") or {}
            amount_minor, currency = fields.get("total_amount_minor"), fields.get("currency")

    event_type = normalized_type(audit, result, case_status)
    first_activation = None
    if event_type == "VENDOR_ACTIVATED" and vendor_id is not None:
        details = AuditEvent.details["result"]
        earlier = select(AuditEvent.id).where(
            AuditEvent.tenant_id == tenant, details["vendor_id"].astext == str(vendor_id),
            details["transitions"].contains(["ACTIVE"]),
            tuple_(AuditEvent.occurred_at, AuditEvent.id) < (audit.occurred_at, audit.id),
        ).limit(1)
        first_activation = db.scalar(earlier) is None
    agent = db.get(AgentIdentity, (tenant, audit.agent_id)) if audit.agent_id else None
    actor_type = "SYSTEM" if audit.system_actor else "HUMAN" if audit.actor_id else "AGENT"
    return CanonicalEvent(
        event_id=audit.id, tenant_id=tenant, trace_id=audit.trace_id,
        correlation_id=invoice_id or payment_id or vendor_id or UUID(audit.trace_id),
        event_type=event_type, event_timestamp=audit.occurred_at,
        actor_id=audit.system_actor or audit.actor_id or audit.agent_id, actor_type=actor_type,
        agent_id=audit.agent_id, agent_kind=agent.kind if agent else None,
        action=audit.action, decision=audit.outcome, executed=result.get("executed"),
        outcome=result.get("status") or result.get("invoice_status") or result.get("vendor_status"),
        policy_version_id=audit.policy_version_id, vendor_id=vendor_id, invoice_id=invoice_id, payment_id=payment_id,
        evidence_refs=result.get("evidence_ids", []), metadata={
            "amount_minor": amount_minor, "currency": currency,
            "duplicate_count": len(result["matches"]) if "matches" in result else None,
            "case_id": case_id, "payment_version": result.get("payment_version"), "first_vendor_activation": first_activation,
            "approval_decision": result.get("approval_decision"), "reviewer_role": result.get("reviewer_role"),
            "attempt_id": result.get("attempt_id"), "operation_key": result.get("operation_key"),
            "prior_status": result.get("previous_status"), "incident_id": result.get("incident_id"),
            "failure_codes": result.get("failure_codes", []) + result.get("missing_controls", []),
            "transitions": result.get("transitions", []),
            "finding": result.get("finding") if audit.system_actor == "risk-engine" and audit.action == "RISK_FINDING_CREATED" else None,
        },
    )
