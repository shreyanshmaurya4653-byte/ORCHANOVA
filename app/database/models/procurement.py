"""Procurement purchase order ORM model with ₹2,000 human approval constraints."""

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum as SQLEnum,
    ForeignKey,
    Integer,
    Numeric,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, TimestampMixin
from app.database.models.enums import ApprovalStatus, PurchaseStatus

if TYPE_CHECKING:
    from app.database.models.budget import Budget
    from app.database.models.inventory import Part


class PurchaseOrder(TimestampMixin, Base):
    """Procurement transaction enforcing ₹2,000 human approval requirements."""

    __tablename__ = "purchase_orders"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint("unit_price >= 0", name="unit_price_non_negative"),
        CheckConstraint("total_amount >= 0", name="total_amount_non_negative"),
        CheckConstraint("total_amount = quantity * unit_price", name="total_matches_line"),
        CheckConstraint(
            "(total_amount <= 2000.00) OR (approval_status != 'NOT_REQUIRED')",
            name="approval_required_over_2000",
        ),
        CheckConstraint(
            "(total_amount <= 2000.00) "
            "OR (purchase_status NOT IN ('APPROVED', 'ORDERED', 'RECEIVED')) "
            "OR (approval_status = 'APPROVED')",
            name="must_be_approved_before_execution_over_2000",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    part_id: Mapped[int] = mapped_column(
        ForeignKey("parts.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    budget_id: Mapped[int | None] = mapped_column(
        ForeignKey("budgets.id", ondelete="RESTRICT"),
        index=True,
        nullable=True,
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    purchase_status: Mapped[PurchaseStatus] = mapped_column(
        SQLEnum(PurchaseStatus, name="purchase_status_enum", native_enum=True),
        index=True,
        nullable=False,
        default=PurchaseStatus.DRAFT,
    )
    approval_status: Mapped[ApprovalStatus] = mapped_column(
        SQLEnum(ApprovalStatus, name="approval_status_enum", native_enum=True),
        index=True,
        nullable=False,
        default=ApprovalStatus.NOT_REQUIRED,
    )
    approved_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    part: Mapped["Part"] = relationship(back_populates="purchase_orders")
    budget: Mapped["Budget | None"] = relationship(back_populates="purchase_orders")
