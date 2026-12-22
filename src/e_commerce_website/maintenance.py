"""Periodic cleanup of expired authentication records."""

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete
from sqlalchemy.orm import Session

from .models import EmailVerificationCode, PasswordResetCode, RefreshToken

logger = logging.getLogger(__name__)

RETENTION = timedelta(days=1)


def purge_expired_auth_data(db: Session, now: datetime | None = None) -> int:
    """Delete refresh tokens and codes that expired more than a day ago."""
    cutoff = (now or datetime.now(UTC)) - RETENTION
    total = 0
    for model in (RefreshToken, PasswordResetCode, EmailVerificationCode):
        result = db.execute(delete(model).where(model.expires_at < cutoff))
        total += result.rowcount or 0
    db.commit()
    if total:
        logger.info("Purged %s expired authentication records", total)
    return total