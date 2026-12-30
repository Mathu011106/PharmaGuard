"""Point of Sale (POS), FEFO checkout, invoice display, and sales history blueprint."""

from __future__ import annotations

import json
import uuid

from flask import Blueprint, flash, g, redirect, render_template, request, url_for

from database import get_db, get_db_path, today_ist
from routes.auth import login_required
from services.fefo import (
    DuplicateSubmissionError,
    InsufficientStockError,
    SaleValidationError,
    process_sale,
)
from services.inventory import format_inr, get_medicines_with_stock, normalize_text

sales_bp = Blueprint("sales", __name__, url_prefix="/sales")


@sales_bp.route("/pos")
@login_required
def pos():
    conn = get_db()
    today = today_ist()
    medicines = get_medicines_with_stock(conn, include_inactive=False, reference_date=today)

    pos_products = [
        {
            "id": m["id"],
            "name": m["name"],
            "generic_name": m["generic_name"],
            "strength": m["strength"],
            "dosage_form": m["dosage_form"],
            "category": m["category"],
            "manufacturer": m["manufacturer"],
            "selling_price_paise": m["selling_price_paise"],
            "selling_price_display": format_inr(m["selling_price_paise"]),
            "sellable_stock": m["sellable_stock"],
            "stock_status": m["stock_status"],
            "nearest_expiry_date": m["nearest_expiry_date"],
        }
        for m in medicines
    ]
    categories = sorted({m["category"] for m in medicines})

    return render_template(
        "sales/pos.html",
        products=pos_products,
        categories=categories,
        submission_token=str(uuid.uuid4()),
    )


@sales_bp.route("/checkout", methods=["POST"])
@login_required
def checkout():
    submission_token = normalize_text(request.form.get("submission_token"))
    cart_json = request.form.get("cart_json", "[]")

    try:
        raw_items = json.loads(cart_json)
        if not isinstance(raw_items, list):
            raise ValueError("Invalid cart format.")
    except (ValueError, TypeError):
        flash("Could not read cart items. Please try again.", "danger")
        return redirect(url_for("sales.pos"))

    try:
        result = process_sale(
            get_db_path(),
            user_id=g.user["id"],
            items=raw_items,
            submission_token=submission_token or None,
        )
        flash(
            f"Sale completed! Invoice {result['invoice_number']} — "
            f"{result['total_items']} unit(s) for {format_inr(result['total_amount_paise'])}.",
            "success",
        )
        return redirect(url_for("sales.invoice", sale_id=result["sale_id"]))
    except DuplicateSubmissionError as exc:
        flash(f"Duplicate submission prevented. Showing existing invoice {exc.invoice_number}.", "warning")
        return redirect(url_for("sales.invoice", sale_id=exc.sale_id))
    except (SaleValidationError, InsufficientStockError) as exc:
        flash(str(exc), "danger")
        return redirect(url_for("sales.pos"))


@sales_bp.route("/history")
@login_required
def history():
    conn = get_db()
    invoice_q = normalize_text(request.args.get("q"))
    date_from = normalize_text(request.args.get("date_from"))
    date_to = normalize_text(request.args.get("date_to"))

    conditions = []
    params = []
    if invoice_q:
        conditions.append("(s.invoice_number LIKE ? OR u.full_name LIKE ?)")
        pat = f"%{invoice_q}%"
        params.extend([pat, pat])
    if date_from:
        conditions.append("substr(s.sale_date, 1, 10) >= ?")
        params.append(date_from)
    if date_to:
        conditions.append("substr(s.sale_date, 1, 10) <= ?")
        params.append(date_to)

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    sales = conn.execute(
        f"""
        SELECT s.*, u.full_name AS cashier_name, COUNT(si.id) AS batch_line_count
        FROM sales s
        JOIN users u ON u.id = s.user_id
        LEFT JOIN sale_items si ON si.sale_id = s.id
        {where_clause}
        GROUP BY s.id
        ORDER BY s.sale_date DESC, s.id DESC
        """,
        params,
    ).fetchall()

    total_revenue_paise = sum(int(s["total_amount_paise"]) for s in sales)
    total_units_sold = sum(int(s["total_items"]) for s in sales)

    return render_template(
        "sales/history.html",
        sales=sales,
        total_revenue_paise=total_revenue_paise,
        total_units_sold=total_units_sold,
        invoice_q=invoice_q,
        date_from=date_from,
        date_to=date_to,
    )


@sales_bp.route("/<int:sale_id>")
@login_required
def invoice(sale_id: int):
    conn = get_db()
    sale = conn.execute(
        """
        SELECT s.*, u.full_name AS cashier_name, u.email AS cashier_email, u.role AS cashier_role
        FROM sales s
        JOIN users u ON u.id = s.user_id
        WHERE s.id = ?
        """,
        (sale_id,),
    ).fetchone()
    if sale is None:
        flash("Invoice not found.", "danger")
        return redirect(url_for("sales.history"))

    items = conn.execute(
        """
        SELECT si.*, b.expiry_date
        FROM sale_items si
        JOIN medicine_batches b ON b.id = si.batch_id
        WHERE si.sale_id = ?
        ORDER BY si.id ASC
        """,
        (sale_id,),
    ).fetchall()

    return render_template("sales/invoice.html", sale=sale, items=items)
