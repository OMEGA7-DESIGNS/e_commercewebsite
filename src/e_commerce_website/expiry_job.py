"""Release expired reservations and purge old auth records, once or on a schedule."""

import argparse
import logging
import signal
import threading
import time

from .database import get_session_factory
from .maintenance import purge_expired_auth_data
from .order_service import expire_reservations

logger = logging.getLogger(__name__)


def run_expiry_once() -> None:
    """Run a single reservation expiry pass in its own database session."""
    with get_session_factory()() as session:
        try:
            expire_reservations(session)
        except Exception:
            session.rollback()
            raise


def run_cleanup_once() -> None:
    """Run a single auth-data cleanup pass in its own database session."""
    with get_session_factory()() as session:
        try:
            purge_expired_auth_data(session)
        except Exception:
            session.rollback()
            raise


def run_once() -> None:
    """Run one expiry pass and one cleanup pass."""
    run_expiry_once()
    run_cleanup_once()


def run_loop(interval_seconds: int, cleanup_interval_seconds: int) -> None:
    """Repeat the expiry pass, and the cleanup pass less often, until stopped."""
    stop = threading.Event()

    def request_stop(signum, _frame) -> None:
        logger.info("Received signal %s, stopping worker", signum)
        stop.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    logger.info(
        "Worker started: expiry every %s s, cleanup every %s s",
        interval_seconds,
        cleanup_interval_seconds,
    )
    last_cleanup: float | None = None
    while not stop.is_set():
        try:
            run_expiry_once()
        except Exception:
            logger.exception("Reservation expiry pass failed")

        now = time.monotonic()
        if last_cleanup is None or now - last_cleanup >= cleanup_interval_seconds:
            try:
                run_cleanup_once()
            except Exception:
                logger.exception("Auth data cleanup pass failed")
            last_cleanup = now

        stop.wait(interval_seconds)
    logger.info("Worker stopped")


def main() -> None:
    """Run the maintenance job from the command line."""
    parser = argparse.ArgumentParser(
        description="Release expired reservations and purge old auth records."
    )
    parser.add_argument(
        "--loop",
        action="store_true",
        help="keep running instead of doing a single pass",
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=60,
        help="seconds between expiry passes in loop mode (minimum 10)",
    )
    parser.add_argument(
        "--cleanup-interval",
        type=int,
        default=3600,
        help="seconds between cleanup passes in loop mode (minimum 60)",
    )
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if args.loop:
        run_loop(max(args.interval, 10), max(args.cleanup_interval, 60))
    else:
        run_once()


if __name__ == "__main__":
    main()