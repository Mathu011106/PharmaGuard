"""My Profile and Change Password blueprint (available to all authenticated users)."""

from __future__ import annotations

from flask import Blueprint, flash, g, redirect, render_template, request, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from database import get_db, now_timestamp
from routes.auth import login_required, validate_email, validate_password_strength, validate_phone
from services.inventory import normalize_text

profile_bp = Blueprint("profile", __name__, url_prefix="/profile")


@profile_bp.route("/", methods=["GET", "POST"])
@login_required
def index():
    conn = get_db()
    user = conn.execute(
        """
        SELECT id, full_name, email, phone, password_hash, role, must_change_password, created_at, updated_at
        FROM users
        WHERE id = ?
        """,
        (g.user["id"],),
    ).fetchone()

    form_data = dict(user)
    if request.method == "POST":
        full_name = normalize_text(request.form.get("full_name"))
        email = normalize_text(request.form.get("email")).lower()
        phone = normalize_text(request.form.get("phone"))
        current_password = request.form.get("current_password") or ""

        errors: list[str] = []
        if not full_name:
            errors.append("Full name is required.")
        if not validate_email(email):
            errors.append("Enter a valid email address.")
        if not validate_phone(phone):
            errors.append("Enter a valid phone number.")

        if not current_password or not check_password_hash(user["password_hash"], current_password):
            errors.append("Enter your correct current password to save profile changes.")

        if not errors:
            dup = conn.execute(
                "SELECT id FROM users WHERE LOWER(email) = LOWER(?) AND id != ?",
                (email, g.user["id"]),
            ).fetchone()
            if dup:
                errors.append("That email address is already registered to another account.")

        if errors:
            for err in errors:
                flash(err, "danger")
            form_data.update({"full_name": full_name, "email": email, "phone": phone})
        else:
            conn.execute(
                """
                UPDATE users
                SET full_name = ?, email = ?, phone = ?, updated_at = ?
                WHERE id = ?
                """,
                (full_name, email, phone, now_timestamp(), g.user["id"]),
            )
            conn.commit()
            flash("Your profile has been updated.", "success")
            return redirect(url_for("profile.index"))

    return render_template("profile/index.html", profile_user=form_data)


@profile_bp.route("/change-password", methods=["GET", "POST"])
@login_required
def change_password():
    conn = get_db()
    user = conn.execute(
        "SELECT id, full_name, password_hash, must_change_password FROM users WHERE id = ?",
        (g.user["id"],),
    ).fetchone()

    forced = bool(user["must_change_password"])
    if request.method == "POST":
        current_password = request.form.get("current_password") or ""
        new_password = request.form.get("new_password") or ""
        confirm_password = request.form.get("confirm_password") or ""

        errors: list[str] = []
        if not current_password or not check_password_hash(user["password_hash"], current_password):
            errors.append("Current password is incorrect.")
        errors.extend(validate_password_strength(new_password))
        if new_password != confirm_password:
            errors.append("New password and confirmation do not match.")
        if current_password and new_password and check_password_hash(user["password_hash"], new_password):
            errors.append("Choose a new password different from your current password.")

        if errors:
            for err in errors:
                flash(err, "danger")
        else:
            conn.execute(
                """
                UPDATE users
                SET password_hash = ?, must_change_password = 0, updated_at = ?
                WHERE id = ?
                """,
                (generate_password_hash(new_password), now_timestamp(), g.user["id"]),
            )
            conn.commit()
            flash("Your password has been updated successfully.", "success")
            if forced:
                return redirect(url_for("dashboard.index"))
            return redirect(url_for("profile.index"))

    return render_template("profile/change_password.html", forced=forced)
