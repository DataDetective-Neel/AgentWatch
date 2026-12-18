# Hosting the simulated workflow

This deployment uses a single Linux Lightsail instance. It remains a demo with simulated payments and development tokens. An attached static IPv4 address identifies the worker to Snowflake. Cloudflare Access controls who can open the console.

## Before starting

1. Verify the AWS account, available credits, expiry and spending limit. Choose a Linux instance with public IPv4 and attach a static IP. Restrict SSH to the administrator and keep inbound web and database ports closed.
2. Install Docker Engine with Compose v2 and Node.js 22.12 or newer. Check out the reviewed release. Run `npm ci --prefix frontend` and `npm run build --prefix frontend`.
3. Use a private directory with mode 0700 for deployment secrets. Create a server-specific .env with mode 0600 from .env.example and replace every password placeholder with the same fresh random hex value. Never copy laptop credentials into Git or instance user data.
4. Configure Cloudflare Access for the exact hostname with an explicit email allowlist and default denial before publishing the tunnel route. Set the tunnel origin to `http://api:8000`. Store its token in private/tunnel, readable by the connector container user (UID 65532) only. Keep the parent directory private.
5. Add the static IPv4 address as a separate /32 ingress rule on the Snowflake service policy. Preserve existing rules during cutover. Issue a dedicated server token scoped to the ingest role. Configure the Snowflake fields in .env and select snowflake mode.

## Cutover

Back up and test restoration first. Stop laptop writers before taking the final dump. Restore the existing database to the private server PostgreSQL service before migration. Use the seed command only for a fresh demo. Never run two independent writers against the same tenant history.

```bash
set -eu
export COMPOSE_FILE=docker-compose.yml:compose.console.yml:compose.lightsail.yml
export COMPOSE_PROFILES=app
docker compose config -q
docker compose build api
docker compose up -d --wait postgres
# Restore the final backup here for a migration.
docker compose run --rm migrate
docker compose run --rm --no-deps analytics-worker python -m scripts.analytics_worker --check-snowflake
docker compose up -d --wait api analytics-worker payment-worker
curl -fsS http://127.0.0.1:8000/api/v1/health/ready
docker compose up -d tunnel
```

Verify anonymous visitors meet the Access login page. Sign in and compare a fresh event ID against RAW_AGENT_EVENTS with the laptop worker stopped. Reboot the server and repeat the health check. Retire the laptop network rule only after confirming remote delivery. If the migration fails, stop server writes before restoring laptop service and reconcile any new data.
