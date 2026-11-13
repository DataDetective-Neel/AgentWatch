from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


Decision = Literal["ALLOW", "HOLD", "REJECT", "REQUIRES_REVIEW"]


class GatewayDecision(BaseModel):
    decision: Decision
    executed: bool
    reason: str
    trace_id: str
    policy_version: int | None = None
    policy_version_id: UUID | None = None
    evidence_ids: list[UUID] = Field(default_factory=list)
