import json
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID

import httpx2
import pytest

from backend.app.core.analytics_config import AnalyticsSettings, SnowflakeConfigurationError
from backend.app.models.analytics import AnalyticsEventRecord
from backend.app.services import snowflake
from backend.app.services.snowflake import SnowflakeDeliveryError, SnowflakeSink

FAKE_TOKEN = "mock-token-for-unit-tests"
HANDLE = "1c18fa58-d534-434d-a893-32d36180cab5"
SUCCESS = {"code": "090001", "sqlState": "00000", "statementHandle": HANDLE}


@pytest.fixture
def settings(monkeypatch):
    for key, value in {
        "ANALYTICS_MODE": "snowflake",
        "SNOWFLAKE_ACCOUNT": "sample-test",
        "SNOWFLAKE_USER": "service",
        "SNOWFLAKE_AUTH_METHOD": "pat",
        "SNOWFLAKE_WAREHOUSE": "warehouse",
        "SNOWFLAKE_DATABASE": "database",
        "SNOWFLAKE_SCHEMA": "analytics",
        "SNOWFLAKE_ROLE": "ingest",
        "SNOWFLAKE_TOKEN": FAKE_TOKEN,
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(snowflake, "sleep", lambda seconds: None)
    return AnalyticsSettings(_env_file=None)


@pytest.fixture
def record():
    return AnalyticsEventRecord(
        tenant_id="tenant-sample",
        event_id=UUID("dbcda3cf-68a7-4e69-96f6-a25e35452c62"),
        schema_version=1,
        event_timestamp=datetime(2026, 1, 1, 12, tzinfo=timezone(timedelta(hours=5, minutes=30))),
        received_at=datetime(2026, 1, 1, 7, tzinfo=UTC),
        payload={"event_type": "VENDOR_VERIFIED", "metadata": {"example": "x'); --"}},
        payload_hash="a" * 64,
    )


def test_analytics_mode_defaults_local(monkeypatch):
    monkeypatch.delenv("ANALYTICS_MODE", raising=False)
    assert AnalyticsSettings(_env_file=None).mode == "local"


@pytest.mark.parametrize(("field", "value"), [
    ("SNOWFLAKE_ACCOUNT", "sample-test/path"),
    ("SNOWFLAKE_ROLE", "role;SELECT"),
    ("SNOWFLAKE_AUTH_METHOD", "password"),
    ("SNOWFLAKE_TOKEN", "invalid token\n"),
])
def test_config_rejects_invalid_credentials_and_identifiers(settings, monkeypatch, field, value):
    monkeypatch.setenv(field, value)
    requested = AnalyticsSettings(_env_file=None)
    assert requested.mode == "snowflake"
    with pytest.raises(SnowflakeConfigurationError, match=field) as exc:
        requested.snowflake_config()
    assert value not in str(exc.value)


def test_merge_binds_data_and_waits_for_confirmed_result(settings, record):
    requests = []

    def request_handler(request):
        requests.append(request)
        assert request.url.host == "sample-test.snowflakecomputing.com"
        assert request.url.scheme == "https"
        assert request.headers["Authorization"] == f"Bearer {FAKE_TOKEN}"
        assert request.headers["X-Snowflake-Authorization-Token-Type"] == "PROGRAMMATIC_ACCESS_TOKEN"
        if request.method == "POST":
            assert request.url.path == "/api/v2/statements"
            assert request.url.params["async"] == "true"
            assert UUID(request.url.params["requestId"])
            body = json.loads(request.content)
            assert [body[k] for k in ("warehouse", "database", "schema", "role")] == [
                "WAREHOUSE", "DATABASE", "ANALYTICS", "INGEST"
            ]
            sql = body["statement"]
            assert sql.lstrip().startswith("MERGE INTO RAW_AGENT_EVENTS")
            assert "ON target.tenant_id = source.tenant_id AND target.event_id = source.event_id" in sql
            assert "WHEN MATCHED" not in sql
            assert "PARSE_JSON(?)" in sql
            assert record.tenant_id not in sql
            assert record.payload["metadata"]["example"] not in sql
            assert body["bindings"]["1"]["type"] == "TEXT"
            assert json.loads(body["bindings"]["1"]["value"]) == [{
                "tenant_id": record.tenant_id,
                "event_id": str(record.event_id),
                "schema_version": 1,
                "event_timestamp": "2026-01-01T06:30:00+00:00",
                "received_at": "2026-01-01T07:00:00+00:00",
                "payload": record.payload,
                "payload_hash": record.payload_hash,
            }]
            return httpx2.Response(202, json={
                "statementHandle": HANDLE, "statementStatusUrl": "https://external.invalid/"
            })
        assert request.url.path == f"/api/v2/statements/{HANDLE}"
        if len(requests) == 2:
            return httpx2.Response(429, json={"statementHandle": HANDLE})
        return httpx2.Response(200, json=SUCCESS)

    config = settings.snowflake_config()
    assert FAKE_TOKEN not in repr(config)
    SnowflakeSink(config, transport=httpx2.MockTransport(request_handler)).deliver([record])
    assert [request.method for request in requests] == ["POST", "GET", "GET"]


@pytest.mark.parametrize(("status", "body", "code", "retryable"), [
    (401, {"code": "390432"}, "SNOWFLAKE_HTTP_401_390432", False),
    (422, {"code": FAKE_TOKEN}, "SNOWFLAKE_HTTP_422", False),
    (503, {}, "SNOWFLAKE_HTTP_503", True),
    (200, {"code": "090001", "sqlState": "42000"}, "SNOWFLAKE_INVALID_RESULT", True),
    (202, {"statementHandle": "../../external.invalid"}, "SNOWFLAKE_INVALID_HANDLE", True),
    (302, {}, "SNOWFLAKE_HTTP_302", False),
])
def test_unconfirmed_delivery_returns_safe_error(settings, record, status, body, code, retryable):
    def reject(request):
        assert request.url.host == "sample-test.snowflakecomputing.com"
        return httpx2.Response(
            status, json=body | {"message": FAKE_TOKEN}, headers={"Location": "https://external.invalid/"}
        )

    sink = SnowflakeSink(settings.snowflake_config(), transport=httpx2.MockTransport(reject))
    with pytest.raises(SnowflakeDeliveryError) as exc:
        sink.deliver([record])
    assert exc.value.code == str(exc.value) == code
    assert exc.value.retryable is retryable


def test_timeout_reports_an_unknown_outcome(settings, record, monkeypatch):
    times = iter([0, 60])
    monkeypatch.setattr(snowflake, "monotonic", lambda: next(times))

    def wait(request):
        assert request.method == "POST"
        return httpx2.Response(202, json={"statementHandle": HANDLE})

    sink = SnowflakeSink(settings.snowflake_config(), transport=httpx2.MockTransport(wait))
    with pytest.raises(SnowflakeDeliveryError, match="SNOWFLAKE_CONFIRMATION_TIMEOUT") as exc:
        sink.deliver([record])
    assert exc.value.outcome_unknown


def test_poll_returns_the_statement_failure(settings, record):
    def fail_after_submission(request):
        if request.method == "POST":
            return httpx2.Response(202, json={"statementHandle": HANDLE})
        return httpx2.Response(422, json={"code": "000904", "message": FAKE_TOKEN})

    sink = SnowflakeSink(settings.snowflake_config(), transport=httpx2.MockTransport(fail_after_submission))
    with pytest.raises(SnowflakeDeliveryError) as exc:
        sink.deliver([record])
    assert str(exc.value) == "SNOWFLAKE_HTTP_422_000904"
    assert exc.value.outcome_unknown is False


def test_transport_failure_exposes_no_request_details(settings, record):
    def disconnected(request):
        raise httpx2.ReadTimeout(FAKE_TOKEN, request=request)

    sink = SnowflakeSink(settings.snowflake_config(), transport=httpx2.MockTransport(disconnected))
    with pytest.raises(SnowflakeDeliveryError) as exc:
        sink.deliver([record])
    assert str(exc.value) == "SNOWFLAKE_TRANSPORT"
    assert exc.value.outcome_unknown


@pytest.mark.parametrize("account_user", ["SERVICE", "UNEXPECTED_USER"])
def test_connection_check_is_read_only_and_checks_identity(settings, account_user):
    def check(request):
        body = json.loads(request.content)
        assert body["statement"].startswith("SELECT CURRENT_USER(), CURRENT_ROLE()")
        assert "bindings" not in body
        return httpx2.Response(200, json=SUCCESS | {"data": [[account_user, "INGEST", "0"]]})

    sink = SnowflakeSink(settings.snowflake_config(), transport=httpx2.MockTransport(check))
    if account_user == "SERVICE":
        sink.verify_connection()
    else:
        with pytest.raises(SnowflakeDeliveryError, match="SNOWFLAKE_IDENTITY_MISMATCH"):
            sink.verify_connection()
