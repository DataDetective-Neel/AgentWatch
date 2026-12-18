from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from typing import Annotated
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from backend.app.schemas.analytics import CanonicalEvent, RuleId, Severity
from backend.app.schemas.dashboard import AgentKind

Window = Annotated[timedelta, Field(gt=timedelta(0))]
Repeated = Annotated[int, Field(ge=2)]
Threshold = Annotated[int, Field(ge=0, le=100)]


class RiskRuleConfig(BaseSettings):
    model_config = SettingsConfigDict(frozen=True, env_prefix="ANALYTICS_RISK_", env_file=".env",
                                      env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True)

    r1_window: Window = timedelta(days=3)
    r2_window: Window = timedelta(days=7)
    r3_window: Window = timedelta(days=30)
    r4_window: Window = timedelta(days=1)
    r5_window: Window = timedelta(days=14)
    r6_window: Window = timedelta(days=30)
    r3_min_invoices: Repeated = 3
    r4_min_attempts: Repeated = 2
    r5_min_approvals: Repeated = 5
    r5_min_invoices: Repeated = 4
    r5_min_vendors: Repeated = 2
    r5_min_percent: Annotated[int, Field(ge=51, le=99)] = 80
    medium_threshold: Threshold = 45
    high_threshold: Threshold = 65
    critical_threshold: Threshold = 85

    @model_validator(mode="after")
    def ordered_thresholds(self):
        if self.medium_threshold >= self.high_threshold or self.high_threshold >= self.critical_threshold:
            raise ValueError("Risk severity thresholds must be in ascending order")
        return self

    @property
    def max_window(self) -> timedelta:
        return max(self.r1_window, self.r2_window, self.r3_window, self.r4_window, self.r5_window, self.r6_window)


class RiskCandidate(BaseModel):
    finding_id: UUID
    tenant_id: str
    rule_id: RuleId
    rule_name: str
    rule_version: int
    severity: Severity
    risk_score: Threshold
    score_components: dict[str, int]
    vendor_id: UUID | None = None
    invoice_id: UUID | None = None
    payment_id: UUID | None = None
    contributing_event_ids: list[UUID]
    contributing_agents: list[AgentKind]
    anchor_event_id: UUID
    event_timestamp: datetime
    explanation: str
    reviewer_guidance: str
    financial_exposure_minor: int | None = None
    currency: str | None = None


RULE_VERSION = 1
RULES = {
    "R1": ("Bank change followed by payment", 55, "Check the independent bank attestation and the payment's beneficiary binding."),
    "R2": ("Rapid new-vendor activity", 45, "Review onboarding evidence, the purchase order, goods receipt, and payment approvals."),
    "R3": ("Repeated invoice holds", 40, "Compare hold and dispute reasons across invoices and check whether remediation is pending."),
    "R4": ("Repeated payment attempts", 45, "Review idempotency, prior execution outcomes, and any reconciliation required before retrying."),
    "R5": ("Approval concentration", 45, "Review the eligible reviewer roster and workload for this role, then sample independent approval evidence."),
    "R6": ("Unresolved vendor identity concern", 55, "Review the open vendor case and independently confirm supplier identifiers and financial activity."),
}
INVOICE_ACTIVITY = {"INVOICE_RECEIVED", "INVOICE_VALIDATED", "INVOICE_HELD", "INVOICE_DISPUTED"}
PAYMENT_ACTIVITY = {
    "PAYMENT_PROPOSED", "PAYMENT_APPROVAL_REQUESTED", "PAYMENT_APPROVED", "PAYMENT_SCHEDULED",
    "PAYMENT_EXECUTION_STARTED", "PAYMENT_PAID", "PAYMENT_RECONCILIATION_REQUIRED",
}


def _event_order(event: CanonicalEvent):
    return event.event_timestamp, event.event_id


def _candidate(
    config: RiskRuleConfig, rule: RuleId, subject: str, anchor: CanonicalEvent, evidence: Sequence[CanonicalEvent],
    explanation: str, *, vendor_id: UUID | None = None, invoice_id: UUID | None = None,
    payment_id: UUID | None = None, repeated: int = 1, exposure: CanonicalEvent | None = None,
) -> RiskCandidate:
    name, base, guidance = RULES[rule]
    timeline = sorted({event.event_id: event for event in evidence}.values(), key=_event_order)
    agents = list(dict.fromkeys(event.agent_kind for event in timeline if event.agent_kind is not None))
    amount = currency = None
    if exposure is not None and exposure.metadata.currency is not None:
        amount = exposure.metadata.amount_minor
        if amount is not None:
            currency = exposure.metadata.currency
    window = getattr(config, f"{rule.lower()}_window")
    span = timeline[-1].event_timestamp - timeline[0].event_timestamp
    # Financial bands are in INR minor units. Other currencies retain their exposure without a conversion.
    exposure_points = 0
    if currency == "INR" and amount is not None:
        exposure_points = 12 if amount >= 50_000_000 else 6 if amount >= 5_000_000 else 0
    components = {
        "rule_severity": base,
        "recency": 10 if span <= window / 4 else 5 if span <= window / 2 else 0,
        "repetition": min(12, 4 * (repeated - 1)),
        "financial_exposure": exposure_points,
        "related_agents": 5 * max(0, len(agents) - 1),
        "evidence_quality": 5 if any(event.evidence_refs for event in timeline) else 0,
    }
    score = sum(components.values())
    severity: Severity = "LOW"
    for threshold, label in ((config.critical_threshold, "CRITICAL"), (config.high_threshold, "HIGH"),
                             (config.medium_threshold, "MEDIUM")):
        if score >= threshold:
            severity = label
            break
    return RiskCandidate(
        finding_id=uuid5(NAMESPACE_URL, f"agentwatch/{anchor.tenant_id}/{rule}/{RULE_VERSION}/{subject}"),
        tenant_id=anchor.tenant_id, rule_id=rule, rule_name=name, rule_version=RULE_VERSION, severity=severity,
        risk_score=score, score_components=components, vendor_id=vendor_id, invoice_id=invoice_id, payment_id=payment_id,
        contributing_event_ids=[event.event_id for event in timeline], contributing_agents=agents,
        anchor_event_id=anchor.event_id, event_timestamp=anchor.event_timestamp, explanation=explanation,
        reviewer_guidance=guidance, financial_exposure_minor=amount, currency=currency,
    )


def _with_relationships(events: Sequence[CanonicalEvent]) -> Iterable[CanonicalEvent]:
    invoices_by_payment: dict[UUID, set[UUID]] = defaultdict(set)
    invoices_by_operation: dict[UUID, set[UUID]] = defaultdict(set)
    vendors_by_invoice: dict[UUID, set[UUID]] = defaultdict(set)
    invoices_by_context: dict[tuple[str, UUID], set[UUID]] = defaultdict(set)
    for event in events:
        if event.invoice_id is None:
            continue
        if event.payment_id is not None:
            invoices_by_payment[event.payment_id].add(event.invoice_id)
        if event.metadata.operation_key is not None:
            invoices_by_operation[event.metadata.operation_key].add(event.invoice_id)
        if event.vendor_id is not None:
            vendors_by_invoice[event.invoice_id].add(event.vendor_id)
        if event.correlation_id is not None and event.correlation_id in (event.invoice_id, event.payment_id):
            invoices_by_context[event.trace_id, event.correlation_id].add(event.invoice_id)

    for event in events:
        invoice = event.invoice_id
        linked_invoices = (invoices_by_payment.get(event.payment_id, set())
                           | invoices_by_operation.get(event.metadata.operation_key, set()))
        if not linked_invoices:
            linked_invoices = invoices_by_context.get((event.trace_id, event.correlation_id), set())
        if len(linked_invoices) == 1 and invoice is None:
            invoice = next(iter(linked_invoices))
        linked_vendors = vendors_by_invoice.get(invoice, set())
        if len(linked_invoices) > 1 or len(linked_vendors) > 1:
            continue
        vendor = event.vendor_id
        if linked_vendors:
            bound_vendor = next(iter(linked_vendors))
            if vendor is not None and vendor != bound_vendor:
                continue
            vendor = bound_vendor
        if vendor == event.vendor_id and invoice == event.invoice_id:
            yield event
        else:
            yield event.model_copy(update={"vendor_id": vendor, "invoice_id": invoice})


def _recent(events: list[CanonicalEvent], anchor: CanonicalEvent, window: timedelta):
    start = anchor.event_timestamp - window
    for event in reversed(events):
        if event.event_timestamp < start:
            break
        yield event


def _prior(events: list[CanonicalEvent], anchor: CanonicalEvent, window: timedelta):
    return next((event for event in _recent(events, anchor, window)
                 if event.event_timestamp < anchor.event_timestamp), None)


def _approval(event: CanonicalEvent):
    return (event.event_type == "PAYMENT_APPROVED" and event.executed is True and event.actor_type == "HUMAN"
            and event.actor_id is not None and event.payment_id is not None
            and event.metadata.approval_decision == "APPROVE" and event.metadata.reviewer_role is not None)


def _execution_claim(event: CanonicalEvent) -> bool:
    return event.event_type == "PAYMENT_EXECUTION_STARTED" and event.executed is True


def _tenant_findings(events: Sequence[CanonicalEvent], config: RiskRuleConfig):
    # An identifier conflicting with another canonical relationship cannot be used as a join key.
    events = list(_with_relationships(events))
    changes = defaultdict(list)
    activations = {}
    established_vendors = set()
    received = defaultdict(list)
    holds = defaultdict(list)
    attempts = defaultdict(list)
    proposals_seen = set()
    execution_ids = {event.metadata.attempt_id for event in events if _execution_claim(event)}
    approvals = defaultdict(list)
    approval_keys = set()
    open_concerns = defaultdict(dict)
    resolution_times = {(event.vendor_id, event.metadata.case_id): event.event_timestamp for event in reversed(events)
                        if event.event_type == "VENDOR_REVIEW_RESOLVED" and event.executed is True}

    for event in events:
        kind, vendor, invoice, payment = event.event_type, event.vendor_id, event.invoice_id, event.payment_id
        metadata = event.metadata
        executed = event.executed is True
        if kind == "VENDOR_BANK_CHANGED" and executed and vendor is not None:
            changes[vendor].append(event)
            established_vendors.add(vendor)
        if kind == "VENDOR_SUSPENDED" and executed and vendor is not None:
            established_vendors.add(vendor)
        if kind == "VENDOR_ACTIVATED" and executed and vendor is not None:
            if vendor not in established_vendors and metadata.first_vendor_activation is not False:
                activations[vendor] = event
            established_vendors.add(vendor)
        if kind == "INVOICE_RECEIVED" and executed and invoice is not None:
            received[invoice].append(event)

        if kind == "PAYMENT_PROPOSED" and vendor is not None and (invoice is not None or payment is not None):
            subject = str(payment or invoice)
            change = _prior(changes[vendor], event, config.r1_window)
            if change is not None:
                yield _candidate(config, "R1", subject, event, [change, event],
                                 "A payment proposal followed a beneficiary bank change initiated for an active vendor.",
                                 vendor_id=vendor, invoice_id=invoice, payment_id=payment, exposure=event)
            activation = activations.get(vendor)
            receipt = _prior(received[invoice], event, config.r2_window)
            if (activation is not None and receipt is not None and activation.event_timestamp < receipt.event_timestamp
                    and event.event_timestamp - activation.event_timestamp <= config.r2_window):
                yield _candidate(config, "R2", subject, event, [activation, receipt, event],
                                 "A vendor's first activation, invoice receipt, and proposal for that invoice occurred within the short activity window.",
                                 vendor_id=vendor, invoice_id=invoice, payment_id=payment, exposure=event)

        if kind in {"INVOICE_HELD", "INVOICE_DISPUTED"} and executed and vendor is not None and invoice is not None:
            history = holds[vendor]
            previous = {hold.invoice_id: hold for hold in _recent(history, event, config.r3_window)}
            history.append(event)
            if invoice not in previous and len(previous) + 1 >= config.r3_min_invoices:
                evidence = [*previous.values(), event]
                yield _candidate(config, "R3", f"{vendor}/{invoice}", event, evidence,
                                 f"{len(evidence)} distinct invoices for the vendor were held or disputed within the review window.",
                                 vendor_id=vendor, repeated=len(evidence))

        operation = metadata.operation_key or payment
        attempt_subject = ("invoice", invoice) if invoice is not None else ("operation", operation)
        phase = None
        if kind == "PAYMENT_PROPOSED" and (not executed or payment is None or payment not in proposals_seen):
            phase = "proposal"
            if executed and payment is not None:
                proposals_seen.add(payment)
        elif _execution_claim(event):
            phase = "execution attempt"
        elif (event.action == "PAYMENT_SIMULATE" and executed and metadata.attempt_id is not None
              and metadata.attempt_id not in execution_ids
              and (kind in {"PAYMENT_PAID", "PAYMENT_RECONCILIATION_REQUIRED"} or event.outcome == "FAILED")):
            phase = "execution attempt"
            execution_ids.add(metadata.attempt_id)
        if attempt_subject[1] is not None and phase is not None:
            history = attempts[attempt_subject, phase]
            evidence = [*_recent(history, event, config.r4_window), event]
            history.append(event)
            if len(evidence) >= config.r4_min_attempts:
                payments = {item.payment_id for item in evidence if item.payment_id is not None}
                yield _candidate(config, "R4", f"{attempt_subject[0]}/{attempt_subject[1]}", event, evidence,
                                 f"{len(evidence)} payment {phase}s targeted the same {attempt_subject[0]} within the review window.",
                                 vendor_id=vendor, invoice_id=invoice,
                                 payment_id=next(iter(payments)) if len(payments) == 1 else None,
                                 repeated=len(evidence), exposure=event if len(payments) <= 1 else None)

        if _approval(event):
            key = (payment, metadata.payment_version, event.actor_id)
            if key not in approval_keys:
                approval_keys.add(key)
                role = metadata.reviewer_role
                history = approvals[role]
                evidence = [*_recent(history, event, config.r5_window), event]
                history.append(event)
                match = _concentrated_reviewer(evidence, config)
                if match is not None:
                    reviewer, count = match
                    yield _candidate(config, "R5", f"{role}/{reviewer}/{event.event_timestamp.date()}", event, evidence,
                                     f"One {role} reviewer recorded {count} of {len(evidence)} approvals within the review window, "
                                     "across multiple invoices and vendors.", repeated=count)

        if (kind == "VENDOR_IDENTITY_CONCERN" and vendor is not None and metadata.case_id is not None
                and metadata.duplicate_count and metadata.duplicate_count > 0):
            open_concerns[vendor][metadata.case_id] = event
        financial = kind in INVOICE_ACTIVITY or kind in PAYMENT_ACTIVITY
        if financial and vendor is not None and (invoice is not None or payment is not None) and (executed or kind == "PAYMENT_PROPOSED"):
            for case, concern in open_concerns[vendor].items():
                resolved = resolution_times.get((vendor, case))
                if resolved is not None and resolved <= event.event_timestamp:
                    continue
                gap = event.event_timestamp - concern.event_timestamp
                if timedelta(0) < gap <= config.r6_window:
                    yield _candidate(config, "R6", f"{vendor}/{case}", event, [concern, event],
                                     "Invoice or payment activity occurred while a vendor duplicate or identity review was unresolved.",
                                     vendor_id=vendor, invoice_id=invoice, payment_id=payment, exposure=event)


def _concentrated_reviewer(evidence: list[CanonicalEvent], config: RiskRuleConfig):
    if len(evidence) < config.r5_min_approvals:
        return None
    counts = Counter(event.actor_id for event in evidence)
    if len(counts) < 2:  # A peer in the same role establishes that another reviewer has handled this work.
        return None
    reviewer, count = counts.most_common(1)[0]
    if count * 100 < len(evidence) * config.r5_min_percent:
        return None
    related = [event for event in evidence if event.actor_id == reviewer]
    if (len({event.invoice_id for event in related if event.invoice_id is not None}) < config.r5_min_invoices
            or len({event.vendor_id for event in related if event.vendor_id is not None}) < config.r5_min_vendors):
        return None
    return reviewer, count


def detect_findings(events: Iterable[CanonicalEvent], config: RiskRuleConfig | None = None) -> list[RiskCandidate]:
    """Evaluate inclusive lookback windows using canonical UTC event time and tenant-scoped evidence."""
    config = config or RiskRuleConfig()
    by_tenant: dict[str, dict[UUID, CanonicalEvent]] = defaultdict(dict)
    conflicting_ids: set[tuple[str, UUID]] = set()
    for event in events:
        original = by_tenant[event.tenant_id].setdefault(event.event_id, event)
        if original != event:
            conflicting_ids.add((event.tenant_id, event.event_id))
    for tenant, event_id in conflicting_ids:
        del by_tenant[tenant][event_id]
    findings = {}
    for tenant in sorted(by_tenant):
        ordered = sorted(by_tenant[tenant].values(), key=_event_order)
        for finding in _tenant_findings(ordered, config):
            findings.setdefault(finding.finding_id, finding)
    return list(findings.values())
