"""Database URL normalization, engine creation, and session dependencies."""

import os
from collections.abc import Generator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from .config import get_settings
from .models import Base


def normalize_database_url(database_url: str) -> str:
    """Convert supported PostgreSQL URLs to the synchronous psycopg driver."""
    if database_url.startswith("postgresql+asyncpg://"):
        return database_url.replace("postgresql+asyncpg://", "postgresql+psycopg://", 1)
    if database_url.startswith("postgresql://"):
        return database_url.replace("postgresql://", "postgresql+psycopg://", 1)
    return database_url


@lru_cache
def get_engine() -> Engine:
    """Return a cached SQLAlchemy engine for the configured database URL."""
    database_url = get_settings().database_url.get_secret_value()
    database_url = normalize_database_url(database_url)
    return create_engine(database_url, pool_pre_ping=True)


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    """Return a cached factory for non-expiring SQLAlchemy sessions."""
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    """Yield a database session and close it when request handling completes."""
    with get_session_factory()() as session:
        yield session


def create_tables() -> None:
    """Create any ORM-managed tables that do not yet exist."""
    Base.metadata.create_all(bind=get_engine())
