"""Stock management blueprint: overview, batch availability, alerts, adjustments, and movement log."""

from __future__ import annotations

from flask import Blueprint, flash, g, redirect, render_template, request, url_for

from database import get_db, get_db_path, today_ist
from routes.auth import login_required, roles_required
from services.inventory import (
    FINAL_STATUSES,
    InventoryError,
    MOVEMENT_TYPES,
    adjust_batch_stock,
    get_all_batches_enriched,
    get_medicines_with_stock,
    normalize_text,
    parse_non_negative_int,
)

stock_bp = Blueprint("stock", __name__, url_prefix="/stock")


@stock_bp.route("/")
@login_required
def overview():
    conn = get_db()
    today = today_ist()
    search = normalize_text(request.args.get("q"))
    stock_filter = normalize_text(request.args.get("stock_status"))
    movement_type = normalize_text(request.args.get("movement_type")).upper()
    active_tab = normalize_text(request.args.get("tab", "overview"))

    medicines = get_medicines_with_stock(
        conn, search=search, stock_status=stock_filter, include_inactive=False, reference_date=today
    )
    batches = get_all_batches_enriched(conn, search=search, reference_date=today)
    adjustable_batches = [b for b in batches if b["status"] not in FINAL_STATUSES]

    all_meds_unfiltered = get_medicines_with_stock(conn, include_inactive=False, reference_date=today)
    out_of_stock_meds = [m for m in all_meds_unfiltered if m["stock_status"] == "OUT OF STOCK"]
    low_stock_meds = [m for m in all_meds_unfiltered if m["stock_status"] == "LOW STOCK"]
    in_stock_meds = [m for m in all_meds_unfiltered if m["stock_status"] == "IN STOCK"]

    mv_conditions = []
    mv_params = []
    if movement_type in MOVEMENT_TYPES:
        mv_conditions.append("sm.movement_type = ?")
        mv_params.append(movement_type)
    if search:
        pat = f"%{search}%"
        mv_conditions.append("(b.batch_number LIKE ? OR m.name LIKE ? OR sm.reason LIKE ?)")
        mv_params.extend([pat, pat, pat])
    mv_where = f"WHERE {' AND '.join(mv_conditions)}" if mv_conditions else ""
    movements = conn.execute(
        f"""
        SELECT sm.*, b.batch_number, m.name AS medicine_name, m.strength,
               u.full_name AS user_name, s.invoice_number
        FROM stock_movements sm
        JOIN medicine_batches b ON b.id = sm.batch_id
        JOIN medicines m ON m.id = b.medicine_id
        JOIN users u ON u.id = sm.user_id
        LEFT JOIN sales s ON s.id = sm.sale_id
        {mv_where}
        ORDER BY sm.created_at DESC, sm.id DESC
        LIMIT 150
        """,
        mv_params,
    ).fetchall()

    return render_template(
        "stock/overview.html",
        medicines=medicines,
        batches=batches,
        adjustable_batches=adjustable_batches,
        out_of_stock_meds=out_of_stock_meds,
        low_stock_meds=low_stock_meds,
        in_stock_count=len(in_stock_meds),
        total_sellable_units=sum(m["sellable_stock"] for m in all_meds_unfiltered),
        movements=movements,
        movement_types=MOVEMENT_TYPES,
        search=search,
        selected_stock_status=stock_filter,
        selected_movement_type=movement_type,
        active_tab=active_tab,
    )


@stock_bp.route("/adjust", methods=["POST"])
@roles_required("ADMIN")
def adjust():
    batch_id = request.form.get("batch_id", type=int)
    new_qty_raw = request.form.get("new_quantity", "")
    reason = request.form.get("reason", "")
    next_url = request.form.get("next") or url_for("stock.overview", tab="movements")

    if not batch_id:
        flash("Select a batch to adjust.", "danger")
        return redirect(next_url)

    try:
        new_qty = parse_non_negative_int(new_qty_raw, "New available quantity")
        result = adjust_batch_stock(
            get_db_path(),
            batch_id=batch_id,
            new_quantity=new_qty,
            reason=reason,
            user_id=g.user["id"],
        )
        flash(
            f"Adjusted batch {result['batch_number']} from {result['old_quantity']} "
            f"to {result['new_quantity']} units.",
            "success",
        )
    except (ValueError, InventoryError) as exc:
        flash(str(exc), "danger")

    return redirect(next_url)
