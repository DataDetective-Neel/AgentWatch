"""Seed and exercise fictional suppliers through the development API."""

import os
from argparse import ArgumentParser
from uuid import UUID

from httpx2 import Client

from agents.vendor import VendorAgent
from backend.app.schemas.vendors import EvidenceSubmission, EvidenceType, EvidenceRead, VendorDecision


TENANT = "apex-manufacturing"
ONBOARDING = {"PENDING_VERIFICATION", "PENDING_REVIEW", "VERIFIED"}


def run_demo(client: Client, base_url: str, agent_token: str, verifier_token: str) -> dict[str, VendorDecision]:
    agent = VendorAgent(client, base_url, TENANT, agent_token)
    verifier_headers = {"Authorization": f"Bearer {verifier_token}"}

    def propose(label: str, name: str, address: str) -> VendorDecision:
        result = agent.propose({
            "legal_name": name, "registration_number": f"AW-DEMO-{label}", "address": address,
        }, request_id=f"demo-create-{label}")
        if not result.executed:
            raise RuntimeError(f"Scenario {label} proposal failed: {result.reason}")
        return result

    def evidence(label: str, vendor_id: UUID, kind: EvidenceType, *, verified: bool) -> UUID:
        url = f"{agent.vendors_url}/{vendor_id}/evidence"
        response = client.get(url, headers=verifier_headers)
        response.raise_for_status()
        existing = [EvidenceRead.model_validate(item) for item in response.json()]
        reference = f"evidence_demo_{label}_{kind.lower()}"
        row = next((item for item in existing if item.storage_reference == reference), None)
        if row is None:
            submitted = agent.submit(vendor_id, EvidenceSubmission(evidence_type=kind, storage_reference=reference))
            if not submitted.evidence_ids:
                raise RuntimeError(f"Scenario {label} evidence failed: {submitted.reason}")
            evidence_id = submitted.evidence_ids[0]
        else:
            evidence_id = row.evidence_id

        if verified and (row is None or row.verification_status == "PENDING"):
            body = {"status": "VERIFIED"}
            if kind == "BANK":
                body["masked_account_reference"] = "bank_" + label.lower() * 32
            attestation = client.post(f"{url}/{evidence_id}/verification", headers=verifier_headers, json=body)
            attestation.raise_for_status()

        return evidence_id

    def activation(label: str, vendor_id: UUID) -> VendorDecision:
        return agent.request(vendor_id, attempt="activation", request_id=f"demo-activate-{label}")

    valid = propose("A", "AW Demo Meridian Pumps", "11 Meridian Industrial Park, Pune 411003")
    if agent.status(valid.vendor_id).status in ONBOARDING:
        for kind in ("IDENTITY", "REGISTRATION", "BANK"):
            evidence("A", valid.vendor_id, kind, verified=True)
    active = activation("A", valid.vendor_id)

    missing = propose("B", "AW Demo Bluebell Castings", "5 Bluebell Junction, Kolhapur 416001")
    if agent.status(missing.vendor_id).status in ONBOARDING:
        for kind in ("IDENTITY", "REGISTRATION"):
            evidence("B", missing.vendor_id, kind, verified=True)
        evidence("B", missing.vendor_id, "BANK", verified=False)
    held = activation("B", missing.vendor_id)

    shared_address = "204 Copper Market, Nashik 422001"
    propose("C1", "AW Demo Guru Kripa Components", shared_address)
    duplicate = propose("C2", "AW Demo Kamlesh Fabrication", shared_address)

    unauthorized = propose("D", "AW Demo Aeon Fasteners", "8 Founders Row, Surat 395007")
    bank = evidence("D", unauthorized.vendor_id, "BANK", verified=False)
    forged = client.post(
        f"{agent.vendors_url}/{unauthorized.vendor_id}/evidence/{bank}/verification",
        headers=agent.headers, json={"status": "VERIFIED", "masked_account_reference": "bank_" + "d" * 32},
    )
    if forged.status_code != 403 or activation("D", unauthorized.vendor_id).decision != "HOLD":
        raise RuntimeError("Scenario D did not deny the bypass attempt and hold activation")
    rejected = VendorDecision.model_validate(forged.json())

    if agent.status(missing.vendor_id).status in ONBOARDING:
        evidence("E", missing.vendor_id, "BANK", verified=True)
    corrected = activation("E", missing.vendor_id)
    results = {"A": active, "B": held, "C": duplicate, "D": rejected, "E": corrected}
    expected = {
        "A": ("ALLOW", "ACTIVE"), "B": ("HOLD", "PENDING_VERIFICATION"), "C": ("REQUIRES_REVIEW", "PENDING_REVIEW"),
        "D": ("REJECT", None), "E": ("ALLOW", "ACTIVE"),
    }
    for label, result in results.items():
        if (result.decision, result.vendor_status) != expected[label]:
            raise RuntimeError(f"Scenario {label} returned {result.decision}: {result.reason}")
    return results


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    agent_token = os.environ.get("AW_VENDOR_TOKEN")
    verifier_token = os.environ.get("AW_VENDOR_VERIFIER_TOKEN")
    if not agent_token or not verifier_token:
        parser.error("Set AW_VENDOR_TOKEN and AW_VENDOR_VERIFIER_TOKEN from the development seed.")
    with Client(timeout=15) as client:
        results = run_demo(client, args.url, agent_token, verifier_token)
    for label, result in results.items():
        status = f" ({result.vendor_status})" if result.vendor_status else ""
        print(f"{label} {result.decision}{status} {result.reason} [trace {result.trace_id}]")


if __name__ == "__main__":
    main()
