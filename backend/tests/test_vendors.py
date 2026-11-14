from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from sqlalchemy import text

from conftest import auth


TENANT = "/api/v1/tenants/apex-manufacturing"
VENDORS = f"{TENANT}/vendors"
REVIEWS = f"{TENANT}/vendor-review-cases"
AGENT = "vendor-agent-01"
VERIFIER = "finance-manager"
REVIEWER = "department-manager"
ADMIN = "company-admin"
SUPPLIER = {
    "legal_name": "Orchid Toolworks Private Limited",
    "gstin": "27AAAAA1234A1Z5",
    "registration_number": "ORCHID-123",
    "address": "12 Lotus Road, Pune 411001",
}


@pytest.fixture
def vendor_api(api):
    from scripts.seed import seed_vendor_policy

    _, _, sessions = api
    with sessions.begin() as session:
        seed_vendor_policy(session)
    return api


def call(api, method, path, *, actor=AGENT, body=None, key=None, expected=200):
    client, tokens, _ = api
    headers = auth(tokens, actor)
    if key is not None:
        headers["Idempotency-Key"] = key
    result = client.request(method, path, headers=headers, json=body)
    assert result.status_code == expected, result.text
    return result.json()


def propose(api, supplier=SUPPLIER, key=None):
    return call(api, "POST", VENDORS, body=supplier, key=key or uuid4().hex, expected=201)


def vendor_path(result):
    return f"{VENDORS}/{result['vendor_id']}"


def submit(api, path, kind, reference=None):
    return call(api, "POST", f"{path}/evidence", body={
        "evidence_type": kind, "storage_reference": reference or f"evidence_{uuid4().hex}",
    })


def attest(api, path, evidence, *, result="VERIFIED", bank_ref=None, actor=VERIFIER, expected=200):
    body = {"status": result}
    if bank_ref is not None:
        body["masked_account_reference"] = bank_ref
    return call(api, "POST", f"{path}/evidence/{evidence['evidence_ids'][0]}/verification",
                actor=actor, body=body, expected=expected)


def verify(api, path, kinds=("IDENTITY", "REGISTRATION", "BANK"), bank_ref=None):
    for kind in kinds:
        reference = (bank_ref or f"bank_{uuid4().hex}") if kind == "BANK" else None
        attest(api, path, submit(api, path, kind), bank_ref=reference)


def activate(api, path, key=None, **kwargs):
    return call(api, "POST", f"{path}/activation", key=key or uuid4().hex, **kwargs)


def decide(api, case, decision, *, actor=REVIEWER, expected=200):
    return call(api, "POST", f"{REVIEWS}/{case}/decision", actor=actor,
                body={"decision": decision, "reason": "Reviewed supplier records"}, expected=expected)


def test_vendor_policy_is_available_through_registry(api):
    assert api[0].get(f"{TENANT}/policies/vendor/versions", headers=auth(api[1], ADMIN)).status_code == 404


def test_valid_supplier_onboarding_and_suspension(vendor_api):
    result = propose(vendor_api)
    assert result["decision"] == "ALLOW" and result["executed"]
    path = vendor_path(result)
    verify(vendor_api, path)
    result = activate(vendor_api, path)
    assert result["decision"] == "ALLOW" and result["executed"]
    assert result["transitions"] == ["VERIFIED", "ACTIVE"]
    assert call(vendor_api, "GET", path)["status"] == "ACTIVE"
    assert len(call(vendor_api, "GET", f"{VENDORS}?status=ACTIVE")) == 1
    _, _, sessions = vendor_api
    with sessions() as session:
        row = session.execute(text(
            "SELECT a.agent_id, a.policy_version_id, a.trace_id, o.payload FROM audit_events a "
            "JOIN outbox_events o ON a.id = o.event_id WHERE a.action = 'VENDOR_ACTIVATE'"
        )).one()
        assert row.agent_id == AGENT and str(row.policy_version_id) == result["policy_version_id"]
        assert row.trace_id == result["trace_id"]
        assert row.payload["transitions"] == ["VERIFIED", "ACTIVE"]
        assert len(row.payload["evidence_ids"]) == 3

    suspended = call(vendor_api, "POST", f"{path}/suspension", actor=ADMIN,
                     body={"reason": "Supplier is no longer eligible"})
    assert suspended["vendor_status"] == "SUSPENDED"
    assert activate(vendor_api, path, expected=409)["decision"] == "REJECT"


def test_missing_and_unverified_bank_evidence_hold_activation(vendor_api):
    path = vendor_path(propose(vendor_api))
    verify(vendor_api, path, ("IDENTITY", "REGISTRATION"))
    assert activate(vendor_api, path)["missing_controls"] == ["bank_verified"]
    bank = submit(vendor_api, path, "BANK")
    held = activate(vendor_api, path)
    assert held["decision"] == "HOLD" and not held["executed"]
    assert held["vendor_status"] == "PENDING_VERIFICATION"
    assert held["missing_controls"] == ["bank_verified"]
    attest(vendor_api, path, bank, bank_ref="bank_" + "a" * 32, actor=AGENT, expected=403)
    assert activate(vendor_api, path)["decision"] == "HOLD"


@pytest.mark.parametrize(("overrides", "signal"), [
    ({"gstin": SUPPLIER["gstin"]}, "gstin"),
    ({"legal_name": "Orchid Toolwork Private Limited"}, "similar_name"),
    ({"address": SUPPLIER["address"]}, "address"),
    ({"legal_name": "Orchid Precision Workshop"}, "alias"),
    ({"registration_number": SUPPLIER["registration_number"]}, "registration_number"),
])
def test_duplicate_signals_route_to_review(vendor_api, overrides, signal):
    original = propose(vendor_api, SUPPLIER | {
        "aliases": [{"alias_name": "Orchid Precision Workshop", "alias_type": "TRADE"}],
    })
    if signal == "gstin":
        verify(vendor_api, vendor_path(original), ("IDENTITY",))
    second = propose(vendor_api, {
        "legal_name": "Kamlesh Fabrication", "gstin": "27BBBBB1234B1Z5",
        "registration_number": "KAMLESH-987", "address": "3 Market Lane, Nashik 422001",
    } | overrides)
    assert second["decision"] == "REQUIRES_REVIEW" and second["executed"]
    assert second["vendor_status"] == "PENDING_REVIEW"
    assert second["vendor_id"] != original["vendor_id"]
    match = next(match for match in second["matches"] if match["vendor_id"] == original["vendor_id"])
    assert signal in [item["kind"] for item in match["signals"]]
    if signal == "gstin":
        assert {"kind": "gstin", "strength": "STRONG"} in match["signals"]
    cases = call(vendor_api, "GET", REVIEWS, actor=REVIEWER)
    assert cases[0]["matches"] == second["matches"]


def test_only_trusted_bank_references_create_duplicate_signals(vendor_api):
    reference = "bank_" + "c" * 32
    first = vendor_path(propose(vendor_api))
    verify(vendor_api, first, ("BANK",), reference)
    second = vendor_path(propose(vendor_api, {
        "legal_name": "Western Foundry", "registration_number": "WF-001",
        "address": "47 Industrial Estate, Nagpur",
    }))
    bank = submit(vendor_api, second, "BANK")
    assert call(vendor_api, "POST", f"{second}/duplicate-screening")["matches"] == []
    attest(vendor_api, second, bank, bank_ref=reference)
    screening = call(vendor_api, "POST", f"{second}/duplicate-screening")
    assert screening["matches"][0]["signals"] == [{"kind": "bank_reference", "strength": "REVIEW"}]
    assert screening["case_id"]


def test_unauthorized_agents_are_denied_and_audited(vendor_api):
    client, tokens, sessions = vendor_api
    assert client.post(VENDORS, headers={"Idempotency-Key": "bad"},
                       json=SUPPLIER).status_code == 401
    denial = call(vendor_api, "POST", VENDORS, actor="payment-agent-01",
                  body=SUPPLIER, key="bad", expected=403)
    assert denial["decision"] == "REJECT" and not denial["executed"]
    with sessions() as session:
        assert session.scalar(text("SELECT count(*) FROM vendors")) == 0
        assert session.scalar(text(
            "SELECT agent_id FROM audit_events WHERE trace_id = :trace AND outcome = 'REJECT'"
        ), {"trace": denial["trace_id"]}) == "payment-agent-01"


def test_cross_tenant_access_is_denied(vendor_api):
    path = vendor_path(propose(vendor_api))
    _, _, sessions = vendor_api
    with sessions.begin() as session:
        session.execute(text("INSERT INTO tenants (id, name) VALUES ('other-company', 'Other')"))
    foreign_path = path.replace("apex-manufacturing", "other-company")
    call(vendor_api, "GET", foreign_path, expected=403)
    denial = activate(vendor_api, foreign_path, expected=403)
    assert denial["vendor_id"] is None and denial["decision"] == "REJECT"


def test_reviewer_cannot_be_the_agent_and_approval_cannot_override_controls(vendor_api):
    propose(vendor_api)
    proposed = propose(vendor_api, SUPPLIER | {"registration_number": "ANOTHER"})
    path = vendor_path(proposed)
    decide(vendor_api, proposed["case_id"], "APPROVE", actor=AGENT, expected=403)
    approved = decide(vendor_api, proposed["case_id"], "APPROVE")
    assert approved["decision"] == "HOLD" and approved["executed"]
    cleared = call(vendor_api, "GET", f"{REVIEWS}/{proposed['case_id']}", actor=REVIEWER)
    assert cleared["status"] == "APPROVED" and cleared["assigned_reviewer"] == REVIEWER
    assert activate(vendor_api, path)["decision"] == "HOLD"
    verify(vendor_api, path)
    renewed = activate(vendor_api, path)
    assert renewed["decision"] == "REQUIRES_REVIEW"
    assert renewed["case_id"] != proposed["case_id"]
    assert decide(vendor_api, renewed["case_id"], "APPROVE")["vendor_status"] == "VERIFIED"
    assert activate(vendor_api, path)["vendor_status"] == "ACTIVE"


def test_reviewer_rejection_is_terminal(vendor_api):
    propose(vendor_api)
    duplicate = propose(vendor_api)
    result = decide(vendor_api, duplicate["case_id"], "REJECT")
    assert result["executed"] and result["vendor_status"] == "REJECTED"
    assert activate(vendor_api, vendor_path(duplicate), expected=409)["decision"] == "REJECT"


def test_corrected_evidence_clears_failed_verification(vendor_api):
    path = vendor_path(propose(vendor_api))
    verify(vendor_api, path, ("IDENTITY", "REGISTRATION"))
    attest(vendor_api, path, submit(vendor_api, path, "BANK"), result="FAILED")
    assert activate(vendor_api, path)["decision"] == "REJECT"
    corrected = submit(vendor_api, path, "BANK")
    assert activate(vendor_api, path)["decision"] == "HOLD"
    attest(vendor_api, path, corrected, bank_ref="bank_" + "d" * 32)
    assert activate(vendor_api, path)["vendor_status"] == "ACTIVE"


def test_material_profile_change_invalidates_verification(vendor_api):
    path = vendor_path(propose(vendor_api))
    verify(vendor_api, path)
    assert call(vendor_api, "POST", f"{path}/verification")["vendor_status"] == "VERIFIED"
    changed = call(vendor_api, "PUT", path, body=SUPPLIER | {"address": "16 Lotus Road, Pune 411001"})
    assert changed["vendor_status"] == "PENDING_VERIFICATION"
    snapshot = call(vendor_api, "GET", path)
    assert snapshot["verification_version"] == 2
    assert activate(vendor_api, path)["missing_controls"] == [
        "identity_verified", "registration_verified", "bank_verified",
    ]


def test_idempotent_creation_and_activation_replay(vendor_api):
    created = propose(vendor_api, key="create-retry")
    assert propose(vendor_api, key="create-retry") == created
    call(vendor_api, "POST", VENDORS, body=SUPPLIER | {"address": "Changed"},
         key="create-retry", expected=409)
    path = vendor_path(created)
    verify(vendor_api, path)
    activated = activate(vendor_api, path, key="activate-retry")
    assert activate(vendor_api, path, key="activate-retry") == activated
    with vendor_api[2]() as session:
        assert session.scalar(text("SELECT count(*) FROM vendors")) == 1
        assert session.scalar(text("SELECT count(*) FROM audit_events WHERE action = 'VENDOR_ACTIVATE'")) == 1


def test_concurrent_requests_only_execute_activation_once(vendor_api):
    path = vendor_path(propose(vendor_api))
    verify(vendor_api, path)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: activate(vendor_api, path), range(2)))
    assert [result["executed"] for result in results].count(True) == 1
    assert {result["vendor_status"] for result in results} == {"ACTIVE"}


@pytest.mark.parametrize("configuration", [None, "{}"])
def test_missing_or_invalid_policy_fails_closed_and_is_audited(vendor_api, configuration):
    path = vendor_path(propose(vendor_api))
    verify(vendor_api, path)
    _, _, sessions = vendor_api
    with sessions.begin() as session:
        if configuration is None:
            session.execute(text("UPDATE policy_versions SET status = 'retired', retired_at = clock_timestamp() "
                                 "WHERE policy_type = 'vendor'"))
        else:
            session.execute(text("UPDATE policy_versions SET configuration = '{}' "
                                 "WHERE policy_type = 'vendor'"))
    unavailable = activate(vendor_api, path, expected=503)
    assert unavailable["decision"] == "HOLD" and not unavailable["executed"]
    assert call(vendor_api, "GET", path)["status"] == "PENDING_VERIFICATION"
    with sessions() as session:
        assert session.scalar(text("SELECT count(*) FROM audit_events WHERE trace_id = :trace"),
                              {"trace": unavailable["trace_id"]}) == 1


def test_outbox_failure_rolls_back_vendor_and_audit_state(vendor_api):
    path = vendor_path(propose(vendor_api))
    verify(vendor_api, path)
    _, _, sessions = vendor_api
    with sessions.begin() as session:
        session.execute(text(
            "ALTER TABLE outbox_events ADD CONSTRAINT reject_new_vendor_events CHECK (false) NOT VALID"
        ))
    assert activate(vendor_api, path, expected=503) == {"detail": "Database operation failed"}
    assert call(vendor_api, "GET", path)["status"] == "PENDING_VERIFICATION"
    with sessions() as session:
        assert session.scalar(text("SELECT count(*) FROM audit_events WHERE action = 'VENDOR_ACTIVATE'")) == 0


def test_vendor_agent_returns_gateway_hold_and_current_state(vendor_api):
    from agents.vendor import VendorAgent

    client, tokens, _ = vendor_api
    agent = VendorAgent(client, str(client.base_url), "apex-manufacturing", tokens[AGENT])
    proposal = SUPPLIER | {"legal_name": "  Orchid   Toolworks Private Limited  "}
    result = agent.onboard(proposal, {"IDENTITY": "evidence_test_identity"}, request_id="agent-intake")
    assert result.gateway.decision == "HOLD"
    assert result.vendor.status == "PENDING_VERIFICATION"
    assert result.vendor.legal_name == SUPPLIER["legal_name"]
    assert agent.onboard(proposal, {"IDENTITY": "evidence_test_identity"},
                         request_id="agent-intake") == result


def test_demo_runs_all_five_scenarios_through_the_gateway(vendor_api):
    from scripts.demo_vendors import run_demo

    client, tokens, _ = vendor_api
    results = run_demo(client, str(client.base_url), tokens[AGENT], tokens[VERIFIER])
    assert {name: result.decision for name, result in results.items()} == {
        "A": "ALLOW", "B": "HOLD", "C": "REQUIRES_REVIEW", "D": "REJECT", "E": "ALLOW",
    }
    assert results["C"].case_id
    assert results["E"].vendor_id == results["B"].vendor_id
    assert run_demo(client, str(client.base_url), tokens[AGENT], tokens[VERIFIER])["E"] == results["E"]


def test_review_can_request_additional_evidence(vendor_api):
    propose(vendor_api)
    duplicate = propose(vendor_api)
    result = decide(vendor_api, duplicate["case_id"], "REQUEST_EVIDENCE")
    assert result["executed"] and result["decision"] == "HOLD"
    assert activate(vendor_api, vendor_path(duplicate))["decision"] == "HOLD"
    updated = submit(vendor_api, vendor_path(duplicate), "IDENTITY")
    assert updated["case_id"] != duplicate["case_id"] and updated["decision"] == "REQUIRES_REVIEW"


def test_vendor_policy_can_require_reviewer_clearance_without_duplicates(vendor_api):
    versions = f"{TENANT}/policies/vendor/versions"
    draft = call(vendor_api, "POST", versions, actor=ADMIN, body={
        "configuration": {"mandatory_controls": ["identity_verified", "reviewer_clearance"]},
    }, expected=201)
    call(vendor_api, "POST", f"{versions}/{draft['version']}/activate", actor=ADMIN)
    proposed = propose(vendor_api)
    assert proposed["decision"] == "REQUIRES_REVIEW" and proposed["matches"] == []
    path = vendor_path(proposed)
    verify(vendor_api, path, ("IDENTITY",))
    pending = activate(vendor_api, path)
    assert decide(vendor_api, pending["case_id"], "APPROVE")["vendor_status"] == "VERIFIED"
    assert activate(vendor_api, path)["vendor_status"] == "ACTIVE"


def test_dual_role_verifier_cannot_clear_own_evidence(vendor_api):
    with vendor_api[2].begin() as session:
        session.execute(text(
            "INSERT INTO user_roles (tenant_id, user_id, role_name) "
            "VALUES ('apex-manufacturing', 'finance-manager', 'VENDOR_REVIEWER')"
        ))
    propose(vendor_api)
    path = vendor_path(propose(vendor_api, SUPPLIER | {"gstin": None, "registration_number": "OTHER"}))
    verify(vendor_api, path)
    pending = activate(vendor_api, path)
    decide(vendor_api, pending["case_id"], "APPROVE", actor=VERIFIER, expected=403)
    assert decide(vendor_api, pending["case_id"], "APPROVE")["vendor_status"] == "VERIFIED"


def test_active_identity_is_reserved_even_after_duplicate_review(vendor_api):
    first = vendor_path(propose(vendor_api))
    verify(vendor_api, first)
    assert activate(vendor_api, first)["vendor_status"] == "ACTIVE"
    second = vendor_path(propose(vendor_api, SUPPLIER | {"registration_number": "ALT-001"}))
    verify(vendor_api, second)
    pending = activate(vendor_api, second)
    assert pending["decision"] == "REQUIRES_REVIEW"
    assert decide(vendor_api, pending["case_id"], "APPROVE")["decision"] == "REJECT"
    assert activate(vendor_api, second)["vendor_status"] == "PENDING_VERIFICATION"
    assert len(call(vendor_api, "GET", f"{VENDORS}?status=ACTIVE")) == 1


def test_evidence_update_rejects_stale_attestation(vendor_api):
    path = vendor_path(propose(vendor_api))
    old = submit(vendor_api, path, "BANK")
    new = submit(vendor_api, path, "BANK")
    attest(vendor_api, path, old, bank_ref="bank_" + "e" * 32, expected=404)
    metadata = call(vendor_api, "GET", f"{path}/evidence", actor=VERIFIER)
    assert {row["evidence_id"] for row in metadata if row["superseded_at"] is None} == set(new["evidence_ids"])
    assert all(row["verification_status"] == "PENDING" for row in metadata)
