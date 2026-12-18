import csv
from datetime import datetime
from io import StringIO
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from backend.app.api.vendors import Limit, Offset
from backend.app.core.database import Database
from backend.app.core.security import COMPANY_ADMIN, Caller, Identity
from backend.app.models import AuditEvent, OutboxEvent, UserRole
from backend.app.models.incidents import Incident
from backend.app.schemas.payments import Reason
from backend.app.schemas.policies import Identifier
from backend.app.services.payments import TENANT_READ_ROLES
from backend.app.services.policies import lock_tenant

router = APIRouter(tags=["incidents"])
IncidentStatus = Literal["OPEN", "INVESTIGATING", "AWAITING_EVIDENCE", "RESOLVED", "CLOSED"]
Severity = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
EDITORS = {COMPANY_ADMIN, "AUDITOR"}
TRANSITIONS = {
    "OPEN": {"INVESTIGATING"},
    "INVESTIGATING": {"AWAITING_EVIDENCE", "RESOLVED"},
    "AWAITING_EVIDENCE": {"INVESTIGATING", "RESOLVED"},
    "RESOLVED": {"INVESTIGATING", "CLOSED"},
    "CLOSED": set(),
}


class IncidentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Reason
    assigned_reviewer_id: Identifier | None = None


class IncidentCreate(IncidentInput):
    source_event_id: UUID
    severity: Severity | None = None


class IncidentUpdate(IncidentInput):
    expected_status: IncidentStatus
    expected_updated_at: AwareDatetime | None = None
    status: IncidentStatus


class IncidentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    incident_id: UUID
    source_event_id: UUID
    entity_type: str | None
    entity_id: UUID | None
    agent_id: str | None
    severity: Severity
    status: IncidentStatus
    reason: str
    assigned_reviewer_id: str | None
    resolution_notes: str | None
    created_at: datetime
    updated_at: datetime
    source_trace_id: str | None = None
    policy_version_id: UUID | None = None
    evidence_ids: list[UUID] = Field(default_factory=list)
    violation_codes: list[str] = Field(default_factory=list)
    detection_reason: str | None = None


class IncidentPage(BaseModel):
    items: list[IncidentRead]
    total: int
    limit: int
    offset: int


class IncidentHistory(BaseModel):
    id: UUID
    occurred_at: datetime
    actor_id: str
    status: IncidentStatus
    previous_status: IncidentStatus | None
    assigned_reviewer_id: str | None
    reason: str
    trace_id: str


def require_access(caller: Identity, tenant_id: str, *, edit: bool = False) -> None:
    caller.require_tenant(tenant_id)
    if not caller.roles & (EDITORS if edit else TENANT_READ_ROLES) or caller.kind != "human":
        raise HTTPException(403, "Incident editing is restricted" if edit else "Incident access denied")


def get_incident(db: Session, tenant_id: str, incident_id: UUID, *, lock: bool = False) -> Incident:
    row = db.get(Incident, (tenant_id, incident_id), with_for_update=lock)
    if row is None:
        raise HTTPException(404, "Incident not found")
    return row


def check_assignee(db: Session, tenant_id: str, user_id: str | None) -> None:
    if user_id is not None and db.scalar(select(UserRole.role_name).where(
        UserRole.tenant_id == tenant_id, UserRole.user_id == user_id,
        UserRole.role_name.in_(EDITORS),
    ).limit(1)) is None:
        raise HTTPException(422, "Assignee must be an incident editor in this company")


def projection(row: Incident, source: AuditEvent) -> IncidentRead:
    result = (source.details or {}).get("result", {})
    return IncidentRead.model_validate(row).model_copy(update={
        "source_trace_id": source.trace_id,
        "policy_version_id": source.policy_version_id,
        "evidence_ids": [UUID(value) for value in result.get("evidence_ids", [])],
        "violation_codes": result.get("failure_codes", []) + result.get("missing_controls", []),
        "detection_reason": result.get("reason"),
    })


def source_subject(result: dict) -> tuple[str | None, UUID | None]:
    for kind in ("payment", "invoice", "vendor"):
        if identifier := result.get(f"{kind}_id"):
            return kind, UUID(identifier)
    return None, None


def record_incident(db: Session, row: Incident, source: AuditEvent, actor: str, trace: str,
                    reason: str, previous: str | None = None) -> None:
    action = "INCIDENT_OPEN" if previous is None else "INCIDENT_UPDATE"
    result = {
        "incident_id": str(row.incident_id), "entity_type": row.entity_type,
        "entity_id": str(row.entity_id) if row.entity_id else None,
        "status": row.status, "previous_status": previous, "executed": True,
        "transitions": [row.status] if previous != row.status else [],
        "assigned_reviewer_id": row.assigned_reviewer_id, "source_event_id": str(source.id),
        "evidence_ids": (source.details or {}).get("result", {}).get("evidence_ids", []),
    }
    event = AuditEvent(
        id=uuid4(), tenant_id=row.tenant_id, actor_id=actor, agent_id=row.agent_id, action=action,
        occurred_at=row.updated_at, trace_id=trace, outcome="SUCCEEDED", policy_version_id=source.policy_version_id,
        details={"result": result, "actor_reason": reason},
    )
    db.add(event)
    db.flush()
    db.add(OutboxEvent(
        event_id=event.id, tenant_id=row.tenant_id, event_type=action, occurred_at=row.updated_at,
        payload=result | {"event_id": str(event.id), "tenant_id": row.tenant_id, "actor_id": actor,
                          "action": action, "trace_id": trace, "occurred_at": row.updated_at.isoformat()},
    ))


def incident_filter(tenant_id: str, status: IncidentStatus | None, severity: Severity | None):
    conditions = [Incident.tenant_id == tenant_id]
    if status is not None:
        conditions.append(Incident.status == status)
    if severity is not None:
        conditions.append(Incident.severity == severity)
    return conditions


@router.get("/dashboard/incidents")
def incident_list(tenant_id: Identifier, db: Database, caller: Caller, status: IncidentStatus | None = None,
                  severity: Severity | None = None, limit: Limit = 50, offset: Offset = 0) -> IncidentPage:
    require_access(caller, tenant_id)
    conditions = incident_filter(tenant_id, status, severity)
    rows = db.execute(select(Incident, AuditEvent).join(AuditEvent, (Incident.source_event_id == AuditEvent.id)
                      & (Incident.tenant_id == AuditEvent.tenant_id)).where(*conditions).order_by(
                          Incident.created_at.desc(), Incident.incident_id.desc()).limit(limit).offset(offset))
    items = [projection(incident, source) for incident, source in rows]
    total = db.scalar(select(func.count()).select_from(Incident).where(*conditions))
    return IncidentPage(items=items, total=total, limit=limit, offset=offset)


@router.post("/incidents", status_code=201)
def open_incident(tenant_id: Identifier, body: IncidentCreate, db: Database, caller: Caller,
                  request: Request) -> IncidentRead:
    require_access(caller, tenant_id, edit=True)
    lock_tenant(db, tenant_id)
    source = db.scalar(select(AuditEvent).where(AuditEvent.id == body.source_event_id,
                       AuditEvent.tenant_id == tenant_id).with_for_update())
    if source is None:
        raise HTTPException(404, "Source audit event not found")
    if source.action in {"INCIDENT_OPEN", "INCIDENT_UPDATE"}:
        raise HTTPException(422, "Select an underlying audit event as the investigation source")
    if db.scalar(select(Incident.incident_id).where(Incident.tenant_id == tenant_id,
                                                   Incident.source_event_id == source.id)) is not None:
        raise HTTPException(409, "An incident already exists for this audit event")
    check_assignee(db, tenant_id, body.assigned_reviewer_id)
    result = (source.details or {}).get("result", {})
    kind, entity_id = source_subject(result)
    if result.get("status") in {"RECONCILIATION_REQUIRED", "FAILED"} or source.outcome == "REJECT":
        severity = "HIGH"
    elif source.outcome in {"HOLD", "REQUIRES_REVIEW"}:
        severity = "MEDIUM"
    else:
        severity = "LOW"
    now = db.scalar(select(func.clock_timestamp()))
    row = Incident(tenant_id=tenant_id, incident_id=uuid4(), source_event_id=source.id, entity_type=kind,
                   entity_id=entity_id, agent_id=source.agent_id, severity=body.severity or severity, status="OPEN",
                   reason=body.reason, assigned_reviewer_id=body.assigned_reviewer_id, created_at=now, updated_at=now)
    db.add(row)
    record_incident(db, row, source, caller.id, request.state.trace_id, body.reason)
    output = projection(row, source)
    db.commit()
    return output


@router.get("/incidents/{incident_id}")
def get_incident_detail(tenant_id: Identifier, incident_id: UUID, db: Database, caller: Caller) -> IncidentRead:
    require_access(caller, tenant_id)
    row = get_incident(db, tenant_id, incident_id)
    return projection(row, db.get(AuditEvent, row.source_event_id))


@router.patch("/incidents/{incident_id}")
def change_incident(tenant_id: Identifier, incident_id: UUID, body: IncidentUpdate, db: Database, caller: Caller,
                    request: Request) -> IncidentRead:
    require_access(caller, tenant_id, edit=True)
    row = get_incident(db, tenant_id, incident_id, lock=True)
    previous = row.status
    if previous != body.expected_status or (body.expected_updated_at is not None and
                                            body.expected_updated_at != row.updated_at):
        raise HTTPException(409, "This incident has changed. Refresh and review its latest state.")
    assignment = body.assigned_reviewer_id if "assigned_reviewer_id" in body.model_fields_set else row.assigned_reviewer_id
    if previous == body.status:
        if assignment == row.assigned_reviewer_id or previous == "CLOSED":
            raise HTTPException(409, "No permitted incident change was requested")
    elif body.status not in TRANSITIONS[previous]:
        raise HTTPException(409, f"Incident cannot move from {previous} to {body.status}")
    check_assignee(db, tenant_id, assignment)
    row.status, row.assigned_reviewer_id = body.status, assignment
    if body.status in {"RESOLVED", "CLOSED"} and previous != body.status:
        row.resolution_notes = body.reason
    row.updated_at = db.scalar(select(func.clock_timestamp()))
    source = db.get(AuditEvent, row.source_event_id)
    record_incident(db, row, source, caller.id, request.state.trace_id, body.reason, previous)
    output = projection(row, source)
    db.commit()
    return output


@router.get("/incidents/{incident_id}/timeline")
def incident_history(tenant_id: Identifier, incident_id: UUID, db: Database, caller: Caller) -> list[IncidentHistory]:
    require_access(caller, tenant_id)
    get_incident(db, tenant_id, incident_id)
    rows = db.scalars(select(AuditEvent).where(
        AuditEvent.tenant_id == tenant_id, AuditEvent.action.in_(("INCIDENT_OPEN", "INCIDENT_UPDATE")),
        text("details['result']->>'incident_id' = :incident").bindparams(incident=str(incident_id)),
    ).order_by(AuditEvent.occurred_at, AuditEvent.id))
    return [IncidentHistory(id=event.id, occurred_at=event.occurred_at, actor_id=event.actor_id or event.system_actor,
                            trace_id=event.trace_id, reason=event.details["actor_reason"],
                            **{key: event.details["result"][key] for key in (
                                "status", "previous_status", "assigned_reviewer_id")}) for event in rows]


@router.get("/reports/incidents", response_class=Response)
def incident_csv(tenant_id: Identifier, db: Database, caller: Caller, status: IncidentStatus | None = None,
                 severity: Severity | None = None, start: AwareDatetime | None = None,
                 end: AwareDatetime | None = None) -> Response:
    require_access(caller, tenant_id)
    filters = incident_filter(tenant_id, status, severity)
    if start is not None and end is not None and start >= end:
        raise HTTPException(422, "The end must be later than the start")
    if start is not None:
        filters.append(Incident.created_at >= start)
    if end is not None:
        filters.append(Incident.created_at < end)
    rows = db.scalars(select(Incident).where(*filters).order_by(Incident.created_at, Incident.incident_id).limit(10001))
    output = StringIO()
    writer = csv.writer(output)
    fields = ("incident_id", "source_event_id", "entity_type", "entity_id", "severity", "status", "created_at", "updated_at")
    writer.writerow(fields)
    for number, row in enumerate(rows, 1):
        if number > 10000:
            raise HTTPException(422, "Filter the report to 10,000 incidents or fewer")
        writer.writerow([getattr(row, field) for field in fields])
    return Response(output.getvalue(), media_type="text/csv", headers={
        "Content-Disposition": 'attachment; filename="incidents.csv"', "Cache-Control": "no-store",
    })
