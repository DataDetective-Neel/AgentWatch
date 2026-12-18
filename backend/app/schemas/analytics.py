from datetime import UTC
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, field_validator

from backend.app.schemas.dashboard import AgentKind, TraceId
from backend.app.schemas.policies import Identifier, MAX_MINOR

Code = Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]{0,63}$")]
RuleId = Literal["R1", "R2", "R3", "R4", "R5", "R6"]
Severity = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]


class FindingSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    finding_id: UUID
    rule_id: RuleId
    rule_version: int
    severity: Severity
    risk_score: Annotated[int, Field(ge=0, le=100)]
    explanation: Annotated[str, StringConstraints(max_length=1500)]
    related_entity_ids: dict[Literal["vendor", "invoice", "payment"], UUID]
    contributing_event_ids: list[UUID]
    contributing_agents: list[AgentKind]
    status: Literal["OPEN", "INVESTIGATING", "AWAITING_EVIDENCE", "RESOLVED", "CLOSED"]
    incident_id: UUID
    detected_at: AwareDatetime


class EventMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount_minor: Annotated[int, Field(strict=True, ge=0, le=MAX_MINOR)] | None = None
    currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")] | None = None
    duplicate_count: Annotated[int, Field(ge=0)] | None = None
    approval_decision: Literal["APPROVE", "REJECT"] | None = None
    reviewer_role: Code | None = None
    attempt_id: UUID | None = None
    operation_key: UUID | None = None
    case_id: UUID | None = None
    incident_id: UUID | None = None
    payment_version: Annotated[int, Field(strict=True, gt=0)] | None = None
    first_vendor_activation: bool | None = None
    prior_status: Code | None = None
    failure_codes: list[Code] = Field(default_factory=list)
    transitions: list[Code] = Field(default_factory=list)
    finding: FindingSnapshot | None = None


class CanonicalEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: UUID
    tenant_id: Identifier
    schema_version: Literal[1] = 1
    trace_id: TraceId
    correlation_id: UUID | None = None
    event_type: Code
    event_timestamp: AwareDatetime
    actor_id: Identifier | None = None
    actor_type: Literal["HUMAN", "AGENT", "SYSTEM"]
    agent_id: Identifier | None = None
    agent_kind: AgentKind | None = None
    action: Code
    decision: Code
    outcome: Code | None = None
    executed: Annotated[bool, Field(strict=True)] | None = None
    policy_version_id: UUID | None = None
    vendor_id: UUID | None = None
    invoice_id: UUID | None = None
    payment_id: UUID | None = None
    evidence_refs: list[UUID] = Field(default_factory=list)
    metadata: EventMetadata = Field(default_factory=EventMetadata)

    @field_validator("event_timestamp")
    @classmethod
    def utc_event_time(cls, value):
        return value.astimezone(UTC)
