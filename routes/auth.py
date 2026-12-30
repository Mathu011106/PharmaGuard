"""Authentication, first-time administrator setup, rate limiting, and RBAC decorators."""

from __future__ import annotations

import hmac
import math
import re
import time
from functools import wraps
from urllib.parse import urlparse

from flask import (
    Blueprint,
    current_app,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

from database import create_connection, get_db, get_db_path, has_admin_account, now_timestamp
from services.inventory import normalize_text

auth_bp = Blueprint("auth", __name__)

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
SPECIAL_CHAR_RE = re.compile(r"[^A-Za-z0-9\s]")

# Basic in-memory login rate limiter (keyed by client IP + email)
LOGIN_MAX_ATTEMPTS = 5
LOGIN_WINDOW_SECONDS = 15 * 60
_failed_logins: dict[tuple[str, str], list[float]] = {}


def reset_rate_limit_store() -> None:
    """Clear login rate-limit counters (used by tests or maintenance)."""
    _failed_logins.clear()


def _prune_attempts(key: tuple[str, str], now_ts: float) -> list[float]:
    cutoff = now_ts - LOGIN_WINDOW_SECONDS
    recent = [t for t in _failed_logins.get(key, []) if t > cutoff]
    if recent:
        _failed_logins[key] = recent
    else:
        _failed_logins.pop(key, None)
    return recent


def is_login_rate_limited(ip_addr: str, email: str) -> tuple[bool, int]:
    """Return (is_blocked, minutes_remaining)."""
    key = (ip_addr or "unknown", (email or "").lower())
    now_ts = time.monotonic()
    recent = _prune_attempts(key, now_ts)
    if len(recent) >= LOGIN_MAX_ATTEMPTS:
        oldest = min(recent)
        remaining_sec = max(1, int(LOGIN_WINDOW_SECONDS - (now_ts - oldest)))
        return True, max(1, math.ceil(remaining_sec / 60))
    return False, 0


def record_failed_login(ip_addr: str, email: str) -> None:
    key = (ip_addr or "unknown", (email or "").lower())
    now_ts = time.monotonic()
    recent = _prune_attempts(key, now_ts)
    recent.append(now_ts)
    _failed_logins[key] = recent


def clear_failed_logins(ip_addr: str, email: str) -> None:
    key = (ip_addr or "unknown", (email or "").lower())
    _failed_logins.pop(key, None)


def validate_email(email: str) -> bool:
    return bool(email and EMAIL_RE.match(email))


def validate_phone(phone: str) -> bool:
    digits = re.sub(r"\D", "", phone or "")
    return len(digits) >= 7


def validate_password_strength(password: str) -> list[str]:
    """Validate strong password rules suitable for real-world pharmacy staff accounts."""
    errors: list[str] = []
    if len(password) < 8:
        errors.append("Password must be at least 8 characters long.")
    if not re.search(r"[A-Z]", password):
        errors.append("Password must contain at least one uppercase letter.")
    if not re.search(r"[a-z]", password):
        errors.append("Password must contain at least one lowercase letter.")
    if not re.search(r"\d", password):
        errors.append("Password must contain at least one digit.")
    if not SPECIAL_CHAR_RE.search(password):
        errors.append("Password must contain at least one special character (e.g. !@#$%&*).")
    return errors


def load_logged_in_user() -> None:
    """Populate g.user from the session user_id and enforce active-account & setup guards."""
    if request.endpoint == "static":
        g.user = None
        return

    db = get_db()
    admin_exists = has_admin_account(db)

    user_id = session.get("user_id")
    if user_id is None:
        g.user = None
    else:
        row = db.execute(
            """
            SELECT id, full_name, email, phone, role, is_active, must_change_password, created_at, updated_at
            FROM users
            WHERE id = ?
            """,
            (user_id,),
        ).fetchone()
        if row is None or not row["is_active"]:
            session.clear()
            g.user = None
            flash("Your account is no longer active. Please contact the administrator.", "warning")
        else:
            g.user = dict(row)

    # First-time setup redirect when no administrator exists yet.
    # Allow /login as well so users visiting /login directly see the
    # "Create Administrator Account" link cleanly.
    if not admin_exists and request.endpoint not in ("auth.setup", "auth.login"):
        return redirect(url_for("auth.setup"))

    # Mandatory temporary password change on first login
    if (
        g.user is not None
        and g.user.get("must_change_password")
        and request.endpoint not in ("profile.change_password", "auth.logout")
    ):
        flash("Please change your temporary password before continuing.", "warning")
        return redirect(url_for("profile.change_password"))


def login_required(view):
    """Require an authenticated active user."""

    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            flash("Please sign in to access PharmaGuard.", "warning")
            target = request.full_path if request.query_string else request.path
            return redirect(url_for("auth.login", next=target))
        return view(*args, **kwargs)

    return wrapped


def roles_required(*allowed_roles: str):
    """Require an authenticated user with one of the specified roles."""

    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if g.user is None:
                flash("Please sign in to access PharmaGuard.", "warning")
                return redirect(url_for("auth.login", next=request.path))
            if g.user["role"] not in allowed_roles:
                return (
                    render_template(
                        "components/error.html",
                        code=403,
                        title="Access Denied",
                        message="Your account role does not have permission to access this resource.",
                    ),
                    403,
                )
            return view(*args, **kwargs)

        return wrapped

    return decorator


def _is_safe_next_url(target: str | None) -> bool:
    if not target:
        return False
    parsed = urlparse(target)
    return not parsed.scheme and not parsed.netloc and target.startswith("/")


@auth_bp.route("/setup", methods=["GET", "POST"])
def setup():
    """One-time initial pharmacy administrator registration protected by INITIAL_SETUP_TOKEN."""
    db = get_db()
    if has_admin_account(db):
        if request.method == "POST":
            return (
                render_template(
                    "components/error.html",
                    code=403,
                    title="Setup Disabled",
                    message="Initial administrator registration is permanently disabled because an administrator account already exists.",
                ),
                403,
            )
        flash("Initial setup is already complete. Please sign in.", "info")
        return redirect(url_for("auth.login"))

    configured_token = (current_app.config.get("INITIAL_SETUP_TOKEN") or "").strip()
    token_missing = (
        not configured_token
        or configured_token == "replace-with-a-random-one-time-setup-token"
    )

    form_data = {
        "full_name": "",
        "pharmacy_name": "",
        "email": "",
        "phone": "",
    }

    if request.method == "POST":
        if token_missing:
            flash("INITIAL_SETUP_TOKEN is not configured in .env. Set a secure token and restart the server.", "danger")
            return render_template("setup.html", form_data=form_data, token_missing=True), 503

        provided_token = (request.form.get("setup_token") or "").strip()
        full_name = normalize_text(request.form.get("full_name"))
        pharmacy_name = normalize_text(request.form.get("pharmacy_name"))
        email = normalize_text(request.form.get("email")).lower()
        phone = normalize_text(request.form.get("phone"))
        password = request.form.get("password") or ""
        confirm_password = request.form.get("confirm_password") or ""

        form_data = {
            "full_name": full_name,
            "pharmacy_name": pharmacy_name,
            "email": email,
            "phone": phone,
        }

        errors: list[str] = []
        if not provided_token or not hmac.compare_digest(provided_token, configured_token):
            errors.append("Invalid one-time setup token.")
        if not full_name:
            errors.append("Full name is required.")
        if not pharmacy_name:
            errors.append("Pharmacy name is required.")
        if not validate_email(email):
            errors.append("Enter a valid email address.")
        if not validate_phone(phone):
            errors.append("Enter a valid phone number.")
        errors.extend(validate_password_strength(password))
        if password != confirm_password:
            errors.append("Password and confirm password do not match.")

        if not errors:
            conn = create_connection(get_db_path(), autocommit=True)
            try:
                conn.execute("BEGIN IMMEDIATE;")
                # Re-check inside exclusive write lock to block concurrent double-setup
                if conn.execute("SELECT 1 FROM users WHERE role = 'ADMIN' LIMIT 1").fetchone():
                    conn.execute("ROLLBACK;")
                    flash("Initial setup has already been completed.", "warning")
                    return redirect(url_for("auth.login"))

                if conn.execute("SELECT 1 FROM users WHERE LOWER(email) = LOWER(?)", (email,)).fetchone():
                    conn.execute("ROLLBACK;")
                    errors.append("An account with this email address already exists.")
                else:
                    ts = now_timestamp()
                    conn.execute(
                        """
                        INSERT INTO users (
                            full_name, email, phone, password_hash, role,
                            is_active, must_change_password, created_at, updated_at
                        )
                        VALUES (?, ?, ?, ?, 'ADMIN', 1, 0, ?, ?)
                        """,
                        (full_name, email, phone, generate_password_hash(password), ts, ts),
                    )
                    conn.execute(
                        """
                        INSERT INTO pharmacy_settings (id, pharmacy_name, address, contact_number, email, updated_at)
                        VALUES (1, ?, '', ?, ?, ?)
                        ON CONFLICT(id) DO UPDATE SET
                            pharmacy_name = excluded.pharmacy_name,
                            contact_number = excluded.contact_number,
                            email = excluded.email,
                            updated_at = excluded.updated_at
                        """,
                        (pharmacy_name, phone, email, ts),
                    )
                    conn.execute("COMMIT;")
                    flash("Account created successfully. Please sign in.", "success")
                    return redirect(url_for("auth.login"))
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")
                raise
            finally:
                conn.close()

        for err in errors:
            flash(err, "danger")

    return render_template("setup.html", form_data=form_data, token_missing=token_missing)


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if g.user is not None:
        return redirect(url_for("dashboard.index"))

    db = get_db()
    setup_available = not has_admin_account(db)
    email_value = ""
    if request.method == "POST":
        email_value = normalize_text(request.form.get("email")).lower()
        password = request.form.get("password") or ""
        ip_addr = request.remote_addr or "unknown"

        blocked, minutes_left = is_login_rate_limited(ip_addr, email_value)
        if blocked:
            flash(
                f"Too many failed sign-in attempts. Please wait {minutes_left} minute(s) and try again.",
                "danger",
            )
            return (
                render_template(
                    "login.html",
                    email_value=email_value,
                    next_url=request.form.get("next", ""),
                    setup_available=setup_available,
                ),
                429,
            )

        if not email_value or not password:
            flash("Enter both email address and password.", "danger")
        else:
            user = db.execute(
                """
                SELECT id, full_name, email, password_hash, role, is_active, must_change_password
                FROM users
                WHERE LOWER(TRIM(email)) = ?
                """,
                (email_value,),
            ).fetchone()
            if user is None or not check_password_hash(user["password_hash"], password):
                record_failed_login(ip_addr, email_value)
                flash("Invalid email address or password.", "danger")
            elif not user["is_active"]:
                flash("This account has been deactivated. Contact your pharmacy administrator.", "danger")
            else:
                clear_failed_logins(ip_addr, email_value)
                session.clear()
                session["user_id"] = user["id"]
                session["user_role"] = user["role"]
                session.permanent = True

                if user["must_change_password"]:
                    flash("Welcome! Please change your temporary password to continue.", "warning")
                    return redirect(url_for("profile.change_password"))

                flash(f"Welcome back, {user['full_name']}!", "success")
                next_url = request.form.get("next") or request.args.get("next")
                if _is_safe_next_url(next_url):
                    return redirect(next_url)
                return redirect(url_for("dashboard.index"))

    return render_template(
        "login.html",
        email_value=email_value,
        next_url=request.args.get("next", ""),
        setup_available=setup_available,
    )


@auth_bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("You have been signed out safely.", "info")
    return redirect(url_for("auth.login"))
