"""Operator and operator clearance ORM models."""

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum as SQLEnum,
    ForeignKey,
    Integer,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, CreatedAtMixin
from app.database.models.enums import CertificationLevel

if TYPE_CHECKING:
    from app.database.models.fabrication import BayBooking


class Operator(CreatedAtMixin, Base):
    """Factory operator qualified to perform fabrication operations."""

    __tablename__ = "operators"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    employee_code: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    department: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    clearances: Mapped[list["OperatorClearance"]] = relationship(
        back_populates="operator",
        cascade="all, delete-orphan",
    )
    bay_bookings: Mapped[list["BayBooking"]] = relationship(
        back_populates="operator",
    )


class OperatorClearance(Base):
    """Qualification or certification held by a factory operator."""

    __tablename__ = "operator_clearances"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    operator_id: Mapped[int] = mapped_column(
        ForeignKey("operators.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    operation_type: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    certification_level: Mapped[CertificationLevel] = mapped_column(
        SQLEnum(CertificationLevel, name="certification_level_enum", native_enum=True),
        nullable=False,
    )
    is_valid: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    valid_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    operator: Mapped["Operator"] = relationship(back_populates="clearances")
