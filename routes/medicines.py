"""Medicine catalog management blueprint (CRUD with safe deactivation & duplicate checks)."""

from __future__ import annotations

import math

from flask import Blueprint, flash, redirect, render_template, request, url_for

from database import get_db, now_timestamp
from routes.auth import login_required, roles_required
from services.inventory import (
    DOSAGE_FORMS,
    MEDICINE_CATEGORIES,
    get_all_batches_enriched,
    get_medicines_with_stock,
    identity_key,
    normalize_text,
    paise_to_input_str,
    parse_non_negative_int,
    parse_rupees_to_paise,
)

medicines_bp = Blueprint("medicines", __name__, url_prefix="/medicines")
PER_PAGE = 10


def _find_duplicate_medicine(conn, name: str, strength: str, dosage_form: str, manufacturer: str, exclude_id: int | None = None):
    """Check duplicate name + strength + dosage_form + manufacturer ignoring whitespace & case."""
    target = (
        identity_key(name),
        identity_key(strength),
        identity_key(dosage_form),
        identity_key(manufacturer),
    )
    rows = conn.execute("SELECT id, name, strength, dosage_form, manufacturer FROM medicines").fetchall()
    for row in rows:
        if exclude_id is not None and int(row["id"]) == int(exclude_id):
            continue
        candidate = (
            identity_key(row["name"]),
            identity_key(row["strength"]),
            identity_key(row["dosage_form"]),
            identity_key(row["manufacturer"]),
        )
        if candidate == target:
            return row
    return None


def _validate_medicine_form(form) -> tuple[dict, list[str]]:
    errors: list[str] = []
    name = normalize_text(form.get("name"))
    generic_name = normalize_text(form.get("generic_name"))
    strength = normalize_text(form.get("strength"))
    dosage_form = normalize_text(form.get("dosage_form"))
    category = normalize_text(form.get("category"))
    manufacturer = normalize_text(form.get("manufacturer"))
    price_raw = form.get("selling_price", "")
    reorder_raw = form.get("reorder_level", "10")

    if not name:
        errors.append("Medicine name is required.")
    if not generic_name:
        errors.append("Generic name is required.")
    if not strength:
        errors.append("Strength is required (e.g. 500 mg).")
    if not dosage_form:
        errors.append("Dosage form is required.")
    if not category:
        errors.append("Category is required.")
    if not manufacturer:
        errors.append("Manufacturer is required.")

    selling_price_paise = 0
    try:
        selling_price_paise = parse_rupees_to_paise(price_raw)
    except ValueError as exc:
        errors.append(f"Selling price: {exc}")

    reorder_level = 0
    try:
        reorder_level = parse_non_negative_int(reorder_raw, "Reorder level")
    except ValueError as exc:
        errors.append(str(exc))

    data = {
        "name": name,
        "generic_name": generic_name,
        "strength": strength,
        "dosage_form": dosage_form,
        "category": category,
        "manufacturer": manufacturer,
        "selling_price_paise": selling_price_paise,
        "selling_price_input": price_raw,
        "reorder_level": reorder_level,
    }
    return data, errors


@medicines_bp.route("/")
@login_required
def list_medicines():
    search = normalize_text(request.args.get("q"))
    category = normalize_text(request.args.get("category"))
    stock_status = normalize_text(request.args.get("stock_status"))
    status_filter = normalize_text(request.args.get("active", "all"))
    page = max(1, request.args.get("page", 1, type=int))

    conn = get_db()
    all_meds = get_medicines_with_stock(
        conn,
        search=search,
        category=category,
        stock_status=stock_status,
        include_inactive=True,
    )
    if status_filter == "active":
        all_meds = [m for m in all_meds if m["is_active"]]
    elif status_filter == "inactive":
        all_meds = [m for m in all_meds if not m["is_active"]]

    total_count = len(all_meds)
    total_pages = max(1, math.ceil(total_count / PER_PAGE))
    page = min(page, total_pages)
    start = (page - 1) * PER_PAGE
    medicines_page = all_meds[start : start + PER_PAGE]

    categories = sorted(
        {
            r["category"]
            for r in conn.execute("SELECT DISTINCT category FROM medicines ORDER BY category").fetchall()
        }
        | set(MEDICINE_CATEGORIES)
    )

    return render_template(
        "medicines/list.html",
        medicines=medicines_page,
        total_count=total_count,
        page=page,
        total_pages=total_pages,
        search=search,
        selected_category=category,
        selected_stock_status=stock_status,
        selected_active=status_filter,
        categories=categories,
    )


@medicines_bp.route("/add", methods=["GET", "POST"])
@roles_required("ADMIN")
def add_medicine():
    form_data = {
        "name": "",
        "generic_name": "",
        "strength": "",
        "dosage_form": "",
        "category": "",
        "manufacturer": "",
        "selling_price_input": "",
        "reorder_level": 10,
    }
    if request.method == "POST":
        form_data, errors = _validate_medicine_form(request.form)
        conn = get_db()
        if not errors:
            dup = _find_duplicate_medicine(
                conn,
                form_data["name"],
                form_data["strength"],
                form_data["dosage_form"],
                form_data["manufacturer"],
            )
            if dup:
                errors.append(
                    f"Duplicate medicine detected: '{dup['name']} {dup['strength']} "
                    f"({dup['dosage_form']})' by {dup['manufacturer']} already exists."
                )
        if errors:
            for err in errors:
                flash(err, "danger")
        else:
            ts = now_timestamp()
            cur = conn.execute(
                """
                INSERT INTO medicines (
                    name, generic_name, strength, dosage_form, category,
                    manufacturer, selling_price_paise, reorder_level, is_active, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    form_data["name"],
                    form_data["generic_name"],
                    form_data["strength"],
                    form_data["dosage_form"],
                    form_data["category"],
                    form_data["manufacturer"],
                    form_data["selling_price_paise"],
                    form_data["reorder_level"],
                    ts,
                    ts,
                ),
            )
            conn.commit()
            flash(f"Medicine '{form_data['name']}' added successfully.", "success")
            return redirect(url_for("medicines.view_medicine", medicine_id=cur.lastrowid))

    return render_template(
        "medicines/form.html",
        mode="add",
        medicine=form_data,
        dosage_forms=DOSAGE_FORMS,
        categories=MEDICINE_CATEGORIES,
    )


@medicines_bp.route("/<int:medicine_id>")
@login_required
def view_medicine(medicine_id: int):
    conn = get_db()
    meds = get_medicines_with_stock(conn, include_inactive=True)
    medicine = next((m for m in meds if m["id"] == medicine_id), None)
    if medicine is None:
        flash("Medicine not found.", "danger")
        return redirect(url_for("medicines.list_medicines"))

    batches = get_all_batches_enriched(conn, medicine_id=medicine_id)
    sales_count = conn.execute(
        "SELECT COUNT(*) AS cnt FROM sale_items WHERE medicine_id = ?",
        (medicine_id,),
    ).fetchone()["cnt"]
    return render_template(
        "medicines/detail.html",
        medicine=medicine,
        batches=batches,
        sales_count=sales_count,
    )


@medicines_bp.route("/<int:medicine_id>/edit", methods=["GET", "POST"])
@roles_required("ADMIN")
def edit_medicine(medicine_id: int):
    conn = get_db()
    row = conn.execute("SELECT * FROM medicines WHERE id = ?", (medicine_id,)).fetchone()
    if row is None:
        flash("Medicine not found.", "danger")
        return redirect(url_for("medicines.list_medicines"))

    form_data = dict(row)
    form_data["selling_price_input"] = paise_to_input_str(row["selling_price_paise"])

    if request.method == "POST":
        updated, errors = _validate_medicine_form(request.form)
        if not errors:
            dup = _find_duplicate_medicine(
                conn,
                updated["name"],
                updated["strength"],
                updated["dosage_form"],
                updated["manufacturer"],
                exclude_id=medicine_id,
            )
            if dup:
                errors.append(
                    f"Duplicate medicine detected: '{dup['name']} {dup['strength']} "
                    f"({dup['dosage_form']})' by {dup['manufacturer']} already exists."
                )
        if errors:
            for err in errors:
                flash(err, "danger")
            updated["id"] = medicine_id
            updated["is_active"] = row["is_active"]
            form_data = updated
        else:
            ts = now_timestamp()
            conn.execute(
                """
                UPDATE medicines
                SET name = ?, generic_name = ?, strength = ?, dosage_form = ?,
                    category = ?, manufacturer = ?, selling_price_paise = ?,
                    reorder_level = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    updated["name"],
                    updated["generic_name"],
                    updated["strength"],
                    updated["dosage_form"],
                    updated["category"],
                    updated["manufacturer"],
                    updated["selling_price_paise"],
                    updated["reorder_level"],
                    ts,
                    medicine_id,
                ),
            )
            conn.commit()
            flash(f"Medicine '{updated['name']}' updated.", "success")
            return redirect(url_for("medicines.view_medicine", medicine_id=medicine_id))

    return render_template(
        "medicines/form.html",
        mode="edit",
        medicine=form_data,
        dosage_forms=DOSAGE_FORMS,
        categories=MEDICINE_CATEGORIES,
    )


@medicines_bp.route("/<int:medicine_id>/toggle-status", methods=["POST"])
@roles_required("ADMIN")
def toggle_status(medicine_id: int):
    conn = get_db()
    row = conn.execute("SELECT id, name, is_active FROM medicines WHERE id = ?", (medicine_id,)).fetchone()
    if row is None:
        flash("Medicine not found.", "danger")
        return redirect(url_for("medicines.list_medicines"))

    new_status = 0 if row["is_active"] else 1
    conn.execute(
        "UPDATE medicines SET is_active = ?, updated_at = ? WHERE id = ?",
        (new_status, now_timestamp(), medicine_id),
    )
    conn.commit()
    action_word = "reactivated" if new_status else "deactivated"
    flash(f"Medicine '{row['name']}' has been {action_word}. Historical records are preserved.", "success")
    return redirect(request.referrer or url_for("medicines.view_medicine", medicine_id=medicine_id))
