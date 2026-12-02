"""Tests for PostgreSQL connectivity, schema presence, and LangGraph URI separation."""

from sqlalchemy import inspect, text

from app.database.base import Base
from app.database.connection import (
    engine,
    get_langgraph_database_url,
    get_sqlalchemy_database_url,
    verify_connection,
)


def test_database_connection():
    """Verify Neon PostgreSQL connection succeeds."""
    version = verify_connection()
    assert "PostgreSQL" in version


def test_all_tables_exist_in_database():
    """Verify all ORM-defined tables are migrated and present in PostgreSQL."""
    inspector = inspect(engine)
    db_tables = set(inspector.get_table_names())
    expected_tables = set(Base.metadata.tables.keys())
    missing = expected_tables - db_tables
    assert not missing, f"Missing tables in database: {missing}"


def test_btree_gist_extension_enabled():
    """Verify btree_gist extension is installed for bay booking exclusion constraints."""
    with engine.connect() as conn:
        ext = conn.execute(
            text("SELECT extname FROM pg_extension WHERE extname = 'btree_gist'")
        ).scalar_one_or_none()
    assert ext == "btree_gist"


def test_langgraph_uri_compatibility():
    """Verify SQLAlchemy and LangGraph URIs stay properly formatted and separated."""
    sa_url = get_sqlalchemy_database_url("postgresql://user:pass@host/db")
    lg_url = get_langgraph_database_url("postgresql+psycopg://user:pass@host/db")
    assert sa_url.startswith("postgresql+psycopg://")
    assert lg_url.startswith("postgresql://")
    assert "+psycopg" not in lg_url
