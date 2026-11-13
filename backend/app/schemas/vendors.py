from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from backend.app.schemas.gateway import GatewayDecision


VendorStatus = Literal[
    "DRAFT", "PENDING_VERIFICATION", "PENDING_REVIEW", "VERIFIED", "ACTIVE", "REJECTED", "SUSPENDED",
]
EvidenceType = Literal["IDENTITY", "REGISTRATION", "BANK"]
VerificationStatus = Literal["PENDING", "VERIFIED", "FAILED"]
ReviewStatus = Literal["OPEN", "CHANGES_REQUESTED", "APPROVED", "REJECTED", "SUPERSEDED"]
VendorControl = Literal[
    "identity_verified", "registration_verified", "duplicate_screening", "bank_verified", "reviewer_clearance",
]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=200)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]
BankReference = Annotated[str, StringConstraints(pattern=r"^bank_[0-9a-f]{32}$")]


class VendorPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mandatory_controls: Annotated[list[VendorControl], Field(min_length=1, max_length=5)]
    name_similarity_threshold: Annotated[float, Field(strict=True, ge=0.7, le=1)] = 0.88
    address_similarity_threshold: Annotated[float, Field(strict=True, ge=0.7, le=1)] = 0.9

    @field_validator("mandatory_controls")
    @classmethod
    def unique_controls(cls, values: list[VendorControl]) -> list[VendorControl]:
        if len(values) != len(set(values)):
            raise ValueError("Mandatory controls must be unique")
        return values


class VendorRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class AliasInput(VendorRequest):
    alias_name: Name
    alias_type: Literal["TRADE", "FORMER", "OTHER"]


class VendorProposal(VendorRequest):
    legal_name: Name
    gstin: Annotated[str, StringConstraints(
        to_upper=True, pattern=r"^[0-9]{2}[A-Za-z]{5}[0-9]{4}[A-Za-z][1-9A-Za-z][Zz][0-9A-Za-z]$",
    )] | None = None
    registration_number: Annotated[str, StringConstraints(
        to_upper=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9 ./-]{1,79}$",
    )]
    address: Annotated[str, StringConstraints(min_length=5, max_length=500)]
    aliases: Annotated[list[AliasInput], Field(max_length=20)] = Field(default_factory=list)

    @field_validator("legal_name", "address", "registration_number")
    @classmethod
    def contains_text(cls, value: str) -> str:
        if not any(character.isalnum() for character in value):
            raise ValueError("At least one letter or digit is required")
        return value


class EvidenceSubmission(VendorRequest):
    evidence_type: EvidenceType
    storage_reference: Annotated[str, StringConstraints(pattern=r"^evidence_[A-Za-z0-9_-]{8,96}$")]


class EvidenceVerification(VendorRequest):
    status: Literal["VERIFIED", "FAILED"]
    masked_account_reference: BankReference | None = None


class ReasonRequest(VendorRequest):
    reason: Reason


class ReviewDecision(ReasonRequest):
    decision: Literal["APPROVE", "REJECT", "REQUEST_EVIDENCE"]


class DuplicateSignal(BaseModel):
    kind: Literal[
        "gstin", "registration_number", "legal_name", "alias", "similar_name", "address", "bank_reference",
    ]
    strength: Literal["STRONG", "REVIEW"]


class DuplicateMatch(BaseModel):
    vendor_id: UUID
    signals: list[DuplicateSignal]


class VendorDecision(GatewayDecision):
    vendor_id: UUID | None = None
    vendor_status: VendorStatus | None = None
    verification_version: int | None = None
    transitions: list[VendorStatus] = Field(default_factory=list)
    matches: list[DuplicateMatch] = Field(default_factory=list)
    case_id: UUID | None = None
    missing_controls: list[VendorControl] = Field(default_factory=list)


class VendorRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    vendor_id: UUID
    tenant_id: str
    legal_name: str
    normalized_name: str
    gstin: str | None
    registration_number: str
    address: str
    status: VendorStatus
    verification_version: int
    created_at: datetime
    updated_at: datetime


class EvidenceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    evidence_id: UUID
    evidence_type: EvidenceType
    storage_reference: str
    verification_status: VerificationStatus
    verification_version: int
    submitted_at: datetime
    verified_by: str | None
    verified_at: datetime | None
    superseded_at: datetime | None


class ReviewRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    case_id: UUID
    vendor_id: UUID
    reason: str
    status: ReviewStatus
    verification_version: int
    assigned_reviewer: str | None
    decision_reason: str | None
    matches: list[DuplicateMatch]
    created_at: datetime
    resolved_at: datetime | None


class ReviewDetail(ReviewRead):
    vendor: VendorRead
    evidence: list[EvidenceRead]
