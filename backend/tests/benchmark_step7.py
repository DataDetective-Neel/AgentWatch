"""Run explicitly with pytest -q -s backend/tests/benchmark_step7.py."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from math import ceil
from os import cpu_count
from platform import platform, python_version
from time import perf_counter
from uuid import uuid4

from sqlalchemy import select, text

from backend.app.models.analytics import AnalyticsEventRecord
from backend.app.schemas.analytics import CanonicalEvent
from backend.app.services.analytics_delivery import delivery_metrics, poll_analytics
from backend.app.services.risk_rules import detect_findings
from scripts.demo_analytics import DEFAULT_START, DEMO_TENANT, seed_demo
from test_api import EVALUATE, PAYMENT
from test_invoices import ROOT, call, procurement, validate  # noqa: F401
from test_payments import ADMIN, AGENT, payments, prepare, propose_payment  # noqa: F401
from test_vendors import propose, vendor_path, verify

REQUESTS = 40
CLIENTS = 4


def report(name, samples, concurrency, elapsed, errors, **extra):
    ordered = sorted(samples)
    percentiles = [ordered[ceil(len(ordered) * p / 100) - 1] * 1000 for p in (50, 95, 99)]
    success = 100 * (1 - sum(errors.values()) / len(samples))
    print(f"{name} | {len(samples)} | {concurrency} | {success:.1f}% | "
          f"{percentiles[0]:.2f} | {percentiles[1]:.2f} | {percentiles[2]:.2f} | "
          f"{len(samples) / elapsed:.2f} | {100 - success:.1f}%")
    if extra:
        print(f"{name} details", extra)
    assert not errors, errors


def measure(name, action, inputs, *, concurrency=CLIENTS):
    def sample(value):
        started = perf_counter()
        try:
            assert action(value)
            error = None
        except Exception as exc:
            error = type(exc).__name__
        return perf_counter() - started, error

    start = perf_counter()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        results = list(pool.map(sample, inputs))
    elapsed = perf_counter() - start
    report(name, [seconds for seconds, _ in results], concurrency, elapsed,
           Counter(error for _, error in results if error is not None))


def test_benchmark_gateway_and_dashboard(payments):
    api, *_, po = payments
    with api[2]() as db:
        server = db.scalar(text("SHOW server_version"))
    print(f"Platform {platform()}, Python {python_version()}, PostgreSQL {server}, logical CPUs {cpu_count()}")
    print("Workload | Samples | Concurrency | Success | p50 ms | p95 ms | p99 ms | Samples/s | Error")

    pending_vendors = []
    for _ in range(REQUESTS):
        suffix = uuid4().hex
        vendor = propose(api, {
            "legal_name": f"Fictional supplier {suffix}",
            "registration_number": f"BENCH-{suffix}",
            "address": f"{uuid4().hex} Industrial Park",
        })
        path = vendor_path(vendor)
        verify(api, path)
        pending_vendors.append(path)

    invoice_ids = [prepare(
        (*payments[:-1], po | {"po_number": f"BENCH-PO-{index}"}), amount=85_000_000, validate_now=False,
        number=f"BENCH-INV-{index}",
    ) for index in range(REQUESTS)]

    measure("Gateway policy evaluation", lambda _: call(api, "POST", EVALUATE, PAYMENT, actor=AGENT)[
        "required_roles"] == ["FINANCE_MANAGER"], range(REQUESTS))
    measure("Vendor verification", lambda path: call(
        api, "POST", path + "/verification", actor="vendor-agent-01")["vendor_status"] == "VERIFIED", pending_vendors)
    measure("Invoice validation", lambda value: validate(api, value)["invoice_status"] == "VALIDATED", invoice_ids)
    measure("Payment proposal", lambda value: propose_payment(api, value)["status"] == "PENDING_APPROVAL", invoice_ids)
    measure("Dashboard summary", lambda _: bool(call(api, "GET", ROOT + "/dashboard/summary", actor=ADMIN)),
            range(REQUESTS))


def test_benchmark_outbox_and_risk_correlation(database):
    _, sessions = database
    with sessions.begin() as db:
        source_count = sum(seed_demo(db, seed=6 + month, start=DEFAULT_START + timedelta(days=31 * month))[1]
                           for month in range(3))

    batch_size = 25
    polls = []
    errors = Counter()
    for _ in range(ceil(source_count / batch_size) + 8):
        start = perf_counter()
        if not poll_analytics(sessions, batch_size=batch_size):
            errors["delivery_failed"] += 1
        polls.append(perf_counter() - start)
        with sessions() as db:
            metrics = delivery_metrics(db, DEMO_TENANT, "local")
        if not metrics["pending_outbox"]:
            break
    assert metrics["pending_outbox"] == metrics["dead_letter_events"] == 0
    with sessions() as db:
        events = [CanonicalEvent.model_validate(row) for row in db.scalars(select(AnalyticsEventRecord.payload))]
    assert len(events) >= source_count
    elapsed = sum(polls)
    report("Local outbox polling", polls, 1, elapsed, errors, source_events=source_count,
           projected_events=len(events), batch_size=batch_size, projected_events_per_second=round(len(events) / elapsed, 2))
    measure("Risk correlation", lambda _: {row.rule_id for row in detect_findings(events)}
            == {"R1", "R2", "R3", "R4", "R5", "R6"}, range(REQUESTS), concurrency=1)
