"""Dashboard blueprint displaying live pharmacy KPIs, charts, alerts, and recent activity."""

from __future__ import annotations

from datetime import timedelta

from flask import Blueprint, render_template

from database import get_db, now_ist, today_ist
from routes.auth import login_required
from services.inventory import (
    FINAL_STATUSES,
    get_all_batches_enriched,
    get_medicines_with_stock,
)

dashboard_bp = Blueprint("dashboard", __name__)


@dashboard_bp.route("/")
@login_required
def index():
    conn = get_db()
    today = today_ist()
    today_iso = today.isoformat()
    now = now_ist()

    medicines = get_medicines_with_stock(conn, include_inactive=False, reference_date=today)
    all_batches = get_all_batches_enriched(conn, reference_date=today)
    held_batches = [b for b in all_batches if b["status"] not in FINAL_STATUSES and b["available_quantity"] > 0]

    total_medicines = len(medicines)
    available_stock = sum(m["sellable_stock"] for m in medicines)
    low_stock_meds = [m for m in medicines if m["stock_status"] in ("LOW STOCK", "OUT OF STOCK")]
    near_expiry_batches = [b for b in held_batches if b["is_near_expiry"]]
    expired_batches = [b for b in held_batches if b["expiry_class"] == "EXPIRED"]

    today_rev_row = conn.execute(
        """
        SELECT COALESCE(SUM(total_amount_paise), 0) AS revenue, COUNT(*) AS tx_count
        FROM sales
        WHERE substr(sale_date, 1, 10) = ?
        """,
        (today_iso,),
    ).fetchone()
    today_revenue_paise = int(today_rev_row["revenue"])
    today_sales_count = int(today_rev_row["tx_count"])
    potential_loss_paise = sum(b["potential_loss_paise"] for b in held_batches)

    # Sales revenue line chart (last 10 days including today)
    revenue_by_day: dict[str, int] = {}
    for offset in range(-9, 1):
        d = today + timedelta(days=offset)
        revenue_by_day[d.isoformat()] = 0

    start_iso = (today - timedelta(days=9)).isoformat()
    rev_rows = conn.execute(
        """
        SELECT substr(sale_date, 1, 10) AS s_day, SUM(total_amount_paise) AS total_paise
        FROM sales
        WHERE substr(sale_date, 1, 10) >= ?
        GROUP BY s_day
        ORDER BY s_day ASC
        """,
        (start_iso,),
    ).fetchall()
    for r in rev_rows:
        if r["s_day"] in revenue_by_day:
            revenue_by_day[r["s_day"]] = int(r["total_paise"])

    sales_chart_labels = [
        (today + timedelta(days=offset)).strftime("%d %b") for offset in range(-9, 1)
    ]
    sales_chart_values = [round(revenue_by_day[(today + timedelta(days=offset)).isoformat()] / 100, 2) for offset in range(-9, 1)]

    # Medicine category doughnut chart (active medicines count per category)
    cat_counts: dict[str, int] = {}
    for m in medicines:
        cat_counts[m["category"]] = cat_counts.get(m["category"], 0) + 1
    sorted_cats = sorted(cat_counts.items(), key=lambda item: item[1], reverse=True)
    category_labels = [c[0] for c in sorted_cats]
    category_values = [c[1] for c in sorted_cats]

    # Upcoming expiry bar chart (units held by expiry class)
    expiry_buckets = {
        "Expired": 0,
        "0–30 Days": 0,
        "31–60 Days": 0,
        "61–90 Days": 0,
        "Safe (>90d)": 0,
    }
    for b in held_batches:
        cls = b["expiry_class"]
        if cls == "EXPIRED":
            expiry_buckets["Expired"] += b["available_quantity"]
        elif cls == "CRITICAL":
            expiry_buckets["0–30 Days"] += b["available_quantity"]
        elif cls == "WARNING":
            expiry_buckets["31–60 Days"] += b["available_quantity"]
        elif cls == "UPCOMING":
            expiry_buckets["61–90 Days"] += b["available_quantity"]
        else:
            expiry_buckets["Safe (>90d)"] += b["available_quantity"]

    # Recent sales
    recent_sales = conn.execute(
        """
        SELECT s.id, s.invoice_number, s.sale_date, s.total_items, s.total_amount_paise, u.full_name AS cashier
        FROM sales s
        JOIN users u ON u.id = s.user_id
        ORDER BY s.sale_date DESC, s.id DESC
        LIMIT 6
        """
    ).fetchall()

    # Recent stock movements
    recent_movements = conn.execute(
        """
        SELECT sm.*, b.batch_number, m.name AS medicine_name, u.full_name AS user_name
        FROM stock_movements sm
        JOIN medicine_batches b ON b.id = sm.batch_id
        JOIN medicines m ON m.id = b.medicine_id
        JOIN users u ON u.id = sm.user_id
        ORDER BY sm.created_at DESC, sm.id DESC
        LIMIT 6
        """
    ).fetchall()

    # Priority alerts (top expired & critical first, plus low/out-of-stock)
    critical_expiry_alerts = sorted(
        [b for b in held_batches if b["expiry_class"] in ("EXPIRED", "CRITICAL")],
        key=lambda x: x["days_remaining"],
    )[:6]
    low_stock_alerts = sorted(
        low_stock_meds,
        key=lambda x: (0 if x["stock_status"] == "OUT OF STOCK" else 1, x["sellable_stock"]),
    )[:6]

    hour = now.hour
    if hour < 12:
        greeting = "Good morning"
    elif hour < 17:
        greeting = "Good afternoon"
    else:
        greeting = "Good evening"

    return render_template(
        "dashboard.html",
        greeting=greeting,
        current_date_display=now.strftime("%A, %d %B %Y"),
        kpis={
            "total_medicines": total_medicines,
            "available_stock": available_stock,
            "low_stock_count": len(low_stock_meds),
            "near_expiry_count": len(near_expiry_batches),
            "expired_count": len(expired_batches),
            "today_revenue_paise": today_revenue_paise,
            "today_sales_count": today_sales_count,
            "potential_loss_paise": potential_loss_paise,
        },
        charts={
            "sales_labels": sales_chart_labels,
            "sales_values": sales_chart_values,
            "category_labels": category_labels,
            "category_values": category_values,
            "expiry_labels": list(expiry_buckets.keys()),
            "expiry_values": list(expiry_buckets.values()),
        },
        recent_sales=recent_sales,
        recent_movements=recent_movements,
        critical_expiry_alerts=critical_expiry_alerts,
        low_stock_alerts=low_stock_alerts,
    )
