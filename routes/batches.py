"""Medicine batch management blueprint with strict locking and status transition controls."""

from __future__ import annotations

from flask import Blueprint, current_app, flash, g, redirect, render_template, request, url_for

from database import get_db, get_db_path, now_timestamp, today_ist
from routes.auth import login_required, roles_required
from services.inventory import (
    BATCH_STATUSES,
    EXPIRY_CLASSES,
    InventoryError,
    get_all_batches_enriched,
    get_allowed_transitions,
    is_batch_locked,
    normalize_text,
    paise_to_input_str,
    parse_iso_date,
    parse_positive_int,
    parse_rupees_to_paise,
    transition_batch_status,
)

batches_bp = Blueprint("batches", __name__, url_prefix="/batches")


def _parse_batch_core(form, *, require_non_expired: bool, require_qty: bool) -> tuple[dict, list[str]]:
    errors: list[str] = []
    batch_number = normalize_text(form.get("batch_number")).upper()
    mfg_raw = form.get("manufacturing_date", "")
    exp_raw = form.get("expiry_date", "")
    rec_raw = form.get("received_date", "") or today_ist().isoformat()
    price_raw = form.get("purchase_price", "")
    qty_raw = form.get("purchased_quantity", "")

    med_id = request.form.get("medicine_id", type=int)
    sup_id = request.form.get("supplier_id", type=int)

    if not med_id:
        errors.append("Select a medicine.")
    if not sup_id:
        errors.append("Select a supplier.")
    if not batch_number:
        errors.append("Batch number is required.")

    mfg_date = None
    exp_date = None
    rec_date = None
    try:
        mfg_date = parse_iso_date(mfg_raw, "Manufacturing date")
    except ValueError as exc:
        errors.append(str(exc))
    try:
        exp_date = parse_iso_date(exp_raw, "Expiry date")
    except ValueError as exc:
        errors.append(str(exc))
    try:
        rec_date = parse_iso_date(rec_raw, "Received date")
    except ValueError as exc:
        errors.append(str(exc))

    if mfg_date and exp_date and mfg_date >= exp_date:
        errors.append("Manufacturing date must be strictly before expiry date.")
    if require_non_expired and exp_date and exp_date < today_ist():
        errors.append("Already-expired batches cannot be added to active inventory.")

    purchased_qty = None
    if require_qty:
        try:
            purchased_qty = parse_positive_int(qty_raw, "Purchased quantity")
        except ValueError as exc:
            errors.append(str(exc))

    purchase_price_paise = 0
    try:
        purchase_price_paise = parse_rupees_to_paise(price_raw)
    except ValueError as exc:
        errors.append(f"Purchase price: {exc}")

    return (
        {
            "medicine_id": med_id,
            "supplier_id": sup_id,
            "batch_number": batch_number,
            "manufacturing_date": mfg_date.isoformat() if mfg_date else mfg_raw,
            "expiry_date": exp_date.isoformat() if exp_date else exp_raw,
            "received_date": rec_date.isoformat() if rec_date else rec_raw,
            "purchased_quantity": purchased_qty,
            "purchased_quantity_input": qty_raw,
            "purchase_price_paise": purchase_price_paise,
            "purchase_price_input": price_raw,
        },
        errors,
    )


@batches_bp.route("/")
@login_required
def list_batches():
    conn = get_db()
    search = normalize_text(request.args.get("q"))
    medicine_id = request.args.get("medicine_id", type=int)
    supplier_id = request.args.get("supplier_id", type=int)
    expiry_filter = normalize_text(request.args.get("expiry"))
    status_filter = normalize_text(request.args.get("status"))

    batches = get_all_batches_enriched(
        conn,
        search=search,
        medicine_id=medicine_id,
        supplier_id=supplier_id,
        batch_status=status_filter,
        expiry_filter=expiry_filter,
    )
    medicines = conn.execute(
        "SELECT id, name, strength, dosage_form, is_active FROM medicines ORDER BY name ASC"
    ).fetchall()
    suppliers = conn.execute(
        "SELECT id, company_name, is_active FROM suppliers ORDER BY company_name ASC"
    ).fetchall()

    return render_template(
        "batches/list.html",
        batches=batches,
        medicines=medicines,
        suppliers=suppliers,
        batch_statuses=BATCH_STATUSES,
        expiry_classes=EXPIRY_CLASSES,
        search=search,
        selected_medicine_id=medicine_id,
        selected_supplier_id=supplier_id,
        selected_expiry=expiry_filter,
        selected_status=status_filter,
    )


@batches_bp.route("/add", methods=["GET", "POST"])
@roles_required("ADMIN", "PHARMACIST")
def add_batch():
    conn = get_db()
    medicines = conn.execute(
        "SELECT id, name, strength, dosage_form, manufacturer FROM medicines WHERE is_active = 1 ORDER BY name ASC"
    ).fetchall()
    suppliers = conn.execute(
        "SELECT id, company_name FROM suppliers WHERE is_active = 1 ORDER BY company_name ASC"
    ).fetchall()

    form_data = {
        "medicine_id": request.args.get("medicine_id", type=int),
        "supplier_id": request.args.get("supplier_id", type=int),
        "batch_number": "",
        "manufacturing_date": "",
        "expiry_date": "",
        "received_date": today_ist().isoformat(),
        "purchased_quantity_input": "",
        "purchase_price_input": "",
    }

    if request.method == "POST":
        form_data, errors = _parse_batch_core(request.form, require_non_expired=True, require_qty=True)

        if form_data["medicine_id"]:
            med = conn.execute(
                "SELECT id, name, is_active FROM medicines WHERE id = ?",
                (form_data["medicine_id"],),
            ).fetchone()
            if med is None:
                errors.append("Selected medicine does not exist.")
            elif not med["is_active"]:
                errors.append(f"Medicine '{med['name']}' is inactive. Cannot add batches to inactive medicines.")

        if form_data["supplier_id"]:
            sup = conn.execute(
                "SELECT id, company_name, is_active FROM suppliers WHERE id = ?",
                (form_data["supplier_id"],),
            ).fetchone()
            if sup is None:
                errors.append("Selected supplier does not exist.")
            elif not sup["is_active"]:
                errors.append(f"Supplier '{sup['company_name']}' is inactive. Cannot purchase from inactive suppliers.")

        if not errors:
            dup = conn.execute(
                """
                SELECT id FROM medicine_batches
                WHERE medicine_id = ? AND LOWER(TRIM(batch_number)) = LOWER(TRIM(?))
                """,
                (form_data["medicine_id"], form_data["batch_number"]),
            ).fetchone()
            if dup:
                errors.append(f"Batch number '{form_data['batch_number']}' already exists for this medicine.")

        if errors:
            for err in errors:
                flash(err, "danger")
        else:
            ts = now_timestamp()
            qty = form_data["purchased_quantity"]
            cur = conn.execute(
                """
                INSERT INTO medicine_batches (
                    medicine_id, supplier_id, batch_number, manufacturing_date, expiry_date,
                    purchased_quantity, available_quantity, purchase_price_paise,
                    received_date, status, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?, ?)
                """,
                (
                    form_data["medicine_id"],
                    form_data["supplier_id"],
                    form_data["batch_number"],
                    form_data["manufacturing_date"],
                    form_data["expiry_date"],
                    qty,
                    qty,
                    form_data["purchase_price_paise"],
                    form_data["received_date"],
                    ts,
                    ts,
                ),
            )
            batch_id = int(cur.lastrowid)
            conn.execute(
                """
                INSERT INTO stock_movements (
                    batch_id, movement_type, previous_quantity, new_quantity,
                    previous_status, new_status, reason, user_id, sale_id, created_at
                )
                VALUES (?, 'PURCHASE', 0, ?, NULL, 'ACTIVE', ?, ?, NULL, ?)
                """,
                (batch_id, qty, f"New batch purchase ({form_data['batch_number']})", g.user["id"], ts),
            )
            conn.commit()
            flash(f"Batch '{form_data['batch_number']}' added with {qty} units.", "success")
            return redirect(url_for("batches.view_batch", batch_id=batch_id))

    return render_template(
        "batches/form.html",
        mode="add",
        batch=form_data,
        medicines=medicines,
        suppliers=suppliers,
        locked=False,
    )


@batches_bp.route("/<int:batch_id>")
@login_required
def view_batch(batch_id: int):
    conn = get_db()
    rows = get_all_batches_enriched(conn)
    batch = next((b for b in rows if b["id"] == batch_id), None)
    if batch is None:
        flash("Medicine batch not found.", "danger")
        return redirect(url_for("batches.list_batches"))

    locked = is_batch_locked(conn, batch_id)
    allowed_transitions = get_allowed_transitions(batch["status"], batch["expiry_date"], g.user["role"])

    movements = conn.execute(
        """
        SELECT sm.*, u.full_name AS user_name, s.invoice_number
        FROM stock_movements sm
        JOIN users u ON u.id = sm.user_id
        LEFT JOIN sales s ON s.id = sm.sale_id
        WHERE sm.batch_id = ?
        ORDER BY sm.created_at DESC, sm.id DESC
        """,
        (batch_id,),
    ).fetchall()

    return render_template(
        "batches/detail.html",
        batch=batch,
        locked=locked,
        allowed_transitions=allowed_transitions,
        movements=movements,
    )


@batches_bp.route("/<int:batch_id>/edit", methods=["GET", "POST"])
@roles_required("ADMIN")
def edit_batch(batch_id: int):
    conn = get_db()
    row = conn.execute("SELECT * FROM medicine_batches WHERE id = ?", (batch_id,)).fetchone()
    if row is None:
        flash("Medicine batch not found.", "danger")
        return redirect(url_for("batches.list_batches"))

    locked = is_batch_locked(conn, batch_id)
    medicines = conn.execute(
        "SELECT id, name, strength, dosage_form, manufacturer, is_active FROM medicines ORDER BY name ASC"
    ).fetchall()
    suppliers = conn.execute(
        "SELECT id, company_name, is_active FROM suppliers ORDER BY company_name ASC"
    ).fetchall()

    form_data = dict(row)
    form_data["purchase_price_input"] = paise_to_input_str(row["purchase_price_paise"])
    form_data["purchased_quantity_input"] = str(row["purchased_quantity"])

    if request.method == "POST":
        # Reject any attempt to edit available_quantity directly
        if "available_quantity" in request.form and str(request.form.get("available_quantity")).strip() not in ("", str(row["available_quantity"])):
            flash("Available quantity cannot be edited directly. Use Stock Adjustments instead.", "danger")
            return redirect(url_for("batches.edit_batch", batch_id=batch_id))

        if locked:
            # When locked, only batch_number may be updated; reject tampering with locked fields
            new_batch_no = normalize_text(request.form.get("batch_number")).upper()
            errors: list[str] = []
            if not new_batch_no:
                errors.append("Batch number is required.")
            dup = conn.execute(
                """
                SELECT id FROM medicine_batches
                WHERE medicine_id = ? AND LOWER(TRIM(batch_number)) = LOWER(TRIM(?)) AND id != ?
                """,
                (row["medicine_id"], new_batch_no, batch_id),
            ).fetchone()
            if dup:
                errors.append(f"Batch number '{new_batch_no}' already exists for this medicine.")

            # Verify no locked field was tampered with
            if (
                (request.form.get("medicine_id") and str(request.form.get("medicine_id")) != str(row["medicine_id"]))
                or (request.form.get("supplier_id") and str(request.form.get("supplier_id")) != str(row["supplier_id"]))
                or (request.form.get("manufacturing_date") and request.form.get("manufacturing_date") != row["manufacturing_date"])
                or (request.form.get("expiry_date") and request.form.get("expiry_date") != row["expiry_date"])
                or (request.form.get("received_date") and request.form.get("received_date") != row["received_date"])
                or (request.form.get("purchased_quantity") and str(request.form.get("purchased_quantity")).strip() != str(row["purchased_quantity"]))
            ):
                errors.append("This batch is locked because it has recorded sales or stock adjustments. Only the batch number can be edited.")

            if errors:
                for err in errors:
                    flash(err, "danger")
                form_data["batch_number"] = new_batch_no
            else:
                conn.execute(
                    "UPDATE medicine_batches SET batch_number = ?, updated_at = ? WHERE id = ?",
                    (new_batch_no, now_timestamp(), batch_id),
                )
                conn.commit()
                flash("Batch number updated. Locked fields were preserved.", "success")
                return redirect(url_for("batches.view_batch", batch_id=batch_id))
        else:
            updated, errors = _parse_batch_core(request.form, require_non_expired=False, require_qty=False)
            # Never silently change purchased/available quantity during edit
            if request.form.get("purchased_quantity") and str(request.form.get("purchased_quantity")).strip() != str(row["purchased_quantity"]):
                errors.append("Quantities cannot be edited directly. Use Stock Adjustments to record quantity changes.")

            if not errors:
                dup = conn.execute(
                    """
                    SELECT id FROM medicine_batches
                    WHERE medicine_id = ? AND LOWER(TRIM(batch_number)) = LOWER(TRIM(?)) AND id != ?
                    """,
                    (updated["medicine_id"], updated["batch_number"], batch_id),
                ).fetchone()
                if dup:
                    errors.append(f"Batch number '{updated['batch_number']}' already exists for this medicine.")

            if errors:
                for err in errors:
                    flash(err, "danger")
                updated["id"] = batch_id
                updated["available_quantity"] = row["available_quantity"]
                updated["purchased_quantity"] = row["purchased_quantity"]
                updated["purchased_quantity_input"] = str(row["purchased_quantity"])
                updated["status"] = row["status"]
                form_data = updated
            else:
                conn.execute(
                    """
                    UPDATE medicine_batches
                    SET medicine_id = ?, supplier_id = ?, batch_number = ?,
                        manufacturing_date = ?, expiry_date = ?, purchase_price_paise = ?,
                        received_date = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        updated["medicine_id"],
                        updated["supplier_id"],
                        updated["batch_number"],
                        updated["manufacturing_date"],
                        updated["expiry_date"],
                        updated["purchase_price_paise"],
                        updated["received_date"],
                        now_timestamp(),
                        batch_id,
                    ),
                )
                conn.commit()
                flash(f"Batch '{updated['batch_number']}' updated.", "success")
                return redirect(url_for("batches.view_batch", batch_id=batch_id))

    return render_template(
        "batches/form.html",
        mode="edit",
        batch=form_data,
        medicines=medicines,
        suppliers=suppliers,
        locked=locked,
    )


@batches_bp.route("/<int:batch_id>/status", methods=["POST"])
@roles_required("ADMIN", "PHARMACIST")
def change_status(batch_id: int):
    new_status = normalize_text(request.form.get("new_status")).upper()
    reason = request.form.get("reason", "")
    next_url = request.form.get("next") or url_for("batches.view_batch", batch_id=batch_id)

    try:
        result = transition_batch_status(
            get_db_path(),
            batch_id=batch_id,
            new_status=new_status,
            reason=reason,
            user_id=g.user["id"],
            user_role=g.user["role"],
        )
        msg = f"Batch {result['batch_number']} transitioned from {result['old_status']} to {result['new_status']}."
        if result["new_status"] in ("RETURNED", "DISPOSED"):
            msg += " Available quantity set to 0."
        flash(msg, "success")
    except InventoryError as exc:
        flash(str(exc), "danger")

    return redirect(next_url)
