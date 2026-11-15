from collections import defaultdict
from uuid import uuid4

from sqlalchemy import and_, desc, func, or_, select
from sqlalchemy.orm import Session

from backend.app.models import AuditEvent, OutboxEvent
from backend.app.models.analytics import AnalyticsEventRecord, RiskFinding
from backend.app.models.incidents import Incident
from backend.app.schemas.analytics import CanonicalEvent, FindingSnapshot
from backend.app.services.analytics_events import InvalidAnalyticsEvent, project_batch  # Delivery uses the exception contract.
from backend.app.services.risk_rules import RiskCandidate, RiskRuleConfig, detect_findings

OPEN_STATUSES = ("OPEN", "INVESTIGATING", "AWAITING_EVIDENCE")
SYSTEM_ACTOR = "risk-engine"


def emit_event(db: Session, tenant: str, action: str, occurred_at, trace_id: str, result: dict,
               reason: str | None = None) -> None:
    event_id = uuid4()
    details = {"result": result}
    if reason is not None:
        details["actor_reason"] = reason
    db.add(AuditEvent(id=event_id, tenant_id=tenant, system_actor=SYSTEM_ACTOR, action=action,
                      occurred_at=occurred_at, trace_id=trace_id, outcome="SUCCEEDED", details=details))
    db.flush()
    db.add(OutboxEvent(
        event_id=event_id, tenant_id=tenant, event_type=action, occurred_at=occurred_at,
        payload=result | {"event_id": str(event_id), "tenant_id": tenant, "action": action, "trace_id": trace_id,
                          "occurred_at": occurred_at.isoformat()},
    ))


def persist_finding(db: Session, finding: RiskCandidate) -> bool:
    tenant = finding.tenant_id
    if db.get(RiskFinding, (tenant, finding.finding_id)) is not None:
        return False
    anchor = db.scalar(select(AuditEvent).where(AuditEvent.tenant_id == tenant,
                       AuditEvent.id == finding.anchor_event_id).with_for_update())
    if anchor is None:
        raise InvalidAnalyticsEvent(finding.anchor_event_id)
    entities = {kind: value for kind in ("vendor", "invoice", "payment")
                if (value := getattr(finding, f"{kind}_id")) is not None}
    entity_type = next(reversed(entities), None)
    entity_id = entities.get(entity_type)
    same_source = Incident.source_event_id == anchor.id
    subjects = [same_source]
    if entity_type is not None:
        subjects.append(and_(Incident.entity_type == entity_type, Incident.entity_id == entity_id,
                             Incident.status.in_(OPEN_STATUSES)))
    incident = db.scalar(select(Incident).where(Incident.tenant_id == tenant, or_(*subjects)).order_by(
        desc(same_source), Incident.created_at.desc(), Incident.incident_id,
    ).limit(1).with_for_update())
    now = db.scalar(select(func.clock_timestamp()))
    trace_id = uuid4().hex
    if incident is None:
        incident = Incident(tenant_id=tenant, incident_id=uuid4(), source_event_id=anchor.id, agent_id=anchor.agent_id,
                            entity_type=entity_type, entity_id=entity_id, severity=finding.severity, status="OPEN",
                            reason=finding.explanation[:500], created_at=now, updated_at=now)
        db.add(incident)
        emit_event(db, tenant, "INCIDENT_OPEN", now, trace_id, {
            "incident_id": str(incident.incident_id), "source_event_id": str(anchor.id),
            "entity_type": entity_type, "entity_id": str(entity_id) if entity_id else None,
            "status": "OPEN", "previous_status": None, "assigned_reviewer_id": None,
            "executed": True, "transitions": ["OPEN"],
        }, reason=finding.explanation)

    db.add(RiskFinding(
        finding_id=finding.finding_id, tenant_id=tenant, anchor_event_id=anchor.id, incident_id=incident.incident_id,
        rule_id=finding.rule_id, rule_version=finding.rule_version, severity=finding.severity, risk_score=finding.risk_score,
        event_timestamp=finding.event_timestamp, detected_at=now, vendor_id=finding.vendor_id,
        invoice_id=finding.invoice_id, payment_id=finding.payment_id, details=finding.model_dump(mode="json"),
    ))
    snapshot = FindingSnapshot(
        finding_id=finding.finding_id, rule_id=finding.rule_id, rule_version=finding.rule_version,
        severity=finding.severity, risk_score=finding.risk_score, explanation=finding.explanation,
        related_entity_ids=entities, contributing_event_ids=finding.contributing_event_ids,
        contributing_agents=finding.contributing_agents, status=incident.status, incident_id=incident.incident_id,
        detected_at=now,
    )
    emit_event(db, tenant, "RISK_FINDING_CREATED", now, trace_id, {
        "finding_id": str(finding.finding_id), "incident_id": str(incident.incident_id),
        **{f"{kind}_id": str(identifier) for kind, identifier in entities.items()},
        "status": incident.status, "executed": True, "reason": finding.explanation,
        "finding": snapshot.model_dump(mode="json"),
    })
    return True


def process_analytics_batch(db: Session, outbox: list[OutboxEvent], config: RiskRuleConfig | None = None) -> int:
    config = config or RiskRuleConfig()
    for tenant in sorted({row.tenant_id for row in outbox}):
        # Serialize event-window evaluation independently of the tenant lock used by financial writes.
        db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(f"agentwatch.analytics:{tenant}", 0))))
    inserted = project_batch(db, outbox)
    by_tenant = defaultdict(list)
    for event in inserted:
        if event.agent_kind is not None:
            by_tenant[event.tenant_id].append(event)

    for tenant, events in by_tenant.items():
        inserted_ids = {row.event_id for row in events}
        times = [event.event_timestamp for event in events]
        begin, end = min(times) - config.max_window, max(times) + config.max_window
        history = db.scalars(select(AnalyticsEventRecord.payload).where(
            AnalyticsEventRecord.tenant_id == tenant, AnalyticsEventRecord.event_timestamp.between(begin, end),
        ))
        for finding in detect_findings((CanonicalEvent.model_validate(row) for row in history), config):
            if inserted_ids.intersection(finding.contributing_event_ids):
                persist_finding(db, finding)
    return len(inserted)
