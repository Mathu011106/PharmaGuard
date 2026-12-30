"""Pharmacy settings blueprint (ADMIN only)."""

from __future__ import annotations

from flask import Blueprint, flash, redirect, render_template, request, url_for

from database import get_db, get_pharmacy_settings, now_timestamp
from routes.auth import roles_required, validate_email, validate_phone
from services.inventory import normalize_text

settings_bp = Blueprint("settings", __name__, url_prefix="/settings")


@settings_bp.route("/", methods=["GET", "POST"])
@roles_required("ADMIN")
def index():
    conn = get_db()
    settings = get_pharmacy_settings(conn)

    if request.method == "POST":
        pharmacy_name = normalize_text(request.form.get("pharmacy_name"))
        address = normalize_text(request.form.get("address"))
        contact_number = normalize_text(request.form.get("contact_number"))
        email = normalize_text(request.form.get("email")).lower()

        errors: list[str] = []
        if not pharmacy_name:
            errors.append("Pharmacy name is required.")
        if contact_number and not validate_phone(contact_number):
            errors.append("Enter a valid contact phone number.")
        if email and not validate_email(email):
            errors.append("Enter a valid pharmacy email address.")

        if errors:
            for err in errors:
                flash(err, "danger")
            settings = {
                "pharmacy_name": pharmacy_name,
                "address": address,
                "contact_number": contact_number,
                "email": email,
                "updated_at": settings.get("updated_at", ""),
            }
        else:
            ts = now_timestamp()
            conn.execute(
                """
                INSERT INTO pharmacy_settings (id, pharmacy_name, address, contact_number, email, updated_at)
                VALUES (1, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    pharmacy_name = excluded.pharmacy_name,
                    address = excluded.address,
                    contact_number = excluded.contact_number,
                    email = excluded.email,
                    updated_at = excluded.updated_at
                """,
                (pharmacy_name, address, contact_number, email, ts),
            )
            conn.commit()
            flash("Pharmacy settings saved. Invoices and reports will now display the updated details.", "success")
            return redirect(url_for("settings.index"))

    return render_template("settings/index.html", settings=settings)
