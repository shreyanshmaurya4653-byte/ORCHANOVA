"""Fabrication bay, booking, and request ORM models."""

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum as SQLEnum,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    literal_column,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, ExcludeConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, CreatedAtMixin, TimestampMixin
from app.database.models.enums import BookingStatus, RequestStatus

if TYPE_CHECKING:
    from app.database.models.budget import Budget
    from app.database.models.inventory import Part, PartTransaction
    from app.database.models.operator import Operator


class FabricationBay(CreatedAtMixin, Base):
    """Physical fabrication workspace supporting specific operations."""

    __tablename__ = "fabrication_bays"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    bay_name: Mapped[str] = mapped_column(String(150), nullable=False)
    bay_code: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    supported_operations: Mapped[list[str]] = mapped_column(
        ARRAY(String(100)),
        nullable=False,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    bookings: Mapped[list["BayBooking"]] = relationship(
        back_populates="bay",
    )


class FabricationRequest(TimestampMixin, Base):
    """User-submitted natural-language fabrication request."""

    __tablename__ = "fabrication_requests"
    __table_args__ = (
        CheckConstraint("required_quantity > 0", name="required_quantity_positive"),
        CheckConstraint("maximum_budget >= 0", name="maximum_budget_non_negative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_description: Mapped[str] = mapped_column(Text, nullable=False)
    requested_operation: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    required_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    preferred_deadline: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    maximum_budget: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    budget_id: Mapped[int | None] = mapped_column(
        ForeignKey("budgets.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    request_status: Mapped[RequestStatus] = mapped_column(
        SQLEnum(RequestStatus, name="request_status_enum", native_enum=True),
        index=True,
        nullable=False,
        default=RequestStatus.PENDING,
    )

    budget: Mapped["Budget | None"] = relationship(back_populates="fabrication_requests")
    requested_parts: Mapped[list["FabricationRequestPart"]] = relationship(
        back_populates="request",
        cascade="all, delete-orphan",
    )
    bay_bookings: Mapped[list["BayBooking"]] = relationship(
        back_populates="request",
    )
    part_transactions: Mapped[list["PartTransaction"]] = relationship(
        back_populates="request",
    )


class FabricationRequestPart(Base):
    """Normalized child table linking fabrication requests to required parts."""

    __tablename__ = "fabrication_request_parts"
    __table_args__ = (
        UniqueConstraint("request_id", "part_id", name="request_part_unique"),
        CheckConstraint("required_quantity > 0", name="required_quantity_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_id: Mapped[int] = mapped_column(
        ForeignKey("fabrication_requests.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    part_id: Mapped[int] = mapped_column(
        ForeignKey("parts.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    required_quantity: Mapped[int] = mapped_column(Integer, nullable=False)

    request: Mapped["FabricationRequest"] = relationship(back_populates="requested_parts")
    part: Mapped["Part"] = relationship(back_populates="request_parts")


class BayBooking(CreatedAtMixin, Base):
    """Fabrication bay reservation with PostgreSQL GiST overlap exclusion."""

    __tablename__ = "bay_bookings"
    __table_args__ = (
        CheckConstraint("end_time > start_time", name="valid_time_range"),
        ExcludeConstraint(
            ("bay_id", "="),
            (literal_column("tstzrange(start_time, end_time, '[)')"), "&&"),
            name="excl_bay_bookings_no_overlap",
            using="gist",
            where=text("booking_status IN ('PENDING', 'CONFIRMED', 'IN_PROGRESS')"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    bay_id: Mapped[int] = mapped_column(
        ForeignKey("fabrication_bays.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    operator_id: Mapped[int] = mapped_column(
        ForeignKey("operators.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    request_id: Mapped[int | None] = mapped_column(
        ForeignKey("fabrication_requests.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    booking_status: Mapped[BookingStatus] = mapped_column(
        SQLEnum(BookingStatus, name="booking_status_enum", native_enum=True),
        index=True,
        nullable=False,
        default=BookingStatus.PENDING,
    )

    bay: Mapped["FabricationBay"] = relationship(back_populates="bookings")
    operator: Mapped["Operator"] = relationship(back_populates="bay_bookings")
    request: Mapped["FabricationRequest | None"] = relationship(back_populates="bay_bookings")
