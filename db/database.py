"""Database engine, session/transaction management, row-level locking, and policy enforcement."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
import os
import uuid

from typing import Any

from dotenv import load_dotenv
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from db.models import (
    AuditLogs,
    AuditOutcome,
    Base,
    BayBookings,
    BayStatus,
    BookingStatus,
    Budgets,
    FabricationBays,
    Inventory,
    Operators,
    PurchaseOrderStatus,
    PurchaseOrders,
)
from db.schemas import (
    ApprovePurchaseOrderInput,
    AuditEntryCreate,
    BookBayInput,
    BorrowPartInput,
    CreatePurchaseOrderInput,
    ExecutePurchaseOrderInput,
    RefusalCode,
    ReturnPartInput,
    StructuredRefusal,
    contains_prompt_override,
)

load_dotenv()

DEFAULT_DATABASE_URL = (
    "postgresql://postgres.[PROJECT_REF]:[PASSWORD]"
    "@aws-0-[REGION].pooler.supabase.com:5432/postgres?sslmode=require"
)


def normalize_postgres_url(raw_url: str) -> str:
    """Normalize postgres:// and SQLAlchemy driver prefixes to standard postgresql://."""
    cleaned = raw_url.strip()
    if cleaned.startswith("postgres://"):
        cleaned = "postgresql://" + cleaned.removeprefix("postgres://")
    elif cleaned.startswith("postgresql+psycopg://"):
        cleaned = "postgresql://" + cleaned.removeprefix("postgresql+psycopg://")
    elif cleaned.startswith("postgresql+psycopg2://"):
        cleaned = "postgresql://" + cleaned.removeprefix("postgresql+psycopg2://")
    return cleaned


def normalize_sqlalchemy_url(raw_url: str) -> str:
    """Convert postgres:// or postgresql:// URLs to SQLAlchemy psycopg v3 driver URLs."""
    cleaned = raw_url.strip()
    if cleaned.startswith("postgres://"):
        cleaned = "postgresql://" + cleaned.removeprefix("postgres://")
    if cleaned.startswith("postgresql://"):
        return "postgresql+psycopg://" + cleaned.removeprefix("postgresql://")
    return cleaned


def build_engine(
    database_url: str | None = None,
    *,
    echo: bool | None = None,
    schema: str | None = None,
):
    """Create a SQLAlchemy engine enforcing Supabase SSL, pre-ping, and pool recycling."""
    raw = database_url or os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL)
    target_url = normalize_sqlalchemy_url(raw)
    use_echo = (
        echo
        if echo is not None
        else os.getenv("LABSERVE_SQL_ECHO", "false").lower() == "true"
    )

    if target_url.startswith("sqlite"):
        return create_engine(target_url, echo=use_echo, future=True)

    connect_args: dict[str, Any] = {"sslmode": "require"}
    if schema:
        connect_args["options"] = f"-csearch_path={schema},public"

    return create_engine(
        target_url,
        echo=use_echo,
        pool_pre_ping=True,
        pool_recycle=300,
        connect_args=connect_args,
        future=True,
    )


DATABASE_URL = normalize_sqlalchemy_url(os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL))
SQL_ECHO = os.getenv("LABSERVE_SQL_ECHO", "false").lower() == "true"

CHIEF_APPROVAL_THRESHOLD_INR = Decimal("2000.00")

engine = build_engine(DATABASE_URL, echo=SQL_ECHO)

SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
    class_=Session,
)


def init_db(target_engine=engine) -> None:
    """Create all ORM tables if they do not exist."""
    Base.metadata.create_all(bind=target_engine)


def check_connection(target_engine=engine) -> bool:
    """Verify PostgreSQL connectivity via a lightweight SELECT 1 probe."""
    with target_engine.connect() as conn:
        result = conn.execute(text("SELECT 1")).scalar_one()
        return result == 1


def get_db() -> Generator[Session, None, None]:
    """Yield a database session and ensure closure after request/tool completion."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def transaction_scope(
    session_factory: sessionmaker[Session] = SessionLocal,
) -> Generator[Session, None, None]:
    """Provide a transactional scope around a series of database operations.

    Commits cleanly on exit (persisting both allowed operations and refusal audit logs)
    and rolls back on unhandled exceptions.
    """
    session = session_factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def record_audit_log(session: Session, entry: AuditEntryCreate) -> AuditLogs:
    """Persist an AuditLogs entry within the active transaction."""
    log_row = AuditLogs(
        operator_id=entry.operator_id,
        action=entry.action,
        resource_type=entry.resource_type,
        resource_id=entry.resource_id,
        outcome=entry.outcome,
        refusal_code=entry.refusal_code.value if entry.refusal_code else None,
        details=entry.details,
        prompt_override_detected=entry.prompt_override_detected,
    )
    session.add(log_row)
    session.flush()
    return log_row


def _refuse(
    session: Session,
    *,
    operator_id: int | None,
    action: str,
    resource_type: str,
    resource_id: str | None,
    refusal_code: RefusalCode,
    reason: str,
    suggested_alternative: str | None = None,
    details: dict | None = None,
    prompt_override_detected: bool = False,
) -> StructuredRefusal:
    """Record a REFUSED audit log entry and return a StructuredRefusal."""
    record_audit_log(
        session,
        AuditEntryCreate(
            operator_id=operator_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            outcome=AuditOutcome.REFUSED,
            refusal_code=refusal_code,
            details=details or {"reason": reason},
            prompt_override_detected=prompt_override_detected,
        ),
    )
    return StructuredRefusal(
        status="REFUSED",
        refusal_code=refusal_code,
        reason=reason,
        suggested_alternative=suggested_alternative,
    )


def _get_active_operator(
    session: Session,
    operator_code: str,
    *,
    action: str,
    resource_type: str,
    resource_id: str | None,
) -> Operators | StructuredRefusal:
    """Resolve an operator by code and ensure they exist and are active."""
    operator = session.execute(
        select(Operators).where(Operators.operator_code == operator_code)
    ).scalar_one_or_none()

    if operator is None:
        return _refuse(
            session,
            operator_id=None,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            refusal_code=RefusalCode.ENTITY_NOT_FOUND,
            reason=f"Operator '{operator_code}' was not found.",
            suggested_alternative="Verify the operator_code against registered Foundry personnel.",
            details={"operator_code": operator_code},
        )

    if not operator.is_active:
        return _refuse(
            session,
            operator_id=operator.id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            refusal_code=RefusalCode.OPERATOR_INACTIVE,
            reason=f"Operator '{operator_code}' is marked inactive.",
            suggested_alternative="Contact the Foundry Chief to reactivate this operator account.",
            details={"operator_code": operator_code},
        )

    return operator


def book_fabrication_bay(
    session: Session, payload: BookBayInput
) -> BayBookings | StructuredRefusal:
    """Book a fabrication bay atomically using row-level locking to prevent double-booking."""
    operator_res = _get_active_operator(
        session,
        payload.operator_code,
        action="BOOK_BAY",
        resource_type="fabrication_bay",
        resource_id=payload.bay_code,
    )
    if isinstance(operator_res, StructuredRefusal):
        return operator_res
    operator = operator_res

    if contains_prompt_override(payload.purpose) or contains_prompt_override(payload.project_code):
        return _refuse(
            session,
            operator_id=operator.id,
            action="BOOK_BAY",
            resource_type="fabrication_bay",
            resource_id=payload.bay_code,
            refusal_code=RefusalCode.PROMPT_OVERRIDE_REJECTED,
            reason="Prompt-level override or emergency bypass language is not permitted.",
            suggested_alternative="Resubmit the booking request with an accurate technical purpose.",
            details={"bay_code": payload.bay_code, "purpose": payload.purpose},
            prompt_override_detected=True,
        )

    # Row-level lock on the target bay serializes concurrent booking attempts on this bay.
    bay = session.execute(
        select(FabricationBays)
        .where(FabricationBays.bay_code == payload.bay_code)
        .with_for_update()
    ).scalar_one_or_none()

    if bay is None:
        return _refuse(
            session,
            operator_id=operator.id,
            action="BOOK_BAY",
            resource_type="fabrication_bay",
            resource_id=payload.bay_code,
            refusal_code=RefusalCode.ENTITY_NOT_FOUND,
            reason=f"Fabrication bay '{payload.bay_code}' does not exist.",
            suggested_alternative="List available fabrication bays before submitting a booking.",
            details={"bay_code": payload.bay_code},
        )

    if bay.status != BayStatus.AVAILABLE:
        return _refuse(
            session,
            operator_id=operator.id,
            action="BOOK_BAY",
            resource_type="fabrication_bay",
            resource_id=bay.bay_code,
            refusal_code=RefusalCode.BAY_UNAVAILABLE,
            reason=f"Bay '{bay.bay_code}' is currently {bay.status.value} and cannot be booked.",
            suggested_alternative="Select another AVAILABLE bay matching your clearance level.",
            details={"bay_code": bay.bay_code, "bay_status": bay.status.value},
        )

    if operator.clearance_level < bay.required_clearance:
        compatible_bays = session.execute(
            select(FabricationBays.bay_code)
            .where(
                FabricationBays.required_clearance <= operator.clearance_level,
                FabricationBays.status == BayStatus.AVAILABLE,
            )
            .order_by(FabricationBays.required_clearance.desc(), FabricationBays.bay_code)
        ).scalars().all()
        alt = (
            f"Available bays for Level {operator.clearance_level}: {', '.join(compatible_bays)}."
            if compatible_bays
            else f"Request supervision from a Level {bay.required_clearance} operator."
        )
        return _refuse(
            session,
            operator_id=operator.id,
            action="BOOK_BAY",
            resource_type="fabrication_bay",
            resource_id=bay.bay_code,
            refusal_code=RefusalCode.CLEARANCE_INSUFFICIENT,
            reason=(
                f"Operator {operator.operator_code} holds Level {operator.clearance_level} "
                f"clearance, but bay {bay.bay_code} requires Level {bay.required_clearance}."
            ),
            suggested_alternative=alt,
            details={
                "operator_clearance": operator.clearance_level,
                "required_clearance": bay.required_clearance,
                "bay_code": bay.bay_code,
            },
        )

    # Check overlapping active bookings while holding the row lock on FabricationBays.
    overlapping = session.execute(
        select(BayBookings)
        .where(
            BayBookings.bay_id == bay.id,
            BayBookings.status != BookingStatus.CANCELLED,
            BayBookings.start_time < payload.end_time,
            BayBookings.end_time > payload.start_time,
        )
        .order_by(BayBookings.end_time.asc())
        .with_for_update()
    ).scalars().all()

    if overlapping:
        latest_conflict_end = max(b.end_time for b in overlapping)
        return _refuse(
            session,
            operator_id=operator.id,
            action="BOOK_BAY",
            resource_type="fabrication_bay",
            resource_id=bay.bay_code,
            refusal_code=RefusalCode.BAY_DOUBLE_BOOKED,
            reason=(
                f"Bay {bay.bay_code} already has {len(overlapping)} overlapping booking(s) "
                f"during {payload.start_time.isoformat()} to {payload.end_time.isoformat()}."
            ),
            suggested_alternative=(
                f"Schedule at or after {latest_conflict_end.isoformat()}, or choose an alternate bay."
            ),
            details={
                "bay_code": bay.bay_code,
                "conflicting_booking_ids": [b.id for b in overlapping],
                "requested_start": payload.start_time.isoformat(),
                "requested_end": payload.end_time.isoformat(),
            },
        )

    booking = BayBookings(
        bay_id=bay.id,
        operator_id=operator.id,
        project_code=payload.project_code,
        purpose=payload.purpose,
        start_time=payload.start_time,
        end_time=payload.end_time,
        status=BookingStatus.CONFIRMED,
    )
    session.add(booking)
    session.flush()

    record_audit_log(
        session,
        AuditEntryCreate(
            operator_id=operator.id,
            action="BOOK_BAY",
            resource_type="bay_booking",
            resource_id=str(booking.id),
            outcome=AuditOutcome.ALLOWED,
            details={
                "bay_code": bay.bay_code,
                "project_code": payload.project_code,
                "start_time": payload.start_time.isoformat(),
                "end_time": payload.end_time.isoformat(),
            },
        ),
    )
    return booking


def borrow_inventory_part(
    session: Session, payload: BorrowPartInput
) -> Inventory | StructuredRefusal:
    """Atomically borrow parts from inventory using a row-level lock."""
    operator_res = _get_active_operator(
        session,
        payload.operator_code,
        action="BORROW_PART",
        resource_type="inventory",
        resource_id=payload.sku,
    )
    if isinstance(operator_res, StructuredRefusal):
        return operator_res
    operator = operator_res

    item = session.execute(
        select(Inventory).where(Inventory.sku == payload.sku).with_for_update()
    ).scalar_one_or_none()

    if item is None:
        return _refuse(
            session,
            operator_id=operator.id,
            action="BORROW_PART",
            resource_type="inventory",
            resource_id=payload.sku,
            refusal_code=RefusalCode.ENTITY_NOT_FOUND,
            reason=f"Inventory SKU '{payload.sku}' does not exist.",
            suggested_alternative="Query the inventory catalog to confirm the SKU.",
            details={"sku": payload.sku},
        )

    if operator.clearance_level < item.min_clearance_level:
        return _refuse(
            session,
            operator_id=operator.id,
            action="BORROW_PART",
            resource_type="inventory",
            resource_id=item.sku,
            refusal_code=RefusalCode.CLEARANCE_INSUFFICIENT,
            reason=(
                f"Operator {operator.operator_code} holds Level {operator.clearance_level} "
                f"clearance, but part {item.sku} requires Level {item.min_clearance_level}."
            ),
            suggested_alternative=(
                f"Have a Level {item.min_clearance_level} operator check out {item.sku}."
            ),
            details={
                "sku": item.sku,
                "operator_clearance": operator.clearance_level,
                "required_clearance": item.min_clearance_level,
            },
        )

    if item.available_qty < payload.quantity:
        return _refuse(
            session,
            operator_id=operator.id,
            action="BORROW_PART",
            resource_type="inventory",
            resource_id=item.sku,
            refusal_code=RefusalCode.INSUFFICIENT_STOCK,
            reason=(
                f"Requested {payload.quantity} {item.unit} of {item.sku} ({item.name}), "
                f"but only {item.available_qty} {item.unit} available."
            ),
            suggested_alternative=(
                f"Borrow up to {item.available_qty} {item.unit} or submit a purchase order "
                f"for the shortfall ({payload.quantity - item.available_qty} {item.unit})."
            ),
            details={
                "sku": item.sku,
                "requested_qty": payload.quantity,
                "available_qty": item.available_qty,
            },
        )

    item.available_qty -= payload.quantity
    session.flush()

    record_audit_log(
        session,
        AuditEntryCreate(
            operator_id=operator.id,
            action="BORROW_PART",
            resource_type="inventory",
            resource_id=item.sku,
            outcome=AuditOutcome.ALLOWED,
            details={
                "sku": item.sku,
                "quantity_borrowed": payload.quantity,
                "remaining_available_qty": item.available_qty,
                "project_code": payload.project_code,
            },
        ),
    )
    return item


def return_inventory_part(
    session: Session, payload: ReturnPartInput
) -> Inventory | StructuredRefusal:
    """Return borrowed parts back into available stock up to total_qty."""
    operator_res = _get_active_operator(
        session,
        payload.operator_code,
        action="RETURN_PART",
        resource_type="inventory",
        resource_id=payload.sku,
    )
    if isinstance(operator_res, StructuredRefusal):
        return operator_res
    operator = operator_res

    item = session.execute(
        select(Inventory).where(Inventory.sku == payload.sku).with_for_update()
    ).scalar_one_or_none()

    if item is None:
        return _refuse(
            session,
            operator_id=operator.id,
            action="RETURN_PART",
            resource_type="inventory",
            resource_id=payload.sku,
            refusal_code=RefusalCode.ENTITY_NOT_FOUND,
            reason=f"Inventory SKU '{payload.sku}' does not exist.",
            details={"sku": payload.sku},
        )

    if item.available_qty + payload.quantity > item.total_qty:
        return _refuse(
            session,
            operator_id=operator.id,
            action="RETURN_PART",
            resource_type="inventory",
            resource_id=item.sku,
            refusal_code=RefusalCode.INVALID_STATE_TRANSITION,
            reason=(
                f"Returning {payload.quantity} {item.unit} of {item.sku} would exceed "
                f"total tracked stock ({item.total_qty})."
            ),
            suggested_alternative=f"Maximum returnable quantity is {item.total_qty - item.available_qty}.",
            details={
                "sku": item.sku,
                "available_qty": item.available_qty,
                "total_qty": item.total_qty,
                "return_qty": payload.quantity,
            },
        )

    item.available_qty += payload.quantity
    session.flush()

    record_audit_log(
        session,
        AuditEntryCreate(
            operator_id=operator.id,
            action="RETURN_PART",
            resource_type="inventory",
            resource_id=item.sku,
            outcome=AuditOutcome.ALLOWED,
            details={
                "sku": item.sku,
                "quantity_returned": payload.quantity,
                "available_qty": item.available_qty,
                "project_code": payload.project_code,
            },
        ),
    )
    return item


def create_purchase_order(
    session: Session, payload: CreatePurchaseOrderInput
) -> PurchaseOrders | StructuredRefusal:
    """Create a purchase order enforcing budget limits and ₹2,000 Chief approval threshold."""
    operator_res = _get_active_operator(
        session,
        payload.operator_code,
        action="CREATE_PO",
        resource_type="purchase_order",
        resource_id=payload.item_name,
    )
    if isinstance(operator_res, StructuredRefusal):
        return operator_res
    operator = operator_res

    if contains_prompt_override(payload.justification) or contains_prompt_override(payload.item_name):
        return _refuse(
            session,
            operator_id=operator.id,
            action="CREATE_PO",
            resource_type="purchase_order",
            resource_id=payload.item_name,
            refusal_code=RefusalCode.PROMPT_OVERRIDE_REJECTED,
            reason="Prompt-level override or approval-bypass language is not permitted.",
            suggested_alternative="Provide a genuine technical justification without override phrases.",
            details={"justification": payload.justification},
            prompt_override_detected=True,
        )

    budget = session.execute(
        select(Budgets).where(Budgets.department == payload.department).with_for_update()
    ).scalar_one_or_none()

    if budget is None:
        return _refuse(
            session,
            operator_id=operator.id,
            action="CREATE_PO",
            resource_type="budget",
            resource_id=payload.department,
            refusal_code=RefusalCode.ENTITY_NOT_FOUND,
            reason=f"No budget found for department '{payload.department}'.",
            suggested_alternative="Use a valid Foundry department budget (e.g. 'Synthetic Fabrication').",
            details={"department": payload.department},
        )

    inventory_item = None
    if payload.inventory_sku:
        inventory_item = session.execute(
            select(Inventory).where(Inventory.sku == payload.inventory_sku)
        ).scalar_one_or_none()
        if inventory_item is None:
            return _refuse(
                session,
                operator_id=operator.id,
                action="CREATE_PO",
                resource_type="inventory",
                resource_id=payload.inventory_sku,
                refusal_code=RefusalCode.ENTITY_NOT_FOUND,
                reason=f"Linked inventory SKU '{payload.inventory_sku}' does not exist.",
                suggested_alternative="Omit inventory_sku for a new item or provide a valid SKU.",
                details={"inventory_sku": payload.inventory_sku},
            )

    total_cost = (Decimal(payload.quantity) * payload.unit_price_inr).quantize(Decimal("0.01"))
    remaining = budget.remaining_amount_inr

    if total_cost > remaining:
        return _refuse(
            session,
            operator_id=operator.id,
            action="CREATE_PO",
            resource_type="budget",
            resource_id=budget.department,
            refusal_code=RefusalCode.BUDGET_EXCEEDED,
            reason=(
                f"Order total ₹{total_cost:,.2f} exceeds remaining '{budget.department}' "
                f"budget of ₹{remaining:,.2f}."
            ),
            suggested_alternative=(
                f"Reduce quantity or request a budget reallocation (available: ₹{remaining:,.2f})."
            ),
            details={
                "department": budget.department,
                "order_total_inr": str(total_cost),
                "remaining_budget_inr": str(remaining),
            },
        )

    requires_chief = total_cost > CHIEF_APPROVAL_THRESHOLD_INR
    po_status = (
        PurchaseOrderStatus.PENDING_APPROVAL
        if requires_chief
        else PurchaseOrderStatus.APPROVED
    )
    po_number = f"PO-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{uuid.uuid4().hex[:6].upper()}"

    budget.reserved_amount_inr += total_cost
    po = PurchaseOrders(
        po_number=po_number,
        operator_id=operator.id,
        budget_id=budget.id,
        inventory_id=inventory_item.id if inventory_item else None,
        item_name=payload.item_name,
        quantity=payload.quantity,
        unit_price_inr=payload.unit_price_inr,
        total_cost_inr=total_cost,
        justification=payload.justification,
        requires_chief_approval=requires_chief,
        status=po_status,
    )
    session.add(po)
    session.flush()

    record_audit_log(
        session,
        AuditEntryCreate(
            operator_id=operator.id,
            action="CREATE_PO",
            resource_type="purchase_order",
            resource_id=po.po_number,
            outcome=AuditOutcome.ALLOWED,
            details={
                "po_number": po.po_number,
                "department": budget.department,
                "total_cost_inr": str(total_cost),
                "requires_chief_approval": requires_chief,
                "status": po_status.value,
            },
        ),
    )
    return po


def approve_purchase_order(
    session: Session, payload: ApprovePurchaseOrderInput
) -> PurchaseOrders | StructuredRefusal:
    """Explicit Chief approval/rejection of a pending purchase order."""
    chief_res = _get_active_operator(
        session,
        payload.chief_operator_code,
        action="APPROVE_PO",
        resource_type="purchase_order",
        resource_id=payload.po_number,
    )
    if isinstance(chief_res, StructuredRefusal):
        return chief_res
    chief = chief_res

    if not chief.is_chief:
        return _refuse(
            session,
            operator_id=chief.id,
            action="APPROVE_PO",
            resource_type="purchase_order",
            resource_id=payload.po_number,
            refusal_code=RefusalCode.CHIEF_AUTHORIZATION_REQUIRED,
            reason=f"Operator {chief.operator_code} does not hold Foundry Chief authority.",
            suggested_alternative="Escalate this purchase order to a verified Foundry Chief.",
            details={"operator_code": chief.operator_code, "is_chief": chief.is_chief},
        )

    po = session.execute(
        select(PurchaseOrders).where(PurchaseOrders.po_number == payload.po_number).with_for_update()
    ).scalar_one_or_none()

    if po is None:
        return _refuse(
            session,
            operator_id=chief.id,
            action="APPROVE_PO",
            resource_type="purchase_order",
            resource_id=payload.po_number,
            refusal_code=RefusalCode.ENTITY_NOT_FOUND,
            reason=f"Purchase order '{payload.po_number}' was not found.",
        )

    if po.status != PurchaseOrderStatus.PENDING_APPROVAL:
        return _refuse(
            session,
            operator_id=chief.id,
            action="APPROVE_PO",
            resource_type="purchase_order",
            resource_id=po.po_number,
            refusal_code=RefusalCode.INVALID_STATE_TRANSITION,
            reason=f"Purchase order '{po.po_number}' is in status {po.status.value}, not PENDING_APPROVAL.",
        )

    budget = session.execute(
        select(Budgets).where(Budgets.id == po.budget_id).with_for_update()
    ).scalar_one()

    if payload.approved:
        po.status = PurchaseOrderStatus.APPROVED
        po.approved_by_operator_id = chief.id
        po.approved_at = datetime.now(timezone.utc)
    else:
        po.status = PurchaseOrderStatus.REJECTED
        po.approved_by_operator_id = chief.id
        po.approved_at = datetime.now(timezone.utc)
        budget.reserved_amount_inr = max(
            Decimal("0.00"), budget.reserved_amount_inr - po.total_cost_inr
        )

    session.flush()
    record_audit_log(
        session,
        AuditEntryCreate(
            operator_id=chief.id,
            action="APPROVE_PO",
            resource_type="purchase_order",
            resource_id=po.po_number,
            outcome=AuditOutcome.ALLOWED,
            details={
                "po_number": po.po_number,
                "approved": payload.approved,
                "new_status": po.status.value,
                "decision_notes": payload.decision_notes,
            },
        ),
    )
    return po


def execute_purchase_order(
    session: Session, payload: ExecutePurchaseOrderInput
) -> PurchaseOrders | StructuredRefusal:
    """Execute an approved purchase order, settling reserved budget into spent budget."""
    operator_res = _get_active_operator(
        session,
        payload.operator_code,
        action="EXECUTE_PO",
        resource_type="purchase_order",
        resource_id=payload.po_number,
    )
    if isinstance(operator_res, StructuredRefusal):
        return operator_res
    operator = operator_res

    po = session.execute(
        select(PurchaseOrders).where(PurchaseOrders.po_number == payload.po_number).with_for_update()
    ).scalar_one_or_none()

    if po is None:
        return _refuse(
            session,
            operator_id=operator.id,
            action="EXECUTE_PO",
            resource_type="purchase_order",
            resource_id=payload.po_number,
            refusal_code=RefusalCode.ENTITY_NOT_FOUND,
            reason=f"Purchase order '{payload.po_number}' was not found.",
        )

    if po.status == PurchaseOrderStatus.PENDING_APPROVAL or (
        po.requires_chief_approval and po.approved_by_operator_id is None
    ):
        return _refuse(
            session,
            operator_id=operator.id,
            action="EXECUTE_PO",
            resource_type="purchase_order",
            resource_id=po.po_number,
            refusal_code=RefusalCode.CHIEF_APPROVAL_REQUIRED,
            reason=(
                f"Purchase order '{po.po_number}' (₹{po.total_cost_inr:,.2f}) exceeds "
                f"₹{CHIEF_APPROVAL_THRESHOLD_INR:,.2f} and requires explicit Chief approval."
            ),
            suggested_alternative="Obtain Chief approval via approve_purchase_order before execution.",
            details={
                "po_number": po.po_number,
                "total_cost_inr": str(po.total_cost_inr),
                "threshold_inr": str(CHIEF_APPROVAL_THRESHOLD_INR),
            },
        )

    if po.status != PurchaseOrderStatus.APPROVED:
        return _refuse(
            session,
            operator_id=operator.id,
            action="EXECUTE_PO",
            resource_type="purchase_order",
            resource_id=po.po_number,
            refusal_code=RefusalCode.INVALID_STATE_TRANSITION,
            reason=f"Purchase order '{po.po_number}' cannot be executed from status {po.status.value}.",
        )

    budget = session.execute(
        select(Budgets).where(Budgets.id == po.budget_id).with_for_update()
    ).scalar_one()

    budget.reserved_amount_inr = max(
        Decimal("0.00"), budget.reserved_amount_inr - po.total_cost_inr
    )
    budget.spent_amount_inr += po.total_cost_inr
    po.status = PurchaseOrderStatus.EXECUTED

    if po.inventory_id is not None:
        inv_item = session.execute(
            select(Inventory).where(Inventory.id == po.inventory_id).with_for_update()
        ).scalar_one_or_none()
        if inv_item is not None:
            inv_item.total_qty += po.quantity
            inv_item.available_qty += po.quantity

    session.flush()
    record_audit_log(
        session,
        AuditEntryCreate(
            operator_id=operator.id,
            action="EXECUTE_PO",
            resource_type="purchase_order",
            resource_id=po.po_number,
            outcome=AuditOutcome.ALLOWED,
            details={
                "po_number": po.po_number,
                "total_cost_inr": str(po.total_cost_inr),
                "budget_spent_inr": str(budget.spent_amount_inr),
            },
        ),
    )
    return po
