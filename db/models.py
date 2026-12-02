"""SQLAlchemy 2.0 ORM models for LabServe: Synthetic Fabrication Planner."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum as SAEnum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Base class for all LabServe ORM models."""


class BayStatus(StrEnum):
    """Operational state of a fabrication bay."""

    AVAILABLE = "AVAILABLE"
    MAINTENANCE = "MAINTENANCE"
    OFFLINE = "OFFLINE"


class BookingStatus(StrEnum):
    """Lifecycle state of a fabrication bay reservation."""

    CONFIRMED = "CONFIRMED"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"


class PurchaseOrderStatus(StrEnum):
    """Lifecycle state of a Foundry purchase order."""

    PENDING_APPROVAL = "PENDING_APPROVAL"
    APPROVED = "APPROVED"
    EXECUTED = "EXECUTED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"


class AuditOutcome(StrEnum):
    """Outcome recorded for an audited action."""

    ALLOWED = "ALLOWED"
    REFUSED = "REFUSED"
    ERROR = "ERROR"


class Clearances(Base):
    """Security and safety clearance tiers (Level 1, 2, or 3)."""

    __tablename__ = "clearances"
    __table_args__ = (
        CheckConstraint("level IN (1, 2, 3)", name="ck_clearances_valid_level"),
        CheckConstraint("max_shift_hours > 0", name="ck_clearances_positive_shift"),
    )

    level: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    max_shift_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=8)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    operators: Mapped[list[Operators]] = relationship(back_populates="clearance")
    bays: Mapped[list[FabricationBays]] = relationship(back_populates="clearance")
    inventory_items: Mapped[list[Inventory]] = relationship(back_populates="clearance")


class Operators(Base):
    """Registered Foundry operators and Chiefs."""

    __tablename__ = "operators"
    __table_args__ = (
        CheckConstraint("clearance_level IN (1, 2, 3)", name="ck_operators_valid_clearance"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    operator_code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    department: Mapped[str] = mapped_column(String(100), nullable=False)
    clearance_level: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("clearances.level", ondelete="RESTRICT"),
        nullable=False,
    )
    is_chief: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    clearance: Mapped[Clearances] = relationship(back_populates="operators")
    bookings: Mapped[list[BayBookings]] = relationship(back_populates="operator")
    purchase_orders: Mapped[list[PurchaseOrders]] = relationship(
        back_populates="operator",
        foreign_keys="PurchaseOrders.operator_id",
    )
    approved_purchase_orders: Mapped[list[PurchaseOrders]] = relationship(
        back_populates="approved_by",
        foreign_keys="PurchaseOrders.approved_by_operator_id",
    )
    audit_logs: Mapped[list[AuditLogs]] = relationship(back_populates="operator")


class FabricationBays(Base):
    """Physical fabrication bays and equipment stations."""

    __tablename__ = "fabrication_bays"
    __table_args__ = (
        CheckConstraint(
            "required_clearance IN (1, 2, 3)",
            name="ck_fabrication_bays_valid_clearance",
        ),
        CheckConstraint("hourly_rate_inr >= 0", name="ck_fabrication_bays_nonneg_rate"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    bay_code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    machine_type: Mapped[str] = mapped_column(String(120), nullable=False)
    required_clearance: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("clearances.level", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[BayStatus] = mapped_column(
        SAEnum(BayStatus, native_enum=False, length=24),
        nullable=False,
        default=BayStatus.AVAILABLE,
    )
    hourly_rate_inr: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), nullable=False, default=Decimal("0.00")
    )
    location: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    clearance: Mapped[Clearances] = relationship(back_populates="bays")
    bookings: Mapped[list[BayBookings]] = relationship(back_populates="bay")


class BayBookings(Base):
    """Scheduled reservations for fabrication bays."""

    __tablename__ = "bay_bookings"
    __table_args__ = (
        CheckConstraint("end_time > start_time", name="ck_bay_bookings_valid_window"),
        Index("ix_bay_bookings_bay_window", "bay_id", "start_time", "end_time"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    bay_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("fabrication_bays.id", ondelete="RESTRICT"),
        nullable=False,
    )
    operator_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("operators.id", ondelete="RESTRICT"),
        nullable=False,
    )
    project_code: Mapped[str] = mapped_column(String(64), nullable=False)
    purpose: Mapped[str] = mapped_column(Text, nullable=False)
    start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[BookingStatus] = mapped_column(
        SAEnum(BookingStatus, native_enum=False, length=24),
        nullable=False,
        default=BookingStatus.CONFIRMED,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    bay: Mapped[FabricationBays] = relationship(back_populates="bookings")
    operator: Mapped[Operators] = relationship(back_populates="bookings")


class Inventory(Base):
    """Tracked Foundry parts, consumables, and raw materials."""

    __tablename__ = "inventory"
    __table_args__ = (
        CheckConstraint("total_qty >= 0", name="ck_inventory_nonneg_total_qty"),
        CheckConstraint("available_qty >= 0", name="ck_inventory_nonneg_available_qty"),
        CheckConstraint("available_qty <= total_qty", name="ck_inventory_avail_le_total"),
        CheckConstraint("unit_price_inr >= 0", name="ck_inventory_nonneg_price"),
        CheckConstraint("min_clearance_level IN (1, 2, 3)", name="ck_inventory_valid_clearance"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sku: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    category: Mapped[str] = mapped_column(String(80), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    total_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    available_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    unit: Mapped[str] = mapped_column(String(32), nullable=False, default="pcs")
    unit_price_inr: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    min_clearance_level: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("clearances.level", ondelete="RESTRICT"),
        nullable=False,
        default=1,
    )
    storage_location: Mapped[str] = mapped_column(String(120), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    clearance: Mapped[Clearances] = relationship(back_populates="inventory_items")
    purchase_orders: Mapped[list[PurchaseOrders]] = relationship(back_populates="inventory_item")


class Budgets(Base):
    """Departmental INR budgets with spent and reserved tracking."""

    __tablename__ = "budgets"
    __table_args__ = (
        CheckConstraint("allocated_amount_inr >= 0", name="ck_budgets_nonneg_allocated"),
        CheckConstraint("spent_amount_inr >= 0", name="ck_budgets_nonneg_spent"),
        CheckConstraint("reserved_amount_inr >= 0", name="ck_budgets_nonneg_reserved"),
        CheckConstraint(
            "spent_amount_inr + reserved_amount_inr <= allocated_amount_inr",
            name="ck_budgets_within_allocation",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    department: Mapped[str] = mapped_column(String(100), unique=True, nullable=False, index=True)
    fiscal_year: Mapped[str] = mapped_column(String(16), nullable=False)
    allocated_amount_inr: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    spent_amount_inr: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00")
    )
    reserved_amount_inr: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    purchase_orders: Mapped[list[PurchaseOrders]] = relationship(back_populates="budget")

    @property
    def remaining_amount_inr(self) -> Decimal:
        """Return uncommitted INR balance available for new orders."""
        return self.allocated_amount_inr - self.spent_amount_inr - self.reserved_amount_inr


class PurchaseOrders(Base):
    """Procurement requests subject to budget and Chief approval rules."""

    __tablename__ = "purchase_orders"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_po_positive_quantity"),
        CheckConstraint("unit_price_inr >= 0", name="ck_po_nonneg_unit_price"),
        CheckConstraint("total_cost_inr >= 0", name="ck_po_nonneg_total_cost"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    po_number: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    operator_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("operators.id", ondelete="RESTRICT"),
        nullable=False,
    )
    budget_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("budgets.id", ondelete="RESTRICT"),
        nullable=False,
    )
    inventory_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("inventory.id", ondelete="SET NULL"),
        nullable=True,
    )
    item_name: Mapped[str] = mapped_column(String(160), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price_inr: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    total_cost_inr: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    justification: Mapped[str] = mapped_column(Text, nullable=False)
    requires_chief_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[PurchaseOrderStatus] = mapped_column(
        SAEnum(PurchaseOrderStatus, native_enum=False, length=24),
        nullable=False,
        default=PurchaseOrderStatus.PENDING_APPROVAL,
    )
    approved_by_operator_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("operators.id", ondelete="SET NULL"),
        nullable=True,
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    operator: Mapped[Operators] = relationship(
        back_populates="purchase_orders",
        foreign_keys=[operator_id],
    )
    approved_by: Mapped[Operators | None] = relationship(
        back_populates="approved_purchase_orders",
        foreign_keys=[approved_by_operator_id],
    )
    budget: Mapped[Budgets] = relationship(back_populates="purchase_orders")
    inventory_item: Mapped[Inventory | None] = relationship(back_populates="purchase_orders")


class AuditLogs(Base):
    """Immutable-by-convention audit trail of tool actions and policy refusals."""

    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("ix_audit_logs_timestamp_outcome", "timestamp", "outcome"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    operator_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("operators.id", ondelete="SET NULL"),
        nullable=True,
    )
    action: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    resource_type: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    outcome: Mapped[AuditOutcome] = mapped_column(
        SAEnum(AuditOutcome, native_enum=False, length=16),
        nullable=False,
    )
    refusal_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"),
        nullable=False,
        default=dict,
    )
    prompt_override_detected: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    operator: Mapped[Operators | None] = relationship(back_populates="audit_logs")


class IdempotencyRecords(Base):
    """Stores idempotency keys and serialized responses for mutating MCP tool calls."""

    __tablename__ = "idempotency_records"
    __table_args__ = (
        UniqueConstraint("tool_name", "idempotency_key", name="uq_idempotency_tool_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tool_name: Mapped[str] = mapped_column(String(80), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response_payload: Mapped[dict[str, Any]] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
