"""Database connection, session management, and LangGraph URI helpers."""

from contextlib import contextmanager
import os
from typing import Generator

from dotenv import load_dotenv
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session, sessionmaker

load_dotenv()


def get_raw_database_url() -> str:
    """Return the configured DATABASE_URL from environment variables."""
    url = os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError(
            "DATABASE_URL environment variable is not set. "
            "Configure it in .env or the system environment."
        )
    return url


def get_sqlalchemy_database_url(raw_url: str | None = None) -> str:
    """Convert a standard PostgreSQL URI to SQLAlchemy's psycopg3 dialect URI."""
    url = raw_url or get_raw_database_url()
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+psycopg://", 1)
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url


def get_langgraph_database_url(raw_url: str | None = None) -> str:
    """Return a standard postgresql:// URI suitable for LangGraph PostgresSaver.

    LangGraph's PostgreSQL checkpointer manages its own internal tables
    separately from SQLAlchemy ORM models and expects a libpq/psycopg URI.
    """
    url = raw_url or get_raw_database_url()
    if url.startswith("postgresql+psycopg://"):
        return url.replace("postgresql+psycopg://", "postgresql://", 1)
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql://", 1)
    return url


def create_db_engine(database_url: str | None = None, echo: bool = False) -> Engine:
    """Create a SQLAlchemy engine tuned for Neon PostgreSQL."""
    sa_url = get_sqlalchemy_database_url(database_url)
    return create_engine(
        sa_url,
        echo=echo,
        pool_pre_ping=True,
        pool_size=int(os.getenv("DB_POOL_SIZE", "5")),
        max_overflow=int(os.getenv("DB_MAX_OVERFLOW", "10")),
        pool_recycle=int(os.getenv("DB_POOL_RECYCLE", "300")),
    )


engine = create_db_engine(
    echo=os.getenv("SQL_ECHO", "false").lower() == "true",
)

SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
)


def get_db() -> Generator[Session, None, None]:
    """Yield a SQLAlchemy session for dependency injection (FastAPI/MCP/Streamlit)."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def session_scope() -> Generator[Session, None, None]:
    """Provide a transactional scope around a series of database operations."""
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def verify_connection(target_engine: Engine | None = None) -> str:
    """Execute a lightweight query to verify PostgreSQL connectivity."""
    eng = target_engine or engine
    with eng.connect() as conn:
        version = conn.execute(text("SELECT version()")).scalar_one()
    return str(version)
