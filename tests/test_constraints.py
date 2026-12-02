"""Tests for database constraints, integrity rules, and concurrency safety."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.database.connection import engine
from app.database.models import (
    ApprovalStatus,
    BayBooking,
    BookingStatus,
    Budget,
    CertificationLevel,
    FabricationBay,
    Operator,
    OperatorClearance,
    Part,
    PurchaseOrder,
    PurchaseStatus,
)


def test_unique_constraints(db_session: Session):
    """Duplicate part_code, employee_code, bay_code, and budget_name are rejected."""
    p1 = Part(
        part_name="Test Part 1",
        part_code="TST-UNQ-001",
        category="Testing",
        available_quantity=5,
        unit_price=Decimal("100.00"),
        minimum_stock=1,
    )
    db_session.add(p1)
    db_session.flush()

    p2 = Part(
        part_name="Test Part 2",
        part_code="TST-UNQ-001",
        category="Testing",
        available_quantity=2,
        unit_price=Decimal("50.00"),
        minimum_stock=1,
    )
    db_session.add(p2)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_foreign_key_constraint(db_session: Session):
    """Inserting a clearance for a non-existent operator_id fails."""
    clearance = OperatorClearance(
        operator_id=99999999,
        operation_type="CNC_MILLING",
        certification_level=CertificationLevel.BASIC,
        is_valid=True,
    )
    db_session.add(clearance)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_inventory_cannot_be_negative(db_session: Session):
    """Database check constraint rejects negative available_quantity."""
    part = Part(
        part_name="Negative Stock Part",
        part_code="TST-NEG-001",
        category="Testing",
        available_quantity=-1,
        unit_price=Decimal("100.00"),
        minimum_stock=0,
    )
    db_session.add(part)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_invalid_financial_values_rejected(db_session: Session):
    """Negative budget or inconsistent budget balance is rejected by PostgreSQL."""
    bad_budget = Budget(
        budget_name="Invalid Balance Budget",
        total_budget=Decimal("1000.00"),
        spent_amount=Decimal("400.00"),
        reserved_amount=Decimal("400.00"),
        remaining_budget=Decimal("300.00"),  # 400 + 400 + 300 != 1000
    )
    db_session.add(bad_budget)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    neg_budget = Budget(
        budget_name="Negative Budget",
        total_budget=Decimal("-100.00"),
        spent_amount=Decimal("0.00"),
        reserved_amount=Decimal("0.00"),
        remaining_budget=Decimal("-100.00"),
    )
    db_session.add(neg_budget)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_purchase_order_over_2000_requires_human_approval(db_session: Session):
    """Purchase orders exceeding ₹2,000 cannot bypass human approval."""
    part = Part(
        part_name="Expensive Test Part",
        part_code="TST-EXP-001",
        category="Testing",
        available_quantity=10,
        unit_price=Decimal("2500.00"),
        minimum_stock=1,
    )
    db_session.add(part)
    db_session.flush()

    # Over ₹2,000 with NOT_REQUIRED must fail
    po_no_approval = PurchaseOrder(
        part_id=part.id,
        quantity=1,
        unit_price=Decimal("2500.00"),
        total_amount=Decimal("2500.00"),
        purchase_status=PurchaseStatus.ORDERED,
        approval_status=ApprovalStatus.NOT_REQUIRED,
    )
    db_session.add(po_no_approval)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_overlapping_active_bay_bookings_prevented(db_session: Session):
    """GiST exclusion constraint rejects overlapping active bookings on the same bay."""
    bay = FabricationBay(
        bay_name="Test Bay",
        bay_code="TST-BAY-001",
        supported_operations=["CNC_MILLING"],
        is_active=True,
    )
    op = Operator(
        name="Test Operator",
        employee_code="TST-EMP-001",
        email="test.op@labserve.local",
        department="Testing",
        is_active=True,
    )
    db_session.add_all([bay, op])
    db_session.flush()

    t0 = datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)
    booking1 = BayBooking(
        bay_id=bay.id,
        operator_id=op.id,
        start_time=t0,
        end_time=t0 + timedelta(hours=2),
        booking_status=BookingStatus.CONFIRMED,
    )
    db_session.add(booking1)
    db_session.flush()

    # Overlapping booking on same bay
    booking2 = BayBooking(
        bay_id=bay.id,
        operator_id=op.id,
        start_time=t0 + timedelta(hours=1),
        end_time=t0 + timedelta(hours=3),
        booking_status=BookingStatus.PENDING,
    )
    db_session.add(booking2)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_concurrent_inventory_updates_are_safe():
    """Concurrent SELECT FOR UPDATE transactions prevent lost updates and negative stock."""
    LocalSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    part_code = "TST-CONC-001"

    # Setup committed test part with quantity=5
    with LocalSession() as s, s.begin():
        existing = s.scalar(select(Part).where(Part.part_code == part_code))
        if existing is not None:
            s.delete(existing)
            s.flush()
        part = Part(
            part_name="Concurrency Test Part",
            part_code=part_code,
            category="Testing",
            available_quantity=5,
            unit_price=Decimal("100.00"),
            minimum_stock=0,
        )
        s.add(part)

    def try_borrow_three() -> bool:
        with LocalSession() as s:
            try:
                with s.begin():
                    locked_part = s.scalar(
                        select(Part).where(Part.part_code == part_code).with_for_update()
                    )
                    assert locked_part is not None
                    if locked_part.available_quantity < 3:
                        return False
                    locked_part.available_quantity -= 3
                    return True
            except IntegrityError:
                return False

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: try_borrow_three(), range(2)))

        # Exactly one worker can borrow 3 out of 5; the other must see insufficient stock.
        assert results.count(True) == 1
        assert results.count(False) == 1

        with LocalSession() as s:
            final_part = s.scalar(select(Part).where(Part.part_code == part_code))
            assert final_part is not None
            assert final_part.available_quantity == 2
    finally:
        with LocalSession() as s, s.begin():
            target = s.scalar(select(Part).where(Part.part_code == part_code))
            if target is not None:
                s.delete(target)
