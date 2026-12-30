"""Pytest fixtures using an isolated temporary SQLite database per test."""

from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path

import pytest
from werkzeug.security import generate_password_hash

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app import create_app
import database
from routes.auth import reset_rate_limit_store


@pytest.fixture(autouse=True)
def clear_rate_limiter():
    reset_rate_limit_store()
    yield
    reset_rate_limit_store()


@pytest.fixture
def test_db_path(tmp_path: Path) -> Path:
    return tmp_path / "test_pharmaguard.db"


@pytest.fixture
def empty_app(test_db_path: Path):
    """Fresh app with zero users and zero inventory (triggers first-time setup)."""
    return create_app(
        {
            "TESTING": True,
            "APP_ENV": "production",
            "WTF_CSRF_ENABLED": False,
            "SECRET_KEY": "test-secret-key-for-pytest",
            "INITIAL_SETUP_TOKEN": "pytest-setup-token-12345",
            "DATABASE_PATH": str(test_db_path),
            "DATABASE_DIR": str(test_db_path.parent),
            "DATABASE_FILENAME": test_db_path.name,
        }
    )


@pytest.fixture
def empty_client(empty_app):
    return empty_app.test_client()


@pytest.fixture
def app(empty_app, test_db_path: Path):
    """App pre-seeded with one test ADMIN and one test PHARMACIST (empty inventory)."""
    with empty_app.app_context():
        conn = database.create_connection(test_db_path)
        ts = database.now_timestamp()
        conn.execute(
            """
            INSERT INTO users (
                full_name, email, phone, password_hash, role,
                is_active, must_change_password, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, 'ADMIN', 1, 0, ?, ?)
            """,
            ("Test Admin", "admin@test.local", "+91 90000 00001", generate_password_hash("AdminPass!123"), ts, ts),
        )
        conn.execute(
            """
            INSERT INTO users (
                full_name, email, phone, password_hash, role,
                is_active, must_change_password, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, 'PHARMACIST', 1, 0, ?, ?)
            """,
            ("Test Pharmacist", "pharm@test.local", "+91 90000 00002", generate_password_hash("PharmPass!123"), ts, ts),
        )
        conn.commit()
        conn.close()

    yield empty_app


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def login_as(client):
    def _login(email: str, password: str):
        return client.post(
            "/login",
            data={"email": email, "password": password},
            follow_redirects=True,
        )

    return _login


@pytest.fixture
def seed_basic_catalog(app, test_db_path: Path):
    """Create 1 active supplier and 1 active medicine; return IDs and helper dates."""
    today = database.today_ist()
    conn = database.create_connection(test_db_path)
    ts = database.now_timestamp()
    sup_id = conn.execute(
        """
        INSERT INTO suppliers (company_name, contact_person, phone, email, address, is_active, created_at, updated_at)
        VALUES ('Alpha Distributors', 'Meera Shah', '9876543210', 'alpha@test.in', 'Mumbai', 1, ?, ?)
        """,
        (ts, ts),
    ).lastrowid
    med_id = conn.execute(
        """
        INSERT INTO medicines (
            name, generic_name, strength, dosage_form, category, manufacturer,
            selling_price_paise, reorder_level, is_active, created_at, updated_at
        )
        VALUES ('Paracetamol Tab', 'Paracetamol', '500 mg', 'Tablet', 'Antipyretic', 'Micro Labs', 2500, 15, 1, ?, ?)
        """,
        (ts, ts),
    ).lastrowid
    admin_id = conn.execute("SELECT id FROM users WHERE email = 'admin@test.local'").fetchone()["id"]
    conn.commit()
    conn.close()
    return {
        "supplier_id": sup_id,
        "medicine_id": med_id,
        "admin_id": admin_id,
        "today": today,
        "past_date": (today - timedelta(days=5)).isoformat(),
        "mfg_date": (today - timedelta(days=100)).isoformat(),
        "future_30": (today + timedelta(days=30)).isoformat(),
        "future_90": (today + timedelta(days=90)).isoformat(),
        "future_180": (today + timedelta(days=180)).isoformat(),
    }
