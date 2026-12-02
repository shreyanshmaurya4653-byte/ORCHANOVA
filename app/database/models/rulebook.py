"""Centralized, versioned factory operational rulebook ORM model."""

from typing import Any

from sqlalchemy import Boolean, CheckConstraint, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, TimestampMixin


class Rulebook(TimestampMixin, Base):
    """Centralized, versioned factory operational rules."""

    __tablename__ = "rulebook"
    __table_args__ = (
        UniqueConstraint("rule_name", "version", name="rule_name_version_unique"),
        CheckConstraint("version >= 1", name="version_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    rule_name: Mapped[str] = mapped_column(String(150), index=True, nullable=False)
    rule_description: Mapped[str] = mapped_column(Text, nullable=False)
    rule_configuration: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_active: Mapped[bool] = mapped_column(Boolean, index=True, nullable=False, default=True)
