import json

import httpx2
import pytest
from pydantic import SecretStr

from backend.app.core.analytics_config import SnowflakeConfig
from scripts.verify_operations import probe_snowflake


def test_postgres_operational_check_distinguishes_connectivity_from_current_schema(database):
    from alembic import command
    from alembic.config import Config
    from backend.app.core.config import Settings
    from scripts.verify_operations import postgres_status

    url, _ = database
    settings = Settings(database_url=url)
    current = postgres_status(settings)
    assert current["connected"] and current["at_migration_head"] and current["audit_rewrite_trigger_enabled"]
    config = Config("backend/alembic.ini")
    config.attributes["database_url"] = url
    command.downgrade(config, "0007")
    old = postgres_status(settings)
    assert old["connected"] and old["current_revision"] == "0007"
    assert not old["at_migration_head"] and not old["audit_rewrite_trigger_enabled"]


@pytest.mark.parametrize("status,body,category", [
    (401, {"code": "390422", "message": "Incoming request with IP 192.0.2.1 is not allowed"}, "SOURCE_NETWORK_NOT_ALLOWED"),
    (401, {"code": "390422", "message": "INCOMING_REQUEST_BLOCKED"}, "INCOMING_REQUEST_BLOCKED"),
    (404, {"code": "123456", "message": "private-token private-internal-diagnostic"}, "OTHER_REDACTED"),
    (401, {"code": "private-token", "message": "private-token"}, "OTHER_REDACTED"),
])
def test_snowflake_operational_probe_never_submits_sql_or_emits_raw_response(status, body, category):
    config = SnowflakeConfig("ORG-ACCOUNT", "SERVICE", "pat", "WH", "DB", "PUBLIC", "INGEST", SecretStr("private-token"))

    def respond(request):
        assert request.method == "GET" and not request.content
        assert request.headers["Authorization"] == "Bearer private-token"
        return httpx2.Response(status, json=body)

    result = probe_snowflake(config, transport=httpx2.MockTransport(respond))
    assert result["message_category"] == category
    assert not result["sql_submitted"] and not result["identity_verified"] and not result["delivery_verified"]
    assert not any(value in json.dumps(result) for value in ("private-token", "private-internal-diagnostic", "192.0.2.1"))
