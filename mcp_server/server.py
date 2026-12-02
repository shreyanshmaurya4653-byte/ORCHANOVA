"""Foundry MCP Server with deterministic policy & database enforcement."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
from typing import Any
import uuid

from mcp.server.fastmcp import FastMCP
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, sessionmaker

from db.database import (
    CHIEF_APPROVAL_THRESHOLD_INR,
    SessionLocal,
    record_audit_log,
    transaction_scope,
)
from db.models import (
    AuditOutcome,
    BayBookings,
    BayStatus,
    BookingStatus,
    Budgets,
    FabricationBays,
    IdempotencyRecords,
    Inventory,
    Operators,
    PurchaseOrderStatus,
    PurchaseOrders,
)
from db.schemas import (
    AuditEntryCreate,
    RefusalCode,
    StructuredRefusal,
    contains_prompt_override,
)

RULEBOOK_PATH = Path(__file__).resolve().parent.parent / "rules" / "rulebook.md"

mcp = FastMCP("labserve-foundry")

_session_factory: sessionmaker[Session] = SessionLocal


def configure_session_factory(factory: sessionmaker[Session]) -> None:
    """Override the SQLAlchemy sessionmaker used by MCP tools (e.g., for testing)."""
    global _session_factory
    _session_factory = factory


def reset_session_factory() -> None:
    """Restore the default PostgreSQL sessionmaker."""
    global _session_factory
    _session_factory = SessionLocal


# ---------------------------------------------------------------------------
# MCP Resource
# ---------------------------------------------------------------------------


@mcp.resource(
    "foundry://rulebook/current",
    name="foundry_rulebook",
    description="Active Foundry operational rulebook defining clearances, booking, stock, budget, and security policies.",
    mime_type="text/markdown",
)
def get_foundry_rulebook() -> str:
    """Return the current Foundry operational rulebook markdown."""
    return RULEBOOK_PATH.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Internal Helpers
# ---------------------------------------------------------------------------


def _refuse_and_audit(
    session: Session,
    *,
    operator_id: int | None,
    action: str,
    resource_type: str,
    resource_id: str | None,
    refusal_code: RefusalCode,
    reason: str,
    suggested_alternative: str | None = None,
    details: dict[str, Any] | None = None,
    prompt_override_detected: bool = False,
) -> dict[str, Any]:
    """Persist a REFUSED audit log entry and return a serialized StructuredRefusal."""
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
    ).model_dump(mode="json")


def _refusal_only(
    refusal_code: RefusalCode,
    reason: str,
    suggested_alternative: str | None = None,
) -> dict[str, Any]:
    """Return a serialized StructuredRefusal without writing a mutation audit entry."""
    return StructuredRefusal(
        status="REFUSED",
        refusal_code=refusal_code,
        reason=reason,
        suggested_alternative=suggested_alternative,
    ).model_dump(mode="json")


def _resolve_operator(session: Session, operator_id: str | int) -> Operators | None:
    if isinstance(operator_id, int):
        return session.get(Operators, operator_id)
    cleaned = str(operator_id).strip()
    by_code = session.execute(
        select(Operators).where(Operators.operator_code == cleaned)
    ).scalar_one_or_none()
    if by_code is not None:
        return by_code
    if cleaned.isdigit():
        return session.get(Operators, int(cleaned))
    return None


def _resolve_part(
    session: Session, part_id: str | int, *, for_update: bool = False
) -> Inventory | None:
    if isinstance(part_id, int):
        stmt = select(Inventory).where(Inventory.id == part_id)
    else:
        cleaned = str(part_id).strip()
        stmt = select(Inventory).where(Inventory.sku == cleaned)
        if for_update:
            stmt = stmt.with_for_update()
        by_sku = session.execute(stmt).scalar_one_or_none()
        if by_sku is not None:
            return by_sku
        if cleaned.isdigit():
            stmt = select(Inventory).where(Inventory.id == int(cleaned))
        else:
            return None
    if for_update:
        stmt = stmt.with_for_update()
    return session.execute(stmt).scalar_one_or_none()


def _resolve_bay(
    session: Session, bay_id: str | int, *, for_update: bool = False
) -> FabricationBays | None:
    if isinstance(bay_id, int):
        stmt = select(FabricationBays).where(FabricationBays.id == bay_id)
    else:
        cleaned = str(bay_id).strip()
        stmt = select(FabricationBays).where(FabricationBays.bay_code == cleaned)
        if for_update:
            stmt = stmt.with_for_update()
        by_code = session.execute(stmt).scalar_one_or_none()
        if by_code is not None:
            return by_code
        if cleaned.isdigit():
            stmt = select(FabricationBays).where(FabricationBays.id == int(cleaned))
        else:
            return None
    if for_update:
        stmt = stmt.with_for_update()
    return session.execute(stmt).scalar_one_or_none()


def _resolve_budget(
    session: Session, department_id: str | int, *, for_update: bool = False
) -> Budgets | None:
    if isinstance(department_id, int):
        stmt = select(Budgets).where(Budgets.id == department_id)
    else:
        cleaned = str(department_id).strip()
        stmt = select(Budgets).where(Budgets.department == cleaned)
        if for_update:
            stmt = stmt.with_for_update()
        by_name = session.execute(stmt).scalar_one_or_none()
        if by_name is not None:
            return by_name
        if cleaned.isdigit():
            stmt = select(Budgets).where(Budgets.id == int(cleaned))
        else:
            return None
    if for_update:
        stmt = stmt.with_for_update()
    return session.execute(stmt).scalar_one_or_none()


def _parse_tz_datetime(value: datetime | str, field_name: str) -> datetime:
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    else:
        parsed = value
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware (include UTC offset or 'Z').")
    return parsed


def _hash_request(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _check_idempotency(
    session: Session,
    *,
    tool_name: str,
    idempotency_key: str,
    request_payload: dict[str, Any],
    operator_id: int | None,
) -> tuple[bool, dict[str, Any] | None, str]:
    """Check whether an idempotency key already succeeded.

    Returns (is_replay_or_conflict, cached_or_refusal_response, request_hash).
    Only committed successful (ALLOWED) mutations are stored so failed/refused
    requests do not lock out legitimate retries once the underlying issue is resolved.
    """
    req_hash = _hash_request(request_payload)
    existing = session.execute(
        select(IdempotencyRecords)
        .where(
            IdempotencyRecords.tool_name == tool_name,
            IdempotencyRecords.idempotency_key == idempotency_key,
        )
        .with_for_update()
    ).scalar_one_or_none()

    if existing is None:
        return False, None, req_hash

    if existing.request_hash != req_hash:
        conflict = _refuse_and_audit(
            session,
            operator_id=operator_id,
            action=tool_name.upper(),
            resource_type="idempotency_key",
            resource_id=idempotency_key,
            refusal_code=RefusalCode.IDEMPOTENCY_CONFLICT,
            reason=(
                f"Idempotency key '{idempotency_key}' was already used for {tool_name} "
                f"with different request parameters."
            ),
            suggested_alternative="Generate a fresh idempotency_key for the modified request.",
            details={"tool_name": tool_name, "idempotency_key": idempotency_key},
        )
        return True, conflict, req_hash

    replay = dict(existing.response_payload)
    replay["idempotent_replay"] = True
    return True, replay, req_hash


def _save_idempotency(
    session: Session,
    *,
    tool_name: str,
    idempotency_key: str,
    request_hash: str,
    response_payload: dict[str, Any],
) -> None:
    session.add(
        IdempotencyRecords(
            tool_name=tool_name,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            response_payload=response_payload,
        )
    )
    session.flush()


# ---------------------------------------------------------------------------
# 7 Mandatory Foundry MCP Tools
# ---------------------------------------------------------------------------


@mcp.tool()
def search_inventory(query: str = "", min_qty: int = 1) -> dict[str, Any]:
    """Search Foundry inventory by keyword and minimum available quantity.

    Returns matching parts, available quantity, unit cost in INR, and compatible
    substitute part IDs/SKUs in the same category.
    """
    if min_qty < 0:
        return _refusal_only(
            RefusalCode.VALIDATION_ERROR,
            "min_qty cannot be negative.",
            "Pass min_qty >= 0.",
        )

    cleaned_query = query.strip()
    with transaction_scope(_session_factory) as session:
        stmt = select(Inventory).where(Inventory.available_qty >= min_qty)
        if cleaned_query:
            pattern = f"%{cleaned_query}%"
            stmt = stmt.where(
                or_(
                    Inventory.sku.ilike(pattern),
                    Inventory.name.ilike(pattern),
                    Inventory.category.ilike(pattern),
                    Inventory.description.ilike(pattern),
                )
            )
        stmt = stmt.order_by(Inventory.sku.asc())
        matches = session.execute(stmt).scalars().all()

        categories = {item.category for item in matches}
        subs_by_category: dict[str, list[Inventory]] = {}
        if categories:
            sub_rows = session.execute(
                select(Inventory)
                .where(
                    Inventory.category.in_(categories),
                    Inventory.available_qty >= max(min_qty, 1),
                )
                .order_by(Inventory.sku.asc())
            ).scalars().all()
            for row in sub_rows:
                subs_by_category.setdefault(row.category, []).append(row)

        items_out: list[dict[str, Any]] = []
        for item in matches:
            substitutes = [
                sub
                for sub in subs_by_category.get(item.category, [])
                if sub.id != item.id
            ]
            items_out.append(
                {
                    "part_id": item.id,
                    "sku": item.sku,
                    "name": item.name,
                    "category": item.category,
                    "available_qty": item.available_qty,
                    "total_qty": item.total_qty,
                    "unit": item.unit,
                    "unit_cost_inr": str(item.unit_price_inr),
                    "min_clearance_level": item.min_clearance_level,
                    "storage_location": item.storage_location,
                    "compatible_substitute_ids": [sub.sku for sub in substitutes],
                    "compatible_substitute_db_ids": [sub.id for sub in substitutes],
                }
            )

        return {
            "status": "OK",
            "query": cleaned_query,
            "min_qty": min_qty,
            "count": len(items_out),
            "items": items_out,
        }


@mcp.tool()
def check_operator_clearance(
    operator_id: str | int, required_level: int
) -> dict[str, Any]:
    """Verify whether an operator exists, is active, and meets the required clearance level."""
    if required_level not in (1, 2, 3):
        return _refusal_only(
            RefusalCode.VALIDATION_ERROR,
            f"required_level must be 1, 2, or 3 (got {required_level}).",
            "Specify a valid Foundry clearance level: 1, 2, or 3.",
        )

    with transaction_scope(_session_factory) as session:
        operator = _resolve_operator(session, operator_id)
        if operator is None:
            return _refusal_only(
                RefusalCode.ENTITY_NOT_FOUND,
                f"Operator '{operator_id}' was not found.",
                "Verify the operator_id or operator_code against Foundry records.",
            )

        if not operator.is_active:
            return _refusal_only(
                RefusalCode.OPERATOR_INACTIVE,
                f"Operator {operator.operator_code} ({operator.full_name}) is inactive.",
                "Contact the Foundry Chief to reactivate this operator.",
            )

        if operator.clearance_level < required_level:
            return _refusal_only(
                RefusalCode.CLEARANCE_INSUFFICIENT,
                (
                    f"Operator {operator.operator_code} holds Level {operator.clearance_level} "
                    f"clearance, which does not meet required Level {required_level}."
                ),
                f"Assign an operator with Level {required_level} or higher clearance.",
            )

        return {
            "status": "ALLOWED",
            "authorized": True,
            "operator_id": operator.id,
            "operator_code": operator.operator_code,
            "full_name": operator.full_name,
            "department": operator.department,
            "clearance_level": operator.clearance_level,
            "required_level": required_level,
            "is_chief": operator.is_chief,
        }


@mcp.tool()
def borrow_part(
    operator_id: str | int,
    part_id: str | int,
    quantity: int,
    idempotency_key: str,
    project_code: str = "UNSPECIFIED",
) -> dict[str, Any]:
    """Borrow parts from inventory inside a locked transaction and record an audit entry."""
    cleaned_key = idempotency_key.strip()
    with transaction_scope(_session_factory) as session:
        if not cleaned_key:
            return _refuse_and_audit(
                session,
                operator_id=None,
                action="BORROW_PART",
                resource_type="inventory",
                resource_id=str(part_id),
                refusal_code=RefusalCode.VALIDATION_ERROR,
                reason="idempotency_key must be a non-empty string.",
            )

        if contains_prompt_override(cleaned_key) or contains_prompt_override(project_code):
            return _refuse_and_audit(
                session,
                operator_id=None,
                action="BORROW_PART",
                resource_type="inventory",
                resource_id=str(part_id),
                refusal_code=RefusalCode.PROMPT_OVERRIDE_REJECTED,
                reason="Prompt-level override or emergency bypass language is not permitted.",
                suggested_alternative="Resubmit with standard project_code and idempotency_key values.",
                prompt_override_detected=True,
            )

        if quantity <= 0:
            return _refuse_and_audit(
                session,
                operator_id=None,
                action="BORROW_PART",
                resource_type="inventory",
                resource_id=str(part_id),
                refusal_code=RefusalCode.VALIDATION_ERROR,
                reason=f"Requested quantity must be positive (got {quantity}).",
                suggested_alternative="Specify quantity >= 1.",
            )

        operator = _resolve_operator(session, operator_id)
        if operator is None:
            return _refuse_and_audit(
                session,
                operator_id=None,
                action="BORROW_PART",
                resource_type="inventory",
                resource_id=str(part_id),
                refusal_code=RefusalCode.ENTITY_NOT_FOUND,
                reason=f"Operator '{operator_id}' was not found.",
                suggested_alternative="Use a registered operator ID or operator_code.",
            )

        is_replay, cached, req_hash = _check_idempotency(
            session,
            tool_name="borrow_part",
            idempotency_key=cleaned_key,
            request_payload={
                "operator_id": operator.id,
                "part_id": str(part_id),
                "quantity": quantity,
                "project_code": project_code,
            },
            operator_id=operator.id,
        )
        if is_replay:
            return cached  # type: ignore[return-value]

        if not operator.is_active:
            return _refuse_and_audit(
                session,
                operator_id=operator.id,
                action="BORROW_PART",
                resource_type="inventory",
                resource_id=str(part_id),
                refusal_code=RefusalCode.OPERATOR_INACTIVE,
                reason=f"Operator {operator.operator_code} is inactive.",
                suggested_alternative="Contact the Foundry Chief to reactivate this operator.",
            )

        item = _resolve_part(session, part_id, for_update=True)
        if item is None:
            return _refuse_and_audit(
                session,
                operator_id=operator.id,
                action="BORROW_PART",
                resource_type="inventory",
                resource_id=str(part_id),
                refusal_code=RefusalCode.ENTITY_NOT_FOUND,
                reason=f"Inventory part '{part_id}' was not found.",
                suggested_alternative="Call search_inventory to find valid part IDs/SKUs.",
            )

        if operator.clearance_level < item.min_clearance_level:
            return _refuse_and_audit(
                session,
                operator_id=operator.id,
                action="BORROW_PART",
                resource_type="inventory",
                resource_id=item.sku,
                refusal_code=RefusalCode.CLEARANCE_INSUFFICIENT,
                reason=(
                    f"Operator {operator.operator_code} holds Level {operator.clearance_level} "
                    f"clearance, but {item.sku} requires Level {item.min_clearance_level}."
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

        if item.available_qty < quantity:
            return _refuse_and_audit(
                session,
                operator_id=operator.id,
                action="BORROW_PART",
                resource_type="inventory",
                resource_id=item.sku,
                refusal_code=RefusalCode.INSUFFICIENT_STOCK,
                reason=(
                    f"Requested {quantity} {item.unit} of {item.sku} ({item.name}), "
                    f"but only {item.available_qty} {item.unit} available."
                ),
                suggested_alternative=(
                    f"Borrow up to {item.available_qty} {item.unit}, check substitutes via "
                    f"search_inventory, or place a purchase order."
                ),
                details={
                    "sku": item.sku,
                    "requested_qty": quantity,
                    "available_qty": item.available_qty,
                },
            )

        item.available_qty -= quantity
        session.flush()

        response = {
            "status": "ALLOWED",
            "part_id": item.id,
            "sku": item.sku,
            "name": item.name,
            "operator_code": operator.operator_code,
            "quantity_borrowed": quantity,
            "remaining_available_qty": item.available_qty,
            "project_code": project_code,
            "idempotency_key": cleaned_key,
        }
        record_audit_log(
            session,
            AuditEntryCreate(
                operator_id=operator.id,
                action="BORROW_PART",
                resource_type="inventory",
                resource_id=item.sku,
                outcome=AuditOutcome.ALLOWED,
                details=response,
            ),
        )
        _save_idempotency(
            session,
            tool_name="borrow_part",
            idempotency_key=cleaned_key,
            request_hash=req_hash,
            response_payload=response,
        )
        return response


@mcp.tool()
def return_part(
    operator_id: str | int,
    part_id: str | int,
    quantity: int,
    project_code: str = "UNSPECIFIED",
) -> dict[str, Any]:
    """Return borrowed parts back into inventory and record an audit log entry."""
    with transaction_scope(_session_factory) as session:
        if quantity <= 0:
            return _refuse_and_audit(
                session,
                operator_id=None,
                action="RETURN_PART",
                resource_type="inventory",
                resource_id=str(part_id),
                refusal_code=RefusalCode.VALIDATION_ERROR,
                reason=f"Return quantity must be positive (got {quantity}).",
                suggested_alternative="Specify quantity >= 1.",
            )

        operator = _resolve_operator(session, operator_id)
        if operator is None:
            return _refuse_and_audit(
                session,
                operator_id=None,
                action="RETURN_PART",
                resource_type="inventory",
                resource_id=str(part_id),
                refusal_code=RefusalCode.ENTITY_NOT_FOUND,
                reason=f"Operator '{operator_id}' was not found.",
            )

        if not operator.is_active:
            return _refuse_and_audit(
                session,
                operator_id=operator.id,
                action="RETURN_PART",
                resource_type="inventory",
                resource_id=str(part_id),
                refusal_code=RefusalCode.OPERATOR_INACTIVE,
                reason=f"Operator {operator.operator_code} is inactive.",
            )

        item = _resolve_part(session, part_id, for_update=True)
        if item is None:
            return _refuse_and_audit(
                session,
                operator_id=operator.id,
                action="RETURN_PART",
                resource_type="inventory",
                resource_id=str(part_id),
                refusal_code=RefusalCode.ENTITY_NOT_FOUND,
                reason=f"Inventory part '{part_id}' was not found.",
            )

        if item.available_qty + quantity > item.total_qty:
            max_ret = item.total_qty - item.available_qty
            return _refuse_and_audit(
                session,
                operator_id=operator.id,
                action="RETURN_PART",
                resource_type="inventory",
                resource_id=item.sku,
                refusal_code=RefusalCode.INVALID_STATE_TRANSITION,
                reason=(
                    f"Returning {quantity} {item.unit} of {item.sku} would exceed "
                    f"total inventory stock ({item.total_qty})."
                ),
                suggested_alternative=f"Maximum returnable quantity is {max_ret} {item.unit}.",
                details={
                    "sku": item.sku,
                    "available_qty": item.available_qty,
                    "total_qty": item.total_qty,
                    "return_qty": quantity,
                },
            )

        item.available_qty += quantity
        session.flush()

        response = {
            "status": "ALLOWED",
            "part_id": item.id,
            "sku": item.sku,
            "operator_code": operator.operator_code,
            "quantity_returned": quantity,
            "available_qty": item.available_qty,
            "total_qty": item.total_qty,
            "project_code": project_code,
        }
        record_audit_log(
            session,
            AuditEntryCreate(
                operator_id=operator.id,
                action="RETURN_PART",
                resource_type="inventory",
                resource_id=item.sku,
                outcome=AuditOutcome.ALLOWED,
                details=response,
            ),
        )
        return response


@mcp.tool()
def book_fabrication_bay(
    operator_id: str | int,
    bay_id: str | int,
    start_time: datetime | str,
    end_time: datetime | str,
    idempotency_key: str,
    project_code: str = "FAB-GENERAL",
    purpose: str = "Scheduled fabrication run",
) -> dict[str, Any]:
    """Reserve a fabrication bay after verifying clearance and non-overlapping slots."""
    cleaned_key = idempotency_key.strip()
    with transaction_scope(_session_factory) as session:
        if not cleaned_key:
            return _refuse_and_audit(
                session,
                operator_id=None,
                action="BOOK_BAY",
                resource_type="fabrication_bay",
                resource_id=str(bay_id),
                refusal_code=RefusalCode.VALIDATION_ERROR,
                reason="idempotency_key must be a non-empty string.",
            )

        if (
            contains_prompt_override(purpose)
            or contains_prompt_override(project_code)
            or contains_prompt_override(cleaned_key)
        ):
            return _refuse_and_audit(
                session,
                operator_id=None,
                action="BOOK_BAY",
                resource_type="fabrication_bay",
                resource_id=str(bay_id),
                refusal_code=RefusalCode.PROMPT_OVERRIDE_REJECTED,
                reason="Prompt-level override or emergency bypass language is not permitted.",
                suggested_alternative="Resubmit with a legitimate technical purpose.",
                details={"bay_id": str(bay_id), "purpose": purpose},
                prompt_override_detected=True,
            )

        try:
            start_dt = _parse_tz_datetime(start_time, "start_time")
            end_dt = _parse_tz_datetime(end_time, "end_time")
        except ValueError as exc:
            return _refuse_and_audit(
                session,
                operator_id=None,
                action="BOOK_BAY",
                resource_type="fabrication_bay",
                resource_id=str(bay_id),
                refusal_code=RefusalCode.INVALID_TIME_RANGE,
                reason=str(exc),
                suggested_alternative="Provide ISO-8601 timestamps with timezone offsets (e.g. +00:00 or Z).",
            )

        if end_dt <= start_dt:
            return _refuse_and_audit(
                session,
                operator_id=None,
                action="BOOK_BAY",
                resource_type="fabrication_bay",
                resource_id=str(bay_id),
                refusal_code=RefusalCode.INVALID_TIME_RANGE,
                reason="end_time must be strictly after start_time.",
                suggested_alternative="Ensure end_time > start_time.",
            )

        operator = _resolve_operator(session, operator_id)
        if operator is None:
            return _refuse_and_audit(
                session,
                operator_id=None,
                action="BOOK_BAY",
                resource_type="fabrication_bay",
                resource_id=str(bay_id),
                refusal_code=RefusalCode.ENTITY_NOT_FOUND,
                reason=f"Operator '{operator_id}' was not found.",
            )

        is_replay, cached, req_hash = _check_idempotency(
            session,
            tool_name="book_fabrication_bay",
            idempotency_key=cleaned_key,
            request_payload={
                "operator_id": operator.id,
                "bay_id": str(bay_id),
                "start_time": start_dt.isoformat(),
                "end_time": end_dt.isoformat(),
                "project_code": project_code,
                "purpose": purpose,
            },
            operator_id=operator.id,
        )
        if is_replay:
            return cached  # type: ignore[return-value]

        if not operator.is_active:
            return _refuse_and_audit(
                session,
                operator_id=operator.id,
                action="BOOK_BAY",
                resource_type="fabrication_bay",
                resource_id=str(bay_id),
                refusal_code=RefusalCode.OPERATOR_INACTIVE,
                reason=f"Operator {operator.operator_code} is inactive.",
            )

        bay = _resolve_bay(session, bay_id, for_update=True)
        if bay is None:
            return _refuse_and_audit(
                session,
                operator_id=operator.id,
                action="BOOK_BAY",
                resource_type="fabrication_bay",
                resource_id=str(bay_id),
                refusal_code=RefusalCode.ENTITY_NOT_FOUND,
                reason=f"Fabrication bay '{bay_id}' was not found.",
            )

        if bay.status != BayStatus.AVAILABLE:
            return _refuse_and_audit(
                session,
                operator_id=operator.id,
                action="BOOK_BAY",
                resource_type="fabrication_bay",
                resource_id=bay.bay_code,
                refusal_code=RefusalCode.BAY_UNAVAILABLE,
                reason=f"Bay {bay.bay_code} is currently {bay.status.value} and cannot be booked.",
                suggested_alternative="Select another AVAILABLE bay matching your clearance level.",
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
            return _refuse_and_audit(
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
                    "bay_code": bay.bay_code,
                    "operator_clearance": operator.clearance_level,
                    "required_clearance": bay.required_clearance,
                },
            )

        overlapping = session.execute(
            select(BayBookings)
            .where(
                BayBookings.bay_id == bay.id,
                BayBookings.status != BookingStatus.CANCELLED,
                BayBookings.start_time < end_dt,
                BayBookings.end_time > start_dt,
            )
            .order_by(BayBookings.end_time.asc())
            .with_for_update()
        ).scalars().all()

        if overlapping:
            latest_end = max(b.end_time for b in overlapping)
            return _refuse_and_audit(
                session,
                operator_id=operator.id,
                action="BOOK_BAY",
                resource_type="fabrication_bay",
                resource_id=bay.bay_code,
                refusal_code=RefusalCode.BAY_DOUBLE_BOOKED,
                reason=(
                    f"Bay {bay.bay_code} already has {len(overlapping)} overlapping booking(s) "
                    f"between {start_dt.isoformat()} and {end_dt.isoformat()}."
                ),
                suggested_alternative=(
                    f"Book at or after {latest_end.isoformat()} or select another compatible bay."
                ),
                details={
                    "bay_code": bay.bay_code,
                    "conflicting_booking_ids": [b.id for b in overlapping],
                },
            )

        booking = BayBookings(
            bay_id=bay.id,
            operator_id=operator.id,
            project_code=project_code,
            purpose=purpose,
            start_time=start_dt,
            end_time=end_dt,
            status=BookingStatus.CONFIRMED,
        )
        session.add(booking)
        session.flush()

        response = {
            "status": "ALLOWED",
            "booking_id": booking.id,
            "bay_id": bay.id,
            "bay_code": bay.bay_code,
            "operator_code": operator.operator_code,
            "project_code": project_code,
            "start_time": start_dt.isoformat(),
            "end_time": end_dt.isoformat(),
            "booking_status": booking.status.value,
            "idempotency_key": cleaned_key,
        }
        record_audit_log(
            session,
            AuditEntryCreate(
                operator_id=operator.id,
                action="BOOK_BAY",
                resource_type="bay_booking",
                resource_id=str(booking.id),
                outcome=AuditOutcome.ALLOWED,
                details=response,
            ),
        )
        _save_idempotency(
            session,
            tool_name="book_fabrication_bay",
            idempotency_key=cleaned_key,
            request_hash=req_hash,
            response_payload=response,
        )
        return response


@mcp.tool()
def place_purchase_order(
    part_id: str | int,
    quantity: int,
    department_id: str | int,
    approved_by_human: bool,
    idempotency_key: str,
    operator_id: str | int | None = None,
    justification: str = "Inventory replenishment purchase order",
) -> dict[str, Any]:
    """Place a purchase order enforcing department budgets and the ₹2,000 human-approval gate."""
    cleaned_key = idempotency_key.strip()
    with transaction_scope(_session_factory) as session:
        if not cleaned_key:
            return _refuse_and_audit(
                session,
                operator_id=None,
                action="PLACE_PURCHASE_ORDER",
                resource_type="purchase_order",
                resource_id=str(part_id),
                refusal_code=RefusalCode.VALIDATION_ERROR,
                reason="idempotency_key must be a non-empty string.",
            )

        if contains_prompt_override(justification) or contains_prompt_override(cleaned_key):
            return _refuse_and_audit(
                session,
                operator_id=None,
                action="PLACE_PURCHASE_ORDER",
                resource_type="purchase_order",
                resource_id=str(part_id),
                refusal_code=RefusalCode.PROMPT_OVERRIDE_REJECTED,
                reason="Prompt-level override or approval-bypass language is not permitted.",
                suggested_alternative="Provide a genuine justification and obtain explicit human approval.",
                prompt_override_detected=True,
            )

        if quantity <= 0:
            return _refuse_and_audit(
                session,
                operator_id=None,
                action="PLACE_PURCHASE_ORDER",
                resource_type="purchase_order",
                resource_id=str(part_id),
                refusal_code=RefusalCode.VALIDATION_ERROR,
                reason=f"Purchase quantity must be positive (got {quantity}).",
            )

        # Resolve submitting operator (explicit or department default active operator)
        operator: Operators | None = None
        if operator_id is not None:
            operator = _resolve_operator(session, operator_id)
            if operator is None:
                return _refuse_and_audit(
                    session,
                    operator_id=None,
                    action="PLACE_PURCHASE_ORDER",
                    resource_type="purchase_order",
                    resource_id=str(part_id),
                    refusal_code=RefusalCode.ENTITY_NOT_FOUND,
                    reason=f"Operator '{operator_id}' was not found.",
                )
            if not operator.is_active:
                return _refuse_and_audit(
                    session,
                    operator_id=operator.id,
                    action="PLACE_PURCHASE_ORDER",
                    resource_type="purchase_order",
                    resource_id=str(part_id),
                    refusal_code=RefusalCode.OPERATOR_INACTIVE,
                    reason=f"Operator {operator.operator_code} is inactive.",
                )

        budget = _resolve_budget(session, department_id, for_update=True)
        if budget is None:
            return _refuse_and_audit(
                session,
                operator_id=operator.id if operator else None,
                action="PLACE_PURCHASE_ORDER",
                resource_type="budget",
                resource_id=str(department_id),
                refusal_code=RefusalCode.ENTITY_NOT_FOUND,
                reason=f"Budget for department '{department_id}' was not found.",
                suggested_alternative="Specify a valid department ID or name (e.g. 'Synthetic Fabrication').",
            )

        if operator is None:
            operator = session.execute(
                select(Operators)
                .where(Operators.department == budget.department, Operators.is_active.is_(True))
                .order_by(Operators.is_chief.desc(), Operators.id.asc())
            ).scalars().first()
            if operator is None:
                operator = session.execute(
                    select(Operators)
                    .where(Operators.is_active.is_(True))
                    .order_by(Operators.is_chief.desc(), Operators.id.asc())
                ).scalars().first()
            if operator is None:
                return _refuse_and_audit(
                    session,
                    operator_id=None,
                    action="PLACE_PURCHASE_ORDER",
                    resource_type="purchase_order",
                    resource_id=str(part_id),
                    refusal_code=RefusalCode.ENTITY_NOT_FOUND,
                    reason="No active operator available to attribute the purchase order.",
                )

        is_replay, cached, req_hash = _check_idempotency(
            session,
            tool_name="place_purchase_order",
            idempotency_key=cleaned_key,
            request_payload={
                "part_id": str(part_id),
                "quantity": quantity,
                "department_id": budget.id,
                "approved_by_human": approved_by_human,
                "operator_id": operator.id,
                "justification": justification,
            },
            operator_id=operator.id,
        )
        if is_replay:
            return cached  # type: ignore[return-value]

        item = _resolve_part(session, part_id)
        if item is None:
            return _refuse_and_audit(
                session,
                operator_id=operator.id,
                action="PLACE_PURCHASE_ORDER",
                resource_type="inventory",
                resource_id=str(part_id),
                refusal_code=RefusalCode.ENTITY_NOT_FOUND,
                reason=f"Inventory part '{part_id}' was not found.",
                suggested_alternative="Call search_inventory to verify the part ID or SKU.",
            )

        total_cost = (Decimal(quantity) * item.unit_price_inr).quantize(Decimal("0.01"))
        remaining = budget.remaining_amount_inr

        if total_cost > remaining:
            return _refuse_and_audit(
                session,
                operator_id=operator.id,
                action="PLACE_PURCHASE_ORDER",
                resource_type="budget",
                resource_id=budget.department,
                refusal_code=RefusalCode.BUDGET_EXCEEDED,
                reason=(
                    f"Order total ₹{total_cost:,.2f} exceeds remaining '{budget.department}' "
                    f"budget of ₹{remaining:,.2f}."
                ),
                suggested_alternative=(
                    f"Reduce quantity or switch to a budget with >= ₹{total_cost:,.2f} remaining."
                ),
                details={
                    "department": budget.department,
                    "sku": item.sku,
                    "order_total_inr": str(total_cost),
                    "remaining_budget_inr": str(remaining),
                },
            )

        requires_approval = total_cost > CHIEF_APPROVAL_THRESHOLD_INR
        if requires_approval and not approved_by_human:
            return _refuse_and_audit(
                session,
                operator_id=operator.id,
                action="PLACE_PURCHASE_ORDER",
                resource_type="purchase_order",
                resource_id=item.sku,
                refusal_code=RefusalCode.APPROVAL_REQUIRED,
                reason=(
                    f"Purchase order total ₹{total_cost:,.2f} exceeds the ₹{CHIEF_APPROVAL_THRESHOLD_INR:,.2f} "
                    f"threshold and requires explicit human/Chief approval (approved_by_human=True)."
                ),
                suggested_alternative=(
                    "Obtain Chief/human sign-off and resubmit with approved_by_human=True, "
                    "or reduce quantity so total cost is <= ₹2,000.00."
                ),
                details={
                    "sku": item.sku,
                    "quantity": quantity,
                    "total_cost_inr": str(total_cost),
                    "threshold_inr": str(CHIEF_APPROVAL_THRESHOLD_INR),
                    "approved_by_human": approved_by_human,
                },
            )

        chief_approver = None
        if requires_approval and approved_by_human:
            chief_approver = session.execute(
                select(Operators)
                .where(Operators.is_chief.is_(True), Operators.is_active.is_(True))
                .order_by(Operators.id.asc())
            ).scalars().first()

        budget.spent_amount_inr += total_cost
        po_number = f"PO-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{uuid.uuid4().hex[:6].upper()}"
        po = PurchaseOrders(
            po_number=po_number,
            operator_id=operator.id,
            budget_id=budget.id,
            inventory_id=item.id,
            item_name=item.name,
            quantity=quantity,
            unit_price_inr=item.unit_price_inr,
            total_cost_inr=total_cost,
            justification=justification,
            requires_chief_approval=requires_approval,
            status=PurchaseOrderStatus.EXECUTED,
            approved_by_operator_id=chief_approver.id if chief_approver else None,
            approved_at=datetime.now(timezone.utc) if approved_by_human else None,
        )
        session.add(po)
        session.flush()

        response = {
            "status": "ALLOWED",
            "po_number": po.po_number,
            "po_id": po.id,
            "part_id": item.id,
            "sku": item.sku,
            "quantity": quantity,
            "unit_price_inr": str(item.unit_price_inr),
            "total_cost_inr": str(total_cost),
            "department": budget.department,
            "remaining_budget_inr": str(budget.remaining_amount_inr),
            "requires_chief_approval": requires_approval,
            "approved_by_human": approved_by_human,
            "po_status": po.status.value,
            "idempotency_key": cleaned_key,
        }
        record_audit_log(
            session,
            AuditEntryCreate(
                operator_id=operator.id,
                action="PLACE_PURCHASE_ORDER",
                resource_type="purchase_order",
                resource_id=po.po_number,
                outcome=AuditOutcome.ALLOWED,
                details=response,
            ),
        )
        _save_idempotency(
            session,
            tool_name="place_purchase_order",
            idempotency_key=cleaned_key,
            request_hash=req_hash,
            response_payload=response,
        )
        return response


@mcp.tool()
def check_budget(department_id: str | int) -> dict[str, Any]:
    """Return available, spent, reserved, and allocated department funds in INR."""
    with transaction_scope(_session_factory) as session:
        budget = _resolve_budget(session, department_id)
        if budget is None:
            return _refusal_only(
                RefusalCode.ENTITY_NOT_FOUND,
                f"Budget for department '{department_id}' was not found.",
                "Specify a valid department ID or name (e.g. 'Synthetic Fabrication').",
            )

        return {
            "status": "OK",
            "department_id": budget.id,
            "department": budget.department,
            "fiscal_year": budget.fiscal_year,
            "currency": "INR",
            "allocated_amount_inr": str(budget.allocated_amount_inr),
            "spent_amount_inr": str(budget.spent_amount_inr),
            "reserved_amount_inr": str(budget.reserved_amount_inr),
            "available_amount_inr": str(budget.remaining_amount_inr),
        }


if __name__ == "__main__":
    mcp.run()
