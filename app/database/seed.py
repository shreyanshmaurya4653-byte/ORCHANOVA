"""Deterministic, idempotent synthetic seed data for LabServe."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.connection import session_scope
from app.database.models import (
    ActionStatus,
    ApprovalStatus,
    AuditLog,
    BayBooking,
    BookingStatus,
    Budget,
    CertificationLevel,
    FabricationBay,
    FabricationRequest,
    FabricationRequestPart,
    Operator,
    OperatorClearance,
    Part,
    PartAlternative,
    PartTransaction,
    PurchaseOrder,
    PurchaseStatus,
    RequestStatus,
    Rulebook,
    TransactionStatus,
    TransactionType,
)

# Fixed reference timestamp for deterministic seeding.
BASE_TIME = datetime(2026, 12, 1, 9, 0, 0, tzinfo=timezone.utc)


def _upsert_parts(session: Session) -> dict[str, Part]:
    parts_spec = [
        ("ALU-6061-PLT", "6061-T6 Aluminum Plate (10mm)", "Raw Metals", 45, Decimal("850.00"), "SUP-MET-01", 10, "Aerospace-grade aluminum plate for CNC milling."),
        ("ALU-7075-PLT", "7075-T651 Aluminum Plate (10mm)", "Raw Metals", 18, Decimal("1250.00"), "SUP-MET-01", 5, "High-strength alternative to 6061-T6 plate."),
        ("SS-304-ROD", "304 Stainless Steel Rod (20mm)", "Raw Metals", 30, Decimal("620.00"), "SUP-MET-01", 8, "Corrosion-resistant stainless rod."),
        ("SS-316-ROD", "316L Stainless Steel Rod (20mm)", "Raw Metals", 12, Decimal("790.00"), "SUP-MET-01", 5, "Marine-grade stainless steel rod alternative."),
        ("TI-GR5-BAR", "Titanium Grade 5 Bar (15mm)", "Raw Metals", 2, Decimal("3400.00"), "SUP-MET-02", 4, "Low-stock high-cost titanium bar."),
        ("ACR-CLR-5MM", "Clear Cast Acrylic Sheet (5mm)", "Polymers", 60, Decimal("320.00"), "SUP-PLY-01", 15, "Optical grade acrylic for laser cutting."),
        ("ACR-CLR-6MM", "Clear Cast Acrylic Sheet (6mm)", "Polymers", 25, Decimal("380.00"), "SUP-PLY-01", 10, "Slightly thicker compatible acrylic sheet."),
        ("FIL-PLA-BLK", "PLA+ Filament 1.75mm Black (1kg)", "3D Printing", 22, Decimal("950.00"), "SUP-3DP-01", 8, "Standard prototyping PLA+ spool."),
        ("FIL-PETG-GRY", "PETG Filament 1.75mm Grey (1kg)", "3D Printing", 14, Decimal("1150.00"), "SUP-3DP-01", 6, "Structural chemical-resistant filament."),
        ("FIL-CF-NYL", "Carbon Fiber Nylon Filament (1kg)", "3D Printing", 0, Decimal("4200.00"), "SUP-3DP-02", 3, "Out-of-stock composite filament for edge-case testing."),
        ("RES-TOUGH-1L", "Tough Engineering SLA Resin (1L)", "3D Printing", 9, Decimal("2800.00"), "SUP-3DP-02", 4, "High-impact photopolymer resin."),
        ("PCB-FR4-2L", "FR4 Copper Clad Board 2-Layer", "Electronics", 50, Decimal("180.00"), "SUP-ELC-01", 15, "Standard 1.6mm FR4 PCB substrate."),
        ("MCU-STM32F4", "STM32F405RGT6 Microcontroller", "Electronics", 35, Decimal("450.00"), "SUP-ELC-01", 10, "ARM Cortex-M4 MCU for controller boards."),
        ("MCU-ESP32S3", "ESP32-S3-WROOM-1 Module", "Electronics", 40, Decimal("390.00"), "SUP-ELC-01", 12, "Wi-Fi/BLE MCU alternative for IoT boards."),
        ("STEP-NEMA17", "NEMA 17 Stepper Motor (1.8 deg)", "Motion", 16, Decimal("780.00"), "SUP-MOT-01", 6, "42mm bipolar stepper motor."),
        ("STEP-NEMA23", "NEMA 23 High-Torque Stepper Motor", "Motion", 5, Decimal("1950.00"), "SUP-MOT-01", 3, "Heavy-duty stepper motor."),
        ("BRG-608ZZ", "608ZZ Ball Bearing (8x22x7mm)", "Hardware", 120, Decimal("45.00"), "SUP-HDW-01", 30, "Shielded deep-groove ball bearing."),
        ("FAST-M4-KIT", "M4 Stainless Socket Cap Screw Kit", "Hardware", 80, Decimal("210.00"), "SUP-HDW-01", 20, "Assorted M4x10-30mm fasteners."),
        ("WELD-TIG-ER4043", "ER4043 Aluminum TIG Filler Rod (1kg)", "Consumables", 11, Decimal("890.00"), "SUP-WLD-01", 5, "Aluminum TIG welding filler."),
        ("CF-TWILL-1M", "3K Twill Carbon Fiber Fabric (1m2)", "Composites", 3, Decimal("2450.00"), "SUP-CMP-01", 5, "Low-stock aerospace composite fabric."),
        ("EPX-INF-1KG", "Infusion Epoxy Resin + Hardener (1kg)", "Composites", 7, Decimal("1650.00"), "SUP-CMP-01", 4, "Low-viscosity vacuum infusion epoxy."),
        ("SNS-LIDAR-01", "ToF Micro LiDAR Sensor Module", "Electronics", 1, Decimal("3200.00"), "SUP-ELC-02", 3, "Critically low-stock precision sensor."),
    ]

    result: dict[str, Part] = {}
    for code, name, cat, qty, price, sup, min_stk, desc in parts_spec:
        part = session.scalar(select(Part).where(Part.part_code == code))
        if part is None:
            part = Part(
                part_code=code,
                part_name=name,
                category=cat,
                available_quantity=qty,
                unit_price=price,
                supplier_id=sup,
                minimum_stock=min_stk,
                description=desc,
            )
            session.add(part)
            session.flush()
        result[code] = part

    # Compatible alternative part mappings
    alt_pairs = [
        ("ALU-6061-PLT", "ALU-7075-PLT", "Higher strength substitute; adjust CNC feed rate."),
        ("SS-304-ROD", "SS-316-ROD", "Drop-in corrosion-resistant substitute."),
        ("ACR-CLR-5MM", "ACR-CLR-6MM", "Compatible if 1mm extra thickness fits housing."),
        ("FIL-CF-NYL", "FIL-PETG-GRY", "Lower stiffness substitute when CF-Nylon is out of stock."),
        ("MCU-STM32F4", "MCU-ESP32S3", "Alternative MCU for non-realtime control boards."),
    ]
    for src_code, alt_code, notes in alt_pairs:
        src = result[src_code]
        alt = result[alt_code]
        exists = session.scalar(
            select(PartAlternative).where(
                PartAlternative.part_id == src.id,
                PartAlternative.alternative_part_id == alt.id,
            )
        )
        if exists is None:
            session.add(
                PartAlternative(
                    part_id=src.id,
                    alternative_part_id=alt.id,
                    compatibility_notes=notes,
                )
            )
    session.flush()
    return result


def _upsert_operators(session: Session) -> dict[str, Operator]:
    operators_spec = [
        ("EMP-001", "Aarav Sharma", "aarav.sharma@labserve.local", "Precision Machining", True),
        ("EMP-002", "Priya Nair", "priya.nair@labserve.local", "Additive Manufacturing", True),
        ("EMP-003", "Rohan Verma", "rohan.verma@labserve.local", "Laser & Optics", True),
        ("EMP-004", "Sneha Kulkarni", "sneha.kulkarni@labserve.local", "Electronics Assembly", True),
        ("EMP-005", "Vikram Singh", "vikram.singh@labserve.local", "Metal Fabrication", True),
        ("EMP-006", "Ananya Iyer", "ananya.iyer@labserve.local", "Composites Lab", True),
        ("EMP-007", "Karthik Reddy", "karthik.reddy@labserve.local", "Precision Machining", True),
        ("EMP-008", "Meera Joshi", "meera.joshi@labserve.local", "Additive Manufacturing", True),
        ("EMP-009", "Devansh Patel", "devansh.patel@labserve.local", "Electronics Assembly", True),
        ("EMP-010", "Neha Gupta", "neha.gupta@labserve.local", "Metal Fabrication", False),  # Inactive operator
        ("EMP-011", "Siddharth Rao", "siddharth.rao@labserve.local", "Trainee Pool", True),  # Unqualified / expired
    ]

    result: dict[str, Operator] = {}
    for code, name, email, dept, active in operators_spec:
        op = session.scalar(select(Operator).where(Operator.employee_code == code))
        if op is None:
            op = Operator(
                employee_code=code,
                name=name,
                email=email,
                department=dept,
                is_active=active,
            )
            session.add(op)
            session.flush()
        result[code] = op

    clearances_spec = [
        ("EMP-001", "CNC_MILLING", CertificationLevel.MASTER, True, BASE_TIME + timedelta(days=365)),
        ("EMP-001", "LASER_CUTTING", CertificationLevel.INTERMEDIATE, True, BASE_TIME + timedelta(days=180)),
        ("EMP-002", "3D_PRINTING", CertificationLevel.MASTER, True, BASE_TIME + timedelta(days=365)),
        ("EMP-002", "PCB_ASSEMBLY", CertificationLevel.BASIC, True, BASE_TIME + timedelta(days=120)),
        ("EMP-003", "LASER_CUTTING", CertificationLevel.ADVANCED, True, BASE_TIME + timedelta(days=300)),
        ("EMP-003", "3D_PRINTING", CertificationLevel.INTERMEDIATE, True, BASE_TIME + timedelta(days=240)),
        ("EMP-004", "PCB_ASSEMBLY", CertificationLevel.MASTER, True, BASE_TIME + timedelta(days=365)),
        ("EMP-005", "WELDING", CertificationLevel.ADVANCED, True, BASE_TIME + timedelta(days=365)),
        ("EMP-005", "CNC_MILLING", CertificationLevel.INTERMEDIATE, True, BASE_TIME + timedelta(days=200)),
        ("EMP-006", "COMPOSITE_LAYUP", CertificationLevel.MASTER, True, BASE_TIME + timedelta(days=365)),
        ("EMP-007", "CNC_MILLING", CertificationLevel.ADVANCED, True, BASE_TIME + timedelta(days=280)),
        ("EMP-008", "3D_PRINTING", CertificationLevel.ADVANCED, True, BASE_TIME + timedelta(days=250)),
        ("EMP-009", "PCB_ASSEMBLY", CertificationLevel.INTERMEDIATE, True, BASE_TIME + timedelta(days=190)),
        # Edge case: expired / invalid clearance for unqualified operator testing
        ("EMP-011", "CNC_MILLING", CertificationLevel.BASIC, False, BASE_TIME - timedelta(days=30)),
    ]

    for emp_code, op_type, level, is_valid, valid_until in clearances_spec:
        operator = result[emp_code]
        exists = session.scalar(
            select(OperatorClearance).where(
                OperatorClearance.operator_id == operator.id,
                OperatorClearance.operation_type == op_type,
            )
        )
        if exists is None:
            session.add(
                OperatorClearance(
                    operator_id=operator.id,
                    operation_type=op_type,
                    certification_level=level,
                    is_valid=is_valid,
                    valid_until=valid_until,
                )
            )
    session.flush()
    return result


def _upsert_bays(session: Session) -> dict[str, FabricationBay]:
    bays_spec = [
        ("BAY-CNC-01", "5-Axis CNC Machining Center A", ["CNC_MILLING"], True),
        ("BAY-CNC-02", "3-Axis CNC Router Bay B", ["CNC_MILLING", "LASER_CUTTING"], True),
        ("BAY-3DP-01", "Additive Prototyping Cluster", ["3D_PRINTING"], True),
        ("BAY-LAS-01", "CO2 & Fiber Laser Cutting Bay", ["LASER_CUTTING"], True),
        ("BAY-ELC-01", "SMT & PCB Assembly Cleanroom", ["PCB_ASSEMBLY"], True),
        ("BAY-WLD-01", "TIG/MIG Welding & Metal Bay", ["WELDING"], True),
        ("BAY-CMP-01", "Vacuum Infusion Composites Bay", ["COMPOSITE_LAYUP"], False),  # Maintenance
    ]
    result: dict[str, FabricationBay] = {}
    for code, name, ops, active in bays_spec:
        bay = session.scalar(select(FabricationBay).where(FabricationBay.bay_code == code))
        if bay is None:
            bay = FabricationBay(
                bay_code=code,
                bay_name=name,
                supported_operations=ops,
                is_active=active,
            )
            session.add(bay)
            session.flush()
        result[code] = bay
    return result


def _upsert_budgets(session: Session) -> dict[str, Budget]:
    budgets_spec = [
        ("R&D Prototyping Q4", Decimal("50000.00"), Decimal("12000.00"), Decimal("5000.00"), Decimal("33000.00")),
        ("Production Tooling", Decimal("120000.00"), Decimal("45000.00"), Decimal("15000.00"), Decimal("60000.00")),
        ("Emergency Micro-Budget", Decimal("2000.00"), Decimal("1500.00"), Decimal("250.00"), Decimal("250.00")),  # Insufficient budget edge case
        ("Procurement Reserve", Decimal("75000.00"), Decimal("10000.00"), Decimal("4200.00"), Decimal("60800.00")),
    ]
    result: dict[str, Budget] = {}
    for name, total, spent, reserved, remaining in budgets_spec:
        budget = session.scalar(select(Budget).where(Budget.budget_name == name))
        if budget is None:
            budget = Budget(
                budget_name=name,
                total_budget=total,
                spent_amount=spent,
                reserved_amount=reserved,
                remaining_budget=remaining,
            )
            session.add(budget)
            session.flush()
        result[name] = budget
    return result


def _upsert_requests_and_bookings(
    session: Session,
    parts: dict[str, Part],
    operators: dict[str, Operator],
    bays: dict[str, FabricationBay],
    budgets: dict[str, Budget],
) -> dict[str, FabricationRequest]:
    requests_spec = [
        {
            "description": "REQ-001: Machine 4x aluminum mounting brackets for robotic arm.",
            "operation": "CNC_MILLING",
            "qty": 4,
            "deadline": BASE_TIME + timedelta(days=2),
            "max_budget": Decimal("8000.00"),
            "budget_name": "R&D Prototyping Q4",
            "status": RequestStatus.APPROVED,
            "parts": [("ALU-6061-PLT", 4), ("FAST-M4-KIT", 2)],
        },
        {
            "description": "REQ-002: 3D print 6x carbon-fiber nylon drone motor mounts.",
            "operation": "3D_PRINTING",
            "qty": 6,
            "deadline": BASE_TIME + timedelta(days=1),
            "max_budget": Decimal("10000.00"),
            "budget_name": "R&D Prototyping Q4",
            "status": RequestStatus.REJECTED,  # Edge case: FIL-CF-NYL out of stock (0 available)
            "parts": [("FIL-CF-NYL", 2), ("BRG-608ZZ", 12)],
        },
        {
            "description": "REQ-003: Assemble 10x STM32 telemetry controller PCBs.",
            "operation": "PCB_ASSEMBLY",
            "qty": 10,
            "deadline": BASE_TIME + timedelta(days=3),
            "max_budget": Decimal("15000.00"),
            "budget_name": "Production Tooling",
            "status": RequestStatus.IN_PROGRESS,
            "parts": [("PCB-FR4-2L", 10), ("MCU-STM32F4", 10)],
        },
        {
            "description": "REQ-004: Laser cut 5x acrylic sensor enclosures under micro-budget.",
            "operation": "LASER_CUTTING",
            "qty": 5,
            "deadline": BASE_TIME + timedelta(days=2),
            "max_budget": Decimal("250.00"),
            "budget_name": "Emergency Micro-Budget",
            "status": RequestStatus.REJECTED,  # Edge case: insufficient budget
            "parts": [("ACR-CLR-5MM", 5)],
        },
        {
            "description": "REQ-005: Laser cut 8x acrylic enclosures (pending planning).",
            "operation": "LASER_CUTTING",
            "qty": 8,
            "deadline": BASE_TIME + timedelta(days=4),
            "max_budget": Decimal("5000.00"),
            "budget_name": "R&D Prototyping Q4",
            "status": RequestStatus.PENDING,
            "parts": [("ACR-CLR-5MM", 8), ("FAST-M4-KIT", 2)],
        },
    ]

    result: dict[str, FabricationRequest] = {}
    for spec in requests_spec:
        req = session.scalar(
            select(FabricationRequest).where(
                FabricationRequest.request_description == spec["description"]
            )
        )
        if req is None:
            req = FabricationRequest(
                request_description=spec["description"],
                requested_operation=spec["operation"],
                required_quantity=spec["qty"],
                preferred_deadline=spec["deadline"],
                maximum_budget=spec["max_budget"],
                budget_id=budgets[spec["budget_name"]].id,
                request_status=spec["status"],
            )
            session.add(req)
            session.flush()
            for part_code, part_qty in spec["parts"]:
                session.add(
                    FabricationRequestPart(
                        request_id=req.id,
                        part_id=parts[part_code].id,
                        required_quantity=part_qty,
                    )
                )
            session.flush()
        result[spec["description"][:7]] = req

    # Bay bookings: include fully occupied bay BAY-CNC-01 for the first day
    bookings_spec = [
        ("BAY-CNC-01", "EMP-001", "REQ-001", BASE_TIME, BASE_TIME + timedelta(hours=4), BookingStatus.CONFIRMED),
        ("BAY-CNC-01", "EMP-007", None, BASE_TIME + timedelta(hours=4), BASE_TIME + timedelta(hours=8), BookingStatus.CONFIRMED),
        ("BAY-CNC-01", "EMP-001", None, BASE_TIME + timedelta(hours=8), BASE_TIME + timedelta(hours=12), BookingStatus.PENDING),
        ("BAY-ELC-01", "EMP-004", "REQ-003", BASE_TIME + timedelta(hours=1), BASE_TIME + timedelta(hours=5), BookingStatus.IN_PROGRESS),
        ("BAY-3DP-01", "EMP-002", None, BASE_TIME - timedelta(hours=10), BASE_TIME - timedelta(hours=4), BookingStatus.COMPLETED),
    ]
    for bay_code, emp_code, req_key, start, end, status in bookings_spec:
        bay = bays[bay_code]
        op = operators[emp_code]
        req_id = result[req_key].id if req_key else None
        exists = session.scalar(
            select(BayBooking).where(
                BayBooking.bay_id == bay.id,
                BayBooking.start_time == start,
                BayBooking.end_time == end,
            )
        )
        if exists is None:
            session.add(
                BayBooking(
                    bay_id=bay.id,
                    operator_id=op.id,
                    request_id=req_id,
                    start_time=start,
                    end_time=end,
                    booking_status=status,
                )
            )
    session.flush()
    return result


def _upsert_procurement_and_transactions(
    session: Session,
    parts: dict[str, Part],
    budgets: dict[str, Budget],
    requests: dict[str, FabricationRequest],
) -> None:
    po_spec = [
        # Under ₹2,000 -> approval NOT_REQUIRED
        ("BRG-608ZZ", "Procurement Reserve", 20, Decimal("45.00"), PurchaseStatus.ORDERED, ApprovalStatus.NOT_REQUIRED, None, None),
        # Over ₹2,000 -> awaiting human approval
        ("FIL-CF-NYL", "Procurement Reserve", 2, Decimal("4200.00"), PurchaseStatus.PENDING_APPROVAL, ApprovalStatus.PENDING, None, None),
        # Over ₹2,000 -> explicitly approved by human
        ("TI-GR5-BAR", "Production Tooling", 2, Decimal("3400.00"), PurchaseStatus.APPROVED, ApprovalStatus.APPROVED, "plant.manager@labserve.local", BASE_TIME - timedelta(hours=2)),
    ]
    for part_code, budget_name, qty, price, p_status, a_status, approver, approved_at in po_spec:
        total = price * qty
        part = parts[part_code]
        exists = session.scalar(
            select(PurchaseOrder).where(
                PurchaseOrder.part_id == part.id,
                PurchaseOrder.quantity == qty,
                PurchaseOrder.total_amount == total,
                PurchaseOrder.purchase_status == p_status,
            )
        )
        if exists is None:
            session.add(
                PurchaseOrder(
                    part_id=part.id,
                    budget_id=budgets[budget_name].id,
                    quantity=qty,
                    unit_price=price,
                    total_amount=total,
                    purchase_status=p_status,
                    approval_status=a_status,
                    approved_by=approver,
                    approved_at=approved_at,
                )
            )

    tx_spec = [
        ("ALU-6061-PLT", "REQ-001", TransactionType.BORROW, 4, TransactionStatus.COMPLETED),
        ("PCB-FR4-2L", "REQ-003", TransactionType.BORROW, 10, TransactionStatus.COMPLETED),
        ("FAST-M4-KIT", "REQ-001", TransactionType.RETURN, 1, TransactionStatus.COMPLETED),
    ]
    for part_code, req_key, tx_type, qty, tx_status in tx_spec:
        part = parts[part_code]
        req = requests[req_key]
        exists = session.scalar(
            select(PartTransaction).where(
                PartTransaction.part_id == part.id,
                PartTransaction.request_id == req.id,
                PartTransaction.transaction_type == tx_type,
                PartTransaction.quantity == qty,
            )
        )
        if exists is None:
            session.add(
                PartTransaction(
                    part_id=part.id,
                    request_id=req.id,
                    transaction_type=tx_type,
                    quantity=qty,
                    transaction_status=tx_status,
                )
            )
    session.flush()


def _upsert_audit_and_rulebook(
    session: Session,
    requests: dict[str, FabricationRequest],
) -> None:
    audit_spec = [
        (
            "PLAN_VALIDATION",
            "fabrication_request",
            str(requests["REQ-001"].id),
            "langgraph_planner",
            ActionStatus.SUCCESS,
            "Inventory, operator clearance, bay availability, and budget verified.",
            {"bay_code": "BAY-CNC-01", "operator_code": "EMP-001"},
        ),
        (
            "PLAN_VALIDATION",
            "fabrication_request",
            str(requests["REQ-002"].id),
            "langgraph_planner",
            ActionStatus.REFUSED,
            "Insufficient stock for FIL-CF-NYL (available: 0, required: 2). Compatible alternative FIL-PETG-GRY suggested.",
            {"missing_part": "FIL-CF-NYL", "alternative_part": "FIL-PETG-GRY"},
        ),
        (
            "BUDGET_CHECK",
            "fabrication_request",
            str(requests["REQ-004"].id),
            "langgraph_planner",
            ActionStatus.REFUSED,
            "Insufficient remaining budget in Emergency Micro-Budget (remaining: 250.00 INR).",
            {"required_estimate": "1600.00", "remaining_budget": "250.00"},
        ),
        (
            "OPERATOR_CLEARANCE_CHECK",
            "operator",
            "EMP-011",
            "langgraph_planner",
            ActionStatus.REFUSED,
            "Operator EMP-011 CNC_MILLING certification is invalid/expired.",
            {"operation_type": "CNC_MILLING"},
        ),
    ]
    for action_type, entity_type, entity_id, actor, status, reason, meta in audit_spec:
        exists = session.scalar(
            select(AuditLog).where(
                AuditLog.action_type == action_type,
                AuditLog.entity_type == entity_type,
                AuditLog.entity_id == entity_id,
                AuditLog.action_status == status,
            )
        )
        if exists is None:
            session.add(
                AuditLog(
                    action_type=action_type,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    actor=actor,
                    action_status=status,
                    reason=reason,
                    event_metadata=meta,
                )
            )

    rules_spec = [
        (
            "procurement_approval_threshold",
            1,
            False,
            "Initial procurement approval threshold.",
            {"currency": "INR", "human_approval_threshold": 1500.00, "require_explicit_approver": True},
        ),
        (
            "procurement_approval_threshold",
            2,
            True,
            "Any purchase order exceeding ₹2,000 requires explicit human approval before execution.",
            {"currency": "INR", "human_approval_threshold": 2000.00, "require_explicit_approver": True},
        ),
        (
            "bay_booking_conflict_policy",
            1,
            True,
            "Prevent overlapping active bay bookings and enforce operation compatibility.",
            {"active_statuses": ["PENDING", "CONFIRMED", "IN_PROGRESS"], "allow_overlap": False},
        ),
        (
            "operator_clearance_policy",
            1,
            True,
            "Operators must be active and hold a valid, non-expired clearance for the requested operation.",
            {"require_active_operator": True, "require_valid_clearance": True, "enforce_expiry": True},
        ),
        (
            "inventory_substitution_policy",
            1,
            True,
            "Allow suggesting compatible alternative parts when primary stock is insufficient.",
            {"allow_compatible_alternatives": True, "prevent_negative_stock": True},
        ),
        (
            "budget_reservation_policy",
            1,
            True,
            "Verify remaining budget before approving fabrication plans or purchase orders.",
            {"prevent_negative_balance": True, "require_reservation_on_approval": True},
        ),
    ]
    for name, version, active, desc, config in rules_spec:
        exists = session.scalar(
            select(Rulebook).where(
                Rulebook.rule_name == name,
                Rulebook.version == version,
            )
        )
        if exists is None:
            session.add(
                Rulebook(
                    rule_name=name,
                    version=version,
                    is_active=active,
                    rule_description=desc,
                    rule_configuration=config,
                )
            )
    session.flush()


def seed_database(session: Session | None = None) -> None:
    """Seed all LabServe tables deterministically and idempotently."""
    if session is not None:
        parts = _upsert_parts(session)
        operators = _upsert_operators(session)
        bays = _upsert_bays(session)
        budgets = _upsert_budgets(session)
        requests = _upsert_requests_and_bookings(session, parts, operators, bays, budgets)
        _upsert_procurement_and_transactions(session, parts, budgets, requests)
        _upsert_audit_and_rulebook(session, requests)
        session.flush()
        return

    with session_scope() as scoped_session:
        seed_database(scoped_session)


if __name__ == "__main__":
    seed_database()
    print("Database seeded successfully!")
