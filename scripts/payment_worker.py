from argparse import ArgumentParser
from logging import basicConfig, getLogger
from time import sleep

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from backend.app.core.config import Settings
from backend.app.core.database import make_engine
from backend.app.services.payment_worker import poll_payments

logger = getLogger(__name__)


def main() -> None:
    parser = ArgumentParser(description="Process AgentWatch simulated payments from PostgreSQL.")
    parser.add_argument("--once", action="store_true", help="Poll once and exit.")
    parser.add_argument("--outcome", choices=("SUCCESS", "DEFINITIVE_FAILURE", "UNKNOWN"), default="SUCCESS",
                        help="Simulator result for operations first executed by this worker.")
    parser.add_argument("--unknown-confirmation", choices=("SUCCESS", "DEFINITIVE_FAILURE", "UNKNOWN"), default="SUCCESS",
                        help="Result known after one minute for timeouts. UNKNOWN leaves the case open.")
    args = parser.parse_args()
    settings = Settings()
    if settings.app_env != "development":
        parser.error("Set APP_ENV=development to run the simulator.")
    basicConfig(level="INFO")
    engine = make_engine(settings.database_url)
    sessions = sessionmaker(engine)
    try:
        while True:
            try:
                succeeded = poll_payments(sessions, args.outcome, unknown_confirmation=args.unknown_confirmation)
            except SQLAlchemyError as exc:
                logger.error("Could not read payment schedule (%s)", type(exc).__name__)
                if args.once:
                    raise SystemExit(1) from None
            if args.once:
                if not succeeded:
                    raise SystemExit(1)
                return
            sleep(2)
    except KeyboardInterrupt:
        pass
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
