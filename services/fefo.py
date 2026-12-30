"""FEFO (First Expiry, First Out) transactional sale processing."""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path
from typing import Any

from database import create_connection, now_ist, now_timestamp, today_ist


class SaleError(Exception):
    """Base error for sale processing failures."""


class SaleValidationError(SaleError):
    """Raised when sale input is invalid (missing items, inactive medicine, bad quantity)."""


class InsufficientStockError(SaleError):
    """Raised when eligible non-expired stock cannot satisfy requested sale quantity."""


class DuplicateSubmissionError(SaleError):
    """Raised when the same checkout submission token is submitted more than once."""

    def __init__(self, sale_id: int, invoice_number: str):
        super().__init__(f"Sale already processed as invoice {invoice_number}.")
        self.sale_id = sale_id
        self.invoice_number = invoice_number


def _generate_invoice_number(conn: sqlite3.Connection, sale_date: date) -> str:
    """Generate sequential invoice number like PG-20261230-0001."""
    prefix = f"PG-{sale_date.strftime('%Y%m%d')}-"
    row = conn.execute(
        """
        SELECT invoice_number
        FROM sales
        WHERE invoice_number LIKE ?
        ORDER BY invoice_number DESC
        LIMIT 1
        """,
        (f"{prefix}%",),
    ).fetchone()
    if row is None:
        next_num = 1
    else:
        tail = row["invoice_number"].split("-")[-1]
        next_num = int(tail) + 1 if tail.isdigit() else 1
    return f"{prefix}{next_num:04d}"


def get_sellable_batches_fefo(
    conn: sqlite3.Connection,
    medicine_id: int,
    ref_date_iso: str,
) -> list[sqlite3.Row]:
    """Return eligible batches sorted by earliest expiry date, then lowest batch ID (FEFO)."""
    return conn.execute(
        """
        SELECT id, batch_number, expiry_date, available_quantity, purchase_price_paise, status
        FROM medicine_batches
        WHERE medicine_id = ?
          AND status = 'ACTIVE'
          AND available_quantity > 0
          AND expiry_date >= ?
        ORDER BY expiry_date ASC, id ASC
        """,
        (medicine_id, ref_date_iso),
    ).fetchall()


def _normalize_cart_items(raw_items: list[dict[str, Any]]) -> list[tuple[int, int]]:
    """Aggregate duplicate medicine IDs and validate positive integer quantities."""
    if not raw_items:
        raise SaleValidationError("Cart is empty. Add at least one medicine before checkout.")

    aggregated: dict[int, int] = {}
    for entry in raw_items:
        try:
            med_id = int(entry["medicine_id"])
            qty = int(entry["quantity"])
        except (KeyError, TypeError, ValueError) as exc:
            raise SaleValidationError("Invalid medicine or quantity in cart.") from exc
        if med_id <= 0 or qty <= 0:
            raise SaleValidationError("Quantity for every medicine must be a positive whole number.")
        aggregated[med_id] = aggregated.get(med_id, 0) + qty

    return list(aggregated.items())


def process_sale(
    db_path: Path | str,
    *,
    user_id: int,
    items: list[dict[str, Any]],
    submission_token: str | None = None,
    reference_date: date | None = None,
) -> dict[str, Any]:
    """
    Execute an entire multi-item sale atomically using SQLite BEGIN IMMEDIATE and FEFO.

    If any medicine is inactive or has insufficient non-expired stock, the entire
    transaction is rolled back so stock is never partially deducted or negative.
    """
    normalized_items = _normalize_cart_items(items)
    token = submission_token.strip() if submission_token else None
    ref_date = reference_date or today_ist()
    ref_date_iso = ref_date.isoformat()
    sale_ts = now_timestamp() if reference_date is None else f"{ref_date_iso} {now_ist().strftime('%H:%M:%S')}"

    conn = create_connection(db_path, autocommit=True)
    try:
        conn.execute("BEGIN IMMEDIATE;")

        # Prevent duplicate sales from repeated form submissions
        if token:
            existing = conn.execute(
                "SELECT id, invoice_number FROM sales WHERE submission_token = ?",
                (token,),
            ).fetchone()
            if existing is not None:
                conn.execute("ROLLBACK;")
                raise DuplicateSubmissionError(existing["id"], existing["invoice_number"])

        # Step 1: Validate every requested medicine and plan FEFO batch deductions
        planned_allocations: list[dict[str, Any]] = []
        total_items = 0
        total_amount_paise = 0

        for med_id, requested_qty in normalized_items:
            med = conn.execute(
                """
                SELECT id, name, strength, dosage_form, selling_price_paise, is_active
                FROM medicines
                WHERE id = ?
                """,
                (med_id,),
            ).fetchone()
            if med is None:
                conn.execute("ROLLBACK;")
                raise SaleValidationError(f"Medicine (ID {med_id}) does not exist.")
            if not med["is_active"]:
                conn.execute("ROLLBACK;")
                raise SaleValidationError(f"'{med['name']}' is inactive and cannot be sold.")

            batches = get_sellable_batches_fefo(conn, med_id, ref_date_iso)
            available_total = sum(int(b["available_quantity"]) for b in batches)
            if available_total < requested_qty:
                conn.execute("ROLLBACK;")
                raise InsufficientStockError(
                    f"Insufficient sellable stock for {med['name']} ({med['strength']}): "
                    f"requested {requested_qty}, available {available_total}."
                )

            remaining = requested_qty
            name_snapshot = f"{med['name']} {med['strength']} ({med['dosage_form']})"
            unit_price = int(med["selling_price_paise"])

            for batch in batches:
                if remaining <= 0:
                    break
                batch_avail = int(batch["available_quantity"])
                take_qty = min(batch_avail, remaining)
                line_total = take_qty * unit_price
                planned_allocations.append(
                    {
                        "medicine_id": med_id,
                        "medicine_name_snapshot": name_snapshot,
                        "batch_id": int(batch["id"]),
                        "batch_number_snapshot": batch["batch_number"],
                        "previous_quantity": batch_avail,
                        "new_quantity": batch_avail - take_qty,
                        "quantity": take_qty,
                        "unit_price_paise": unit_price,
                        "line_total_paise": line_total,
                    }
                )
                remaining -= take_qty

            total_items += requested_qty
            total_amount_paise += requested_qty * unit_price

        # Step 2: Create sales header
        invoice_number = _generate_invoice_number(conn, ref_date)
        cursor = conn.execute(
            """
            INSERT INTO sales (
                invoice_number, submission_token, user_id, sale_date,
                total_items, total_amount_paise, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                invoice_number,
                token,
                user_id,
                sale_ts,
                total_items,
                total_amount_paise,
                sale_ts,
                sale_ts,
            ),
        )
        sale_id = int(cursor.lastrowid)

        # Step 3: Deduct each batch atomically and write sale_items + stock_movements
        for alloc in planned_allocations:
            upd = conn.execute(
                """
                UPDATE medicine_batches
                SET available_quantity = available_quantity - ?, updated_at = ?
                WHERE id = ?
                  AND status = 'ACTIVE'
                  AND expiry_date >= ?
                  AND available_quantity >= ?
                """,
                (
                    alloc["quantity"],
                    sale_ts,
                    alloc["batch_id"],
                    ref_date_iso,
                    alloc["quantity"],
                ),
            )
            if upd.rowcount != 1:
                conn.execute("ROLLBACK;")
                raise InsufficientStockError(
                    f"Stock changed concurrently for batch {alloc['batch_number_snapshot']}. "
                    "Please retry."
                )

            conn.execute(
                """
                INSERT INTO sale_items (
                    sale_id, medicine_id, batch_id, medicine_name_snapshot,
                    batch_number_snapshot, quantity, unit_price_paise, line_total_paise, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sale_id,
                    alloc["medicine_id"],
                    alloc["batch_id"],
                    alloc["medicine_name_snapshot"],
                    alloc["batch_number_snapshot"],
                    alloc["quantity"],
                    alloc["unit_price_paise"],
                    alloc["line_total_paise"],
                    sale_ts,
                ),
            )

            conn.execute(
                """
                INSERT INTO stock_movements (
                    batch_id, movement_type, previous_quantity, new_quantity,
                    previous_status, new_status, reason, user_id, sale_id, created_at
                )
                VALUES (?, 'SALE', ?, ?, 'ACTIVE', 'ACTIVE', ?, ?, ?, ?)
                """,
                (
                    alloc["batch_id"],
                    alloc["previous_quantity"],
                    alloc["new_quantity"],
                    f"Sale {invoice_number}",
                    user_id,
                    sale_id,
                    sale_ts,
                ),
            )

        conn.execute("COMMIT;")
        return {
            "sale_id": sale_id,
            "invoice_number": invoice_number,
            "sale_date": sale_ts,
            "total_items": total_items,
            "total_amount_paise": total_amount_paise,
            "allocations": planned_allocations,
        }
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise
    finally:
        conn.close()
