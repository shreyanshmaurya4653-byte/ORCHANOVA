"""Tests for idempotent synthetic seed data and edge-case scenarios."""

from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database.models import (
    ApprovalStatus,
    AuditLog,
    Budget,
    FabricationBay,
    FabricationRequest,
    Operator,
    OperatorClearance,
    Part,
    PartAlternative,
    PartTransaction,
    PurchaseOrder,
    Rulebook,
)
from app.database.seed import seed_database


def test_seed_is_repeatable_without_duplicates(db_session: Session):
    """Running seed_database twice produces identical row counts."""
    seed_database(db_session)
    counts_first = {
        "parts": db_session.scalar(select(func.count(Part.id))),
        "operators": db_session.scalar(select(func.count(Operator.id))),
        "clearances": db_session.scalar(select(func.count(OperatorClearance.id))),
        "bays": db_session.scalar(select(func.count(FabricationBay.id))),
        "budgets": db_session.scalar(select(func.count(Budget.id))),
        "requests": db_session.scalar(select(func.count(FabricationRequest.id))),
        "purchase_orders": db_session.scalar(select(func.count(PurchaseOrder.id))),
        "transactions": db_session.scalar(select(func.count(PartTransaction.id))),
        "audit_logs": db_session.scalar(select(func.count(AuditLog.id))),
        "rulebook": db_session.scalar(select(func.count(Rulebook.id))),
    }

    seed_database(db_session)
    counts_second = {
        "parts": db_session.scalar(select(func.count(Part.id))),
        "operators": db_session.scalar(select(func.count(Operator.id))),
        "clearances": db_session.scalar(select(func.count(OperatorClearance.id))),
        "bays": db_session.scalar(select(func.count(FabricationBay.id))),
        "budgets": db_session.scalar(select(func.count(Budget.id))),
        "requests": db_session.scalar(select(func.count(FabricationRequest.id))),
        "purchase_orders": db_session.scalar(select(func.count(PurchaseOrder.id))),
        "transactions": db_session.scalar(select(func.count(PartTransaction.id))),
        "audit_logs": db_session.scalar(select(func.count(AuditLog.id))),
        "rulebook": db_session.scalar(select(func.count(Rulebook.id))),
    }

    assert counts_first == counts_second
    assert counts_first["parts"] >= 20
    assert counts_first["operators"] >= 10
    assert counts_first["bays"] >= 5


def test_seed_edge_cases_present(db_session: Session):
    """Verify edge cases (zero stock, alternatives, >₹2000 PO, active rulebook) exist."""
    seed_database(db_session)

    out_of_stock = db_session.scalar(select(Part).where(Part.available_quantity == 0))
    assert out_of_stock is not None

    alternatives_count = db_session.scalar(select(func.count(PartAlternative.id)))
    assert alternatives_count >= 1

    pending_over_2000 = db_session.scalar(
        select(PurchaseOrder).where(
            PurchaseOrder.total_amount > Decimal("2000.00"),
            PurchaseOrder.approval_status == ApprovalStatus.PENDING,
        )
    )
    assert pending_over_2000 is not None

    active_threshold_rule = db_session.scalar(
        select(Rulebook).where(
            Rulebook.rule_name == "procurement_approval_threshold",
            Rulebook.is_active.is_(True),
        )
    )
    assert active_threshold_rule is not None
    assert active_threshold_rule.rule_configuration["human_approval_threshold"] == 2000.0
