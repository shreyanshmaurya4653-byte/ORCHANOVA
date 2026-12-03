"""Shared pytest configuration and fixtures reading DATABASE_URL from .env."""

from __future__ import annotations

import os
import re

from dotenv import load_dotenv
from langgraph.checkpoint.memory import MemorySaver
import pytest
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from agent.graph import get_postgres_checkpointer
from db.database import build_engine, init_db, transaction_scope
from db.seed import seed_database
from mcp_server.server import configure_session_factory, reset_session_factory

load_dotenv(override=False)

_PLACEHOLDER_RE = re.compile(r"\[(?:PROJECT_REF|PASSWORD|REGION)\]")


def resolve_test_database_url() -> str:
    """Resolve the test database URL from .env (LABSERVE_TEST_DATABASE_URL or DATABASE_URL).

    Falls back to in-memory SQLite only if .env still contains unconfigured
    Supabase placeholder tokens.
    """
    candidate = (
        os.getenv("LABSERVE_TEST_DATABASE_URL")
        or os.getenv("DATABASE_URL")
        or ""
    ).strip()
    if not candidate or _PLACEHOLDER_RE.search(candidate):
        return "sqlite+pysqlite:///:memory:"
    return candidate


def resolve_test_schema(db_url: str) -> str | None:
    """Return optional dedicated PostgreSQL schema from LABSERVE_TEST_SCHEMA."""
    if db_url.startswith("sqlite"):
        return None
    schema = (os.getenv("LABSERVE_TEST_SCHEMA") or "").strip()
    return schema or None


@pytest.fixture(scope="session")
def test_db_url() -> str:
    return resolve_test_database_url()


@pytest.fixture(scope="session")
def test_schema(test_db_url: str) -> str | None:
    return resolve_test_schema(test_db_url)


@pytest.fixture()
def db_engine(test_db_url: str, test_schema: str | None):
    """Create a SQLAlchemy engine wired to Supabase/PostgreSQL (or SQLite fallback)."""
    if test_schema and not test_db_url.startswith("sqlite"):
        admin_engine = build_engine(test_db_url)
        with admin_engine.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{test_schema}"'))
        admin_engine.dispose()

    engine = build_engine(test_db_url, schema=test_schema)
    init_db(engine)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def db_session_factory(db_engine):
    """Provide a freshly seeded sessionmaker and bind MCP tools to it."""
    factory = sessionmaker(
        bind=db_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    with transaction_scope(factory) as session:
        seed_database(session, reset=True)

    configure_session_factory(factory)
    try:
        yield factory
    finally:
        reset_session_factory()


@pytest.fixture()
def db_checkpointer(test_db_url: str, test_schema: str | None):
    """Provide PostgresSaver (Supabase) when PostgreSQL is configured, else MemorySaver."""
    if test_db_url.startswith("sqlite"):
        yield MemorySaver()
    else:
        with get_postgres_checkpointer(test_db_url, schema=test_schema) as pg_ckpt:
            yield pg_ckpt
