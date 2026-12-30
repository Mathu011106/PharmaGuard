"""Inventory, expiry classification, batch transitions, and formatting helpers."""

from __future__ import annotations

import re
import sqlite3
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from database import create_connection, now_timestamp, today_ist

BATCH_STATUSES = ("ACTIVE", "QUARANTINED", "RECALLED", "RETURNED", "DISPOSED")
FINAL_STATUSES = ("RETURNED", "DISPOSED")
EXPIRY_CLASSES = ("EXPIRED", "CRITICAL", "WARNING", "UPCOMING", "SAFE")
NEAR_EXPIRY_CLASSES = ("CRITICAL", "WARNING", "UPCOMING")
MOVEMENT_TYPES = ("PURCHASE", "SALE", "ADJUSTMENT", "STATUS_CHANGE")

# Standard transitions allowed for non-expired batches.
# Expired ACTIVE batches may additionally transition to RETURNED or DISPOSED.
BASE_ALLOWED_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "ACTIVE": ("QUARANTINED", "RECALLED"),
    "QUARANTINED": ("ACTIVE", "RECALLED", "RETURNED", "DISPOSED"),
    "RECALLED": ("RETURNED", "DISPOSED"),
    "RETURNED": (),
    "DISPOSED": (),
}

EXPIRY_BADGE_MAP: dict[str, dict[str, str]] = {
    "EXPIRED": {"label": "Expired", "css": "badge-expired", "color": "#DC2626"},
    "CRITICAL": {"label": "Critical (0–30d)", "css": "badge-critical", "color": "#B91C1C"},
    "WARNING": {"label": "Warning (31–60d)", "css": "badge-warning", "color": "#D97706"},
    "UPCOMING": {"label": "Upcoming (61–90d)", "css": "badge-upcoming", "color": "#0284C7"},
    "SAFE": {"label": "Safe (>90d)", "css": "badge-safe", "color": "#059669"},
}

DOSAGE_FORMS = (
    "Tablet",
    "Capsule",
    "Syrup",
    "Suspension",
    "Injection",
    "Inhaler",
    "Ointment",
    "Cream",
    "Drops",
    "Powder",
    "Gel",
    "Spray",
    "Solution",
)

MEDICINE_CATEGORIES = (
    "Analgesic",
    "Antibiotic",
    "Antidiabetic",
    "Antihistamine",
    "Antipyretic",
    "Cardiovascular",
    "Dermatological",
    "Gastrointestinal",
    "Respiratory",
    "Vitamins & Supplements",
    "ENT & Ophthalmic",
    "Emergency & Critical Care",
)


class InventoryError(Exception):
    """Domain error raised for invalid inventory or batch operations."""


def normalize_text(value: str | None) -> str:
    """Trim and collapse consecutive whitespace."""
    if not value:
        return ""
    return re.sub(r"\s+", " ", str(value).strip())


def identity_key(value: str | None) -> str:
    """Normalized lowercase key used for case- and whitespace-insensitive checks."""
    return normalize_text(value).lower()


def parse_rupees_to_paise(raw_value: str | int | float | Decimal) -> int:
    """Convert a rupee amount into exact integer paise without floating-point drift."""
    text = normalize_text(str(raw_value)).replace(",", "").replace("₹", "")
    if not text:
        raise ValueError("Price is required.")
    try:
        dec = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError("Enter a valid numeric price.") from exc
    if dec < 0:
        raise ValueError("Price cannot be negative.")
    if dec.as_tuple().exponent < -2:
        raise ValueError("Price cannot have more than 2 decimal places.")
    paise = int((dec * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return paise


def format_inr(paise: int | None, *, include_symbol: bool = True) -> str:
    """Format integer paise using Indian numbering style (e.g. ₹1,23,456.50)."""
    if paise is None:
        paise = 0
    negative = paise < 0
    amount = abs(int(paise))
    rupees, rem_paise = divmod(amount, 100)
    rupee_str = str(rupees)
    if len(rupee_str) > 3:
        last_three = rupee_str[-3:]
        rest = rupee_str[:-3]
        groups = []
        while len(rest) > 2:
            groups.insert(0, rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.insert(0, rest)
        formatted_rupees = ",".join(groups) + "," + last_three
    else:
        formatted_rupees = rupee_str
    sign = "-" if negative else ""
    symbol = "₹" if include_symbol else ""
    return f"{sign}{symbol}{formatted_rupees}.{rem_paise:02d}"


def paise_to_input_str(paise: int | None) -> str:
    """Format integer paise as plain decimal string for form inputs."""
    if paise is None:
        return "0.00"
    rupees, rem = divmod(abs(int(paise)), 100)
    sign = "-" if paise < 0 else ""
    return f"{sign}{rupees}.{rem:02d}"


def parse_iso_date(raw_value: str | None, field_label: str = "Date") -> date:
    """Strictly parse a YYYY-MM-DD date string."""
    text = normalize_text(raw_value)
    if not text:
        raise ValueError(f"{field_label} is required.")
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{field_label} must be in YYYY-MM-DD format.") from exc


def parse_positive_int(raw_value: str | int | None, field_label: str = "Quantity") -> int:
    text = normalize_text(str(raw_value) if raw_value is not None else "")
    if not text or not re.fullmatch(r"\d+", text):
        raise ValueError(f"{field_label} must be a positive whole number.")
    value = int(text)
    if value <= 0:
        raise ValueError(f"{field_label} must be greater than zero.")
    return value


def parse_non_negative_int(raw_value: str | int | None, field_label: str = "Quantity") -> int:
    text = normalize_text(str(raw_value) if raw_value is not None else "")
    if not text or not re.fullmatch(r"\d+", text):
        raise ValueError(f"{field_label} must be a non-negative whole number.")
    return int(text)


def days_until_expiry(expiry_date_str: str, reference_date: date | None = None) -> int:
    """Return integer days from reference_date (Asia/Kolkata today) to expiry_date."""
    ref = reference_date or today_ist()
    exp = date.fromisoformat(expiry_date_str)
    return (exp - ref).days


def classify_expiry(expiry_date_str: str, reference_date: date | None = None) -> str:
    """Classify a batch dynamically based on days remaining in Asia/Kolkata."""
    days = days_until_expiry(expiry_date_str, reference_date)
    if days < 0:
        return "EXPIRED"
    if days <= 30:
        return "CRITICAL"
    if days <= 60:
        return "WARNING"
    if days <= 90:
        return "UPCOMING"
    return "SAFE"


def is_batch_sellable(
    status: str,
    available_quantity: int,
    expiry_date_str: str,
    medicine_active: int | bool = 1,
    reference_date: date | None = None,
) -> bool:
    """A batch is sellable through its expiry date if active, stocked, and medicine is active."""
    ref = reference_date or today_ist()
    return (
        bool(medicine_active)
        and status == "ACTIVE"
        and int(available_quantity) > 0
        and expiry_date_str >= ref.isoformat()
    )


def calculate_potential_loss_paise(
    available_quantity: int,
    purchase_price_paise: int,
    expiry_class: str,
    status: str,
) -> int:
    """Financial risk for expired and near-expiry stock still held."""
    if available_quantity <= 0 or status in FINAL_STATUSES:
        return 0
    if expiry_class in ("EXPIRED",) + NEAR_EXPIRY_CLASSES:
        return int(available_quantity) * int(purchase_price_paise)
    return 0


def classify_stock_status(sellable_quantity: int, reorder_level: int) -> str:
    """Compute medicine stock status from sellable batch quantity."""
    qty = int(sellable_quantity)
    if qty <= 0:
        return "OUT OF STOCK"
    if qty <= int(reorder_level):
        return "LOW STOCK"
    return "IN STOCK"


def get_allowed_transitions(
    current_status: str,
    expiry_date_str: str,
    user_role: str,
    reference_date: date | None = None,
) -> list[str]:
    """Return allowed next batch statuses for the given batch state and user role."""
    if current_status in FINAL_STATUSES:
        return []
    candidates = list(BASE_ALLOWED_TRANSITIONS.get(current_status, ()))
    if current_status == "ACTIVE" and days_until_expiry(expiry_date_str, reference_date) < 0:
        candidates.extend(["RETURNED", "DISPOSED"])
    if user_role == "ADMIN":
        return candidates
    if user_role == "PHARMACIST":
        return ["QUARANTINED"] if "QUARANTINED" in candidates else []
    return []


def validate_transition(
    current_status: str,
    new_status: str,
    expiry_date_str: str,
    user_role: str,
    reference_date: date | None = None,
) -> tuple[bool, str]:
    """Validate a requested batch status transition against business rules and role."""
    if new_status not in BATCH_STATUSES:
        return False, "Invalid target batch status."
    if current_status in FINAL_STATUSES:
        return False, f"Cannot change status of a {current_status} batch. This status is final."
    if current_status == new_status:
        return False, f"Batch is already {current_status}."

    # Check structural transition rule first
    admin_allowed = get_allowed_transitions(current_status, expiry_date_str, "ADMIN", reference_date)
    if new_status not in admin_allowed:
        if current_status == "ACTIVE" and new_status in ("RETURNED", "DISPOSED"):
            return (
                False,
                "Only expired ACTIVE batches can be returned or disposed directly. Quarantine it first.",
            )
        return False, f"Transition from {current_status} to {new_status} is not allowed."

    # Then enforce role authorization
    role_allowed = get_allowed_transitions(current_status, expiry_date_str, user_role, reference_date)
    if new_status not in role_allowed:
        return (
            False,
            f"Your role ({user_role}) is not permitted to transition a batch to {new_status}.",
        )
    return True, ""


def is_batch_locked(conn: sqlite3.Connection, batch_id: int) -> bool:
    """Return True if the batch has any SALE or ADJUSTMENT stock movement."""
    row = conn.execute(
        """
        SELECT 1
        FROM stock_movements
        WHERE batch_id = ? AND movement_type IN ('SALE', 'ADJUSTMENT')
        LIMIT 1
        """,
        (batch_id,),
    ).fetchone()
    return row is not None


def enrich_batch_row(row: sqlite3.Row | dict[str, Any], reference_date: date | None = None) -> dict[str, Any]:
    """Attach computed expiry, sellability, and financial loss fields to a batch row."""
    item = dict(row)
    ref = reference_date or today_ist()
    days = days_until_expiry(item["expiry_date"], ref)
    exp_class = classify_expiry(item["expiry_date"], ref)
    item["days_remaining"] = days
    item["expiry_class"] = exp_class
    item["expiry_meta"] = EXPIRY_BADGE_MAP[exp_class]
    item["is_near_expiry"] = exp_class in NEAR_EXPIRY_CLASSES
    item["is_expired"] = exp_class == "EXPIRED"
    item["is_sellable"] = is_batch_sellable(
        item["status"],
        item["available_quantity"],
        item["expiry_date"],
        item.get("medicine_active", 1),
        ref,
    )
    item["potential_loss_paise"] = calculate_potential_loss_paise(
        item["available_quantity"],
        item["purchase_price_paise"],
        exp_class,
        item["status"],
    )
    item["stock_value_paise"] = int(item["available_quantity"]) * int(item["purchase_price_paise"])
    return item


def get_medicines_with_stock(
    conn: sqlite3.Connection,
    *,
    search: str = "",
    category: str = "",
    stock_status: str = "",
    include_inactive: bool = True,
    reference_date: date | None = None,
) -> list[dict[str, Any]]:
    """Fetch medicines with dynamically calculated sellable stock and total held stock."""
    ref_iso = (reference_date or today_ist()).isoformat()
    conditions = []
    params: list[Any] = [ref_iso]

    if not include_inactive:
        conditions.append("m.is_active = 1")
    if search:
        pattern = f"%{normalize_text(search)}%"
        conditions.append(
            "(m.name LIKE ? OR m.generic_name LIKE ? OR m.manufacturer LIKE ? OR m.category LIKE ?)"
        )
        params.extend([pattern, pattern, pattern, pattern])
    if category:
        conditions.append("m.category = ?")
        params.append(category)

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    sql = f"""
        SELECT
            m.*,
            COALESCE(
                SUM(
                    CASE
                        WHEN b.status = 'ACTIVE' AND b.expiry_date >= ?
                        THEN b.available_quantity
                        ELSE 0
                    END
                ),
                0
            ) AS sellable_stock,
            COALESCE(
                SUM(
                    CASE
                        WHEN b.status NOT IN ('RETURNED', 'DISPOSED')
                        THEN b.available_quantity
                        ELSE 0
                    END
                ),
                0
            ) AS total_held_stock,
            COUNT(b.id) AS batch_count,
            MIN(
                CASE
                    WHEN b.status = 'ACTIVE' AND b.available_quantity > 0 AND b.expiry_date >= ?
                    THEN b.expiry_date
                    ELSE NULL
                END
            ) AS nearest_expiry_date
        FROM medicines m
        LEFT JOIN medicine_batches b ON b.medicine_id = m.id
        {where_clause}
        GROUP BY m.id
        ORDER BY m.name ASC, m.strength ASC
    """
    # Place second ref_iso right after the first one before where-clause params
    full_params = [ref_iso, ref_iso] + params[1:]
    rows = conn.execute(sql, full_params).fetchall()

    results: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["stock_status"] = classify_stock_status(item["sellable_stock"], item["reorder_level"])
        if stock_status and item["stock_status"] != stock_status:
            continue
        results.append(item)
    return results


def get_all_batches_enriched(
    conn: sqlite3.Connection,
    *,
    search: str = "",
    medicine_id: int | None = None,
    supplier_id: int | None = None,
    batch_status: str = "",
    expiry_filter: str = "",
    only_with_stock: bool = False,
    reference_date: date | None = None,
) -> list[dict[str, Any]]:
    """Fetch batches joined with medicine & supplier metadata and enriched with expiry metrics."""
    conditions = []
    params: list[Any] = []

    if search:
        pattern = f"%{normalize_text(search)}%"
        conditions.append("(b.batch_number LIKE ? OR m.name LIKE ? OR s.company_name LIKE ?)")
        params.extend([pattern, pattern, pattern])
    if medicine_id:
        conditions.append("b.medicine_id = ?")
        params.append(int(medicine_id))
    if supplier_id:
        conditions.append("b.supplier_id = ?")
        params.append(int(supplier_id))
    if batch_status:
        conditions.append("b.status = ?")
        params.append(batch_status)
    if only_with_stock:
        conditions.append("b.available_quantity > 0")

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    sql = f"""
        SELECT
            b.*,
            m.name AS medicine_name,
            m.generic_name,
            m.strength,
            m.dosage_form,
            m.category,
            m.selling_price_paise,
            m.is_active AS medicine_active,
            s.company_name AS supplier_name
        FROM medicine_batches b
        JOIN medicines m ON m.id = b.medicine_id
        JOIN suppliers s ON s.id = b.supplier_id
        {where_clause}
        ORDER BY b.expiry_date ASC, b.id ASC
    """
    rows = conn.execute(sql, params).fetchall()
    ref = reference_date or today_ist()
    enriched = [enrich_batch_row(row, ref) for row in rows]

    if expiry_filter:
        if expiry_filter == "NEAR_EXPIRY":
            enriched = [b for b in enriched if b["is_near_expiry"]]
        else:
            enriched = [b for b in enriched if b["expiry_class"] == expiry_filter]
    return enriched


def get_notification_summary(
    conn: sqlite3.Connection,
    reference_date: date | None = None,
) -> dict[str, Any]:
    """Compute live expiry and stock notifications directly from SQLite."""
    ref = reference_date or today_ist()
    batches = get_all_batches_enriched(conn, only_with_stock=True, reference_date=ref)
    active_batches = [b for b in batches if b["status"] not in FINAL_STATUSES]

    expired_batches = [b for b in active_batches if b["expiry_class"] == "EXPIRED"]
    near_expiry_batches = [b for b in active_batches if b["is_near_expiry"]]

    medicines = get_medicines_with_stock(conn, include_inactive=False, reference_date=ref)
    low_stock_meds = [m for m in medicines if m["stock_status"] == "LOW STOCK"]
    out_of_stock_meds = [m for m in medicines if m["stock_status"] == "OUT OF STOCK"]

    total_count = (
        len(expired_batches)
        + len(near_expiry_batches)
        + len(low_stock_meds)
        + len(out_of_stock_meds)
    )
    return {
        "expired_batches": expired_batches,
        "near_expiry_batches": near_expiry_batches,
        "low_stock_meds": low_stock_meds,
        "out_of_stock_meds": out_of_stock_meds,
        "expired_count": len(expired_batches),
        "near_expiry_count": len(near_expiry_batches),
        "low_stock_count": len(low_stock_meds),
        "out_of_stock_count": len(out_of_stock_meds),
        "total_count": total_count,
    }


def transition_batch_status(
    db_path: Path | str,
    *,
    batch_id: int,
    new_status: str,
    reason: str,
    user_id: int,
    user_role: str,
    reference_date: date | None = None,
) -> dict[str, Any]:
    """Atomically transition a batch status and record a STATUS_CHANGE stock movement."""
    clean_reason = normalize_text(reason)
    if not clean_reason:
        raise InventoryError("A reason is required for every batch status change.")

    conn = create_connection(db_path, autocommit=True)
    try:
        conn.execute("BEGIN IMMEDIATE;")
        batch = conn.execute(
            "SELECT * FROM medicine_batches WHERE id = ?",
            (batch_id,),
        ).fetchone()
        if not batch:
            conn.execute("ROLLBACK;")
            raise InventoryError("Medicine batch not found.")

        old_status = batch["status"]
        old_qty = int(batch["available_quantity"])
        ok, err_msg = validate_transition(
            old_status,
            new_status,
            batch["expiry_date"],
            user_role,
            reference_date,
        )
        if not ok:
            conn.execute("ROLLBACK;")
            raise InventoryError(err_msg)

        new_qty = 0 if new_status in FINAL_STATUSES else old_qty
        ts = now_timestamp()

        conn.execute(
            """
            UPDATE medicine_batches
            SET status = ?, available_quantity = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_status, new_qty, ts, batch_id),
        )
        conn.execute(
            """
            INSERT INTO stock_movements (
                batch_id, movement_type, previous_quantity, new_quantity,
                previous_status, new_status, reason, user_id, sale_id, created_at
            )
            VALUES (?, 'STATUS_CHANGE', ?, ?, ?, ?, ?, ?, NULL, ?)
            """,
            (batch_id, old_qty, new_qty, old_status, new_status, clean_reason, user_id, ts),
        )
        conn.execute("COMMIT;")
        return {
            "batch_id": batch_id,
            "batch_number": batch["batch_number"],
            "old_status": old_status,
            "new_status": new_status,
            "old_quantity": old_qty,
            "new_quantity": new_qty,
        }
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise
    finally:
        conn.close()


def adjust_batch_stock(
    db_path: Path | str,
    *,
    batch_id: int,
    new_quantity: int,
    reason: str,
    user_id: int,
) -> dict[str, Any]:
    """Atomically adjust a batch's available quantity and log an ADJUSTMENT movement."""
    clean_reason = normalize_text(reason)
    if not clean_reason:
        raise InventoryError("A reason is required for every stock adjustment.")
    if int(new_quantity) < 0:
        raise InventoryError("Adjusted quantity cannot be negative.")

    conn = create_connection(db_path, autocommit=True)
    try:
        conn.execute("BEGIN IMMEDIATE;")
        batch = conn.execute(
            "SELECT * FROM medicine_batches WHERE id = ?",
            (batch_id,),
        ).fetchone()
        if not batch:
            conn.execute("ROLLBACK;")
            raise InventoryError("Medicine batch not found.")
        if batch["status"] in FINAL_STATUSES:
            conn.execute("ROLLBACK;")
            raise InventoryError(f"Cannot adjust stock of a {batch['status']} batch.")

        old_qty = int(batch["available_quantity"])
        target_qty = int(new_quantity)
        if target_qty == old_qty:
            conn.execute("ROLLBACK;")
            raise InventoryError("New quantity is the same as the current available quantity.")

        ts = now_timestamp()
        conn.execute(
            "UPDATE medicine_batches SET available_quantity = ?, updated_at = ? WHERE id = ?",
            (target_qty, ts, batch_id),
        )
        conn.execute(
            """
            INSERT INTO stock_movements (
                batch_id, movement_type, previous_quantity, new_quantity,
                previous_status, new_status, reason, user_id, sale_id, created_at
            )
            VALUES (?, 'ADJUSTMENT', ?, ?, ?, ?, ?, ?, NULL, ?)
            """,
            (
                batch_id,
                old_qty,
                target_qty,
                batch["status"],
                batch["status"],
                clean_reason,
                user_id,
                ts,
            ),
        )
        conn.execute("COMMIT;")
        return {
            "batch_id": batch_id,
            "batch_number": batch["batch_number"],
            "old_quantity": old_qty,
            "new_quantity": target_qty,
        }
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise
    finally:
        conn.close()
