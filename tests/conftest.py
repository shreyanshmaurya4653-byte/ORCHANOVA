"""Pytest fixtures providing isolated transactional sessions on Neon PostgreSQL."""

from typing import Generator

import pytest
from sqlalchemy.orm import Session

from app.database.connection import engine


@pytest.fixture()
def db_session() -> Generator[Session, None, None]:
    """Yield a SQLAlchemy Session wrapped in a transaction that always rolls back."""
    connection = engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection, autoflush=False, expire_on_commit=False)
    try:
        yield session
    finally:
        session.close()
        if transaction.is_active:
            transaction.rollback()
        connection.close()
