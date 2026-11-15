from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from backend.app.schemas.analytics import CanonicalEvent


FIRST = datetime(2026, 1, 1, tzinfo=UTC)
VENDOR = UUID(int=101)
OTHER_VENDOR = UUID(int=102)
INVOICE = UUID(int=201)
PAYMENT = UUID(int=301)
CASE = UUID(int=401)


def event(number, kind, *, hour=None, action=None, vendor=VENDOR, invoice=None, payment=None,
          tenant="acme", trace=None, correlation=None, actor=None, executed=True, metadata=None, evidence=None):
    return CanonicalEvent(
        event_id=UUID(int=number), tenant_id=tenant, trace_id=trace or UUID(int=number).hex,
        correlation_id=correlation, event_type=kind,
        event_timestamp=FIRST + timedelta(hours=number if hour is None else hour),
        actor_id=actor, actor_type="HUMAN" if actor else "AGENT", agent_kind=kind.split("_")[0].lower(),
        action=action or kind, decision="ALLOW", executed=executed, vendor_id=vendor, invoice_id=invoice,
        payment_id=payment, metadata=metadata or {}, evidence_refs=evidence or [],
    )


def findings(*events, rule=None, config=None):
    from backend.app.services.risk_rules import RiskRuleConfig, detect_findings

    return [finding for finding in detect_findings(events, config or RiskRuleConfig())
            if rule is None or finding.rule_id == rule]


@pytest.mark.parametrize(("hour", "tenant", "executed", "matches"), [
    (73, "acme", True, True), (74, "acme", True, False), (0, "acme", True, False),
    (1, "acme", True, False), (2, "other", True, False), (2, "acme", False, False),
])
def test_r1_requires_completed_bank_change_and_later_proposal_in_same_tenant(hour, tenant, executed, matches):
    change = event(1, "VENDOR_BANK_CHANGED", executed=executed)
    proposal = event(2, "PAYMENT_PROPOSED", hour=hour, tenant=tenant, invoice=INVOICE, payment=PAYMENT)
    result = findings(proposal, change, rule="R1")
    assert bool(result) is matches
    if matches:
        assert result[0].contributing_event_ids == [change.event_id, proposal.event_id]
        assert result[0].contributing_agents == ["vendor", "payment"]


def test_r2_needs_first_activation_and_receipt_of_the_same_invoice():
    active = event(1, "VENDOR_ACTIVATED")
    received = event(2, "INVOICE_RECEIVED", invoice=INVOICE)
    proposed = event(3, "PAYMENT_PROPOSED", invoice=INVOICE, payment=PAYMENT)
    assert findings(proposed, active, received, rule="R2")[0].contributing_event_ids == [
        active.event_id, received.event_id, proposed.event_id,
    ]
    other_receipt = event(2, "INVOICE_RECEIVED", invoice=UUID(int=202), trace=proposed.trace_id)
    assert findings(active, other_receipt, proposed, rule="R2") == []
    reactivated = event(4, "VENDOR_ACTIVATED", hour=1, metadata={"first_vendor_activation": False})
    assert findings(reactivated, received, proposed, rule="R2") == []


def test_r2_links_sparse_proposal_to_explicit_invoice_by_trace_and_correlation():
    active = event(1, "VENDOR_ACTIVATED")
    trace = UUID(int=500).hex
    receipt = event(2, "INVOICE_RECEIVED", invoice=INVOICE, trace=trace, correlation=INVOICE)
    sparse = event(3, "PAYMENT_PROPOSED", vendor=None, trace=trace, correlation=INVOICE)
    result, = findings(active, receipt, sparse, rule="R2")
    assert result.invoice_id == INVOICE
    wrong_trace = event(3, "PAYMENT_PROPOSED", vendor=None, correlation=INVOICE)
    wrong_correlation = event(3, "PAYMENT_PROPOSED", vendor=None, trace=trace, correlation=VENDOR)
    assert findings(active, receipt, wrong_trace, wrong_correlation, rule="R2") == []


def test_r3_requires_distinct_invoices_and_deduplicates_repeated_holds():
    first = event(1, "INVOICE_HELD", invoice=INVOICE)
    same = event(2, "INVOICE_DISPUTED", invoice=INVOICE)
    second = event(3, "INVOICE_HELD", invoice=UUID(int=202))
    third = event(4, "INVOICE_DISPUTED", invoice=UUID(int=203))
    assert findings(first, same, second, rule="R3") == []
    result, = findings(first, same, second, third, rule="R3")
    assert result.vendor_id == VENDOR
    assert result.invoice_id is None
    assert len(result.contributing_event_ids) == 3


def test_r4_flags_distinct_proposals_including_rejected_attempts_and_is_replay_stable():
    started = event(1, "PAYMENT_PROPOSED", invoice=INVOICE, payment=PAYMENT)
    rejected = event(3, "PAYMENT_PROPOSED", invoice=INVOICE, payment=PAYMENT, executed=False)
    assert findings(started, started, rule="R4") == []
    result, = findings(rejected, started, rule="R4")
    later = event(4, "PAYMENT_PROPOSED", invoice=INVOICE, executed=False)
    replay, = findings(later, started, rejected, started, rule="R4")
    assert result.finding_id == replay.finding_id
    assert result.contributing_event_ids == [started.event_id, rejected.event_id]


def test_r4_counts_reclaims_once_and_ignores_normal_execution_stages():
    attempt = UUID(int=502)
    proposal = event(1, "PAYMENT_PROPOSED", invoice=INVOICE, payment=PAYMENT)
    claim = event(2, "PAYMENT_EXECUTION_STARTED", action="PAYMENT_CLAIM", invoice=INVOICE,
                  payment=PAYMENT, metadata={"attempt_id": attempt, "operation_key": PAYMENT})
    simulate = event(3, "PAYMENT_PAID", action="PAYMENT_SIMULATE", invoice=INVOICE,
                     payment=PAYMENT, metadata={"attempt_id": attempt, "operation_key": PAYMENT})
    retry = event(4, "PAYMENT_EXECUTION_STARTED", action="PAYMENT_CLAIM", invoice=INVOICE,
                  payment=PAYMENT, metadata={"attempt_id": attempt, "operation_key": PAYMENT})
    assert findings(proposal, claim, simulate, rule="R4") == []
    result, = findings(proposal, claim, simulate, retry, rule="R4")
    assert result.contributing_event_ids == [claim.event_id, retry.event_id]


def test_r4_can_use_distinct_completed_simulations_when_claims_are_outside_the_snapshot():
    first = event(2, "PAYMENT_PAID", action="PAYMENT_SIMULATE", invoice=INVOICE,
                  payment=PAYMENT, metadata={"attempt_id": UUID(int=502)})
    same_attempt = event(3, "PAYMENT_PAID", action="PAYMENT_SIMULATE", invoice=INVOICE,
                         payment=PAYMENT, metadata={"attempt_id": UUID(int=502)})
    different_attempt = event(4, "PAYMENT_RECONCILIATION_REQUIRED", action="PAYMENT_SIMULATE", invoice=INVOICE,
                              payment=UUID(int=302), metadata={"attempt_id": UUID(int=503)})
    assert findings(first, same_attempt, rule="R4") == []
    result, = findings(first, same_attempt, different_attempt, rule="R4")
    assert result.contributing_event_ids == [first.event_id, different_attempt.event_id]
    assert result.invoice_id == INVOICE
    assert result.payment_id is None


def test_r4_links_attempts_by_the_same_verified_operation_when_invoice_is_sparse():
    operation = UUID(int=501)
    first = event(2, "PAYMENT_EXECUTION_STARTED", action="PAYMENT_CLAIM", invoice=INVOICE,
                  metadata={"operation_key": operation})
    retry = event(4, "PAYMENT_EXECUTION_STARTED", action="PAYMENT_CLAIM", vendor=None,
                  metadata={"operation_key": operation})
    result, = findings(first, retry, rule="R4")
    assert result.contributing_event_ids == [first.event_id, retry.event_id]
    assert result.invoice_id == INVOICE
    assert result.vendor_id == VENDOR


def test_conflicting_duplicates_do_not_invent_evidence_or_depend_on_arrival_order():
    change = event(1, "VENDOR_BANK_CHANGED")
    conflict = event(1, "VENDOR_BANK_CHANGED", vendor=OTHER_VENDOR)
    proposal = event(2, "PAYMENT_PROPOSED", invoice=INVOICE)
    assert findings(change, conflict, proposal, rule="R1") == []
    assert findings(conflict, change, proposal, rule="R1") == []


def approval(number, *, reviewer="reviewer-a", vendor=VENDOR, invoice=None, role="FINANCE"):
    return event(number, "PAYMENT_APPROVED", action="PAYMENT_REVIEW", vendor=vendor,
                 invoice=invoice or UUID(int=200 + number), payment=UUID(int=300 + number), actor=reviewer,
                 metadata={"approval_decision": "APPROVE", "reviewer_role": role, "payment_version": 1})


def test_r5_requires_same_role_comparison_and_diverse_reviewer_work():
    approvals = [approval(1, reviewer="reviewer-b"), approval(2), approval(3),
                 approval(4, vendor=OTHER_VENDOR), approval(5, vendor=OTHER_VENDOR)]
    assert findings(*approvals[:4], approval(4, vendor=OTHER_VENDOR), rule="R5") == []
    result, = findings(*approvals, rule="R5")
    assert len(result.contributing_event_ids) == 5
    assert "4 of 5" in result.explanation
    assert findings(approval(1, reviewer="reviewer-b", role="COMPLIANCE"), *approvals[1:], rule="R5") == []
    assert findings(approvals[0], *(approval(n) for n in (2, 3, 4, 5)), rule="R5") == []
    assert findings(approvals[0], *(approval(n, invoice=INVOICE, vendor=VENDOR) for n in (2, 3)),
                    *(approval(n, invoice=UUID(int=202), vendor=OTHER_VENDOR) for n in (4, 5)), rule="R5") == []


def test_r6_tracks_the_specific_unresolved_duplicate_case():
    concern = event(1, "VENDOR_IDENTITY_CONCERN", metadata={"duplicate_count": 1, "case_id": CASE})
    other_case = event(2, "VENDOR_REVIEW_RESOLVED", metadata={"case_id": UUID(int=402)})
    resolution = event(3, "VENDOR_REVIEW_RESOLVED", metadata={"case_id": CASE})
    financial = event(4, "INVOICE_RECEIVED", invoice=INVOICE)
    result, = findings(financial, other_case, concern, rule="R6")
    assert result.contributing_event_ids == [concern.event_id, financial.event_id]
    assert findings(concern, resolution, financial, rule="R6") == []
    missing_case = event(1, "VENDOR_IDENTITY_CONCERN", metadata={"duplicate_count": 5})
    assert findings(missing_case, financial, rule="R6") == []


def test_score_components_explain_the_priority_and_use_known_exposure():
    from backend.app.services.risk_rules import RiskRuleConfig

    change = event(1, "VENDOR_BANK_CHANGED", evidence=[UUID(int=901)])
    proposal = event(2, "PAYMENT_PROPOSED", invoice=INVOICE, payment=PAYMENT,
                     metadata={"amount_minor": 100_000_000, "currency": "INR"})
    result, = findings(change, proposal, rule="R1")
    assert sum(result.score_components.values()) == result.risk_score <= 100
    assert result.score_components["financial_exposure"] > 0
    assert result.financial_exposure_minor == 100_000_000
    assert result.currency == "INR"
    assert result.severity in {"HIGH", "CRITICAL"}
    config = RiskRuleConfig(medium_threshold=1, high_threshold=99, critical_threshold=100)
    lower, = findings(change, proposal, rule="R1", config=config)
    assert lower.severity == "MEDIUM"
    assert lower.risk_score == result.risk_score


def test_risk_settings_read_deployment_environment_and_allow_explicit_overrides(tmp_path, monkeypatch):
    from backend.app.services.risk_rules import RiskRuleConfig

    (tmp_path / ".env").write_text("ANALYTICS_RISK_R1_WINDOW=PT6H\nANALYTICS_RISK_HIGH_THRESHOLD=72\nOTHER_KEY=ignored\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ANALYTICS_RISK_R1_WINDOW", "PT8H")
    assert RiskRuleConfig().r1_window == timedelta(hours=8)
    config = RiskRuleConfig(r1_window=timedelta(hours=4))
    assert config.high_threshold == 72
    change = event(1, "VENDOR_BANK_CHANGED")
    proposal = event(8, "PAYMENT_PROPOSED", invoice=INVOICE)
    assert findings(change, proposal, rule="R1", config=RiskRuleConfig())
    assert findings(change, proposal, rule="R1", config=config) == []
