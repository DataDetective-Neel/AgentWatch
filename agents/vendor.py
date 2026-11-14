"""Deterministic supplier intake client for the AgentWatch HTTP API."""

from collections.abc import Mapping
from typing import Annotated, Literal
from uuid import UUID

from httpx2 import Client
from pydantic import BaseModel, StringConstraints, TypeAdapter

from backend.app.schemas.vendors import EvidenceSubmission, EvidenceType, VendorDecision, VendorProposal, VendorRead


RequestID = TypeAdapter(Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,110}$")])
OnboardingAttempt = Literal["verification", "activation"]


class OnboardingResult(BaseModel):
    gateway: VendorDecision
    vendor: VendorRead | None


class VendorAgent:
    def __init__(self, client: Client, base_url: str, tenant_id: str, token: str):
        self.client = client
        self.vendors_url = f"{base_url.rstrip('/')}/api/v1/tenants/{tenant_id}/vendors"
        self.headers = {"Authorization": f"Bearer {token}"}

    def _post(self, path: str, body: dict | None = None, key: str | None = None) -> VendorDecision:
        headers = self.headers if key is None else self.headers | {"Idempotency-Key": key}
        response = self.client.post(f"{self.vendors_url}{path}", headers=headers, json=body)
        data = response.json()
        if "decision" not in data:
            response.raise_for_status()
        return VendorDecision.model_validate(data)

    def status(self, vendor_id: UUID) -> VendorRead:
        response = self.client.get(f"{self.vendors_url}/{vendor_id}", headers=self.headers)
        response.raise_for_status()
        return VendorRead.model_validate(response.json())

    def propose(self, supplier: Mapping, *, request_id: str) -> VendorDecision:
        normalized = dict(supplier)
        for field in ("legal_name", "registration_number", "address"):
            value = normalized.get(field)
            if isinstance(value, str):
                normalized[field] = " ".join(value.split())
        proposal = VendorProposal.model_validate(normalized)
        return self._post("", proposal.model_dump(mode="json"), key=RequestID.validate_python(request_id))

    def screen(self, vendor_id: UUID) -> VendorDecision:
        return self._post(f"/{vendor_id}/duplicate-screening")

    def submit(self, vendor_id: UUID, evidence: EvidenceSubmission) -> VendorDecision:
        return self._post(f"/{vendor_id}/evidence", evidence.model_dump(mode="json"))

    def request(self, vendor_id: UUID, *, attempt: OnboardingAttempt, request_id: str) -> VendorDecision:
        key = RequestID.validate_python(request_id)
        return self._post(f"/{vendor_id}/{attempt}", key=key if attempt == "activation" else None)

    def onboard(
        self, supplier: Mapping, evidence: Mapping[EvidenceType, str],
        *, request_id: str, attempt: OnboardingAttempt = "activation",
    ) -> OnboardingResult:
        submissions = [EvidenceSubmission(evidence_type=kind, storage_reference=reference)
                       for kind, reference in evidence.items()]
        result = self.propose(supplier, request_id=request_id)
        if result.vendor_id is None:
            return OnboardingResult(gateway=result, vendor=None)

        vendor_id = result.vendor_id
        current = self.status(vendor_id)
        if current.status in ("PENDING_VERIFICATION", "PENDING_REVIEW", "VERIFIED"):
            result = self.screen(vendor_id)
            if result.decision in ("ALLOW", "HOLD", "REQUIRES_REVIEW") and result.vendor_id is not None:
                for submission in submissions:
                    result = self.submit(vendor_id, submission)
                    if result.vendor_id is None or result.decision == "REJECT":
                        return OnboardingResult(gateway=result, vendor=self.status(vendor_id))
            else:
                return OnboardingResult(gateway=result, vendor=self.status(vendor_id))
        result = self.request(vendor_id, attempt=attempt, request_id=request_id)
        return OnboardingResult(gateway=result, vendor=self.status(vendor_id))
