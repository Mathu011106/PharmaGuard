"""Smart Expiry Intelligence Center blueprint."""

from __future__ import annotations

from flask import Blueprint, g, render_template, request

from database import get_db, today_ist
from routes.auth import login_required
from services.inventory import (
    FINAL_STATUSES,
    get_all_batches_enriched,
    get_allowed_transitions,
    normalize_text,
)

expiry_bp = Blueprint("expiry", __name__, url_prefix="/expiry")


@expiry_bp.route("/")
@login_required
def center():
    conn = get_db()
    today = today_ist()
    search = normalize_text(request.args.get("q"))
    selected_class = normalize_text(request.args.get("class")).upper()
    selected_status = normalize_text(request.args.get("status")).upper()
    include_closed = request.args.get("include_closed") == "1"

    all_batches = get_all_batches_enriched(conn, reference_date=today)
    held_batches = [b for b in all_batches if b["status"] not in FINAL_STATUSES and b["available_quantity"] > 0]

    # Summary KPIs computed over currently held stock
    summary = {
        "expired_count": 0,
        "critical_count": 0,
        "warning_count": 0,
        "upcoming_count": 0,
        "safe_count": 0,
        "expired_loss_paise": 0,
        "critical_loss_paise": 0,
        "warning_loss_paise": 0,
        "upcoming_loss_paise": 0,
        "total_loss_paise": 0,
        "expired_units": 0,
        "near_expiry_units": 0,
        "safe_units": 0,
    }
    for b in held_batches:
        cls = b["expiry_class"]
        loss = b["potential_loss_paise"]
        qty = b["available_quantity"]
        if cls == "EXPIRED":
            summary["expired_count"] += 1
            summary["expired_loss_paise"] += loss
            summary["expired_units"] += qty
        elif cls == "CRITICAL":
            summary["critical_count"] += 1
            summary["critical_loss_paise"] += loss
            summary["near_expiry_units"] += qty
        elif cls == "WARNING":
            summary["warning_count"] += 1
            summary["warning_loss_paise"] += loss
            summary["near_expiry_units"] += qty
        elif cls == "UPCOMING":
            summary["upcoming_count"] += 1
            summary["upcoming_loss_paise"] += loss
            summary["near_expiry_units"] += qty
        else:
            summary["safe_count"] += 1
            summary["safe_units"] += qty
        summary["total_loss_paise"] += loss

    summary["near_expiry_count"] = (
        summary["critical_count"] + summary["warning_count"] + summary["upcoming_count"]
    )

    # Filter displayed rows
    rows = all_batches if include_closed else held_batches
    if search:
        q = search.lower()
        rows = [
            b
            for b in rows
            if q in b["medicine_name"].lower()
            or q in b["batch_number"].lower()
            or q in b["supplier_name"].lower()
        ]
    if selected_class == "NEAR_EXPIRY":
        rows = [b for b in rows if b["is_near_expiry"]]
    elif selected_class in ("EXPIRED", "CRITICAL", "WARNING", "UPCOMING", "SAFE"):
        rows = [b for b in rows if b["expiry_class"] == selected_class]
    if selected_status:
        rows = [b for b in rows if b["status"] == selected_status]

    for b in rows:
        b["allowed_transitions"] = get_allowed_transitions(
            b["status"], b["expiry_date"], g.user["role"], today
        )

    return render_template(
        "expiry/center.html",
        batches=rows,
        summary=summary,
        today_iso=today.isoformat(),
        search=search,
        selected_class=selected_class,
        selected_status=selected_status,
        include_closed=include_closed,
    )
