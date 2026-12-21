"""Release expired inventory reservations, once or on a repeating schedule."""

import argparse
import logging
import signal
import threading

from .database import get_session_factory
from .order_service import expire_reservations

logger = logging.getLogger(__name__)

def run_once() -> None:
    """Run a single expiry pass in its own database session."""
    with get_session_factory()() as session:
        try:
            expire_reservations(session)
        except Exception:
            session.rollback()
            raise
        
def run_loop(interval_seconds: int) -> None:
    """Repeat the expiry pass until the process is asked to stop."""
    stop = threading.Event()

    def request_stop(signum, _frame) -> None:
        logger.info("Received signal %s, stopping expiry worker", signum)
        stop.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    
    logger.info("Expiry worker started, running every %s seconds", interval_seconds)
    while not stop.is_set():
        try:
            run_once()
        except Exception:
            logger.exception("Reservation expiry pass failed")
        stop.wait(interval_seconds)
    logger.info("Expiry worker stopped")
    
    
def main() -> None:
    """Run the expiry job from the command line."""
    parser = argparse.ArgumentParser(description="Release expired reservations.")
    parser.add_argument(
        "--loop",
        action="store_true",
        help="keep running instead of doing a single pass",
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=60,
        help="seconds between passes in loop mode (minimum 10)",
    )
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if args.loop:
        run_loop(max(args.interval, 10))
    else:
        run_once()


if __name__ == "__main__":
    main()