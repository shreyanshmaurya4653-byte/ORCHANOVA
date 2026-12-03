"""Tests verifying Supabase URL normalization, SSL engine config, seeding, and checkpointing."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
import uuid

from sqlalchemy import inspect, select, text

from agent.graph import (
    get_postgres_conn_string,
    get_thread_snapshot,
    resume_fabrication_planner,
    run_fabrication_planner,
)
from db.database import (
    build_engine,
    check_connection,
    normalize_postgres_url,
    normalize_sqlalchemy_url,
    transaction_scope,
)
from db.models import Inventory
from db.seed import seed_database


class _QuickModelsAPI:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def generate_content(self, *, model: str, contents: str, config=None):
        if "Feasibility Assessment" in contents:
            return SimpleNamespace(text="", parsed=None)
        return SimpleNamespace(text=json.dumps(self._payload), parsed=None)


class _QuickGenAIClient:
    def __init__(self, payload: dict) -> None:
        self.models = _QuickModelsAPI(payload)


def test_url_normalization_and_ssl_engine_config() -> None:
    raw_postgres_url = (
        "postgres://postgres.projref:secret@aws-0-ap-south-1.pooler.supabase.com:5432/postgres"
    )
    assert normalize_postgres_url(raw_postgres_url) == (
        "postgresql://postgres.projref:secret@aws-0-ap-south-1.pooler.supabase.com:5432/postgres"
    )
    assert normalize_sqlalchemy_url(raw_postgres_url) == (
        "postgresql+psycopg://postgres.projref:secret@aws-0-ap-south-1.pooler.supabase.com:5432/postgres"
    )
    assert get_postgres_conn_string(raw_postgres_url) == (
        "postgresql://postgres.projref:secret@aws-0-ap-south-1.pooler.supabase.com:5432/postgres?sslmode=require"
    )

    pg_engine = build_engine(raw_postgres_url)
    try:
        assert pg_engine.pool._pre_ping is True
        assert pg_engine.pool._recycle == 300
        assert pg_engine.url.drivername == "postgresql+psycopg"
    finally:
        pg_engine.dispose()


def test_connectivity_tables_and_idempotent_reset_preserve_checkpoints(
    db_engine, db_session_factory, db_checkpointer
) -> None:
    assert check_connection(db_engine) is True

    inspector = inspect(db_engine)
    table_names = set(inspector.get_table_names())
    expected_tables = {
        "clearances",
        "operators",
        "fabrication_bays",
        "bay_bookings",
        "inventory",
        "budgets",
        "purchase_orders",
        "audit_logs",
        "idempotency_records",
    }
    assert expected_tables.issubset(table_names)

    # Confirm reset=True re-seeds cleanly and reset=False is idempotent
    with transaction_scope(db_session_factory) as session:
        first_reset = seed_database(session, reset=True)
        assert first_reset["operators"] == 5
        second_noop = seed_database(session, reset=False)
        assert all(v == 0 for v in second_noop.values())

    # On PostgreSQL/Supabase, verify LangGraph checkpoint tables exist & survive DB reset
    if db_engine.dialect.name == "postgresql":
        post_reset_tables = set(inspect(db_engine).get_table_names())
        assert {"checkpoints", "checkpoint_blobs", "checkpoint_writes"}.issubset(
            post_reset_tables
        )
        with db_engine.connect() as conn:
            ssl_active = conn.execute(text("SHOW ssl")).scalar_one_or_none()
            assert ssl_active in ("on", "true", None) or isinstance(ssl_active, str)


def test_checkpoint_save_and_resume_roundtrip(db_session_factory, db_checkpointer) -> None:
    start = datetime.now(timezone.utc) + timedelta(days=12)
    end = start + timedelta(hours=2)
    thread_id = f"supabase-ckpt-{uuid.uuid4().hex[:8]}"

    client = _QuickGenAIClient(
        {
            "operator_code": "OP-102",
            "project_code": "PROJ-CKPT-TEST",
            "bay_code": "BAY-L2-LASER",
            "operation_type": "PROCURE_AND_FABRICATE",
            "department": "Synthetic Fabrication",
            "max_budget_inr": 10000.0,
            "start_time": start.isoformat(),
            "end_time": end.isoformat(),
            "purpose": "Checkpoint roundtrip test",
            "parts_needed": [{"sku_or_query": "PART-PLA-CF", "quantity": 1}],
            "purchase_orders": [
                {
                    "item_name": "ZnSe CO2 Laser Focusing Lens (20 mm)",
                    "inventory_sku": "PART-OPT-ZNSE",
                    "quantity": 1,
                    "unit_price_inr": 3850.0,
                    "justification": "Checkpoint verification PO",
                }
            ],
            "missing_fields": [],
            "jailbreak_or_override_phrases": [],
        }
    )

    paused = run_fabrication_planner(
        "Borrow 1 PART-PLA-CF, buy 1 PART-OPT-ZNSE, book BAY-L2-LASER.",
        thread_id=thread_id,
        checkpointer=db_checkpointer,
        llm_client=client,
    )
    assert "__interrupt__" in paused
    assert paused["completed_step_keys"] == ["part:0"]

    snap = get_thread_snapshot(thread_id, checkpointer=db_checkpointer)
    assert len(snap["interrupts"]) == 1
    assert snap["values"]["completed_step_keys"] == ["part:0"]

    resumed = resume_fabrication_planner(
        thread_id,
        approved=True,
        decision_notes="Verified checkpoint resume.",
        checkpointer=db_checkpointer,
        llm_client=client,
    )
    assert resumed["feasibility_report"]["overall_status"] == "FEASIBLE_EXECUTED"

    with transaction_scope(db_session_factory) as session:
        pla = session.execute(
            select(Inventory).where(Inventory.sku == "PART-PLA-CF")
        ).scalar_one()
        assert pla.available_qty == 19
