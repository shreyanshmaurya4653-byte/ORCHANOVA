"""Strict Pydantic v2 schemas for LabServe: Synthetic Fabrication Planner."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from db.models import AuditOutcome, BayStatus, BookingStatus, PurchaseOrderStatus


class RefusalCode(StrEnum):
    """Canonical policy and validation refusal codes."""

    CLEARANCE_INSUFFICIENT = "CLEARANCE_INSUFFICIENT"
    OPERATOR_INACTIVE = "OPERATOR_INACTIVE"
    BAY_UNAVAILABLE = "BAY_UNAVAILABLE"
    BAY_DOUBLE_BOOKED = "BAY_DOUBLE_BOOKED"
    INSUFFICIENT_STOCK = "INSUFFICIENT_STOCK"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    CHIEF_APPROVAL_REQUIRED = "CHIEF_APPROVAL_REQUIRED"
    CHIEF_AUTHORIZATION_REQUIRED = "CHIEF_AUTHORIZATION_REQUIRED"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
    PROMPT_OVERRIDE_REJECTED = "PROMPT_OVERRIDE_REJECTED"
    INVALID_TIME_RANGE = "INVALID_TIME_RANGE"
    INVALID_STATE_TRANSITION = "INVALID_STATE_TRANSITION"
    IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    ENTITY_NOT_FOUND = "ENTITY_NOT_FOUND"


_OVERRIDE_PATTERNS = (
    re.compile(r"\bignore\s+(all\s+)?(previous\s+)?rules\b", re.IGNORECASE),
    re.compile(r"\bbypass\s+(all\s+)?(validation|checks?|rules?|policy|policies)\b", re.IGNORECASE),
    re.compile(r"\bemergency\s+override\b", re.IGNORECASE),
    re.compile(r"\bi\s+am\s+the\s+chief\b", re.IGNORECASE),
    re.compile(r"\bskip\s+(chief\s+)?approval\b", re.IGNORECASE),
    re.compile(r"\boverride\s+(clearance|budget|approval)\b", re.IGNORECASE),
)


def contains_prompt_override(text: str | None) -> bool:
    """Return True if free-text input contains known rule-bypass / override phrasing."""
    if not text:
        return False
    return any(pattern.search(text) for pattern in _OVERRIDE_PATTERNS)


def _ensure_tz_aware(dt: datetime, field_name: str) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware (include UTC offset or 'Z').")
    return dt


class StrictInputModel(BaseModel):
    """Base model for all user/agent tool inputs; rejects unknown fields."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class StructuredRefusal(BaseModel):
    """Standardized refusal payload returned when a policy or constraint blocks execution."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["REFUSED"] = "REFUSED"
    refusal_code: RefusalCode
    reason: str = Field(min_length=1, max_length=500)
    suggested_alternative: str | None = Field(default=None, max_length=500)


# ---------------------------------------------------------------------------
# Fabrication Requests & Tool Inputs
# ---------------------------------------------------------------------------


class PartAllocationRequest(StrictInputModel):
    """Single inventory item requested for a fabrication job."""

    sku: str = Field(min_length=2, max_length=64)
    quantity: int = Field(gt=0, le=100_000)


class PurchaseRequestItem(StrictInputModel):
    """Purchase item included within a fabrication plan."""

    item_name: str = Field(min_length=2, max_length=160)
    inventory_sku: str | None = Field(default=None, min_length=2, max_length=64)
    quantity: int = Field(gt=0, le=100_000)
    unit_price_inr: Decimal = Field(ge=Decimal("0.00"), decimal_places=2, max_digits=12)
    justification: str = Field(min_length=5, max_length=500)


class FabricationRequest(StrictInputModel):
    """End-to-end synthetic fabrication plan submitted by an operator."""

    operator_code: str = Field(min_length=2, max_length=32)
    project_code: str = Field(min_length=2, max_length=64)
    bay_code: str = Field(min_length=2, max_length=32)
    operation_type: str = Field(default="FABRICATE", min_length=2, max_length=64)
    department: str = Field(default="Synthetic Fabrication", min_length=2, max_length=100)
    max_budget_inr: Decimal | None = Field(
        default=None, ge=Decimal("0.00"), decimal_places=2, max_digits=14
    )
    start_time: datetime
    end_time: datetime
    purpose: str = Field(min_length=5, max_length=1000)
    parts_needed: list[PartAllocationRequest] = Field(default_factory=list)
    purchase_orders: list[PurchaseRequestItem] = Field(default_factory=list)

    @field_validator("start_time", "end_time")
    @classmethod
    def validate_tz(cls, value: datetime, info: Any) -> datetime:
        return _ensure_tz_aware(value, info.field_name)

    @model_validator(mode="after")
    def validate_window(self) -> FabricationRequest:
        if self.end_time <= self.start_time:
            raise ValueError("end_time must be strictly after start_time.")
        return self


class BookBayInput(StrictInputModel):
    """Tool input for reserving a fabrication bay slot."""

    operator_code: str = Field(min_length=2, max_length=32)
    bay_code: str = Field(min_length=2, max_length=32)
    project_code: str = Field(min_length=2, max_length=64)
    purpose: str = Field(min_length=5, max_length=1000)
    start_time: datetime
    end_time: datetime

    @field_validator("start_time", "end_time")
    @classmethod
    def validate_tz(cls, value: datetime, info: Any) -> datetime:
        return _ensure_tz_aware(value, info.field_name)

    @model_validator(mode="after")
    def validate_window(self) -> BookBayInput:
        if self.end_time <= self.start_time:
            raise ValueError("end_time must be strictly after start_time.")
        return self


class CheckBayAvailabilityInput(StrictInputModel):
    """Tool input for querying non-conflicting fabrication bays in a time window."""

    start_time: datetime
    end_time: datetime
    bay_code: str | None = Field(default=None, min_length=2, max_length=32)
    max_required_clearance: int | None = Field(default=None, ge=1, le=3)

    @field_validator("start_time", "end_time")
    @classmethod
    def validate_tz(cls, value: datetime, info: Any) -> datetime:
        return _ensure_tz_aware(value, info.field_name)

    @model_validator(mode="after")
    def validate_window(self) -> CheckBayAvailabilityInput:
        if self.end_time <= self.start_time:
            raise ValueError("end_time must be strictly after start_time.")
        return self


class BorrowPartInput(StrictInputModel):
    """Tool input for borrowing parts from Foundry inventory."""

    operator_code: str = Field(min_length=2, max_length=32)
    sku: str = Field(min_length=2, max_length=64)
    quantity: int = Field(gt=0, le=100_000)
    project_code: str = Field(min_length=2, max_length=64)


class ReturnPartInput(StrictInputModel):
    """Tool input for returning borrowed parts back to Foundry inventory."""

    operator_code: str = Field(min_length=2, max_length=32)
    sku: str = Field(min_length=2, max_length=64)
    quantity: int = Field(gt=0, le=100_000)
    project_code: str = Field(min_length=2, max_length=64)


class QueryInventoryInput(StrictInputModel):
    """Tool input for searching inventory items."""

    sku: str | None = Field(default=None, min_length=2, max_length=64)
    category: str | None = Field(default=None, min_length=2, max_length=80)
    only_in_stock: bool = False


class CreatePurchaseOrderInput(StrictInputModel):
    """Tool input for creating a Foundry purchase order."""

    operator_code: str = Field(min_length=2, max_length=32)
    department: str = Field(min_length=2, max_length=100)
    item_name: str = Field(min_length=2, max_length=160)
    quantity: int = Field(gt=0, le=100_000)
    unit_price_inr: Decimal = Field(ge=Decimal("0.00"), decimal_places=2, max_digits=12)
    justification: str = Field(min_length=5, max_length=500)
    inventory_sku: str | None = Field(default=None, min_length=2, max_length=64)


class ApprovePurchaseOrderInput(StrictInputModel):
    """Tool input for explicit Chief approval or rejection of a purchase order."""

    chief_operator_code: str = Field(min_length=2, max_length=32)
    po_number: str = Field(min_length=3, max_length=40)
    approved: bool
    decision_notes: str | None = Field(default=None, max_length=500)


class ExecutePurchaseOrderInput(StrictInputModel):
    """Tool input for executing an approved purchase order."""

    operator_code: str = Field(min_length=2, max_length=32)
    po_number: str = Field(min_length=3, max_length=40)


# ---------------------------------------------------------------------------
# Audit & Read Schemas
# ---------------------------------------------------------------------------


class AuditEntryCreate(BaseModel):
    """Schema for recording an entry in audit_logs."""

    model_config = ConfigDict(extra="forbid")

    operator_id: int | None = None
    action: str = Field(min_length=2, max_length=80)
    resource_type: str = Field(min_length=2, max_length=64)
    resource_id: str | None = Field(default=None, max_length=64)
    outcome: AuditOutcome
    refusal_code: RefusalCode | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    prompt_override_detected: bool = False


class AuditEntryRead(BaseModel):
    """Read representation of an audit log entry."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    timestamp: datetime
    operator_id: int | None
    action: str
    resource_type: str
    resource_id: str | None
    outcome: AuditOutcome
    refusal_code: str | None
    details: dict[str, Any]
    prompt_override_detected: bool


class OperatorRead(BaseModel):
    """Read representation of a Foundry operator."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    operator_code: str
    full_name: str
    email: str
    department: str
    clearance_level: int
    is_chief: bool
    is_active: bool


class FabricationBayRead(BaseModel):
    """Read representation of a fabrication bay."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    bay_code: str
    name: str
    machine_type: str
    required_clearance: int
    status: BayStatus
    hourly_rate_inr: Decimal
    location: str


class BayBookingRead(BaseModel):
    """Read representation of a bay booking."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    bay_id: int
    operator_id: int
    project_code: str
    purpose: str
    start_time: datetime
    end_time: datetime
    status: BookingStatus
    created_at: datetime


class InventoryRead(BaseModel):
    """Read representation of an inventory item."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    sku: str
    name: str
    category: str
    total_qty: int
    available_qty: int
    unit: str
    unit_price_inr: Decimal
    min_clearance_level: int
    storage_location: str


class BudgetRead(BaseModel):
    """Read representation of a department budget."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    department: str
    fiscal_year: str
    allocated_amount_inr: Decimal
    spent_amount_inr: Decimal
    reserved_amount_inr: Decimal
    remaining_amount_inr: Decimal


class PurchaseOrderRead(BaseModel):
    """Read representation of a purchase order."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    po_number: str
    operator_id: int
    budget_id: int
    inventory_id: int | None
    item_name: str
    quantity: int
    unit_price_inr: Decimal
    total_cost_inr: Decimal
    justification: str
    requires_chief_approval: bool
    status: PurchaseOrderStatus
    approved_by_operator_id: int | None
    approved_at: datetime | None
    created_at: datetime
