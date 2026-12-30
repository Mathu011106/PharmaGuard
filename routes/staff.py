"""Staff management blueprint (ADMIN only)."""

from __future__ import annotations

from flask import Blueprint, flash, g, redirect, render_template, request, url_for
from werkzeug.security import generate_password_hash

from database import get_db, now_timestamp
from routes.auth import roles_required, validate_email, validate_password_strength, validate_phone
from services.inventory import normalize_text

staff_bp = Blueprint("staff", __name__, url_prefix="/staff")


def _active_admin_count(conn) -> int:
    return int(
        conn.execute(
            "SELECT COUNT(*) AS cnt FROM users WHERE role = 'ADMIN' AND is_active = 1"
        ).fetchone()["cnt"]
    )


@staff_bp.route("/")
@roles_required("ADMIN")
def list_staff():
    conn = get_db()
    search = normalize_text(request.args.get("q"))
    role_filter = normalize_text(request.args.get("role")).upper()
    active_filter = normalize_text(request.args.get("active", "all"))

    conditions = []
    params = []
    if search:
        pat = f"%{search}%"
        conditions.append("(full_name LIKE ? OR email LIKE ? OR phone LIKE ?)")
        params.extend([pat, pat, pat])
    if role_filter in ("ADMIN", "PHARMACIST"):
        conditions.append("role = ?")
        params.append(role_filter)
    if active_filter == "active":
        conditions.append("is_active = 1")
    elif active_filter == "inactive":
        conditions.append("is_active = 0")

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    staff_rows = conn.execute(
        f"""
        SELECT id, full_name, email, phone, role, is_active, must_change_password, created_at, updated_at
        FROM users
        {where_clause}
        ORDER BY role ASC, full_name ASC
        """,
        params,
    ).fetchall()

    counts = conn.execute(
        """
        SELECT
            COUNT(*) AS total,
            SUM(CASE WHEN is_active = 1 THEN 1 ELSE 0 END) AS active_count,
            SUM(CASE WHEN role = 'ADMIN' AND is_active = 1 THEN 1 ELSE 0 END) AS active_admins,
            SUM(CASE WHEN role = 'PHARMACIST' AND is_active = 1 THEN 1 ELSE 0 END) AS active_pharmacists
        FROM users
        """
    ).fetchone()

    return render_template(
        "staff/list.html",
        staff=staff_rows,
        counts=counts,
        search=search,
        selected_role=role_filter,
        selected_active=active_filter,
    )


@staff_bp.route("/add", methods=["GET", "POST"])
@roles_required("ADMIN")
def add_staff():
    form_data = {
        "full_name": "",
        "email": "",
        "phone": "",
        "role": "PHARMACIST",
    }
    if request.method == "POST":
        full_name = normalize_text(request.form.get("full_name"))
        email = normalize_text(request.form.get("email")).lower()
        phone = normalize_text(request.form.get("phone"))
        role = normalize_text(request.form.get("role", "PHARMACIST")).upper()
        password = request.form.get("password") or ""
        confirm_password = request.form.get("confirm_password") or ""

        form_data = {
            "full_name": full_name,
            "email": email,
            "phone": phone,
            "role": role if role in ("ADMIN", "PHARMACIST") else "PHARMACIST",
        }

        errors: list[str] = []
        if not full_name:
            errors.append("Full name is required.")
        if not validate_email(email):
            errors.append("Enter a valid email address.")
        if not validate_phone(phone):
            errors.append("Enter a valid phone number.")
        if role not in ("ADMIN", "PHARMACIST"):
            errors.append("Select a valid staff role.")
        errors.extend(validate_password_strength(password))
        if password != confirm_password:
            errors.append("Temporary password and confirmation do not match.")

        conn = get_db()
        if not errors:
            existing = conn.execute(
                "SELECT id FROM users WHERE LOWER(email) = LOWER(?)", (email,)
            ).fetchone()
            if existing:
                errors.append("An account with this email address already exists.")

        if errors:
            for err in errors:
                flash(err, "danger")
        else:
            ts = now_timestamp()
            conn.execute(
                """
                INSERT INTO users (
                    full_name, email, phone, password_hash, role,
                    is_active, must_change_password, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, 1, 1, ?, ?)
                """,
                (full_name, email, phone, generate_password_hash(password), role, ts, ts),
            )
            conn.commit()
            flash(
                f"Created {role} account for {full_name}. They must change their temporary password on first login.",
                "success",
            )
            return redirect(url_for("staff.list_staff"))

    return render_template("staff/form.html", mode="add", member=form_data)


@staff_bp.route("/<int:user_id>/edit", methods=["GET", "POST"])
@roles_required("ADMIN")
def edit_staff(user_id: int):
    conn = get_db()
    row = conn.execute(
        "SELECT id, full_name, email, phone, role, is_active, must_change_password, created_at FROM users WHERE id = ?",
        (user_id,),
    ).fetchone()
    if row is None:
        flash("Staff account not found.", "danger")
        return redirect(url_for("staff.list_staff"))

    form_data = dict(row)
    if request.method == "POST":
        full_name = normalize_text(request.form.get("full_name"))
        email = normalize_text(request.form.get("email")).lower()
        phone = normalize_text(request.form.get("phone"))
        role = normalize_text(request.form.get("role", row["role"])).upper()

        errors: list[str] = []
        if not full_name:
            errors.append("Full name is required.")
        if not validate_email(email):
            errors.append("Enter a valid email address.")
        if not validate_phone(phone):
            errors.append("Enter a valid phone number.")
        if role not in ("ADMIN", "PHARMACIST"):
            errors.append("Select a valid role.")

        if not errors:
            dup = conn.execute(
                "SELECT id FROM users WHERE LOWER(email) = LOWER(?) AND id != ?",
                (email, user_id),
            ).fetchone()
            if dup:
                errors.append("Another staff account already uses this email address.")

        if (
            not errors
            and row["role"] == "ADMIN"
            and row["is_active"]
            and role != "ADMIN"
            and _active_admin_count(conn) <= 1
        ):
            errors.append("Cannot change the role of the last active administrator.")

        if errors:
            for err in errors:
                flash(err, "danger")
            form_data.update({"full_name": full_name, "email": email, "phone": phone, "role": role})
        else:
            conn.execute(
                """
                UPDATE users
                SET full_name = ?, email = ?, phone = ?, role = ?, updated_at = ?
                WHERE id = ?
                """,
                (full_name, email, phone, role, now_timestamp(), user_id),
            )
            conn.commit()
            flash(f"Updated staff account for {full_name}.", "success")
            return redirect(url_for("staff.list_staff"))

    return render_template("staff/form.html", mode="edit", member=form_data)


@staff_bp.route("/<int:user_id>/toggle-status", methods=["POST"])
@roles_required("ADMIN")
def toggle_status(user_id: int):
    conn = get_db()
    row = conn.execute(
        "SELECT id, full_name, role, is_active FROM users WHERE id = ?",
        (user_id,),
    ).fetchone()
    if row is None:
        flash("Staff account not found.", "danger")
        return redirect(url_for("staff.list_staff"))

    if row["is_active"] and row["role"] == "ADMIN" and _active_admin_count(conn) <= 1:
        flash("Cannot deactivate the last active administrator account.", "danger")
        return redirect(url_for("staff.list_staff"))

    new_status = 0 if row["is_active"] else 1
    conn.execute(
        "UPDATE users SET is_active = ?, updated_at = ? WHERE id = ?",
        (new_status, now_timestamp(), user_id),
    )
    conn.commit()
    action = "activated" if new_status else "deactivated"
    flash(f"Account for {row['full_name']} has been {action}.", "success")
    return redirect(url_for("staff.list_staff"))


@staff_bp.route("/<int:user_id>/reset-password", methods=["POST"])
@roles_required("ADMIN")
def reset_password(user_id: int):
    conn = get_db()
    row = conn.execute(
        "SELECT id, full_name FROM users WHERE id = ?",
        (user_id,),
    ).fetchone()
    if row is None:
        flash("Staff account not found.", "danger")
        return redirect(url_for("staff.list_staff"))

    temp_password = request.form.get("new_password") or ""
    confirm_password = request.form.get("confirm_password") or ""

    errors = validate_password_strength(temp_password)
    if temp_password != confirm_password:
        errors.append("Temporary password and confirmation do not match.")

    if errors:
        for err in errors:
            flash(err, "danger")
        return redirect(url_for("staff.edit_staff", user_id=user_id))

    require_change = 0 if user_id == g.user["id"] else 1
    conn.execute(
        """
        UPDATE users
        SET password_hash = ?, must_change_password = ?, updated_at = ?
        WHERE id = ?
        """,
        (generate_password_hash(temp_password), require_change, now_timestamp(), user_id),
    )
    conn.commit()
    if require_change:
        flash(f"Temporary password reset for {row['full_name']}. They must change it on next login.", "success")
    else:
        flash("Your password has been updated.", "success")
    return redirect(url_for("staff.list_staff"))
