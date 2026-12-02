"""Idempotent database seeding script for LabServe: Synthetic Fabrication Planner."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import sys

# Support both `python -m db.seed` and `python db/seed.py`
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from db.database import check_connection, engine, init_db, transaction_scope
from db.models import (
    AuditLogs,
    AuditOutcome,
    BayBookings,
    BayStatus,
    BookingStatus,
    Budgets,
    Clearances,
    FabricationBays,
    IdempotencyRecords,
    Inventory,
    Operators,
    PurchaseOrderStatus,
    PurchaseOrders,
)


def seed_database(session: Session, *, reset: bool = False) -> dict[str, int]:
    """Populate realistic Foundry test data. Safe to run repeatedly unless reset=True."""
    if reset:
        dialect_name = session.get_bind().dialect.name
        if dialect_name == "postgresql":
            # Truncate only LabServe domain tables so LangGraph checkpoint tables remain intact.
            session.execute(
                text(
                    "TRUNCATE TABLE "
                    "idempotency_records, audit_logs, purchase_orders, bay_bookings, "
                    "inventory, fabrication_bays, operators, budgets, clearances "
                    "RESTART IDENTITY CASCADE"
                )
            )
        else:
            session.execute(delete(IdempotencyRecords))
            session.execute(delete(AuditLogs))
            session.execute(delete(PurchaseOrders))
            session.execute(delete(BayBookings))
            session.execute(delete(Inventory))
            session.execute(delete(FabricationBays))
            session.execute(delete(Operators))
            session.execute(delete(Budgets))
            session.execute(delete(Clearances))
        session.flush()

    counts = {
        "clearances": 0,
        "operators": 0,
        "bays": 0,
        "inventory": 0,
        "budgets": 0,
        "bookings": 0,
        "purchase_orders": 0,
        "audit_logs": 0,
    }

    # 1. Clearances (Levels 1, 2, 3)
    clearances_data = [
        {
            "level": 1,
            "name": "Level 1 - Basic Prototyping",
            "description": "FDM 3D printing, ESD soldering/rework benches, and standard consumables.",
            "max_shift_hours": 4,
        },
        {
            "level": 2,
            "name": "Level 2 - Precision & Laser",
            "description": "CO2/fiber laser cutting, SLA resin systems, and precision electronics.",
            "max_shift_hours": 8,
        },
        {
            "level": 3,
            "name": "Level 3 - High-Energy & Cleanroom",
            "description": "5-axis CNC machining, cleanroom lithography, and hazardous/high-energy bays.",
            "max_shift_hours": 12,
        },
    ]
    for item in clearances_data:
        if session.get(Clearances, item["level"]) is None:
            session.add(Clearances(**item))
            counts["clearances"] += 1
    session.flush()

    # 2. Operators across clearance levels (including Chief)
    operators_data = [
        {
            "operator_code": "OP-101",
            "full_name": "Aarav Mehta",
            "email": "aarav.mehta@labserve.foundry",
            "department": "Rapid Prototyping",
            "clearance_level": 1,
            "is_chief": False,
            "is_active": True,
        },
        {
            "operator_code": "OP-102",
            "full_name": "Priya Nair",
            "email": "priya.nair@labserve.foundry",
            "department": "Synthetic Fabrication",
            "clearance_level": 2,
            "is_chief": False,
            "is_active": True,
        },
        {
            "operator_code": "OP-103",
            "full_name": "Rohan Kulkarni",
            "email": "rohan.kulkarni@labserve.foundry",
            "department": "Synthetic Fabrication",
            "clearance_level": 3,
            "is_chief": False,
            "is_active": True,
        },
        {
            "operator_code": "OP-001",
            "full_name": "Dr. Kavita Rao",
            "email": "kavita.rao@labserve.foundry",
            "department": "Synthetic Fabrication",
            "clearance_level": 3,
            "is_chief": True,
            "is_active": True,
        },
        {
            "operator_code": "OP-104",
            "full_name": "Vikram Desai",
            "email": "vikram.desai@labserve.foundry",
            "department": "Rapid Prototyping",
            "clearance_level": 1,
            "is_chief": False,
            "is_active": False,
        },
    ]
    for item in operators_data:
        existing = session.execute(
            select(Operators).where(Operators.operator_code == item["operator_code"])
        ).scalar_one_or_none()
        if existing is None:
            session.add(Operators(**item))
            counts["operators"] += 1
    session.flush()

    # 3. Fabrication Bays
    bays_data = [
        {
            "bay_code": "BAY-L1-FDM",
            "name": "Prusa XL Dual-Extruder Bay",
            "machine_type": "FDM 3D Printer",
            "required_clearance": 1,
            "status": BayStatus.AVAILABLE,
            "hourly_rate_inr": Decimal("350.00"),
            "location": "Wing A - Zone 1",
        },
        {
            "bay_code": "BAY-L1-SOLDER",
            "name": "ESD SMD Rework & Assembly Bench",
            "machine_type": "Electronics Assembly Station",
            "required_clearance": 1,
            "status": BayStatus.AVAILABLE,
            "hourly_rate_inr": Decimal("250.00"),
            "location": "Wing A - Zone 2",
        },
        {
            "bay_code": "BAY-L2-LASER",
            "name": "Epilog Fusion Pro 48 Laser Bay",
            "machine_type": "CO2 & Fiber Laser Cutter",
            "required_clearance": 2,
            "status": BayStatus.AVAILABLE,
            "hourly_rate_inr": Decimal("900.00"),
            "location": "Wing B - Precision Floor",
        },
        {
            "bay_code": "BAY-L2-SLA",
            "name": "Formlabs Form 4L Photopolymer Bay",
            "machine_type": "SLA Resin Printer",
            "required_clearance": 2,
            "status": BayStatus.AVAILABLE,
            "hourly_rate_inr": Decimal("750.00"),
            "location": "Wing B - Polymer Lab",
        },
        {
            "bay_code": "BAY-L3-CNC",
            "name": "Haas UMC-500 5-Axis CNC Cell",
            "machine_type": "5-Axis CNC Milling Center",
            "required_clearance": 3,
            "status": BayStatus.AVAILABLE,
            "hourly_rate_inr": Decimal("2500.00"),
            "location": "Wing C - Heavy Machining",
        },
        {
            "bay_code": "BAY-L3-LITHO",
            "name": "Cleanroom Mask Aligner & Sputter Bay",
            "machine_type": "Photolithography Suite",
            "required_clearance": 3,
            "status": BayStatus.MAINTENANCE,
            "hourly_rate_inr": Decimal("4200.00"),
            "location": "Cleanroom ISO-6",
        },
    ]
    for item in bays_data:
        existing = session.execute(
            select(FabricationBays).where(FabricationBays.bay_code == item["bay_code"])
        ).scalar_one_or_none()
        if existing is None:
            session.add(FabricationBays(**item))
            counts["bays"] += 1
    session.flush()

    # 4. Inventory (prices in INR)
    inventory_data = [
        {
            "sku": "PART-PLA-CF",
            "name": "Carbon-Reinforced PLA Filament (1 kg Spool)",
            "category": "Polymers",
            "description": "High-stiffness matte black carbon fiber PLA for structural brackets.",
            "total_qty": 24,
            "available_qty": 20,
            "unit": "spools",
            "unit_price_inr": Decimal("1450.00"),
            "min_clearance_level": 1,
            "storage_location": "Rack A1-04",
        },
        {
            "sku": "PART-PETG-ESD",
            "name": "ESD-Safe PETG Filament (1 kg Spool)",
            "category": "Polymers",
            "description": "Static-dissipative PETG polymer filament for electronics enclosures.",
            "total_qty": 14,
            "available_qty": 12,
            "unit": "spools",
            "unit_price_inr": Decimal("1650.00"),
            "min_clearance_level": 1,
            "storage_location": "Rack A1-05",
        },
        {
            "sku": "PART-M3-HEX",
            "name": "SS304 M3x12 Socket Cap Screws (Pack of 100)",
            "category": "Fasteners",
            "description": "Metric stainless steel hex socket fasteners for chassis assembly.",
            "total_qty": 50,
            "available_qty": 45,
            "unit": "packs",
            "unit_price_inr": Decimal("320.00"),
            "min_clearance_level": 1,
            "storage_location": "Drawer B2-11",
        },
        {
            "sku": "PART-STM32-H7",
            "name": "STM32H743VIT6 ARM Cortex-M7 MCU",
            "category": "Electronics",
            "description": "480 MHz 32-bit microcontroller for closed-loop actuator control.",
            "total_qty": 12,
            "available_qty": 10,
            "unit": "pcs",
            "unit_price_inr": Decimal("1180.00"),
            "min_clearance_level": 2,
            "storage_location": "ESD Cabinet E1-02",
        },
        {
            "sku": "PART-ALU-6061",
            "name": "6061-T6 Aerospace Aluminum Billet (150x150x50 mm)",
            "category": "Metals",
            "description": "Precision-cut aluminum stock for CNC fixture and gimbal machining.",
            "total_qty": 8,
            "available_qty": 6,
            "unit": "blocks",
            "unit_price_inr": Decimal("2400.00"),
            "min_clearance_level": 2,
            "storage_location": "Heavy Rack C1-01",
        },
        {
            "sku": "PART-ALU-7075",
            "name": "7075-T6 High-Strength Aluminum Billet (150x150x50 mm)",
            "category": "Metals",
            "description": "High-strength aircraft aluminum alloy substitute for structural brackets.",
            "total_qty": 5,
            "available_qty": 4,
            "unit": "blocks",
            "unit_price_inr": Decimal("2950.00"),
            "min_clearance_level": 2,
            "storage_location": "Heavy Rack C1-02",
        },
        {
            "sku": "PART-OPT-ZNSE",
            "name": "ZnSe CO2 Laser Focusing Lens (20 mm)",
            "category": "Optics",
            "description": "Anti-reflective zinc selenide replacement lens for laser bay.",
            "total_qty": 4,
            "available_qty": 3,
            "unit": "pcs",
            "unit_price_inr": Decimal("3850.00"),
            "min_clearance_level": 2,
            "storage_location": "Optics Vault V1-03",
        },
        {
            "sku": "PART-ENDMILL-TI",
            "name": "TiAlN Coated 5-Flute Carbide End Mill (6 mm)",
            "category": "CNC Tooling",
            "description": "High-speed milling cutter rated for stainless and titanium alloys.",
            "total_qty": 6,
            "available_qty": 5,
            "unit": "pcs",
            "unit_price_inr": Decimal("1850.00"),
            "min_clearance_level": 3,
            "storage_location": "Tool Crib T3-08",
        },
        {
            "sku": "PART-SI-WAFER",
            "name": "4-inch Prime Silicon Wafer (Cassette of 5)",
            "category": "Cleanroom Substrates",
            "description": "P-type <100> test-grade silicon wafers for lithography runs.",
            "total_qty": 3,
            "available_qty": 2,
            "unit": "cassettes",
            "unit_price_inr": Decimal("9500.00"),
            "min_clearance_level": 3,
            "storage_location": "Cleanroom Dry Box D1",
        },
    ]
    for item in inventory_data:
        existing = session.execute(
            select(Inventory).where(Inventory.sku == item["sku"])
        ).scalar_one_or_none()
        if existing is None:
            session.add(Inventory(**item))
            counts["inventory"] += 1
    session.flush()

    # 5. Budgets (INR)
    budgets_data = [
        {
            "department": "Synthetic Fabrication",
            "fiscal_year": "FY2026-27",
            "allocated_amount_inr": Decimal("150000.00"),
            "spent_amount_inr": Decimal("18500.00"),
            "reserved_amount_inr": Decimal("0.00"),
        },
        {
            "department": "Rapid Prototyping",
            "fiscal_year": "FY2026-27",
            "allocated_amount_inr": Decimal("50000.00"),
            "spent_amount_inr": Decimal("12000.00"),
            "reserved_amount_inr": Decimal("0.00"),
        },
    ]
    for item in budgets_data:
        existing = session.execute(
            select(Budgets).where(Budgets.department == item["department"])
        ).scalar_one_or_none()
        if existing is None:
            session.add(Budgets(**item))
            counts["budgets"] += 1
    session.flush()

    # 6. Initial Bay Bookings (seeded only if table is empty)
    existing_bookings = session.execute(select(BayBookings.id)).first()
    if existing_bookings is None:
        op_102 = session.execute(
            select(Operators).where(Operators.operator_code == "OP-102")
        ).scalar_one()
        op_103 = session.execute(
            select(Operators).where(Operators.operator_code == "OP-103")
        ).scalar_one()
        bay_laser = session.execute(
            select(FabricationBays).where(FabricationBays.bay_code == "BAY-L2-LASER")
        ).scalar_one()
        bay_cnc = session.execute(
            select(FabricationBays).where(FabricationBays.bay_code == "BAY-L3-CNC")
        ).scalar_one()

        base_day = datetime.now(timezone.utc).replace(hour=9, minute=0, second=0, microsecond=0) + timedelta(days=1)
        seeded_bookings = [
            BayBookings(
                bay_id=bay_laser.id,
                operator_id=op_102.id,
                project_code="PROJ-DRONE-V4",
                purpose="Cut carbon-composite airframe plates for prototype v4.",
                start_time=base_day,
                end_time=base_day + timedelta(hours=2),
                status=BookingStatus.CONFIRMED,
            ),
            BayBookings(
                bay_id=bay_cnc.id,
                operator_id=op_103.id,
                project_code="PROJ-GIMBAL-X1",
                purpose="5-axis roughing and finishing of 6061-T6 gimbal yoke.",
                start_time=base_day + timedelta(hours=1),
                end_time=base_day + timedelta(hours=4),
                status=BookingStatus.CONFIRMED,
            ),
        ]
        session.add_all(seeded_bookings)
        counts["bookings"] = len(seeded_bookings)
        session.flush()

    # 7. Sample Purchase Order & Audit Log (if empty)
    existing_pos = session.execute(select(PurchaseOrders.id)).first()
    if existing_pos is None:
        op_102 = session.execute(
            select(Operators).where(Operators.operator_code == "OP-102")
        ).scalar_one()
        synth_budget = session.execute(
            select(Budgets).where(Budgets.department == "Synthetic Fabrication")
        ).scalar_one()
        pla_item = session.execute(
            select(Inventory).where(Inventory.sku == "PART-PLA-CF")
        ).scalar_one()

        sample_po = PurchaseOrders(
            po_number="PO-20261201-SEED01",
            operator_id=op_102.id,
            budget_id=synth_budget.id,
            inventory_id=pla_item.id,
            item_name="Carbon-Reinforced PLA Filament (1 kg Spool)",
            quantity=1,
            unit_price_inr=Decimal("1450.00"),
            total_cost_inr=Decimal("1450.00"),
            justification="Replenish Level 1 FDM stock for bracket iterations.",
            requires_chief_approval=False,
            status=PurchaseOrderStatus.EXECUTED,
        )
        session.add(sample_po)
        counts["purchase_orders"] = 1

        session.add(
            AuditLogs(
                operator_id=op_102.id,
                action="SEED_INIT",
                resource_type="purchase_order",
                resource_id=sample_po.po_number,
                outcome=AuditOutcome.ALLOWED,
                details={"note": "Initial Foundry seed completed."},
                prompt_override_detected=False,
            )
        )
        counts["audit_logs"] = 1
        session.flush()

    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description="Initialize and seed LabServe PostgreSQL database.")
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Clear existing LabServe tables before seeding fresh test data.",
    )
    args = parser.parse_args()

    print("Checking database connection...")
    if not check_connection(engine):
        raise RuntimeError("Database connection probe failed.")
    print("Database connection OK. Creating tables if missing...")
    init_db(engine)

    with transaction_scope() as session:
        counts = seed_database(session, reset=args.reset)
    print(f"Seeding complete. Inserted records: {counts}")

    try:
        from agent.graph import init_checkpointer

        init_checkpointer()
        print("LangGraph PostgresSaver checkpoint tables initialized.")
    except ImportError:
        pass


if __name__ == "__main__":
    main()
