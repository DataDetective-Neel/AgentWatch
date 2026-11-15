from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, StringConstraints, model_validator

from backend.app.schemas.policies import Identifier


AgentKind = Literal["vendor", "invoice", "payment"]
TraceId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
ReportKind = Literal["audit", "vendor-verification", "invoice-validation", "payment-approval", "payment-execution"]


class DashboardFilters(BaseModel):
    agent: Identifier | None = None
    start: AwareDatetime | None = None
    end: AwareDatetime | None = None

    @model_validator(mode="after")
    def validate_range(self):
        if self.start is not None and self.end is not None and self.start >= self.end:
            raise ValueError("start must be before end")
        return self


class AuditFilters(DashboardFilters):
    actor: Identifier | None = None
    action: Annotated[str, StringConstraints(min_length=1, max_length=40)] | None = None
    decision: Literal["ALLOW", "HOLD", "REJECT", "REQUIRES_REVIEW", "SUCCEEDED"] | None = None
    entity_id: UUID | None = None
    trace_id: TraceId | None = None
    policy_version_id: UUID | None = None


class AuditPageFilters(AuditFilters):
    limit: int = Field(default=50, ge=1, le=200)
    offset: int = Field(default=0, ge=0, le=2_147_483_647)


class AuditRead(BaseModel):
    id: UUID
    occurred_at: AwareDatetime
    actor_id: str | None
    agent_id: str | None
    agent_kind: AgentKind | None
    action: str
    decision: str
    tenant_id: str
    policy_version_id: UUID | None
    policy_version: int | None
    trace_id: str
    executed: bool | None
    status: str | None
    transitions: list[str]
    reason: str | None
    evidence_ids: list[UUID]
    entity_type: str | None
    entity_id: UUID | None
    details: dict[str, str | int | list[str]]


class AuditPage(BaseModel):
    items: list[AuditRead]
    total: int
    limit: int
    offset: int


class Count(BaseModel):
    label: str
    count: int


class TrendPoint(BaseModel):
    date: date
    allow: int
    hold: int
    reject: int


class DashboardSummary(BaseModel):
    metrics: dict[str, int]
    trend: list[TrendPoint]
    decisions: list[Count]
    agents: list[Count]
    severities: list[Count]
    recent: list[AuditRead]
    approvals: list[Count]
