"""PostgreSQL ENUM definitions for LabServe database models."""

import enum


class CertificationLevel(str, enum.Enum):
    """Operator certification proficiency levels."""

    BASIC = "BASIC"
    INTERMEDIATE = "INTERMEDIATE"
    ADVANCED = "ADVANCED"
    MASTER = "MASTER"


class BookingStatus(str, enum.Enum):
    """Lifecycle states for fabrication bay reservations."""

    PENDING = "PENDING"
    CONFIRMED = "CONFIRMED"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"


class RequestStatus(str, enum.Enum):
    """Lifecycle states for natural-language fabrication requests."""

    PENDING = "PENDING"
    VALIDATING = "VALIDATING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"


class PurchaseStatus(str, enum.Enum):
    """Lifecycle states for procurement purchase orders."""

    DRAFT = "DRAFT"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    APPROVED = "APPROVED"
    ORDERED = "ORDERED"
    RECEIVED = "RECEIVED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"


class ApprovalStatus(str, enum.Enum):
    """Human approval states for purchase orders (required above ₹2,000)."""

    NOT_REQUIRED = "NOT_REQUIRED"
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class TransactionType(str, enum.Enum):
    """Inventory movement direction for part transactions."""

    BORROW = "BORROW"
    RETURN = "RETURN"


class TransactionStatus(str, enum.Enum):
    """Execution states for part borrow/return transactions."""

    PENDING = "PENDING"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"


class ActionStatus(str, enum.Enum):
    """Outcome states recorded in the system audit log."""

    SUCCESS = "SUCCESS"
    REFUSED = "REFUSED"
    FAILED = "FAILED"
