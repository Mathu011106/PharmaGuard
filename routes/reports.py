"""Reports & CSV export blueprint backed directly by live SQLite queries."""

from __future__ import annotations

import csv
import io
from datetime import timedelta

from flask import Blueprint, Response, render_template, request

from database import get_db, get_pharmacy_settings, today_ist
from routes.auth import login_required
from services.inventory import (
    FINAL_STATUSES,
    format_inr,
    get_all_batches_enriched,
    get_medicines_with_stock,
    normalize_text,
)

reports_bp = Blueprint("reports", __name__, url_prefix="/reports")

REPORT_TYPES = {
    "inventory": "Inventory Overview",
    "expired": "Expired Medicines",
    "near_expiry": "Near-Expiry Stock (0–90 Days)",
    "low_stock": "Low Stock & Out of Stock",
    "sales": "Sales Summary",
    "supplier_purchases": "Supplier Purchases",
    "financial_loss": "Potential Financial Loss",
}


def _build_report(report_type: str, date_from: str, date_to: str):
    conn = get_db()
    today = today_ist()

    if report_type == "inventory":
        meds = get_medicines_with_stock(conn, include_inactive=True, reference_date=today)
        headers = [
            "ID", "Medicine Name", "Generic Name", "Strength", "Form", "Category",
            "Manufacturer", "Selling Price (INR)", "Reorder Level", "Sellable Stock",
            "Total Held Stock", "Stock Status", "Active",
        ]
        rows = [
            [
                m["id"], m["name"], m["generic_name"], m["strength"], m["dosage_form"],
                m["category"], m["manufacturer"], format_inr(m["selling_price_paise"], include_symbol=False),
                m["reorder_level"], m["sellable_stock"], m["total_held_stock"],
                m["stock_status"], "Yes" if m["is_active"] else "No",
            ]
            for m in meds
        ]
        summary = {
            "Total Medicines": len(meds),
            "Active Medicines": sum(1 for m in meds if m["is_active"]),
            "Total Sellable Units": sum(m["sellable_stock"] for m in meds),
        }
        return headers, rows, summary

    if report_type in ("expired", "near_expiry", "financial_loss"):
        batches = get_all_batches_enriched(conn, only_with_stock=True, reference_date=today)
        held = [b for b in batches if b["status"] not in FINAL_STATUSES]
        if report_type == "expired":
            filtered = [b for b in held if b["expiry_class"] == "EXPIRED"]
        elif report_type == "near_expiry":
            filtered = [b for b in held if b["is_near_expiry"]]
        else:
            filtered = [b for b in held if b["potential_loss_paise"] > 0]

        if date_from:
            filtered = [b for b in filtered if b["expiry_date"] >= date_from]
        if date_to:
            filtered = [b for b in filtered if b["expiry_date"] <= date_to]

        headers = [
            "Batch ID", "Medicine", "Batch Number", "Supplier", "Expiry Date",
            "Days Remaining", "Expiry Class", "Batch Status", "Available Qty",
            "Purchase Price (INR)", "Potential Loss (INR)",
        ]
        rows = [
            [
                b["id"], f"{b['medicine_name']} {b['strength']}", b["batch_number"],
                b["supplier_name"], b["expiry_date"], b["days_remaining"],
                b["expiry_class"], b["status"], b["available_quantity"],
                format_inr(b["purchase_price_paise"], include_symbol=False),
                format_inr(b["potential_loss_paise"], include_symbol=False),
            ]
            for b in filtered
        ]
        total_loss = sum(b["potential_loss_paise"] for b in filtered)
        summary = {
            "Batches Listed": len(filtered),
            "Total Units at Risk": sum(b["available_quantity"] for b in filtered),
            "Potential Financial Loss": format_inr(total_loss),
        }
        return headers, rows, summary

    if report_type == "low_stock":
        meds = get_medicines_with_stock(conn, include_inactive=False, reference_date=today)
        filtered = [m for m in meds if m["stock_status"] in ("LOW STOCK", "OUT OF STOCK")]
        headers = [
            "ID", "Medicine Name", "Strength", "Category", "Manufacturer",
            "Reorder Level", "Sellable Stock", "Shortfall", "Stock Status",
        ]
        rows = [
            [
                m["id"], m["name"], m["strength"], m["category"], m["manufacturer"],
                m["reorder_level"], m["sellable_stock"],
                max(0, m["reorder_level"] - m["sellable_stock"]),
                m["stock_status"],
            ]
            for m in filtered
        ]
        summary = {
            "Out of Stock": sum(1 for m in filtered if m["stock_status"] == "OUT OF STOCK"),
            "Low Stock": sum(1 for m in filtered if m["stock_status"] == "LOW STOCK"),
            "Total Action Needed": len(filtered),
        }
        return headers, rows, summary

    if report_type == "sales":
        conditions = []
        params = []
        if date_from:
            conditions.append("substr(s.sale_date, 1, 10) >= ?")
            params.append(date_from)
        if date_to:
            conditions.append("substr(s.sale_date, 1, 10) <= ?")
            params.append(date_to)
        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        sales = conn.execute(
            f"""
            SELECT s.invoice_number, s.sale_date, u.full_name AS cashier,
                   s.total_items, s.total_amount_paise
            FROM sales s
            JOIN users u ON u.id = s.user_id
            {where_clause}
            ORDER BY s.sale_date DESC, s.id DESC
            """,
            params,
        ).fetchall()
        headers = ["Invoice Number", "Sale Date", "Cashier", "Units Sold", "Total Amount (INR)"]
        rows = [
            [
                s["invoice_number"], s["sale_date"], s["cashier"],
                s["total_items"], format_inr(s["total_amount_paise"], include_symbol=False),
            ]
            for s in sales
        ]
        total_rev = sum(int(s["total_amount_paise"]) for s in sales)
        summary = {
            "Total Invoices": len(sales),
            "Total Units Sold": sum(int(s["total_items"]) for s in sales),
            "Total Revenue": format_inr(total_rev),
        }
        return headers, rows, summary

    # supplier_purchases
    conditions = []
    params = []
    if date_from:
        conditions.append("b.received_date >= ?")
        params.append(date_from)
    if date_to:
        conditions.append("b.received_date <= ?")
        params.append(date_to)
    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    purchases = conn.execute(
        f"""
        SELECT b.received_date, s.company_name, m.name AS medicine_name, m.strength,
               b.batch_number, b.purchased_quantity, b.purchase_price_paise,
               (b.purchased_quantity * b.purchase_price_paise) AS line_cost_paise,
               b.expiry_date, b.status
        FROM medicine_batches b
        JOIN suppliers s ON s.id = b.supplier_id
        JOIN medicines m ON m.id = b.medicine_id
        {where_clause}
        ORDER BY b.received_date DESC, b.id DESC
        """,
        params,
    ).fetchall()
    headers = [
        "Received Date", "Supplier", "Medicine", "Batch Number",
        "Purchased Qty", "Unit Cost (INR)", "Total Cost (INR)", "Expiry Date", "Status",
    ]
    rows = [
        [
            p["received_date"], p["company_name"], f"{p['medicine_name']} {p['strength']}",
            p["batch_number"], p["purchased_quantity"],
            format_inr(p["purchase_price_paise"], include_symbol=False),
            format_inr(p["line_cost_paise"], include_symbol=False),
            p["expiry_date"], p["status"],
        ]
        for p in purchases
    ]
    total_spend = sum(int(p["line_cost_paise"]) for p in purchases)
    summary = {
        "Purchase Batches": len(purchases),
        "Total Units Purchased": sum(int(p["purchased_quantity"]) for p in purchases),
        "Total Purchase Value": format_inr(total_spend),
    }
    return headers, rows, summary


@reports_bp.route("/")
@login_required
def index():
    report_type = normalize_text(request.args.get("type", "inventory")).lower()
    if report_type not in REPORT_TYPES:
        report_type = "inventory"

    date_from = normalize_text(request.args.get("date_from"))
    date_to = normalize_text(request.args.get("date_to"))

    # Default helpful date window indicator only for sales if user didn't filter
    headers, rows, summary = _build_report(report_type, date_from, date_to)
    uses_dates = report_type in ("sales", "supplier_purchases", "expired", "near_expiry", "financial_loss")

    return render_template(
        "reports/index.html",
        report_types=REPORT_TYPES,
        selected_type=report_type,
        report_title=REPORT_TYPES[report_type],
        headers=headers,
        rows=rows,
        summary=summary,
        date_from=date_from,
        date_to=date_to,
        uses_dates=uses_dates,
        default_last_30=(today_ist() - timedelta(days=30)).isoformat(),
    )


@reports_bp.route("/export")
@login_required
def export_csv():
    report_type = normalize_text(request.args.get("type", "inventory")).lower()
    if report_type not in REPORT_TYPES:
        report_type = "inventory"
    date_from = normalize_text(request.args.get("date_from"))
    date_to = normalize_text(request.args.get("date_to"))

    headers, rows, _ = _build_report(report_type, date_from, date_to)
    pharmacy = get_pharmacy_settings(get_db())

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([f"{pharmacy['pharmacy_name']} — {REPORT_TYPES[report_type]} ({today_ist().isoformat()})"])
    writer.writerow(headers)
    writer.writerows(rows)

    filename = f"pharmaguard_{report_type}_{today_ist().isoformat()}.csv"
    return Response(
        "\ufeff" + buffer.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
