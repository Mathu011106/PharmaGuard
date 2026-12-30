"""Supplier management blueprint with supplied medicines and purchase history."""

from __future__ import annotations

import re

from flask import Blueprint, flash, redirect, render_template, request, url_for

from database import get_db, now_timestamp
from routes.auth import login_required, roles_required
from services.inventory import get_all_batches_enriched, normalize_text

suppliers_bp = Blueprint("suppliers", __name__, url_prefix="/suppliers")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _validate_supplier_form(form) -> tuple[dict, list[str]]:
    errors: list[str] = []
    company_name = normalize_text(form.get("company_name"))
    contact_person = normalize_text(form.get("contact_person"))
    phone = normalize_text(form.get("phone"))
    email = normalize_text(form.get("email")).lower()
    address = normalize_text(form.get("address"))

    if not company_name:
        errors.append("Company name is required.")
    if not contact_person:
        errors.append("Contact person is required.")
    if not phone or len(re.sub(r"\D", "", phone)) < 7:
        errors.append("Enter a valid phone number.")
    if not email or not EMAIL_RE.match(email):
        errors.append("Enter a valid email address.")
    if not address:
        errors.append("Address is required.")

    return (
        {
            "company_name": company_name,
            "contact_person": contact_person,
            "phone": phone,
            "email": email,
            "address": address,
        },
        errors,
    )


@suppliers_bp.route("/")
@login_required
def list_suppliers():
    search = normalize_text(request.args.get("q"))
    active_filter = normalize_text(request.args.get("active", "all"))
    conn = get_db()

    conditions = []
    params = []
    if search:
        pat = f"%{search}%"
        conditions.append("(s.company_name LIKE ? OR s.contact_person LIKE ? OR s.email LIKE ? OR s.phone LIKE ?)")
        params.extend([pat, pat, pat, pat])
    if active_filter == "active":
        conditions.append("s.is_active = 1")
    elif active_filter == "inactive":
        conditions.append("s.is_active = 0")

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    rows = conn.execute(
        f"""
        SELECT
            s.*,
            COUNT(DISTINCT b.medicine_id) AS medicine_count,
            COUNT(b.id) AS batch_count,
            COALESCE(SUM(b.purchased_quantity * b.purchase_price_paise), 0) AS total_purchase_paise
        FROM suppliers s
        LEFT JOIN medicine_batches b ON b.supplier_id = s.id
        {where_clause}
        GROUP BY s.id
        ORDER BY s.company_name ASC
        """,
        params,
    ).fetchall()

    return render_template(
        "suppliers/list.html",
        suppliers=rows,
        search=search,
        selected_active=active_filter,
    )


@suppliers_bp.route("/add", methods=["GET", "POST"])
@roles_required("ADMIN")
def add_supplier():
    form_data = {
        "company_name": "",
        "contact_person": "",
        "phone": "",
        "email": "",
        "address": "",
    }
    if request.method == "POST":
        form_data, errors = _validate_supplier_form(request.form)
        conn = get_db()
        if not errors:
            dup = conn.execute(
                "SELECT id FROM suppliers WHERE LOWER(TRIM(company_name)) = LOWER(TRIM(?))",
                (form_data["company_name"],),
            ).fetchone()
            if dup:
                errors.append(f"Supplier '{form_data['company_name']}' already exists.")
        if errors:
            for err in errors:
                flash(err, "danger")
        else:
            ts = now_timestamp()
            cur = conn.execute(
                """
                INSERT INTO suppliers (company_name, contact_person, phone, email, address, is_active, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    form_data["company_name"],
                    form_data["contact_person"],
                    form_data["phone"],
                    form_data["email"],
                    form_data["address"],
                    ts,
                    ts,
                ),
            )
            conn.commit()
            flash(f"Supplier '{form_data['company_name']}' added successfully.", "success")
            return redirect(url_for("suppliers.view_supplier", supplier_id=cur.lastrowid))

    return render_template("suppliers/form.html", mode="add", supplier=form_data)


@suppliers_bp.route("/<int:supplier_id>")
@login_required
def view_supplier(supplier_id: int):
    conn = get_db()
    supplier = conn.execute("SELECT * FROM suppliers WHERE id = ?", (supplier_id,)).fetchone()
    if supplier is None:
        flash("Supplier not found.", "danger")
        return redirect(url_for("suppliers.list_suppliers"))

    batches = get_all_batches_enriched(conn, supplier_id=supplier_id)
    supplied_medicines = conn.execute(
        """
        SELECT
            m.id, m.name, m.strength, m.dosage_form, m.category,
            COUNT(b.id) AS batch_count,
            SUM(b.purchased_quantity) AS total_purchased_qty,
            SUM(b.purchased_quantity * b.purchase_price_paise) AS total_spend_paise
        FROM medicine_batches b
        JOIN medicines m ON m.id = b.medicine_id
        WHERE b.supplier_id = ?
        GROUP BY m.id
        ORDER BY m.name ASC
        """,
        (supplier_id,),
    ).fetchall()
    total_spend_paise = sum(b["purchased_quantity"] * b["purchase_price_paise"] for b in batches)

    return render_template(
        "suppliers/detail.html",
        supplier=supplier,
        batches=batches,
        supplied_medicines=supplied_medicines,
        total_spend_paise=total_spend_paise,
    )


@suppliers_bp.route("/<int:supplier_id>/edit", methods=["GET", "POST"])
@roles_required("ADMIN")
def edit_supplier(supplier_id: int):
    conn = get_db()
    row = conn.execute("SELECT * FROM suppliers WHERE id = ?", (supplier_id,)).fetchone()
    if row is None:
        flash("Supplier not found.", "danger")
        return redirect(url_for("suppliers.list_suppliers"))

    form_data = dict(row)
    if request.method == "POST":
        updated, errors = _validate_supplier_form(request.form)
        if not errors:
            dup = conn.execute(
                "SELECT id FROM suppliers WHERE LOWER(TRIM(company_name)) = LOWER(TRIM(?)) AND id != ?",
                (updated["company_name"], supplier_id),
            ).fetchone()
            if dup:
                errors.append(f"Supplier '{updated['company_name']}' already exists.")
        if errors:
            for err in errors:
                flash(err, "danger")
            updated["id"] = supplier_id
            updated["is_active"] = row["is_active"]
            form_data = updated
        else:
            conn.execute(
                """
                UPDATE suppliers
                SET company_name = ?, contact_person = ?, phone = ?, email = ?, address = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    updated["company_name"],
                    updated["contact_person"],
                    updated["phone"],
                    updated["email"],
                    updated["address"],
                    now_timestamp(),
                    supplier_id,
                ),
            )
            conn.commit()
            flash(f"Supplier '{updated['company_name']}' updated.", "success")
            return redirect(url_for("suppliers.view_supplier", supplier_id=supplier_id))

    return render_template("suppliers/form.html", mode="edit", supplier=form_data)


@suppliers_bp.route("/<int:supplier_id>/toggle-status", methods=["POST"])
@roles_required("ADMIN")
def toggle_status(supplier_id: int):
    conn = get_db()
    row = conn.execute("SELECT id, company_name, is_active FROM suppliers WHERE id = ?", (supplier_id,)).fetchone()
    if row is None:
        flash("Supplier not found.", "danger")
        return redirect(url_for("suppliers.list_suppliers"))

    new_status = 0 if row["is_active"] else 1
    conn.execute(
        "UPDATE suppliers SET is_active = ?, updated_at = ? WHERE id = ?",
        (new_status, now_timestamp(), supplier_id),
    )
    conn.commit()
    action_word = "reactivated" if new_status else "deactivated"
    flash(f"Supplier '{row['company_name']}' has been {action_word}.", "success")
    return redirect(request.referrer or url_for("suppliers.view_supplier", supplier_id=supplier_id))
