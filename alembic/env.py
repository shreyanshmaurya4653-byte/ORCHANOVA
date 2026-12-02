from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.database import models  # noqa: F401 - register all ORM models on Base.metadata
from app.database.base import Base
from app.database.connection import get_sqlalchemy_database_url

# Tables managed by LangGraph's PostgresSaver checkpointer must never be
# altered or dropped by application Alembic migrations.
LANGGRAPH_INTERNAL_TABLES = {
    "checkpoints",
    "checkpoint_blobs",
    "checkpoint_writes",
    "checkpoint_migrations",
}

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

config.set_main_option("sqlalchemy.url", get_sqlalchemy_database_url())

target_metadata = Base.metadata


def include_object(object_, name, type_, reflected, compare_to):
    """Exclude LangGraph-managed checkpoint tables from Alembic autogenerate."""
    if type_ == "table" and name in LANGGRAPH_INTERNAL_TABLES:
        return False
    return True


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_object=include_object,
        compare_type=True,
        compare_server_default=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_object=include_object,
            compare_type=True,
            compare_server_default=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
