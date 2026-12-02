"""Inventory, compatible alternative parts, and part transaction ORM models."""

from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    Enum as SQLEnum,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, CreatedAtMixin, TimestampMixin
from app.database.models.enums import TransactionStatus, TransactionType

if TYPE_CHECKING:
    from app.database.models.fabrication import FabricationRequest, FabricationRequestPart
    from app.database.models.procurement import PurchaseOrder


class Part(TimestampMixin, Base):
    """Fabrication component stored in factory inventory."""

    __tablename__ = "parts"
    __table_args__ = (
        CheckConstraint("available_quantity >= 0", name="available_quantity_non_negative"),
        CheckConstraint("minimum_stock >= 0", name="minimum_stock_non_negative"),
        CheckConstraint("unit_price >= 0", name="unit_price_non_negative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    part_name: Mapped[str] = mapped_column(String(200), nullable=False)
    part_code: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    category: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    available_quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    supplier_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    minimum_stock: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    request_parts: Mapped[list["FabricationRequestPart"]] = relationship(
        back_populates="part",
    )
    purchase_orders: Mapped[list["PurchaseOrder"]] = relationship(
        back_populates="part",
    )
    transactions: Mapped[list["PartTransaction"]] = relationship(
        back_populates="part",
    )
    alternatives: Mapped[list["PartAlternative"]] = relationship(
        foreign_keys="PartAlternative.part_id",
        back_populates="part",
        cascade="all, delete-orphan",
    )


class PartAlternative(CreatedAtMixin, Base):
    """Normalized mapping of compatible alternative parts for substitution."""

    __tablename__ = "part_alternatives"
    __table_args__ = (
        UniqueConstraint("part_id", "alternative_part_id", name="part_alternative_pair"),
        CheckConstraint("part_id != alternative_part_id", name="no_self_alternative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    part_id: Mapped[int] = mapped_column(
        ForeignKey("parts.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    alternative_part_id: Mapped[int] = mapped_column(
        ForeignKey("parts.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    compatibility_notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    part: Mapped["Part"] = relationship(
        foreign_keys=[part_id],
        back_populates="alternatives",
    )
    alternative_part: Mapped["Part"] = relationship(
        foreign_keys=[alternative_part_id],
    )


class PartTransaction(CreatedAtMixin, Base):
    """Tracks borrowing and returning of inventory components."""

    __tablename__ = "part_transactions"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="quantity_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    part_id: Mapped[int] = mapped_column(
        ForeignKey("parts.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    request_id: Mapped[int | None] = mapped_column(
        ForeignKey("fabrication_requests.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    transaction_type: Mapped[TransactionType] = mapped_column(
        SQLEnum(TransactionType, name="transaction_type_enum", native_enum=True),
        nullable=False,
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    transaction_status: Mapped[TransactionStatus] = mapped_column(
        SQLEnum(TransactionStatus, name="transaction_status_enum", native_enum=True),
        nullable=False,
        default=TransactionStatus.COMPLETED,
    )

    part: Mapped["Part"] = relationship(back_populates="transactions")
    request: Mapped["FabricationRequest | None"] = relationship(back_populates="part_transactions")
