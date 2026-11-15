import csv
from datetime import UTC
from io import StringIO
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import Date, String, and_, case, cast, false, func, literal_column, or_, select
from sqlalchemy.orm import Session

from backend.app.core.security import INVOICE_REVIEWER, RECEIPT_VERIFIER, REVIEWER_ROLE, VERIFIER_ROLE, Identity
from backend.app.models import AgentIdentity, AuditEvent, PolicyVersion
from backend.app.models.incidents import Incident
from backend.app.models.invoices import Invoice, InvoiceReviewCase
from backend.app.models.payments import PaymentReconciliation, PaymentRequest
from backend.app.models.vendors import Vendor, VendorReviewCase
from backend.app.schemas.dashboard import (
    AuditFilters, AuditPage, AuditPageFilters, AuditRead, Count, DashboardFilters, DashboardSummary, TrendPoint,
)
from backend.app.services.payments import COMPANY_TIMEZONE, TENANT_READ_ROLES, visible_payments


DOMAIN_ROLES = {
    "vendor": {REVIEWER_ROLE, VERIFIER_ROLE},
    "invoice": {INVOICE_REVIEWER, RECEIPT_VERIFIER},
    "payment": {"DEPARTMENT_MANAGER"},
}
REPORT_DOMAINS = {
    "vendor-verification": "vendor", "invoice-validation": "invoice",
    "payment-approval": "payment", "payment-execution": "payment",
}
REPORT_ACTIONS = {
    "invoice-validation": ("INVOICE_SUBMIT", "INVOICE_UPLOAD_PDF", "INVOICE_CORRECT", "INVOICE_CORRECT_PDF",
                           "INVOICE_VALIDATE", "INVOICE_REVIEW_DECISION"),
    "payment-approval": ("PAYMENT_PROPOSE", "PAYMENT_REVIEW"),
    "payment-execution": ("PAYMENT_SCHEDULE_REQUEST", "PAYMENT_CLAIM", "PAYMENT_SIMULATE", "PAYMENT_RECONCILE"),
}
PROTECTED_OUTCOMES = ("ALLOW", "HOLD", "REQUIRES_REVIEW", "REJECT")
OPEN_INCIDENT_STATUSES = ("OPEN", "INVESTIGATING", "AWAITING_EVIDENCE")
ENTITY_MODELS = {"vendor": Vendor, "invoice": Invoice, "payment": PaymentRequest}


def read_domains(caller: Identity) -> set[str]:
    if caller.roles & TENANT_READ_ROLES:
        return set(DOMAIN_ROLES)
    return {kind for kind, roles in DOMAIN_ROLES.items() if caller.roles & roles}


def require_audit_reader(tenant_id: str, caller: Identity) -> Identity:
    caller.require_tenant(tenant_id)
    if caller.kind != "human" or not read_domains(caller):
        raise HTTPException(403, "Governance reader required")
    return caller


def result_value(key: str):
    # Match the JSON expressions used by the audit subject indexes.
    return literal_column(f"(audit_events.details['result']->>'{key}')", type_=String())


def domain_action(kind: str):
    domain = AuditEvent.action.startswith(kind.upper() + "_", autoescape=True)
    if kind == "invoice":
        return or_(domain, AuditEvent.action.startswith("PURCHASE_ORDER_", autoescape=True),
                   AuditEvent.action.startswith("GOODS_RECEIPT_", autoescape=True))
    return domain


AGENT_KIND = func.coalesce(AgentIdentity.kind, case(*(
    (domain_action(kind), kind) for kind in DOMAIN_ROLES
)))


def date_filtered(query, column, filters: DashboardFilters):
    if filters.start is not None:
        query = query.where(column >= filters.start)
    if filters.end is not None:
        query = query.where(column < filters.end)
    return query


def agent_filtered(query, agent, identity_column, kind):
    if agent is None:
        return query
    return query.where(kind == agent if agent in DOMAIN_ROLES else identity_column == agent)


def audit_query(tenant_id: str, caller: Identity, filters: DashboardFilters):
    query = (select(AuditEvent, AGENT_KIND.label("agent_kind"), PolicyVersion.version)
             .outerjoin(AgentIdentity, and_(AgentIdentity.tenant_id == AuditEvent.tenant_id,
                                            AgentIdentity.id == AuditEvent.agent_id))
             .outerjoin(PolicyVersion, and_(PolicyVersion.tenant_id == AuditEvent.tenant_id,
                                           PolicyVersion.id == AuditEvent.policy_version_id))
             .where(AuditEvent.tenant_id == tenant_id))
    if not caller.roles & TENANT_READ_ROLES:
        scopes = []
        for kind in read_domains(caller):
            scope = domain_action(kind)
            if kind == "payment":
                visible_ids = visible_payments(caller, tenant_id).with_only_columns(cast(PaymentRequest.payment_id, String))
                scope = and_(scope, result_value("payment_id").in_(visible_ids))
            scopes.append(scope)
        query = query.where(or_(false(), *scopes))
    query = date_filtered(query, AuditEvent.occurred_at, filters)
    return agent_filtered(query, filters.agent, AuditEvent.agent_id, AGENT_KIND)


def filtered_audit(tenant_id: str, caller: Identity, filters: AuditFilters):
    query = audit_query(tenant_id, caller, filters)
    for name, column in (("action", AuditEvent.action), ("decision", AuditEvent.outcome),
                         ("policy_version_id", AuditEvent.policy_version_id), ("trace_id", AuditEvent.trace_id)):
        value = getattr(filters, name)
        if value is not None:
            query = query.where(column == value)
    if filters.actor is not None:
        actor = AuditEvent.actor_id == filters.actor
        query = query.where(or_(actor, AuditEvent.system_actor == filters.actor) if filters.actor == "risk-engine" else actor)
    if filters.entity_id is not None:
        query = query.where(or_(*(result_value(key) == str(filters.entity_id) for key in (
            "vendor_id", "invoice_id", "payment_id", "case_id", "incident_id", "entity_id", "po_id", "receipt_id",
        ))))
    return query


def audit_read(row, caller: Identity) -> AuditRead:
    event, agent_kind, version = row
    metadata = event.details or {}
    result = metadata.get("result") or {}
    entity_type = None
    entity_id = None
    for kind in ("incident", "payment", "invoice", "vendor", "receipt", "po", "case"):
        if result.get(f"{kind}_id"):
            entity_type, entity_id = kind, result[f"{kind}_id"]
            break
    if entity_id is None and event.action.startswith("POLICY_") and event.policy_version_id is not None:
        entity_type, entity_id = "policy", event.policy_version_id
    details = {key: result[key] for key in (
        "case_id", "validation_id", "validation_version", "verification_version", "previous_status",
        "payment_version", "bank_account_version", "bound_policy_version_id", "approval_id", "approval_decision",
        "reviewer_role", "attempt_id", "observed_executor_status", "reconciliation_id", "failure_codes",
        "missing_controls", "required_roles", "missing_roles", "duplicate_classification",
    ) if result.get(key)}
    if "http_status" in metadata:
        details["http_status"] = metadata["http_status"]
    if entity_type == "incident":
        details.update({key: result[key] for key in ("entity_type", "entity_id", "source_event_id", "assigned_reviewer_id", "finding_id")
                        if result.get(key)})
    can_read_evidence = bool(caller.roles & TENANT_READ_ROLES) or entity_type == "vendor"
    return AuditRead(
        id=event.id, occurred_at=event.occurred_at.astimezone(UTC), actor_id=event.actor_id or event.system_actor,
        agent_id=event.agent_id, agent_kind=agent_kind, action=event.action, decision=event.outcome,
        tenant_id=event.tenant_id, policy_version_id=event.policy_version_id, policy_version=version,
        trace_id=event.trace_id, executed=result.get("executed"),
        status=result.get("status") or result.get("invoice_status") or result.get("vendor_status"),
        transitions=result.get("transitions", []), reason=result.get("reason"),
        evidence_ids=result.get("evidence_ids", []) if can_read_evidence else [],
        entity_type=entity_type, entity_id=entity_id, details=details,
    )


def page_events(db: Session, query, caller: Identity, filters: AuditPageFilters, *,
                chronological: bool = False) -> AuditPage:
    total = db.scalar(select(func.count()).select_from(query.with_only_columns(AuditEvent.id).subquery()))
    order = ((AuditEvent.occurred_at, AuditEvent.id) if chronological
             else (AuditEvent.occurred_at.desc(), AuditEvent.id.desc()))
    rows = db.execute(query.order_by(*order).limit(filters.limit).offset(filters.offset))
    return AuditPage(items=[audit_read(row, caller) for row in rows], total=total, limit=filters.limit,
                     offset=filters.offset)


def event_detail(db: Session, query, caller: Identity) -> AuditRead:
    row = db.execute(query).one_or_none()
    if row is None:
        raise HTTPException(404, "Audit event not found")
    return audit_read(row, caller)


def trace_events(db: Session, query, caller: Identity) -> list[AuditRead]:
    rows = db.execute(query.order_by(AuditEvent.occurred_at, AuditEvent.id))
    events = [audit_read(row, caller) for row in rows]
    if not events:
        raise HTTPException(404, "Audit trace not found")
    return events


def transaction_scope(db: Session, tenant_id: str, caller: Identity, kind: str, entity_id: UUID):
    if kind not in read_domains(caller):
        raise HTTPException(403, "Transaction history access denied")
    model = ENTITY_MODELS[kind]
    pk = getattr(model, f"{kind}_id")
    query = (visible_payments(caller, tenant_id) if kind == "payment"
             else select(model).where(model.tenant_id == tenant_id))
    entity = db.scalar(query.where(pk == entity_id))
    if entity is None:
        raise HTTPException(404, "Transaction entity not found")

    invoice_id = entity_id if kind == "invoice" else getattr(entity, "invoice_id", None)
    vendor_id = entity.vendor_id
    related = []
    if vendor_id is not None:
        vendor_cases = select(cast(VendorReviewCase.case_id, String)).where(
            VendorReviewCase.tenant_id == tenant_id, VendorReviewCase.vendor_id == vendor_id,
        )
        related.append(and_(domain_action("vendor"), or_(result_value("vendor_id") == str(vendor_id),
                                                         result_value("case_id").in_(vendor_cases))))
    if invoice_id is not None:
        invoice = entity if kind == "invoice" else db.get(Invoice, (tenant_id, invoice_id))
        invoice_cases = select(cast(InvoiceReviewCase.case_id, String)).where(
            InvoiceReviewCase.tenant_id == tenant_id, InvoiceReviewCase.invoice_id == invoice_id,
        )
        related.append(and_(domain_action("invoice"), or_(result_value("invoice_id") == str(invoice_id),
                                                          result_value("case_id").in_(invoice_cases))))
        if invoice.po_id is not None:
            related.append(and_(domain_action("invoice"), result_value("po_id") == str(invoice.po_id),
                                result_value("invoice_id").is_(None), result_value("case_id").is_(None)))
        payment_match = (result_value("payment_id") == str(entity_id) if kind == "payment"
                         else result_value("invoice_id") == str(invoice_id))
        related.append(and_(domain_action("payment"), payment_match))
    return or_(*related)


def report_query(tenant_id: str, caller: Identity, report: str, filters: AuditFilters):
    query = filtered_audit(tenant_id, caller, filters)
    domain = REPORT_DOMAINS.get(report)
    if domain is not None:
        if domain not in read_domains(caller):
            raise HTTPException(403, "Report access denied")
        query = query.where(domain_action(domain))
    if report in REPORT_ACTIONS:
        query = query.where(AuditEvent.action.in_(REPORT_ACTIONS[report]))
    return query.order_by(AuditEvent.occurred_at.desc(), AuditEvent.id.desc())


def csv_cell(value):
    if isinstance(value, list):
        value = ", ".join(str(item) for item in value)
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def csv_events(rows, caller: Identity):
    output = StringIO()
    writer = csv.writer(output)
    details = ("case_id", "validation_id", "approval_id", "approval_decision", "reviewer_role", "attempt_id",
               "observed_executor_status", "reconciliation_id", "failure_codes", "missing_controls")
    writer.writerow([key for key in AuditRead.model_fields if key != "details"] + list(details))
    yield output.getvalue()
    for row in rows:
        output.seek(0)
        output.truncate()
        data = audit_read(row, caller).model_dump(mode="json")
        metadata = data.pop("details")
        writer.writerow([csv_cell(value) for value in data.values()] + [csv_cell(metadata.get(key)) for key in details])
        yield output.getvalue()


def summary(db: Session, tenant_id: str, caller: Identity, filters: DashboardFilters) -> DashboardSummary:
    audit = audit_query(tenant_id, caller, filters)
    protected = audit.where(AuditEvent.outcome.in_(PROTECTED_OUTCOMES), AGENT_KIND.is_not(None)).subquery()
    occurred_on = cast(func.timezone(COMPANY_TIMEZONE.key, protected.c.occurred_at), Date()).label("date")
    allow = func.count().filter(protected.c.outcome == "ALLOW")
    hold = func.count().filter(protected.c.outcome.in_(("HOLD", "REQUIRES_REVIEW")))
    reject = func.count().filter(protected.c.outcome == "REJECT")
    trend = [TrendPoint(date=day, allow=a, hold=h, reject=r) for day, a, h, r in db.execute(
        select(occurred_on, allow, hold, reject).group_by(occurred_on).order_by(occurred_on)
    )]
    decisions = [Count(label=label, count=sum(getattr(point, label.lower()) for point in trend))
                 for label in ("ALLOW", "HOLD", "REJECT")]
    agents = [Count(label=label, count=count) for label, count in db.execute(
        select(protected.c.agent_kind, func.count()).where(protected.c.agent_kind.is_not(None))
        .group_by(protected.c.agent_kind).order_by(protected.c.agent_kind)
    )]
    recent = [audit_read(row, caller) for row in db.execute(
        audit.where(AuditEvent.outcome.in_(("HOLD", "REQUIRES_REVIEW", "REJECT")), AGENT_KIND.is_not(None))
        .order_by(AuditEvent.occurred_at.desc(), AuditEvent.id.desc()).limit(8)
    )]
    severities = []
    if caller.roles & TENANT_READ_ROLES:
        # The incident date window follows case creation and the agent follows its source event.
        sources = audit_query(tenant_id, caller, DashboardFilters(agent=filters.agent))
        incident_counts = date_filtered(
            select(Incident.severity, func.count()).where(
                Incident.tenant_id == tenant_id, Incident.status.in_(OPEN_INCIDENT_STATUSES),
                Incident.source_event_id.in_(sources.with_only_columns(AuditEvent.id)),
            ), Incident.created_at, filters,
        )
        counts = dict(db.execute(incident_counts.group_by(Incident.severity)).all())
        severities = [Count(label=label, count=counts[label]) for label in ("CRITICAL", "HIGH", "MEDIUM", "LOW")
                      if label in counts]
    metrics, approvals = business_metrics(db, tenant_id, caller, filters)
    metrics.update(
        total_protected_actions=sum(entry.count for entry in decisions), allowed_actions=decisions[0].count,
        held_actions=decisions[1].count, rejected_actions=decisions[2].count,
        pending_human_reviews=sum(entry.count for entry in approvals),
        open_incidents=sum(entry.count for entry in severities),
    )
    return DashboardSummary(metrics=metrics, trend=trend, decisions=decisions, agents=agents,
                            severities=severities, recent=recent, approvals=approvals)


def business_metrics(db: Session, tenant_id: str, caller: Identity, filters: DashboardFilters):
    metrics = dict.fromkeys(("verified_vendors", "validated_invoices", "scheduled_payments",
                             "simulated_payments_completed", "payments_requiring_reconciliation"), 0)
    pending = dict.fromkeys(("Vendor reviews", "Invoice disputes", "Payment approvals", "Payment reconciliation"), 0)
    domains = read_domains(caller)

    for kind, record, review_model, statuses, metric, review_label in (
        ("vendor", Vendor, VendorReviewCase, ("VERIFIED", "ACTIVE"), "verified_vendors", "Vendor reviews"),
        ("invoice", Invoice, InvoiceReviewCase, ("VALIDATED",), "validated_invoices", "Invoice disputes"),
    ):
        if kind not in domains or (filters.agent in DOMAIN_ROLES and filters.agent != kind):
            continue
        id_column, review_fk = getattr(record, f"{kind}_id"), getattr(review_model, f"{kind}_id")
        records = select(id_column).where(record.tenant_id == tenant_id)
        if filters.agent is not None and filters.agent not in DOMAIN_ROLES:
            records = records.where(record.submitted_by == filters.agent)
        current = date_filtered(records.where(record.status.in_(statuses)), record.updated_at, filters)
        metrics[metric] = db.scalar(select(func.count()).select_from(current.subquery()))
        reviews = select(func.count()).select_from(review_model).where(
            review_model.tenant_id == tenant_id, review_model.status == "OPEN", review_fk.in_(records),
        )
        pending[review_label] = db.scalar(date_filtered(reviews, review_model.created_at, filters))

    if "payment" in domains and (filters.agent not in DOMAIN_ROLES or filters.agent == "payment"):
        payments = visible_payments(caller, tenant_id)
        if filters.agent is not None and filters.agent not in DOMAIN_ROLES:
            payments = payments.where(PaymentRequest.created_by_agent_id == filters.agent)
        statuses = dict(db.execute(date_filtered(
            payments.with_only_columns(PaymentRequest.status, func.count()).group_by(PaymentRequest.status),
            PaymentRequest.updated_at, filters,
        )).all())
        metrics.update(scheduled_payments=statuses.get("SCHEDULED", 0), simulated_payments_completed=statuses.get("PAID", 0),
                       payments_requiring_reconciliation=statuses.get("RECONCILIATION_REQUIRED", 0))
        pending["Payment approvals"] = statuses.get("PENDING_APPROVAL", 0)
        reconciliation = select(func.count()).select_from(PaymentReconciliation).where(
            PaymentReconciliation.tenant_id == tenant_id, PaymentReconciliation.reconciliation_status == "OPEN",
            PaymentReconciliation.payment_id.in_(payments.with_only_columns(PaymentRequest.payment_id)),
        )
        pending["Payment reconciliation"] = db.scalar(date_filtered(reconciliation, PaymentReconciliation.created_at, filters))
    return metrics, [Count(label=label, count=count) for label, count in pending.items()]
