"""Factory budget ORM model with strict financial balance invariants."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, DateTime, Integer, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base

if TYPE_CHECKING:
    from app.database.models.fabrication import FabricationRequest
    from app.database.models.procurement import PurchaseOrder


class Budget(Base):
    """Factory budget tracking total, spent, reserved, and remaining funds."""

    __tablename__ = "budgets"
    __table_args__ = (
        CheckConstraint("total_budget >= 0", name="total_non_negative"),
        CheckConstraint("spent_amount >= 0", name="spent_non_negative"),
        CheckConstraint("reserved_amount >= 0", name="reserved_non_negative"),
        CheckConstraint("remaining_budget >= 0", name="remaining_non_negative"),
        CheckConstraint(
            "spent_amount + reserved_amount + remaining_budget = total_budget",
            name="balance_consistent",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    budget_name: Mapped[str] = mapped_column(String(150), unique=True, index=True, nullable=False)
    total_budget: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    spent_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00")
    )
    reserved_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00")
    )
    remaining_budget: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    fabrication_requests: Mapped[list["FabricationRequest"]] = relationship(
        back_populates="budget",
    )
    purchase_orders: Mapped[list["PurchaseOrder"]] = relationship(
        back_populates="budget",
    )
