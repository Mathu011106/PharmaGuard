"""Database connection, safe schema migration, backup, and time-zone helpers for PharmaGuard."""

from __future__ import annotations

import os
import sqlite3
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import current_app, g

DEFAULT_TIMEZONE = "Asia/Kolkata"
BASE_DIR = Path(__file__).resolve().parent
SCHEMA_PATH = BASE_DIR / "schema.sql"


def get_timezone() -> ZoneInfo:
    tz_name = os.getenv("TIMEZONE", DEFAULT_TIMEZONE)
    try:
        tz_name = current_app.config.get("TIMEZONE", tz_name)
    except RuntimeError:
        pass
    return ZoneInfo(tz_name)


def now_ist() -> datetime:
    """Return current timezone-aware datetime in Asia/Kolkata."""
    return datetime.now(get_timezone())


def today_ist() -> date:
    """Return current local date in Asia/Kolkata."""
    return now_ist().date()


def now_timestamp() -> str:
    """Return ISO-8601 timestamp string in Asia/Kolkata (seconds precision)."""
    return now_ist().strftime("%Y-%m-%d %H:%M:%S")


def get_db_path() -> Path:
    db_path = current_app.config.get("DATABASE_PATH")
    if db_path:
        return Path(db_path)
    db_dir = Path(current_app.config.get("DATABASE_DIR", BASE_DIR / "data"))
    if not db_dir.is_absolute():
        db_dir = BASE_DIR / db_dir
    db_dir.mkdir(parents=True, exist_ok=True)
    return db_dir / current_app.config.get("DATABASE_FILENAME", "pharmaguard.db")


def create_connection(db_path: Path | str, *, autocommit: bool = False) -> sqlite3.Connection:
    """Create a configured SQLite connection with FK enforcement, WAL mode, and busy timeout."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    isolation = None if autocommit else ""
    conn = sqlite3.connect(
        str(path),
        timeout=15.0,
        isolation_level=isolation,
        check_same_thread=True,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 10000;")
    conn.execute("PRAGMA journal_mode = WAL;")
    return conn


def get_db() -> sqlite3.Connection:
    """Return the per-request SQLite connection, creating it on first use."""
    if "db" not in g:
        g.db = create_connection(get_db_path())
    return g.db


def close_db(_exc=None) -> None:
    """Close the per-request SQLite connection if open."""
    db = g.pop("db", None)
    if db is not None:
        db.close()


def _run_migrations(conn: sqlite3.Connection) -> None:
    """Apply safe, additive schema migrations without dropping or recreating tables."""
    user_cols = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(users)").fetchall()
    }
    if "phone" not in user_cols:
        conn.execute("ALTER TABLE users ADD COLUMN phone TEXT NOT NULL DEFAULT ''")
    if "must_change_password" not in user_cols:
        conn.execute(
            "ALTER TABLE users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0 "
            "CHECK (must_change_password IN (0, 1))"
        )

    # Ensure singleton pharmacy_settings row exists
    conn.execute(
        """
        INSERT OR IGNORE INTO pharmacy_settings (id, pharmacy_name, address, contact_number, email, updated_at)
        VALUES (1, 'PharmaGuard Pharmacy', '', '', '', ?)
        """,
        (now_timestamp(),),
    )


def init_db(db_path: Path | str | None = None) -> None:
    """Initialize schema from schema.sql and run safe additive migrations."""
    target = Path(db_path) if db_path is not None else get_db_path()
    conn = create_connection(target)
    try:
        schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
        conn.executescript(schema_sql)
        _run_migrations(conn)
        conn.commit()
    finally:
        conn.close()


def has_admin_account(conn: sqlite3.Connection) -> bool:
    """Return True if at least one active or inactive ADMIN account exists in the database."""
    row = conn.execute(
        "SELECT 1 FROM users WHERE role = 'ADMIN' LIMIT 1"
    ).fetchone()
    return row is not None


def get_pharmacy_settings(conn: sqlite3.Connection) -> dict:
    """Fetch singleton pharmacy configuration from SQLite with safe defaults."""
    row = conn.execute(
        "SELECT pharmacy_name, address, contact_number, email, updated_at FROM pharmacy_settings WHERE id = 1"
    ).fetchone()
    if row is None:
        return {
            "pharmacy_name": "PharmaGuard Pharmacy",
            "address": "",
            "contact_number": "",
            "email": "",
            "updated_at": "",
        }
    return dict(row)


def backup_database(db_path: Path | str) -> Path:
    """Create a consistent timestamped SQLite backup using the online backup API."""
    source_path = Path(db_path)
    backup_dir = source_path.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = now_ist().strftime("%Y%m%d_%H%M%S")
    backup_path = backup_dir / f"{source_path.stem}_backup_{stamp}.db"

    src_conn = create_connection(source_path)
    dst_conn = sqlite3.connect(str(backup_path))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()
    return backup_path


def init_app(app) -> None:
    """Register database teardown hook with the Flask app."""
    app.teardown_appcontext(close_db)
