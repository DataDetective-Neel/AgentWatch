from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.app.schemas.analytics import CanonicalEvent
from backend.app.services.analytics_events import InvalidAnalyticsEvent, normalize_event
from backend.app.models import AuditEvent, OutboxEvent
from test_invoices import ROOT

TENANT = ROOT.rsplit('/', 1)[-1]


def source(action, result):
    event = AuditEvent(id=uuid4(), tenant_id=TENANT, action=action,
                       occurred_at=datetime.now(UTC), trace_id=uuid4().hex, outcome="ALLOW",
                       agent_id="vendor-agent-01", details={"result": result})
    payload = {"tenant_id": TENANT, "action": action, "event_id": str(event.id), **result}
    return event, OutboxEvent(event_id=event.id, tenant_id=TENANT, event_type=action,
                              occurred_at=event.occurred_at, payload=payload)


def test_projection_keeps_evidence_ids_and_filters_private_values(api):
    event, outbox = source("VENDOR_BANK_CHANGE", {
        "vendor_id": str(uuid4()), "vendor_status": "PENDING_VERIFICATION", "executed": True,
        "evidence_ids": [str(uuid4())], "reason": "private note",
        "account_ref_id": str(uuid4()), "evidence_refs": ["private document"], "secret": "private token",
    })
    with api[2]() as db:
        result = normalize_event(db, event, outbox)
    assert result.event_type == "VENDOR_BANK_CHANGED"
    assert str(result.event_id) == outbox.payload["event_id"]
    assert len(result.evidence_refs) == 1
    assert str(result.evidence_refs[0]) == outbox.payload["evidence_ids"][0]
    assert result.correlation_id == result.vendor_id
    assert "private" not in result.model_dump_json()
    assert "account_ref_id" not in result.model_dump_json()


def test_projection_rejects_mismatched_tenant_and_naive_schema(api):
    event, outbox = source("VENDOR_CREATE", {"executed": True})
    with api[2]() as db:
        outbox.payload["tenant_id"] = "another-tenant"
        with pytest.raises(InvalidAnalyticsEvent):
            normalize_event(db, event, outbox)
        outbox.payload["tenant_id"] = TENANT
        outbox.payload["schema_version"] = 2
        with pytest.raises(InvalidAnalyticsEvent):
            normalize_event(db, event, outbox)
        del outbox.payload["schema_version"]
        data = normalize_event(db, event, outbox).model_dump()
    with pytest.raises(ValidationError):
        CanonicalEvent.model_validate(data | {"event_timestamp": datetime.now()})
