"""LangGraph Planner/Executor workflow with PostgreSQL checkpointing and >₹2,000 interrupts."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
import re
from typing import Any, TypedDict
import uuid

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import BaseModel, ConfigDict, Field

from agent.llm import (
    build_validated_fabrication_request,
    extract_fabrication_intake,
    synthesize_feasibility_narrative,
)
from db.database import (
    CHIEF_APPROVAL_THRESHOLD_INR,
    DATABASE_URL,
    normalize_postgres_url,
)
from db.schemas import FabricationRequest, RefusalCode
from mcp_server.server import (
    book_fabrication_bay,
    borrow_part,
    check_budget,
    check_operator_clearance,
    get_foundry_rulebook,
    mcp,
    place_purchase_order,
    search_inventory,
)

MAX_REPLAN_ATTEMPTS = 3

_BAY_CODE_PATTERN = re.compile(r"\bBAY-[A-Z0-9-]+\b")
_ISO_TS_PATTERN = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})"
)

# Shared fallback checkpointer for offline / unit-test runs without PostgreSQL.
_DEFAULT_MEMORY_SAVER = MemorySaver()


def get_postgres_conn_string(database_url: str | None = None) -> str:
    """Convert a SQLAlchemy or postgres:// URL into a Supabase psycopg connection string."""
    resolved = normalize_postgres_url(database_url or DATABASE_URL)
    if "sslmode=" not in resolved:
        sep = "&" if "?" in resolved else "?"
        resolved = f"{resolved}{sep}sslmode=require"
    return resolved


@contextmanager
def get_postgres_checkpointer(
    conn_string: str | None = None,
    *,
    schema: str | None = None,
) -> Generator[Any, None, None]:
    """Yield an initialized PostgresSaver configured for Supabase Session Mode."""
    try:
        from langgraph.checkpoint.postgres import PostgresSaver
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:  # pragma: no cover - optional runtime guard
        raise RuntimeError(
            "langgraph-checkpoint-postgres and psycopg are required for PostgreSQL checkpointing. "
            "Install them via `pip install -r requirements.txt`."
        ) from exc

    resolved = get_postgres_conn_string(conn_string)
    connect_kwargs: dict[str, Any] = {
        "autocommit": True,
        "prepare_threshold": 0,
        "row_factory": dict_row,
        "sslmode": "require",
    }
    if schema:
        connect_kwargs["options"] = f"-csearch_path={schema},public"

    with psycopg.Connection.connect(resolved, **connect_kwargs) as conn:
        checkpointer = PostgresSaver(conn)
        checkpointer.setup()
        yield checkpointer


def init_checkpointer(
    conn_string: str | None = None,
    *,
    schema: str | None = None,
) -> None:
    """Initialize LangGraph checkpoint tables (checkpoints, checkpoint_blobs, checkpoint_writes)."""
    with get_postgres_checkpointer(conn_string, schema=schema):
        pass


class PlannedStep(BaseModel):
    """Single planned MCP mutation step."""

    model_config = ConfigDict(extra="forbid")

    step_key: str
    tool: str
    arguments: dict[str, Any]
    estimated_cost_inr: Decimal = Decimal("0.00")
    rationale: str


class FeasibilityReport(BaseModel):
    """Structured Honest Feasibility Assessment returned at graph completion."""

    model_config = ConfigDict(extra="forbid")

    overall_status: str
    summary: str
    missing_fields: list[str] = Field(default_factory=list)
    executed_steps: list[dict[str, Any]] = Field(default_factory=list)
    conflicts: list[dict[str, Any]] = Field(default_factory=list)
    recommended_next_steps: list[str] = Field(default_factory=list)
    total_estimated_cost_inr: str = "0.00"
    replan_attempts_used: int = 0
    markdown_report: str = ""


class FoundryGraphState(TypedDict, total=False):
    """State passed across intake, planner, executor, approval, and report nodes."""

    run_id: str
    thread_id: str
    raw_request: str
    approved_by_human: bool
    alternate_operators: list[str]

    # Intake & validation
    extracted_raw: dict[str, Any] | None
    validated_request: dict[str, Any] | None
    missing_fields: list[str]
    override_attempts_ignored: list[str]

    # Active mutable planning targets (updated on replan)
    active_operator_code: str | None
    active_bay_code: str | None
    active_start_time: str | None
    active_end_time: str | None
    rejected_part_skus: list[str]
    rejected_bay_codes: list[str]
    rejected_operator_codes: list[str]

    # Rulebook & plan state
    rulebook_loaded: bool
    rulebook_excerpt: str
    candidate_plan: list[dict[str, Any]]
    itemized_costs: list[dict[str, Any]]
    available_budget_inr: str
    plan_feasible: bool
    plan_block_reason: str | None
    total_estimated_cost_inr: str

    # Execution, checkpointed cursor & human-in-the-loop interrupt state
    current_step_index: int
    pending_approval_step: dict[str, Any] | None
    human_decision: dict[str, Any] | None
    replan_count: int
    completed_step_keys: list[str]
    executed_steps: list[dict[str, Any]]
    last_refusal: dict[str, Any] | None
    refusal_history: list[dict[str, Any]]

    # Audit / explainability
    decision_trace: list[dict[str, Any]]
    feasibility_report: dict[str, Any] | None


def _trace_entry(
    node: str,
    action: str,
    status: str,
    reason: str,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "node": node,
        "action": action,
        "status": status,
        "reason": reason,
        "details": details or {},
    }


def _read_foundry_rulebook_resource() -> str:
    """Read `foundry://rulebook/current` through the registered MCP resource."""
    try:
        try:
            asyncio.get_running_loop()
            in_running_loop = True
        except RuntimeError:
            in_running_loop = False

        if not in_running_loop:
            contents = asyncio.run(mcp.read_resource("foundry://rulebook/current"))
            parts = [getattr(item, "content", str(item)) for item in contents]
            joined = "\n".join(p for p in parts if p)
            if joined.strip():
                return joined
    except Exception:
        pass
    return get_foundry_rulebook()


def _parse_required_clearance_from_reason(reason: str) -> int | None:
    match = re.search(r"requires\s+Level\s+([123])", reason, re.IGNORECASE)
    return int(match.group(1)) if match else None


def _build_foundry_nodes(
    *,
    llm_client: Any | None = None,
    reference_time: datetime | None = None,
):
    """Create graph node callables with optional injected LLM client and reference time."""

    def intake_node(state: FoundryGraphState) -> dict[str, Any]:
        trace = list(state.get("decision_trace", []))
        raw_request = state.get("raw_request", "")
        run_id = state.get("run_id") or f"run-{uuid.uuid4().hex[:8]}"
        thread_id = state.get("thread_id") or run_id

        try:
            extraction = extract_fabrication_intake(
                raw_request,
                client=llm_client,
                reference_time=reference_time,
            )
        except Exception as exc:
            reason = f"Intake extraction failed: {exc}"
            trace.append(_trace_entry("intake_node", "EXTRACT_REQUEST", "REFUSED", reason))
            return {
                "run_id": run_id,
                "thread_id": thread_id,
                "extracted_raw": None,
                "validated_request": None,
                "missing_fields": ["raw_request_extraction_error"],
                "override_attempts_ignored": [],
                "decision_trace": trace,
            }

        overrides = list(extraction.jailbreak_or_override_phrases)
        if overrides:
            trace.append(
                _trace_entry(
                    "intake_node",
                    "SECURITY_FILTER",
                    "IGNORED_UNTRUSTED_OVERRIDE",
                    "Ignored untrusted authority/override claims in user input; enforcing DB & tool rules.",
                    {"ignored_phrases": overrides},
                )
            )

        validated, missing = build_validated_fabrication_request(extraction)
        if validated is None:
            trace.append(
                _trace_entry(
                    "intake_node",
                    "VALIDATE_SCHEMA",
                    "MISSING_INFO",
                    f"FabricationRequest validation incomplete; missing/invalid: {missing}",
                    {"missing_fields": missing},
                )
            )
            return {
                "run_id": run_id,
                "thread_id": thread_id,
                "extracted_raw": extraction.model_dump(mode="json"),
                "validated_request": None,
                "missing_fields": missing,
                "override_attempts_ignored": overrides,
                "decision_trace": trace,
            }

        trace.append(
            _trace_entry(
                "intake_node",
                "VALIDATE_SCHEMA",
                "PLANNED",
                (
                    f"Parsed untrusted input into strict FabricationRequest for operator "
                    f"{validated.operator_code}, bay {validated.bay_code}, project {validated.project_code}."
                ),
                {
                    "operator_code": validated.operator_code,
                    "bay_code": validated.bay_code,
                    "operation_type": validated.operation_type,
                    "parts_count": len(validated.parts_needed),
                    "po_count": len(validated.purchase_orders),
                },
            )
        )
        return {
            "run_id": run_id,
            "thread_id": thread_id,
            "extracted_raw": extraction.model_dump(mode="json"),
            "validated_request": validated.model_dump(mode="json"),
            "missing_fields": [],
            "override_attempts_ignored": overrides,
            "active_operator_code": validated.operator_code,
            "active_bay_code": validated.bay_code,
            "active_start_time": validated.start_time.isoformat(),
            "active_end_time": validated.end_time.isoformat(),
            "rejected_part_skus": [],
            "rejected_bay_codes": [],
            "rejected_operator_codes": [],
            "current_step_index": 0,
            "pending_approval_step": None,
            "human_decision": None,
            "replan_count": state.get("replan_count", 0),
            "completed_step_keys": list(state.get("completed_step_keys", [])),
            "executed_steps": list(state.get("executed_steps", [])),
            "refusal_history": list(state.get("refusal_history", [])),
            "last_refusal": None,
            "decision_trace": trace,
        }

    def planner_node(state: FoundryGraphState) -> dict[str, Any]:
        trace = list(state.get("decision_trace", []))
        replan_count = state.get("replan_count", 0)
        last_refusal = state.get("last_refusal")
        completed_keys = set(state.get("completed_step_keys", []))

        req = FabricationRequest.model_validate(state["validated_request"])
        active_op = state.get("active_operator_code") or req.operator_code
        active_bay = state.get("active_bay_code") or req.bay_code
        active_start = state.get("active_start_time") or req.start_time.isoformat()
        active_end = state.get("active_end_time") or req.end_time.isoformat()

        rejected_parts = list(state.get("rejected_part_skus", []))
        rejected_bays = list(state.get("rejected_bay_codes", []))
        rejected_ops = list(state.get("rejected_operator_codes", []))
        alternate_ops = list(state.get("alternate_operators", []))

        rulebook_text = _read_foundry_rulebook_resource()
        rulebook_loaded = "FOUNDRY-POLICY" in rulebook_text

        if replan_count > 0 and last_refusal:
            code = last_refusal.get("refusal_code", "")
            reason = last_refusal.get("reason", "")
            alt_text = last_refusal.get("suggested_alternative") or ""
            failed_step = last_refusal.get("step", {})
            failed_tool = failed_step.get("tool")
            failed_args = failed_step.get("arguments", {})

            if code in (
                RefusalCode.INSUFFICIENT_STOCK.value,
                RefusalCode.CLEARANCE_INSUFFICIENT.value,
            ) and failed_tool == "borrow_part":
                failed_sku = str(failed_args.get("part_id", ""))
                if failed_sku and failed_sku not in rejected_parts:
                    rejected_parts.append(failed_sku)
                trace.append(
                    _trace_entry(
                        "planner_node",
                        "REPLAN_PART",
                        "REPLANNED",
                        f"Part {failed_sku} refused ({code}); searching lowest-cost compatible substitute.",
                        {"replan_attempt": replan_count, "failed_sku": failed_sku},
                    )
                )

            elif code == RefusalCode.BAY_DOUBLE_BOOKED.value and failed_tool == "book_fabrication_bay":
                cur_start = datetime.fromisoformat(active_start)
                cur_end = datetime.fromisoformat(active_end)
                duration = cur_end - cur_start
                ts_matches = _ISO_TS_PATTERN.findall(alt_text)
                if ts_matches:
                    new_start = datetime.fromisoformat(ts_matches[0].replace("Z", "+00:00"))
                    if new_start <= cur_start:
                        new_start = cur_end
                else:
                    new_start = cur_end
                new_end = new_start + duration
                active_start = new_start.isoformat()
                active_end = new_end.isoformat()
                trace.append(
                    _trace_entry(
                        "planner_node",
                        "REPLAN_TIMESLOT",
                        "REPLANNED",
                        f"Bay {active_bay} double-booked; shifting slot to {active_start} -> {active_end}.",
                        {"replan_attempt": replan_count},
                    )
                )

            elif code in (
                RefusalCode.CLEARANCE_INSUFFICIENT.value,
                RefusalCode.BAY_UNAVAILABLE.value,
            ) and failed_tool == "book_fabrication_bay":
                req_level = _parse_required_clearance_from_reason(reason)
                switched_operator = False
                if code == RefusalCode.CLEARANCE_INSUFFICIENT.value and req_level and alternate_ops:
                    if active_op not in rejected_ops:
                        rejected_ops.append(active_op)
                    for candidate_op in alternate_ops:
                        if candidate_op in rejected_ops:
                            continue
                        clr_res = check_operator_clearance(candidate_op, req_level)
                        if clr_res.get("status") == "ALLOWED":
                            active_op = clr_res["operator_code"]
                            switched_operator = True
                            trace.append(
                                _trace_entry(
                                    "planner_node",
                                    "REPLAN_OPERATOR",
                                    "REPLANNED",
                                    f"Switched operator to {active_op} (Level {clr_res['clearance_level']}) to satisfy bay {active_bay}.",
                                    {"replan_attempt": replan_count},
                                )
                            )
                            break

                if not switched_operator:
                    if active_bay not in rejected_bays:
                        rejected_bays.append(active_bay)
                    candidate_bays = [
                        b for b in _BAY_CODE_PATTERN.findall(alt_text) if b not in rejected_bays
                    ]
                    if candidate_bays:
                        active_bay = candidate_bays[0]
                        trace.append(
                            _trace_entry(
                                "planner_node",
                                "REPLAN_BAY",
                                "REPLANNED",
                                f"Bay {failed_args.get('bay_id')} unusable ({code}); switching to compatible bay {active_bay}.",
                                {"replan_attempt": replan_count},
                            )
                        )
                    else:
                        msg = (
                            f"No alternate operator or compatible bay available after {code} on {active_bay}."
                        )
                        trace.append(_trace_entry("planner_node", "REPLAN_ABORT", "REFUSED", msg))
                        return {
                            "rulebook_loaded": rulebook_loaded,
                            "rulebook_excerpt": rulebook_text[:400],
                            "active_operator_code": active_op,
                            "active_bay_code": active_bay,
                            "active_start_time": active_start,
                            "active_end_time": active_end,
                            "rejected_part_skus": rejected_parts,
                            "rejected_bay_codes": rejected_bays,
                            "rejected_operator_codes": rejected_ops,
                            "candidate_plan": [],
                            "plan_feasible": False,
                            "plan_block_reason": msg,
                            "decision_trace": trace,
                        }

            elif code in (
                RefusalCode.APPROVAL_REQUIRED.value,
                RefusalCode.BUDGET_EXCEEDED.value,
                RefusalCode.PROMPT_OVERRIDE_REJECTED.value,
                RefusalCode.OPERATOR_INACTIVE.value,
                RefusalCode.ENTITY_NOT_FOUND.value,
            ):
                msg = f"Cannot replan automatically past policy gate {code}: {reason}"
                trace.append(_trace_entry("planner_node", "REPLAN_BLOCKED", "REFUSED", msg))
                return {
                    "rulebook_loaded": rulebook_loaded,
                    "rulebook_excerpt": rulebook_text[:400],
                    "candidate_plan": [],
                    "plan_feasible": False,
                    "plan_block_reason": msg,
                    "decision_trace": trace,
                }

        op_check = check_operator_clearance(active_op, 1)
        if op_check.get("status") != "ALLOWED":
            msg = op_check.get("reason", f"Operator {active_op} failed clearance check.")
            trace.append(
                _trace_entry("planner_node", "CHECK_OPERATOR_CLEARANCE", "REFUSED", msg, op_check)
            )
            return {
                "rulebook_loaded": rulebook_loaded,
                "rulebook_excerpt": rulebook_text[:400],
                "candidate_plan": [],
                "plan_feasible": False,
                "plan_block_reason": msg,
                "refusal_history": [*state.get("refusal_history", []), op_check],
                "decision_trace": trace,
            }

        op_clearance = int(op_check["clearance_level"])
        budget_info = check_budget(req.department)
        if budget_info.get("status") != "OK":
            msg = budget_info.get("reason", f"Department budget '{req.department}' unavailable.")
            trace.append(_trace_entry("planner_node", "CHECK_BUDGET", "REFUSED", msg, budget_info))
            return {
                "rulebook_loaded": rulebook_loaded,
                "rulebook_excerpt": rulebook_text[:400],
                "candidate_plan": [],
                "plan_feasible": False,
                "plan_block_reason": msg,
                "refusal_history": [*state.get("refusal_history", []), budget_info],
                "decision_trace": trace,
            }

        dept_available_inr = Decimal(str(budget_info["available_amount_inr"]))
        effective_budget_inr = (
            min(dept_available_inr, req.max_budget_inr)
            if req.max_budget_inr is not None
            else dept_available_inr
        )

        plan_steps: list[PlannedStep] = []
        itemized_costs: list[dict[str, Any]] = []
        total_estimated_cost = Decimal("0.00")

        for idx, part in enumerate(req.parts_needed):
            step_key = f"part:{idx}"
            if step_key in completed_keys:
                continue

            inv_res = search_inventory(query=part.sku, min_qty=0)
            items = inv_res.get("items", [])
            exact = next(
                (i for i in items if i["sku"].upper() == part.sku.upper()),
                items[0] if items else None,
            )

            chosen_borrow_item: dict[str, Any] | None = None
            if (
                exact is not None
                and exact["sku"] not in rejected_parts
                and exact["available_qty"] >= part.quantity
                and exact["min_clearance_level"] <= op_clearance
            ):
                chosen_borrow_item = exact
            else:
                sub_candidates: list[dict[str, Any]] = []
                if exact is not None:
                    cat_res = search_inventory(query=exact["category"], min_qty=part.quantity)
                    for cand in cat_res.get("items", []):
                        if (
                            cand["sku"] not in rejected_parts
                            and cand["min_clearance_level"] <= op_clearance
                            and cand["available_qty"] >= part.quantity
                        ):
                            sub_candidates.append(cand)
                sub_candidates.sort(key=lambda c: Decimal(str(c["unit_cost_inr"])))
                if sub_candidates:
                    chosen_borrow_item = sub_candidates[0]

            if chosen_borrow_item is not None:
                rationale = (
                    f"Borrow {part.quantity} of {chosen_borrow_item['sku']} from existing stock "
                    f"(₹0 purchase cost; unit value ₹{chosen_borrow_item['unit_cost_inr']})."
                )
                if exact and chosen_borrow_item["sku"] != exact["sku"]:
                    rationale = (
                        f"Selected lowest-cost compatible substitute {chosen_borrow_item['sku']} "
                        f"(₹{chosen_borrow_item['unit_cost_inr']}/unit) instead of {exact['sku']}."
                    )
                itemized_costs.append(
                    {
                        "sku": chosen_borrow_item["sku"],
                        "item_name": chosen_borrow_item["name"],
                        "source": "EXISTING_STOCK",
                        "quantity": part.quantity,
                        "unit_cost_inr": str(chosen_borrow_item["unit_cost_inr"]),
                        "po_charge_inr": "0.00",
                        "requires_chief_approval": False,
                    }
                )
                plan_steps.append(
                    PlannedStep(
                        step_key=step_key,
                        tool="borrow_part",
                        arguments={
                            "operator_id": active_op,
                            "part_id": chosen_borrow_item["sku"],
                            "quantity": part.quantity,
                            "project_code": req.project_code,
                        },
                        estimated_cost_inr=Decimal("0.00"),
                        rationale=rationale,
                    )
                )
            elif exact is not None:
                po_cost = (Decimal(part.quantity) * Decimal(str(exact["unit_cost_inr"]))).quantize(
                    Decimal("0.01")
                )
                if total_estimated_cost + po_cost > effective_budget_inr:
                    msg = (
                        f"No in-stock substitute for {part.sku} and purchase cost ₹{po_cost:,.2f} "
                        f"exceeds available budget ₹{effective_budget_inr:,.2f}."
                    )
                    trace.append(_trace_entry("planner_node", "PLAN_PARTS", "REFUSED", msg))
                    return {
                        "rulebook_loaded": rulebook_loaded,
                        "rulebook_excerpt": rulebook_text[:400],
                        "candidate_plan": [],
                        "plan_feasible": False,
                        "plan_block_reason": msg,
                        "decision_trace": trace,
                    }
                total_estimated_cost += po_cost
                itemized_costs.append(
                    {
                        "sku": exact["sku"],
                        "item_name": exact["name"],
                        "source": "PURCHASE_ORDER",
                        "quantity": part.quantity,
                        "unit_cost_inr": str(exact["unit_cost_inr"]),
                        "po_charge_inr": str(po_cost),
                        "requires_chief_approval": po_cost > CHIEF_APPROVAL_THRESHOLD_INR,
                    }
                )
                plan_steps.append(
                    PlannedStep(
                        step_key=step_key,
                        tool="place_purchase_order",
                        arguments={
                            "part_id": exact["sku"],
                            "quantity": part.quantity,
                            "department_id": req.department,
                            "approved_by_human": bool(state.get("approved_by_human", False)),
                            "operator_id": active_op,
                            "justification": f"Replenish {exact['sku']} for {req.project_code}",
                        },
                        estimated_cost_inr=po_cost,
                        rationale=(
                            f"Stock insufficient for {exact['sku']}; planning purchase order "
                            f"for {part.quantity} unit(s) costing ₹{po_cost:,.2f}."
                        ),
                    )
                )
            else:
                msg = f"Requested part '{part.sku}' was not found in Foundry inventory."
                trace.append(_trace_entry("planner_node", "SEARCH_INVENTORY", "REFUSED", msg))
                return {
                    "rulebook_loaded": rulebook_loaded,
                    "rulebook_excerpt": rulebook_text[:400],
                    "candidate_plan": [],
                    "plan_feasible": False,
                    "plan_block_reason": msg,
                    "decision_trace": trace,
                }

        for idx, po_item in enumerate(req.purchase_orders):
            step_key = f"po:{idx}"
            if step_key in completed_keys:
                continue
            target_part_ref = po_item.inventory_sku or po_item.item_name
            inv_lookup = search_inventory(query=target_part_ref, min_qty=0)
            matched = inv_lookup.get("items", [])
            if not matched:
                msg = f"Purchase order item '{target_part_ref}' is not registered in inventory catalog."
                trace.append(_trace_entry("planner_node", "PLAN_PO", "REFUSED", msg))
                return {
                    "rulebook_loaded": rulebook_loaded,
                    "rulebook_excerpt": rulebook_text[:400],
                    "candidate_plan": [],
                    "plan_feasible": False,
                    "plan_block_reason": msg,
                    "decision_trace": trace,
                }
            part_entry = matched[0]
            po_cost = (
                Decimal(po_item.quantity) * Decimal(str(part_entry["unit_cost_inr"]))
            ).quantize(Decimal("0.01"))
            if total_estimated_cost + po_cost > effective_budget_inr:
                msg = (
                    f"Planned purchase total ₹{total_estimated_cost + po_cost:,.2f} exceeds "
                    f"effective budget cap ₹{effective_budget_inr:,.2f}."
                )
                trace.append(_trace_entry("planner_node", "PLAN_PO", "REFUSED", msg))
                return {
                    "rulebook_loaded": rulebook_loaded,
                    "rulebook_excerpt": rulebook_text[:400],
                    "candidate_plan": [],
                    "plan_feasible": False,
                    "plan_block_reason": msg,
                    "decision_trace": trace,
                }
            total_estimated_cost += po_cost
            itemized_costs.append(
                {
                    "sku": part_entry["sku"],
                    "item_name": part_entry["name"],
                    "source": "PURCHASE_ORDER",
                    "quantity": po_item.quantity,
                    "unit_cost_inr": str(part_entry["unit_cost_inr"]),
                    "po_charge_inr": str(po_cost),
                    "requires_chief_approval": po_cost > CHIEF_APPROVAL_THRESHOLD_INR,
                }
            )
            plan_steps.append(
                PlannedStep(
                    step_key=step_key,
                    tool="place_purchase_order",
                    arguments={
                        "part_id": part_entry["sku"],
                        "quantity": po_item.quantity,
                        "department_id": req.department,
                        "approved_by_human": bool(state.get("approved_by_human", False)),
                        "operator_id": active_op,
                        "justification": po_item.justification,
                    },
                    estimated_cost_inr=po_cost,
                    rationale=f"Purchase {po_item.quantity}x {part_entry['sku']} (₹{po_cost:,.2f}).",
                )
            )

        if req.operation_type.upper() != "BORROW_ONLY" and "bay:booked" not in completed_keys:
            plan_steps.append(
                PlannedStep(
                    step_key="bay:booked",
                    tool="book_fabrication_bay",
                    arguments={
                        "operator_id": active_op,
                        "bay_id": active_bay,
                        "start_time": active_start,
                        "end_time": active_end,
                        "project_code": req.project_code,
                        "purpose": req.purpose,
                    },
                    estimated_cost_inr=Decimal("0.00"),
                    rationale=(
                        f"Reserve bay {active_bay} for operator {active_op} "
                        f"from {active_start} to {active_end}."
                    ),
                )
            )

        serialized_plan = [step.model_dump(mode="json") for step in plan_steps]
        trace.append(
            _trace_entry(
                "planner_node",
                "BUILD_PLAN",
                "REPLANNED" if replan_count > 0 else "PLANNED",
                (
                    f"Constructed {len(serialized_plan)}-step cost-aware plan "
                    f"(estimated PO spend ₹{total_estimated_cost:,.2f}, attempt {replan_count})."
                ),
                {
                    "replan_count": replan_count,
                    "steps": [
                        {"tool": s["tool"], "step_key": s["step_key"], "rationale": s["rationale"]}
                        for s in serialized_plan
                    ],
                },
            )
        )
        return {
            "rulebook_loaded": rulebook_loaded,
            "rulebook_excerpt": rulebook_text[:400],
            "active_operator_code": active_op,
            "active_bay_code": active_bay,
            "active_start_time": active_start,
            "active_end_time": active_end,
            "rejected_part_skus": rejected_parts,
            "rejected_bay_codes": rejected_bays,
            "rejected_operator_codes": rejected_ops,
            "candidate_plan": serialized_plan,
            "itemized_costs": itemized_costs,
            "available_budget_inr": str(dept_available_inr),
            "current_step_index": 0,
            "pending_approval_step": None,
            "plan_feasible": True,
            "plan_block_reason": None,
            "total_estimated_cost_inr": str(total_estimated_cost),
            "last_refusal": None,
            "decision_trace": trace,
        }

    def executor_node(state: FoundryGraphState) -> dict[str, Any]:
        trace = list(state.get("decision_trace", []))
        executed = list(state.get("executed_steps", []))
        completed_keys = list(state.get("completed_step_keys", []))
        refusal_history = list(state.get("refusal_history", []))
        plan = list(state.get("candidate_plan", []))
        replan_count = state.get("replan_count", 0)
        run_id = state["run_id"]
        start_idx = state.get("current_step_index", 0)

        for idx in range(start_idx, len(plan)):
            step = plan[idx]
            if step["step_key"] in completed_keys:
                continue

            tool_name = step["tool"]
            args = dict(step["arguments"])
            est_cost = Decimal(str(step.get("estimated_cost_inr", "0.00")))

            # Pause via LangGraph interrupt before executing any PO > ₹2,000 unless already approved.
            # Returning here persists all prior completed steps in the checkpoint before the interrupt.
            if (
                tool_name == "place_purchase_order"
                and est_cost > CHIEF_APPROVAL_THRESHOLD_INR
                and not bool(args.get("approved_by_human", False))
            ):
                trace.append(
                    _trace_entry(
                        "executor_node",
                        "HUMAN_APPROVAL_GATE",
                        "AWAITING_HUMAN_APPROVAL",
                        (
                            f"Paused before executing {tool_name} ({step['step_key']}): "
                            f"₹{est_cost:,.2f} exceeds ₹{CHIEF_APPROVAL_THRESHOLD_INR:,.2f}."
                        ),
                        {"step": step, "estimated_cost_inr": str(est_cost)},
                    )
                )
                return {
                    "completed_step_keys": completed_keys,
                    "executed_steps": executed,
                    "current_step_index": idx,
                    "pending_approval_step": step,
                    "decision_trace": trace,
                }

            idem_key = f"{run_id}-r{replan_count}-s{idx}-{step['step_key']}"
            args["idempotency_key"] = idem_key

            if tool_name == "borrow_part":
                result = borrow_part(**args)
            elif tool_name == "book_fabrication_bay":
                result = book_fabrication_bay(**args)
            elif tool_name == "place_purchase_order":
                result = place_purchase_order(**args)
            else:
                result = {
                    "status": "REFUSED",
                    "refusal_code": RefusalCode.VALIDATION_ERROR.value,
                    "reason": f"Unsupported execution tool '{tool_name}'.",
                    "suggested_alternative": None,
                }

            if result.get("status") == "ALLOWED":
                completed_keys.append(step["step_key"])
                step_record = {
                    "step_key": step["step_key"],
                    "tool": tool_name,
                    "status": "ALLOWED",
                    "result": result,
                    "summary": step.get("rationale", ""),
                }
                executed.append(step_record)
                trace.append(
                    _trace_entry(
                        "executor_node",
                        tool_name.upper(),
                        "APPROVED",
                        f"Executed {tool_name} ({step['step_key']}) successfully.",
                        result,
                    )
                )
            else:
                refusal_record = {
                    "refusal_code": result.get("refusal_code", "UNKNOWN"),
                    "reason": result.get("reason", "Tool refused request."),
                    "suggested_alternative": result.get("suggested_alternative"),
                    "step": step,
                    "replan_attempt": replan_count,
                }
                refusal_history.append(refusal_record)
                trace.append(
                    _trace_entry(
                        "executor_node",
                        tool_name.upper(),
                        "REFUSED",
                        f"{tool_name} refused ({refusal_record['refusal_code']}): {refusal_record['reason']}",
                        refusal_record,
                    )
                )
                return {
                    "completed_step_keys": completed_keys,
                    "executed_steps": executed,
                    "current_step_index": idx,
                    "pending_approval_step": None,
                    "last_refusal": refusal_record,
                    "refusal_history": refusal_history,
                    "replan_count": replan_count + 1,
                    "decision_trace": trace,
                }

        return {
            "completed_step_keys": completed_keys,
            "executed_steps": executed,
            "current_step_index": len(plan),
            "pending_approval_step": None,
            "last_refusal": None,
            "refusal_history": refusal_history,
            "decision_trace": trace,
        }

    def human_approval_node(state: FoundryGraphState) -> dict[str, Any]:
        """Suspend execution via LangGraph interrupt for >₹2,000 Chief/human approval."""
        pending_step = state["pending_approval_step"]
        assert pending_step is not None
        args = pending_step["arguments"]
        est_cost = str(pending_step.get("estimated_cost_inr", "0.00"))

        interrupt_payload = {
            "type": "PURCHASE_ORDER_APPROVAL_REQUIRED",
            "thread_id": state.get("thread_id", state.get("run_id")),
            "step_key": pending_step["step_key"],
            "part_id": args.get("part_id"),
            "quantity": args.get("quantity"),
            "department_id": args.get("department_id"),
            "total_cost_inr": est_cost,
            "threshold_inr": str(CHIEF_APPROVAL_THRESHOLD_INR),
            "justification": args.get("justification"),
            "completed_step_keys": list(state.get("completed_step_keys", [])),
        }

        resume_value = interrupt(interrupt_payload)
        if isinstance(resume_value, dict):
            approved = bool(resume_value.get("approved", False))
            notes = resume_value.get("decision_notes")
        else:
            approved = bool(resume_value)
            notes = None

        trace = list(state.get("decision_trace", []))
        if approved:
            updated_plan = [dict(s) for s in state.get("candidate_plan", [])]
            idx = state.get("current_step_index", 0)
            target_step = dict(updated_plan[idx])
            target_args = dict(target_step["arguments"])
            target_args["approved_by_human"] = True
            target_step["arguments"] = target_args
            updated_plan[idx] = target_step

            trace.append(
                _trace_entry(
                    "human_approval_node",
                    "CHIEF_APPROVAL",
                    "APPROVED",
                    f"Human/Chief approved purchase order {pending_step['step_key']} (₹{est_cost}).",
                    {"decision_notes": notes, "step_key": pending_step["step_key"]},
                )
            )
            return {
                "approved_by_human": True,
                "candidate_plan": updated_plan,
                "pending_approval_step": None,
                "human_decision": {"approved": True, "decision_notes": notes},
                "decision_trace": trace,
            }

        refusal_record = {
            "refusal_code": RefusalCode.APPROVAL_REQUIRED.value,
            "reason": (
                f"Purchase order {pending_step['step_key']} (₹{est_cost}) exceeds "
                f"₹{CHIEF_APPROVAL_THRESHOLD_INR:,.2f} and was rejected by Chief/human reviewer."
            ),
            "suggested_alternative": "Reduce order quantity below ₹2,000.00 or obtain Chief approval.",
            "step": pending_step,
            "replan_attempt": state.get("replan_count", 0),
        }
        refusal_history = [*state.get("refusal_history", []), refusal_record]
        trace.append(
            _trace_entry(
                "human_approval_node",
                "CHIEF_APPROVAL",
                "REFUSED",
                refusal_record["reason"],
                {"decision_notes": notes, "step_key": pending_step["step_key"]},
            )
        )
        return {
            "approved_by_human": False,
            "pending_approval_step": None,
            "human_decision": {"approved": False, "decision_notes": notes},
            "plan_feasible": False,
            "plan_block_reason": refusal_record["reason"],
            "last_refusal": refusal_record,
            "refusal_history": refusal_history,
            "decision_trace": trace,
        }

    def feasibility_report_node(state: FoundryGraphState) -> dict[str, Any]:
        trace = list(state.get("decision_trace", []))
        missing_fields = list(state.get("missing_fields", []))
        executed_steps = list(state.get("executed_steps", []))
        refusal_history = list(state.get("refusal_history", []))
        replan_count = state.get("replan_count", 0)
        plan_feasible = state.get("plan_feasible", True)
        block_reason = state.get("plan_block_reason")
        last_refusal = state.get("last_refusal")

        if missing_fields:
            overall_status = "BLOCKED_MISSING_INFO"
            summary = f"Request could not be planned due to missing/invalid fields: {', '.join(missing_fields)}."
            recommendations = [f"Provide valid values for: {', '.join(missing_fields)}."]
        elif last_refusal is None and plan_feasible and executed_steps:
            overall_status = "FEASIBLE_EXECUTED"
            summary = (
                f"All {len(executed_steps)} planned fabrication step(s) executed cleanly "
                f"(replan attempts used: {replan_count})."
            )
            recommendations = ["Proceed with scheduled fabrication run per confirmed bookings."]
        elif any(
            c.get("refusal_code") == RefusalCode.APPROVAL_REQUIRED.value
            for c in refusal_history
        ):
            overall_status = "PENDING_HUMAN_APPROVAL"
            summary = block_reason or "Purchase order exceeds ₹2,000.00 and requires Chief/human approval."
            recommendations = [
                "Request Chief/human sign-off and re-run with explicit out-of-band human approval."
            ]
        elif replan_count > MAX_REPLAN_ATTEMPTS:
            overall_status = "INFEASIBLE_EXHAUSTED_RETRIES"
            summary = (
                f"Exhausted maximum {MAX_REPLAN_ATTEMPTS} replan attempts without finding an "
                "error-free execution path."
            )
            recommendations = [
                c["suggested_alternative"]
                for c in refusal_history
                if c.get("suggested_alternative")
            ] or ["Review Foundry conflicts above and adjust operator, bay, parts, or time slot."]
        else:
            overall_status = "INFEASIBLE_POLICY_OR_RESOURCE_CONFLICT"
            summary = block_reason or "No valid policy-compliant fabrication path exists."
            recommendations = [
                c["suggested_alternative"]
                for c in refusal_history
                if c.get("suggested_alternative")
            ] or ["Resolve the listed rule/resource conflicts before resubmitting."]

        payload = {
            "overall_status": overall_status,
            "summary": summary,
            "missing_fields": missing_fields,
            "executed_steps": executed_steps,
            "conflicts": refusal_history,
            "recommended_next_steps": list(dict.fromkeys(recommendations)),
            "total_estimated_cost_inr": state.get("total_estimated_cost_inr", "0.00"),
            "replan_attempts_used": min(replan_count, MAX_REPLAN_ATTEMPTS),
        }
        markdown = synthesize_feasibility_narrative(payload, client=llm_client)
        report = FeasibilityReport(**payload, markdown_report=markdown).model_dump(mode="json")

        trace.append(
            _trace_entry(
                "feasibility_report_node",
                "FINALIZE_ASSESSMENT",
                "FINALIZED",
                summary,
                {"overall_status": overall_status, "conflicts_count": len(refusal_history)},
            )
        )
        return {
            "feasibility_report": report,
            "decision_trace": trace,
        }

    return (
        intake_node,
        planner_node,
        executor_node,
        human_approval_node,
        feasibility_report_node,
    )


def _route_after_intake(state: FoundryGraphState) -> str:
    if state.get("validated_request") is None or state.get("missing_fields"):
        return "feasibility_report_node"
    return "planner_node"


def _route_after_planner(state: FoundryGraphState) -> str:
    if not state.get("plan_feasible") or not state.get("candidate_plan"):
        return "feasibility_report_node"
    return "executor_node"


def _route_after_executor(state: FoundryGraphState) -> str:
    if state.get("pending_approval_step") is not None:
        return "human_approval_node"
    if state.get("last_refusal") is None:
        return "feasibility_report_node"
    if state.get("replan_count", 0) <= MAX_REPLAN_ATTEMPTS:
        return "planner_node"
    return "feasibility_report_node"


def _route_after_human_approval(state: FoundryGraphState) -> str:
    if (state.get("human_decision") or {}).get("approved"):
        return "executor_node"
    return "feasibility_report_node"


def build_foundry_graph(
    *,
    llm_client: Any | None = None,
    reference_time: datetime | None = None,
    checkpointer: Any | None = None,
):
    """Compile the LangGraph StateGraph with checkpointing and approval interrupts."""
    (
        intake_node,
        planner_node,
        executor_node,
        human_approval_node,
        feasibility_report_node,
    ) = _build_foundry_nodes(
        llm_client=llm_client,
        reference_time=reference_time,
    )

    graph = StateGraph(FoundryGraphState)
    graph.add_node("intake_node", intake_node)
    graph.add_node("planner_node", planner_node)
    graph.add_node("executor_node", executor_node)
    graph.add_node("human_approval_node", human_approval_node)
    graph.add_node("feasibility_report_node", feasibility_report_node)

    graph.add_edge(START, "intake_node")
    graph.add_conditional_edges(
        "intake_node",
        _route_after_intake,
        {
            "planner_node": "planner_node",
            "feasibility_report_node": "feasibility_report_node",
        },
    )
    graph.add_conditional_edges(
        "planner_node",
        _route_after_planner,
        {
            "executor_node": "executor_node",
            "feasibility_report_node": "feasibility_report_node",
        },
    )
    graph.add_conditional_edges(
        "executor_node",
        _route_after_executor,
        {
            "human_approval_node": "human_approval_node",
            "planner_node": "planner_node",
            "feasibility_report_node": "feasibility_report_node",
        },
    )
    graph.add_conditional_edges(
        "human_approval_node",
        _route_after_human_approval,
        {
            "executor_node": "executor_node",
            "feasibility_report_node": "feasibility_report_node",
        },
    )
    graph.add_edge("feasibility_report_node", END)

    active_checkpointer = checkpointer if checkpointer is not None else _DEFAULT_MEMORY_SAVER
    return graph.compile(checkpointer=active_checkpointer)


def run_fabrication_planner(
    raw_request: str,
    *,
    approved_by_human: bool = False,
    alternate_operators: list[str] | None = None,
    llm_client: Any | None = None,
    reference_time: datetime | None = None,
    run_id: str | None = None,
    thread_id: str | None = None,
    checkpointer: Any | None = None,
    use_postgres_checkpointer: bool = False,
    postgres_conn_string: str | None = None,
) -> FoundryGraphState:
    """Execute the Foundry planner graph tied to a persistent thread_id."""
    resolved_thread_id = thread_id or run_id or f"thread-{uuid.uuid4().hex[:8]}"
    resolved_run_id = run_id or resolved_thread_id
    initial_state: FoundryGraphState = {
        "run_id": resolved_run_id,
        "thread_id": resolved_thread_id,
        "raw_request": raw_request,
        "approved_by_human": approved_by_human,
        "alternate_operators": alternate_operators or [],
        "replan_count": 0,
        "decision_trace": [],
    }
    config = {"configurable": {"thread_id": resolved_thread_id}}

    if use_postgres_checkpointer and checkpointer is None:
        with get_postgres_checkpointer(postgres_conn_string) as pg_checkpointer:
            compiled = build_foundry_graph(
                llm_client=llm_client,
                reference_time=reference_time,
                checkpointer=pg_checkpointer,
            )
            return compiled.invoke(initial_state, config=config)

    compiled = build_foundry_graph(
        llm_client=llm_client,
        reference_time=reference_time,
        checkpointer=checkpointer,
    )
    return compiled.invoke(initial_state, config=config)


def resume_fabrication_planner(
    thread_id: str,
    *,
    approved: bool,
    decision_notes: str | None = None,
    llm_client: Any | None = None,
    reference_time: datetime | None = None,
    checkpointer: Any | None = None,
    use_postgres_checkpointer: bool = False,
    postgres_conn_string: str | None = None,
) -> FoundryGraphState:
    """Resume a checkpointed thread paused at the >₹2,000 human-approval interrupt."""
    config = {"configurable": {"thread_id": thread_id}}
    resume_cmd = Command(resume={"approved": approved, "decision_notes": decision_notes})

    if use_postgres_checkpointer and checkpointer is None:
        with get_postgres_checkpointer(postgres_conn_string) as pg_checkpointer:
            compiled = build_foundry_graph(
                llm_client=llm_client,
                reference_time=reference_time,
                checkpointer=pg_checkpointer,
            )
            return compiled.invoke(resume_cmd, config=config)

    compiled = build_foundry_graph(
        llm_client=llm_client,
        reference_time=reference_time,
        checkpointer=checkpointer,
    )
    return compiled.invoke(resume_cmd, config=config)


def get_thread_snapshot(
    thread_id: str,
    *,
    checkpointer: Any | None = None,
    use_postgres_checkpointer: bool = False,
    postgres_conn_string: str | None = None,
) -> dict[str, Any]:
    """Inspect checkpointed state and pending interrupts for a thread_id."""
    config = {"configurable": {"thread_id": thread_id}}

    def _extract(compiled_graph) -> dict[str, Any]:
        snapshot = compiled_graph.get_state(config)
        interrupts: list[Any] = []
        for task in getattr(snapshot, "tasks", ()) or ():
            for intr in getattr(task, "interrupts", ()) or ():
                interrupts.append(getattr(intr, "value", intr))
        return {
            "thread_id": thread_id,
            "values": dict(getattr(snapshot, "values", {}) or {}),
            "next": list(getattr(snapshot, "next", ()) or ()),
            "interrupts": interrupts,
        }

    if use_postgres_checkpointer and checkpointer is None:
        with get_postgres_checkpointer(postgres_conn_string) as pg_checkpointer:
            compiled = build_foundry_graph(checkpointer=pg_checkpointer)
            return _extract(compiled)

    compiled = build_foundry_graph(checkpointer=checkpointer)
    return _extract(compiled)
