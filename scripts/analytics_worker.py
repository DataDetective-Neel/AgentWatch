from argparse import ArgumentParser
from logging import basicConfig, getLogger
from math import isfinite
from time import sleep
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from backend.app.core.analytics_config import AnalyticsSettings, SnowflakeConfigurationError
from backend.app.core.config import Settings
from backend.app.core.database import make_engine
from backend.app.services.analytics_delivery import poll_analytics, requeue_delivery

logger = getLogger(__name__)


def main() -> None:
    parser = ArgumentParser(description="Process the AgentWatch analytics outbox.")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--once", action="store_true", help="Poll once and exit.")
    action.add_argument("--check-snowflake", action="store_true", help="Verify Snowflake connectivity without writing events.")
    action.add_argument("--requeue", type=UUID, metavar="EVENT_ID", help="Requeue one dead-letter delivery and exit.")
    parser.add_argument("--batch-size", type=int, default=100, help="Maximum events claimed per target.")
    parser.add_argument("--poll-seconds", type=float, default=2, help="Wait between polls.")
    parser.add_argument("--tenant", metavar="TENANT_ID", help="Tenant of the event to requeue.")
    parser.add_argument("--target", choices=("local", "snowflake"), help="Target of the delivery to requeue.")
    args = parser.parse_args()
    if not 1 <= args.batch_size <= 500:
        parser.error("--batch-size must be between 1 and 500")
    if not isfinite(args.poll_seconds) or args.poll_seconds <= 0:
        parser.error("--poll-seconds must be positive")
    if args.requeue and not (args.tenant and args.target):
        parser.error("--requeue requires --tenant and --target")
    if not args.requeue and (args.tenant or args.target):
        parser.error("--tenant and --target require --requeue")
    basicConfig(level="INFO")
    getLogger("httpx").setLevel("WARNING")
    getLogger("httpx2").setLevel("WARNING")

    if not args.requeue:
        try:
            settings = AnalyticsSettings()
            sink = None
            if args.check_snowflake or settings.mode == "snowflake":
                from backend.app.services.snowflake import SnowflakeDeliveryError, SnowflakeSink

                sink = SnowflakeSink(settings.snowflake_config())
        except (ValidationError, SnowflakeConfigurationError):
            parser.error("Invalid analytics worker configuration.")
        if args.check_snowflake:
            try:
                sink.verify_connection()
            except SnowflakeDeliveryError as error:
                logger.error("event=snowflake_connection_failed code=%s", error.code)
                raise SystemExit(1) from None
            logger.info("event=snowflake_connection_verified")
            return

    try:
        database_url = Settings().database_url
    except ValidationError:
        parser.error("Invalid AgentWatch database configuration.")
    engine = make_engine(database_url)
    sessions = sessionmaker(engine)
    try:
        if args.requeue:
            with sessions.begin() as db:
                if not requeue_delivery(db, args.tenant, args.requeue, args.target):
                    parser.error("No matching dead-letter delivery.")
            logger.info("event=analytics_delivery_requeued target=%s event_id=%s", args.target, args.requeue)
            return
        logger.info("event=analytics_worker_started mode=%s", settings.mode)
        while True:
            try:
                succeeded = poll_analytics(sessions, sink, batch_size=args.batch_size)
            except SQLAlchemyError:
                logger.error("event=analytics_worker_error code=POSTGRESQL_OPERATION_FAILED")
                succeeded = False
            if args.once:
                raise SystemExit(0 if succeeded else 1)
            sleep(args.poll_seconds)
    except KeyboardInterrupt:
        return
    except SQLAlchemyError:
        logger.error("event=analytics_worker_error code=POSTGRESQL_OPERATION_FAILED")
        raise SystemExit(1) from None
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
