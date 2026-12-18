"""Read-only operational checks with allowlisted, credential-free evidence."""

import json
import re
import subprocess
from argparse import ArgumentParser
from datetime import UTC, datetime
from pathlib import Path

import httpx2
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text

from backend.app.core.analytics_config import AnalyticsSettings, SnowflakeConfig
from backend.app.core.config import Settings
from backend.app.core.database import make_engine


def postgres_status(settings: Settings) -> dict:
    result = {"connected": False, "at_migration_head": False, "audit_rewrite_trigger_enabled": False}
    engine = make_engine(settings.database_url)
    try:
        expected = ScriptDirectory.from_config(Config("backend/alembic.ini")).get_current_head()
        result["expected_revision"] = expected
        with engine.connect() as db:
            result["connected"] = db.scalar(text("SELECT 1")) == 1
            current = db.scalar(text("SELECT version_num FROM alembic_version"))
            result["current_revision"] = current if isinstance(current, str) and re.fullmatch(r"[0-9]{4}", current) else "unknown"
            result["at_migration_head"] = current == expected
            result["audit_rewrite_trigger_enabled"] = db.scalar(text("""
                SELECT EXISTS (SELECT 1 FROM pg_trigger
                WHERE tgrelid = to_regclass('audit_events') AND tgname = 'audit_events_append_only'
                  AND tgenabled IN ('O', 'A') AND NOT tgisinternal)
            """))
    except Exception:
        result["error"] = "DATABASE_OR_MIGRATION_CHECK_FAILED"
    finally:
        engine.dispose()
    return result


def probe_snowflake(config: SnowflakeConfig, *, transport=None) -> dict:
    # GET an unallocated handle: no statement, warehouse, resume or write is submitted.
    # Even a non-401 response is not proof of identity, SELECT grants or delivery.
    result = {"operation": "GET_NONEXISTENT_STATEMENT_STATUS", "sql_submitted": False,
              "identity_verified": False, "delivery_verified": False}
    try:
        with httpx2.Client(timeout=10, trust_env=False, follow_redirects=False, transport=transport) as client:
            response = client.get(
                f"https://{config.account.lower()}.snowflakecomputing.com/api/v2/statements/00000000-0000-0000-0000-000000000000",
                headers={"Authorization": "Bearer " + config.token.get_secret_value(),
                         "X-Snowflake-Authorization-Token-Type": "PROGRAMMATIC_ACCESS_TOKEN"},
            )
        result["http_status"] = response.status_code
        try:
            body = response.json()
        except ValueError:
            body = {}
        body = body if isinstance(body, dict) else {}
        code = str(body.get("code", ""))
        result["snowflake_code"] = code if re.fullmatch(r"[0-9]{6}", code) else "absent_or_redacted"
        message = str(body.get("message", "")).lower()
        result["message_category"] = (
            "INCOMING_REQUEST_BLOCKED" if "incoming_request_blocked" in message else
            "SOURCE_NETWORK_NOT_ALLOWED" if ("ip" in message or "network" in message)
            and ("not allowed" in message or "blocked" in message) else "OTHER_REDACTED"
        )
    except httpx2.RequestError:
        result["error"] = "TRANSPORT_FAILED"
    return result


def service_status() -> dict:
    result = {name: {"state": "not_running"} for name in ("postgres", "api", "payment-worker", "analytics-worker")}
    try:
        process = subprocess.run(["docker", "compose", "--profile", "app", "ps", "--format", "json"],
                                 capture_output=True, text=True, timeout=15, check=True)
        for line in process.stdout.splitlines():
            decoded = json.loads(line)
            for row in decoded if isinstance(decoded, list) else [decoded]:
                if row.get("Service") in result:
                    state = row.get("State")
                    health = row.get("Health")
                    result[row["Service"]] = {
                        "state": state if state in ("running", "restarting", "exited", "created") else "unknown",
                        "health": health if health in ("healthy", "unhealthy", "starting") else "no_healthcheck",
                    }
    except Exception:
        return {"error": "COMPOSE_INVENTORY_UNAVAILABLE"}
    return result


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--probe-snowflake", action="store_true", help="Make an HTTPS status request without submitting SQL.")
    parser.add_argument("--output", type=Path, help="Save sanitized evidence JSON; no raw responses or environment dumps.")
    parser.add_argument("--api-port", type=int, default=8000, help="Loopback API port; match API_PORT if overridden.")
    args = parser.parse_args()
    if not 1 <= args.api_port <= 65535:
        parser.error("API port must be between 1 and 65535")
    evidence = {"utc": datetime.now(UTC).isoformat(), "mutates_database": False,
                "worker_heartbeat_implemented": False}
    try:
        evidence["postgres"] = postgres_status(Settings())
    except Exception:
        evidence["postgres"] = {"error": "INVALID_CONFIGURATION"}
    evidence["compose"] = service_status()
    evidence["api"] = {}
    with httpx2.Client(timeout=3, trust_env=False, follow_redirects=False) as client:
        for name in ("live", "ready"):
            try:
                evidence["api"][name] = client.get(f"http://127.0.0.1:{args.api_port}/api/v1/health/{name}").status_code
            except httpx2.RequestError:
                evidence["api"][name] = "unreachable"
    if args.probe_snowflake:
        try:
            config = AnalyticsSettings().snowflake_config()
            evidence["snowflake_configuration"] = {key: getattr(config, key) for key in
                                                    ("account", "user", "auth_method", "warehouse", "database", "schema", "role")}
            evidence["snowflake"] = probe_snowflake(config)
        except Exception:
            evidence["snowflake"] = {"error": "INVALID_CONFIGURATION"}
    output = json.dumps(evidence, indent=2) + "\n"
    if args.output:
        args.output.write_text(output, encoding="utf-8")
    print(output, end="")
    if not (evidence["postgres"].get("at_migration_head") and evidence["postgres"].get("audit_rewrite_trigger_enabled")
            and evidence["api"].get("ready") == 200
            and all(evidence["compose"].get(name, {}).get("state") == "running"
                    for name in ("api", "payment-worker", "analytics-worker"))
            and (not args.probe_snowflake or evidence.get("snowflake", {}).get("http_status") == 404)):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
