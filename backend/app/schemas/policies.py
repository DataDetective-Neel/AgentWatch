from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from backend.app.schemas.invoices import InvoicePolicy
from backend.app.schemas.vendors import VendorPolicy

MAX_MINOR = 999_999_999_999_999_999
Identifier = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")]
MinorUnits = Annotated[int, Field(strict=True, gt=0, le=MAX_MINOR)]
Control = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
ApprovalRole = Literal["DEPARTMENT_MANAGER", "FINANCE_MANAGER", "CFO"]
PolicyType = Literal["payment", "vendor", "invoice"]


class PaymentPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    currency: Literal["INR"]
    automatic_max_minor: MinorUnits
    department_manager_max_minor: MinorUnits
    finance_manager_max_minor: MinorUnits
    mandatory_controls: Annotated[list[Control], Field(min_length=1, max_length=32)]

    @model_validator(mode="after")
    def check_configuration(self) -> "PaymentPolicy":
        if not self.automatic_max_minor < self.department_manager_max_minor < self.finance_manager_max_minor:
            raise ValueError("Payment thresholds must be strictly increasing")
        if len(self.mandatory_controls) != len(set(self.mandatory_controls)):
            raise ValueError("Mandatory control identifiers must be unique")
        return self


class DraftPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    configuration: PaymentPolicy | VendorPolicy | InvoicePolicy
    effective_at: AwareDatetime | None = None


class PaymentEvaluation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant_id: Identifier
    action: Literal["PAYMENT_SCHEDULE"]
    amount: Annotated[str, StringConstraints(strict=True, pattern=r"^[0-9]{1,16}(\.[0-9]{1,2})?$")]
    currency: Literal["INR"]
    agent_id: Identifier

    @field_validator("amount")
    @classmethod
    def reject_zero(cls, value: str) -> str:
        if not value.replace(".", "").strip("0"):
            raise ValueError("Payment amount must be positive")
        return value

    @property
    def amount_minor(self) -> int:
        rupees, _, paise = self.amount.partition(".")
        return int(rupees) * 100 + int(paise.ljust(2, "0"))


class EvaluationResult(BaseModel):
    decision: Literal["NO_AMOUNT_APPROVAL_REQUIRED", "REQUIRES_APPROVAL"]
    required_roles: list[ApprovalRole]
    caller_approval_roles: list[ApprovalRole]
    mandatory_controls: list[Control]
    policy_version: int
    policy_version_id: UUID
    reason: str
    execution_authorized: Literal[False] = False


class PolicyVersionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: Identifier
    policy_type: PolicyType
    version: int
    configuration: PaymentPolicy | VendorPolicy | InvoicePolicy
    effective_at: datetime
    status: Literal["draft", "active", "retired"]
    created_at: datetime
    created_by: Identifier
    retired_at: datetime | None


class PolicyRead(BaseModel):
    policy_type: PolicyType
    active_version: PolicyVersionRead | None


class CompanyRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: Identifier
    name: str
