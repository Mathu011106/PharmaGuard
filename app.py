"""PharmaGuard Smart Pharmacy Inventory & Expiry Management System."""

from __future__ import annotations

import os
import secrets
from datetime import timedelta
from pathlib import Path

import click
from dotenv import load_dotenv
from flask import Flask, g, redirect, render_template, request, url_for
from flask_wtf.csrf import CSRFError, CSRFProtect
from werkzeug.security import generate_password_hash

import database
from routes.auth import auth_bp, load_logged_in_user, login_required, validate_password_strength
from routes.batches import batches_bp
from routes.dashboard import dashboard_bp
from routes.expiry import expiry_bp
from routes.medicines import medicines_bp
from routes.profile import profile_bp
from routes.reports import reports_bp
from routes.sales import sales_bp
from routes.settings import settings_bp
from routes.staff import staff_bp
from routes.stock import stock_bp
from routes.suppliers import suppliers_bp
from services.inventory import (
    format_inr,
    get_notification_summary,
    normalize_text,
    paise_to_input_str,
)

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

csrf = CSRFProtect()


def create_app(test_config: dict | None = None) -> Flask:
    """Application factory for PharmaGuard (real-world empty start, no demo auto-seeding)."""
    app = Flask(__name__, instance_relative_config=False)

    app_env = os.getenv("APP_ENV", "production").strip().lower()
    secret_key = os.getenv("SECRET_KEY", "").strip()
    if not secret_key or secret_key == "replace-with-a-random-64-char-hex-secret-key":
        # Ephemeral fallback only prevents crash; configure SECRET_KEY in .env for persistent sessions.
        secret_key = secrets.token_hex(32)

    app.config.from_mapping(
        SECRET_KEY=secret_key,
        INITIAL_SETUP_TOKEN=os.getenv("INITIAL_SETUP_TOKEN", "").strip(),
        APP_ENV=app_env,
        DEBUG=os.getenv("DEBUG", "false").strip().lower() == "true",
        TIMEZONE=os.getenv("TIMEZONE", "Asia/Kolkata"),
        DATABASE_DIR=os.getenv("DATABASE_DIR", str(BASE_DIR / "data")),
        DATABASE_FILENAME=os.getenv("DATABASE_FILENAME", "pharmaguard.db"),
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        WTF_CSRF_TIME_LIMIT=3600,
    )

    if test_config:
        app.config.update(test_config)

    csrf.init_app(app)
    database.init_app(app)

    # Ensure database schema exists and apply safe additive migrations.
    # Never seeds sample data or drops existing records.
    with app.app_context():
        database.init_db(database.get_db_path())

    app.before_request(load_logged_in_user)

    @app.context_processor
    def inject_globals():
        notifications = None
        pharmacy = {
            "pharmacy_name": "PharmaGuard Pharmacy",
            "address": "",
            "contact_number": "",
            "email": "",
            "updated_at": "",
        }
        if request.endpoint != "static":
            try:
                db = database.get_db()
                pharmacy = database.get_pharmacy_settings(db)
                if g.get("user") is not None:
                    notifications = get_notification_summary(db)
            except Exception:
                pass
        return {
            "current_user": g.get("user"),
            "notifications": notifications,
            "pharmacy_settings": pharmacy,
            "today_ist_iso": database.today_ist().isoformat(),
            "app_name": "PharmaGuard",
            "app_tagline": "Smart Stock. Safe Medicines. Smarter Pharmacy.",
            "is_admin": bool(g.get("user") and g.user["role"] == "ADMIN"),
        }

    app.jinja_env.filters["inr"] = format_inr
    app.jinja_env.filters["paise_input"] = paise_to_input_str

    app.register_blueprint(auth_bp)
    app.register_blueprint(dashboard_bp)
    app.register_blueprint(medicines_bp)
    app.register_blueprint(suppliers_bp)
    app.register_blueprint(batches_bp)
    app.register_blueprint(expiry_bp)
    app.register_blueprint(stock_bp)
    app.register_blueprint(sales_bp)
    app.register_blueprint(reports_bp)
    app.register_blueprint(staff_bp)
    app.register_blueprint(profile_bp)
    app.register_blueprint(settings_bp)

    @app.route("/search")
    @login_required
    def global_search():
        query = normalize_text(request.args.get("q"))
        if not query:
            return redirect(request.referrer or url_for("dashboard.index"))
        pat = f"%{query}%"
        conn = database.get_db()
        medicines = conn.execute(
            """
            SELECT id, name, generic_name, strength, dosage_form, category, manufacturer, is_active
            FROM medicines
            WHERE name LIKE ? OR generic_name LIKE ? OR manufacturer LIKE ? OR category LIKE ?
            ORDER BY name ASC LIMIT 12
            """,
            (pat, pat, pat, pat),
        ).fetchall()
        batches = conn.execute(
            """
            SELECT b.id, b.batch_number, b.expiry_date, b.available_quantity, b.status, m.name AS medicine_name
            FROM medicine_batches b
            JOIN medicines m ON m.id = b.medicine_id
            WHERE b.batch_number LIKE ? OR m.name LIKE ?
            ORDER BY b.expiry_date ASC LIMIT 12
            """,
            (pat, pat),
        ).fetchall()
        suppliers = conn.execute(
            """
            SELECT id, company_name, contact_person, phone, is_active
            FROM suppliers
            WHERE company_name LIKE ? OR contact_person LIKE ? OR email LIKE ?
            ORDER BY company_name ASC LIMIT 8
            """,
            (pat, pat, pat),
        ).fetchall()
        sales = conn.execute(
            """
            SELECT id, invoice_number, sale_date, total_amount_paise
            FROM sales
            WHERE invoice_number LIKE ?
            ORDER BY sale_date DESC LIMIT 8
            """,
            (pat,),
        ).fetchall()
        return render_template(
            "components/search_results.html",
            query=query,
            medicines=medicines,
            batches=batches,
            suppliers=suppliers,
            sales=sales,
        )

    @app.errorhandler(CSRFError)
    def handle_csrf_error(_exc):
        return (
            render_template(
                "components/error.html",
                code=400,
                title="Security Check Failed",
                message="Your session token expired or was missing. Please go back, refresh the page, and try again.",
            ),
            400,
        )

    @app.errorhandler(404)
    def handle_not_found(_exc):
        return (
            render_template(
                "components/error.html",
                code=404,
                title="Page Not Found",
                message="The page or record you requested could not be found.",
            ),
            404,
        )

    @app.errorhandler(500)
    def handle_server_error(_exc):
        return (
            render_template(
                "components/error.html",
                code=500,
                title="Unexpected Server Error",
                message="Something went wrong while processing your request. Please try again.",
            ),
            500,
        )

    @app.cli.command("create-admin")
    @click.option("--name", prompt="Full name", help="Full name of the administrator.")
    @click.option("--email", prompt="Email address", help="Administrator login email.")
    @click.option("--phone", prompt="Phone number", help="Administrator contact number.")
    @click.option(
        "--password",
        prompt=True,
        hide_input=True,
        confirmation_prompt=True,
        help="Strong administrator password.",
    )
    def create_admin_cmd(name: str, email: str, phone: str, password: str):
        """Create an ADMIN account from the command line."""
        clean_name = normalize_text(name)
        clean_email = normalize_text(email).lower()
        clean_phone = normalize_text(phone)
        if not clean_name or "@" not in clean_email:
            raise click.ClickException("Provide a valid name and email address.")
        pw_errors = validate_password_strength(password)
        if pw_errors:
            raise click.ClickException(" ".join(pw_errors))

        conn = database.create_connection(database.get_db_path())
        try:
            existing = conn.execute(
                "SELECT id FROM users WHERE LOWER(email) = LOWER(?)", (clean_email,)
            ).fetchone()
            if existing:
                raise click.ClickException(f"A user with email '{clean_email}' already exists.")
            ts = database.now_timestamp()
            conn.execute(
                """
                INSERT INTO users (
                    full_name, email, phone, password_hash, role,
                    is_active, must_change_password, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, 'ADMIN', 1, 0, ?, ?)
                """,
                (clean_name, clean_email, clean_phone, generate_password_hash(password), ts, ts),
            )
            conn.commit()
            click.echo(f"Created ADMIN account for {clean_name} <{clean_email}>.")
        finally:
            conn.close()

    @app.cli.command("reset-admin-password")
    @click.option("--email", prompt="Administrator email", help="Email address of the ADMIN account to recover.")
    @click.option(
        "--password",
        prompt=True,
        hide_input=True,
        confirmation_prompt=True,
        help="New strong administrator password.",
    )
    def reset_admin_password_cmd(email: str, password: str):
        """Secure local CLI recovery command to reset an existing ADMIN account password."""
        clean_email = normalize_text(email).lower()
        pw_errors = validate_password_strength(password)
        if pw_errors:
            raise click.ClickException(" ".join(pw_errors))

        db_path = database.get_db_path()
        if not db_path.exists():
            raise click.ClickException(f"Database file not found at {db_path}.")

        conn = database.create_connection(db_path)
        try:
            row = conn.execute(
                "SELECT id, full_name, email, role FROM users WHERE LOWER(TRIM(email)) = ?",
                (clean_email,),
            ).fetchone()
            if row is None:
                admins = conn.execute(
                    "SELECT email, role FROM users WHERE role = 'ADMIN' ORDER BY id ASC"
                ).fetchall()
                available = ", ".join(a["email"] for a in admins) if admins else "none"
                raise click.ClickException(
                    f"No account found for '{clean_email}'. Existing ADMIN email(s): {available}"
                )
            if row["role"] != "ADMIN":
                raise click.ClickException(
                    f"Account '{clean_email}' has role {row['role']}, not ADMIN. "
                    "Use Staff Management to reset pharmacist passwords."
                )

            backup_path = database.backup_database(db_path)
            conn.execute(
                """
                UPDATE users
                SET password_hash = ?, is_active = 1, must_change_password = 0, updated_at = ?
                WHERE id = ?
                """,
                (generate_password_hash(password), database.now_timestamp(), row["id"]),
            )
            conn.commit()
            click.echo(f"Backup created: {backup_path}")
            click.echo(f"Password reset successfully for ADMIN {row['full_name']} <{row['email']}>.")
        finally:
            conn.close()

    @app.cli.command("cleanup-demo-data")
    def cleanup_demo_data_cmd():
        """Backup the existing database and permanently clear all accounts and inventory records."""
        db_path = database.get_db_path()
        if not db_path.exists():
            raise click.ClickException(f"Database file not found at {db_path}.")

        conn = database.create_connection(db_path)
        try:
            tables = [
                "users",
                "medicines",
                "suppliers",
                "medicine_batches",
                "sales",
                "sale_items",
                "stock_movements",
            ]
            click.echo(f"Database: {db_path}")
            click.echo("Existing user accounts:")
            for u in conn.execute("SELECT id, full_name, email, role FROM users ORDER BY id ASC").fetchall():
                marker = " [obsolete demo]" if u["email"].lower().endswith("@pharmaguard.local") else ""
                click.echo(f"  - #{u['id']} {u['full_name']} <{u['email']}> ({u['role']}){marker}")
            click.echo("Current record counts:")
            for tbl in tables:
                cnt = conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
                click.echo(f"  - {tbl}: {cnt}")
        finally:
            conn.close()

        click.echo("")
        click.echo("WARNING: This will create a backup in data/backups/ and then delete ALL existing")
        click.echo("accounts, medicines, suppliers, batches, sales, and stock movements.")
        phrase = click.prompt("Type CLEANUP to confirm (anything else cancels)", default="")
        if phrase != "CLEANUP":
            click.echo("Cancelled. No data was modified.")
            return

        backup_path = database.backup_database(db_path)
        click.echo(f"Backup created successfully: {backup_path}")

        conn = database.create_connection(db_path, autocommit=True)
        try:
            conn.execute("BEGIN IMMEDIATE;")
            for tbl in (
                "stock_movements",
                "sale_items",
                "sales",
                "medicine_batches",
                "medicines",
                "suppliers",
                "users",
            ):
                conn.execute(f"DELETE FROM {tbl}")
            conn.execute(
                "DELETE FROM sqlite_sequence WHERE name IN "
                "('stock_movements','sale_items','sales','medicine_batches','medicines','suppliers','users')"
            )
            conn.execute(
                """
                UPDATE pharmacy_settings
                SET pharmacy_name = 'PharmaGuard Pharmacy', address = '', contact_number = '', email = '', updated_at = ?
                WHERE id = 1
                """,
                (database.now_timestamp(),),
            )
            conn.execute("COMMIT;")
            click.echo("All records cleared. Visit http://localhost:5000 to complete first-time administrator setup.")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    return app


app = create_app()

if __name__ == "__main__":
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "5000"))
    debug = os.getenv("DEBUG", "false").strip().lower() == "true"
    app.run(host=host, port=port, debug=debug)
