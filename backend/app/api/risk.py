from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import AwareDatetime, BaseModel, Field, model_validator
from sqlalchemy import Date, cast, func, select

from backend.app.api.incidents import IncidentStatus, require_access
from backend.app.core.analytics_config import AnalyticsSettings
from backend.app.core.database import Database
from backend.app.core.security import Caller
from backend.app.models.analytics import AnalyticsEventRecord, RiskFinding
from backend.app.models.incidents import Incident
from backend.app.schemas.analytics import CanonicalEvent, RuleId, Severity
from backend.app.schemas.dashboard import AgentKind, Count
from backend.app.schemas.policies import Identifier
from backend.app.services.analytics_delivery import delivery_metrics
from backend.app.services.payments import COMPANY_TIMEZONE

router = APIRouter(prefix="/risk", tags=["risk intelligence"])
OPEN = ("OPEN", "INVESTIGATING", "AWAITING_EVIDENCE")


class RiskFilters(BaseModel):
    start: AwareDatetime | None = None
    end: AwareDatetime | None = None
    rule_id: RuleId | None = None
    status: IncidentStatus | None = None
    severity: Severity | None = None

    @model_validator(mode="after")
    def validate_range(self):
        if self.start is not None and self.end is not None and self.start >= self.end:
            raise ValueError("start must be before end")
        return self


class RiskPageFilters(RiskFilters):
    limit: int = Field(default=25, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=2_147_483_647)


class FindingRead(BaseModel):
    finding_id: UUID
    rule_id: RuleId
    rule_name: str
    rule_version: int
    severity: Severity
    risk_score: int
    score_components: dict[str, int]
    status: IncidentStatus
    incident_id: UUID
    assigned_reviewer_id: str | None
    explanation: str
    reviewer_guidance: str
    detected_at: datetime
    event_timestamp: datetime
    vendor_id: UUID | None
    invoice_id: UUID | None
    payment_id: UUID | None
    contributing_event_ids: list[UUID]
    contributing_agents: list[AgentKind]
    financial_exposure_minor: int | None = None
    currency: str | None = None


class FindingEvent(BaseModel):
    event_id: UUID
    event_type: str
    event_timestamp: datetime
    agent_kind: AgentKind | None
    trace_id: str
    actor_id: str | None
    decision: str
    outcome: str | None
    executed: bool | None
    policy_version_id: UUID | None
    evidence_refs: list[UUID]


class FindingDetail(FindingRead):
    events: list[FindingEvent]


class RiskPage(BaseModel):
    items: list[FindingRead]
    total: int
    limit: int
    offset: int


class RiskTrend(BaseModel):
    date: date
    count: int


class RiskSummary(BaseModel):
    open_findings: int
    high_severity_findings: int
    affected_vendors: int
    related_invoices: int
    related_payments: int
    by_rule: list[Count]
    trend: list[RiskTrend]


class PipelineRead(BaseModel):
    mode: Literal["local", "snowflake"]
    pending_outbox: int
    local_pending: int
    retries: int
    delivery_failures: int
    dead_letter_events: int
    snowflake_status: Literal["disabled", "unverified", "failing", "available"]
    ingestion_lag_seconds: float | None
    correlation_lag_seconds: float | None
    delivery_latency_seconds: float | None
    risk_findings_generated: int
    duplicate_events_suppressed: int


def risk_query(tenant: str, filters: RiskFilters):
    query = select(RiskFinding, Incident).join(Incident, (Incident.tenant_id == RiskFinding.tenant_id)
                                              & (Incident.incident_id == RiskFinding.incident_id))
    query = query.where(RiskFinding.tenant_id == tenant)
    for condition, value in (
        (RiskFinding.rule_id, filters.rule_id), (RiskFinding.severity, filters.severity),
        (Incident.status, filters.status),
    ):
        if value is not None:
            query = query.where(condition == value)
    if filters.start is not None:
        query = query.where(RiskFinding.detected_at >= filters.start)
    if filters.end is not None:
        query = query.where(RiskFinding.detected_at < filters.end)
    return query


def finding_read(row: RiskFinding, incident: Incident) -> FindingRead:
    return FindingRead.model_validate(row.details | {
        "detected_at": row.detected_at, "status": incident.status, "incident_id": incident.incident_id,
        "assigned_reviewer_id": incident.assigned_reviewer_id,
    })


@router.get("/summary")
def summary(tenant_id: Identifier, caller: Caller, db: Database,
            filters: Annotated[RiskFilters, Query()]) -> RiskSummary:
    require_access(caller, tenant_id)
    rows = risk_query(tenant_id, filters).with_only_columns(
        RiskFinding.rule_id, RiskFinding.severity, RiskFinding.detected_at, RiskFinding.vendor_id,
        RiskFinding.invoice_id, RiskFinding.payment_id, Incident.status,
    ).subquery().c
    opens, high, vendors, invoices, payments = db.execute(select(
        func.count().filter(rows.status.in_(OPEN)),
        func.count().filter(rows.status.in_(OPEN), rows.severity.in_(("HIGH", "CRITICAL"))),
        func.count(func.distinct(rows.vendor_id)), func.count(func.distinct(rows.invoice_id)),
        func.count(func.distinct(rows.payment_id)),
    )).one()
    by_rule = db.execute(select(rows.rule_id, func.count()).group_by(rows.rule_id).order_by(rows.rule_id))
    day = cast(func.timezone(COMPANY_TIMEZONE.key, rows.detected_at), Date())
    trend = db.execute(select(day, func.count()).group_by(day).order_by(day))
    return RiskSummary(open_findings=opens, high_severity_findings=high, affected_vendors=vendors,
                       related_invoices=invoices, related_payments=payments,
                       by_rule=[Count(label=rule, count=count) for rule, count in by_rule],
                       trend=[RiskTrend(date=day, count=count) for day, count in trend])


@router.get("/findings")
def findings(tenant_id: Identifier, caller: Caller, db: Database,
             filters: Annotated[RiskPageFilters, Query()]) -> RiskPage:
    require_access(caller, tenant_id)
    query = risk_query(tenant_id, filters)
    total = db.scalar(select(func.count()).select_from(query.with_only_columns(RiskFinding.finding_id).subquery()))
    rows = db.execute(query.order_by(RiskFinding.detected_at.desc(), RiskFinding.finding_id.desc())
                      .limit(filters.limit).offset(filters.offset))
    return RiskPage(items=[finding_read(row, incident) for row, incident in rows], total=total,
                    limit=filters.limit, offset=filters.offset)


@router.get("/findings/{finding_id}")
def detail(tenant_id: Identifier, finding_id: UUID, caller: Caller, db: Database) -> FindingDetail:
    require_access(caller, tenant_id)
    row = db.execute(risk_query(tenant_id, RiskFilters()).where(RiskFinding.finding_id == finding_id)).one_or_none()
    if row is None:
        raise HTTPException(404, "Risk finding not found")
    finding = finding_read(*row)
    records = db.scalars(select(AnalyticsEventRecord.payload).where(
        AnalyticsEventRecord.tenant_id == tenant_id,
        AnalyticsEventRecord.event_id.in_(finding.contributing_event_ids),
    ).order_by(AnalyticsEventRecord.event_timestamp, AnalyticsEventRecord.event_id))
    events = [FindingEvent.model_validate(CanonicalEvent.model_validate(payload).model_dump()) for payload in records]
    return FindingDetail(**finding.model_dump(), events=events)


@router.get("/pipeline")
def pipeline(tenant_id: Identifier, caller: Caller, db: Database) -> PipelineRead:
    require_access(caller, tenant_id)
    return PipelineRead.model_validate(delivery_metrics(db, tenant_id, AnalyticsSettings().mode))
