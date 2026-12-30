"""Comprehensive Pytest suite for real-world PharmaGuard behavior, security, and FEFO."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import timedelta

import pytest

import database
from services.fefo import (
    DuplicateSubmissionError,
    InsufficientStockError,
    process_sale,
)
from services.inventory import (
    InventoryError,
    adjust_batch_stock,
    classify_expiry,
    classify_stock_status,
    get_medicines_with_stock,
    transition_batch_status,
)


def _insert_batch(
    db_path,
    *,
    medicine_id: int,
    supplier_id: int,
    batch_number: str,
    mfg_date: str,
    expiry_date: str,
    purchased_qty: int,
    available_qty: int | None = None,
    purchase_price_paise: int = 1500,
    status: str = "ACTIVE",
    admin_id: int = 1,
) -> int:
    conn = database.create_connection(db_path)
    ts = database.now_timestamp()
    avail = purchased_qty if available_qty is None else available_qty
    cur = conn.execute(
        """
        INSERT INTO medicine_batches (
            medicine_id, supplier_id, batch_number, manufacturing_date, expiry_date,
            purchased_quantity, available_quantity, purchase_price_paise, received_date,
            status, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            medicine_id, supplier_id, batch_number, mfg_date, expiry_date,
            purchased_qty, avail, purchase_price_paise, mfg_date, status, ts, ts,
        ),
    )
    batch_id = int(cur.lastrowid)
    conn.execute(
        """
        INSERT INTO stock_movements (
            batch_id, movement_type, previous_quantity, new_quantity,
            previous_status, new_status, reason, user_id, sale_id, created_at
        )
        VALUES (?, 'PURCHASE', 0, ?, NULL, 'ACTIVE', 'Test batch', ?, NULL, ?)
        """,
        (batch_id, purchased_qty, admin_id, ts),
    )
    conn.commit()
    conn.close()
    return batch_id


# =========================================================================
# 1. First-Time Setup & Zero Demo Data Tests
# =========================================================================

def test_fresh_app_redirects_to_setup_and_blocks_bad_tokens(empty_client):
    r = empty_client.get("/")
    assert r.status_code == 302
    assert "/setup" in r.headers["Location"]

    r_login = empty_client.get("/login")
    assert r_login.status_code == 200
    assert b"Create Administrator Account" in r_login.data
    assert b"Contact your pharmacy administrator" not in r_login.data

    bad_tok = empty_client.post(
        "/setup",
        data={
            "setup_token": "wrong-token",
            "full_name": "Dr. Meera",
            "pharmacy_name": "CityCare Pharmacy",
            "email": "meera@citycare.in",
            "phone": "+91 98765 43210",
            "password": "StrongPassword!1",
            "confirm_password": "StrongPassword!1",
        },
        follow_redirects=True,
    )
    assert b"Invalid one-time setup token" in bad_tok.data

    weak_pw = empty_client.post(
        "/setup",
        data={
            "setup_token": "pytest-setup-token-12345",
            "full_name": "Dr. Meera",
            "pharmacy_name": "CityCare Pharmacy",
            "email": "meera@citycare.in",
            "phone": "+91 98765 43210",
            "password": "weak",
            "confirm_password": "mismatch",
        },
        follow_redirects=True,
    )
    assert b"at least 8 characters" in weak_pw.data
    assert b"do not match" in weak_pw.data


def test_first_time_admin_setup_disables_public_registration_and_shows_empty_dashboard(empty_client):
    ok = empty_client.post(
        "/setup",
        data={
            "setup_token": "pytest-setup-token-12345",
            "full_name": "Dr. Meera Nair",
            "pharmacy_name": "CityCare Medical",
            "email": "meera@citycare.in",
            "phone": "+91 98765 43210",
            "password": "StrongPassword!1",
            "confirm_password": "StrongPassword!1",
        },
        follow_redirects=True,
    )
    assert ok.status_code == 200
    assert b"Account created successfully. Please sign in." in ok.data
    assert b"Create Administrator Account" not in ok.data
    assert b"Contact your pharmacy administrator" in ok.data
    assert b"Development Mode" not in ok.data
    assert b"Local Demo" not in ok.data
    assert b"DEMO_ADMIN_EMAIL" not in ok.data

    # Public /setup is now permanently disabled
    assert empty_client.get("/setup").status_code == 302
    blocked_post = empty_client.post(
        "/setup",
        data={
            "setup_token": "pytest-setup-token-12345",
            "full_name": "Attacker",
            "pharmacy_name": "Evil Pharma",
            "email": "attacker@evil.in",
            "phone": "+91 99999 99999",
            "password": "StrongPassword!1",
            "confirm_password": "StrongPassword!1",
        },
    )
    assert blocked_post.status_code == 403

    # Sign in with mixed case and extra whitespace to verify email normalization
    dash = empty_client.post(
        "/login",
        data={"email": "  MEERA@CityCare.IN ", "password": "StrongPassword!1"},
        follow_redirects=True,
    )
    assert dash.status_code == 200
    assert b"Welcome to CityCare Medical" in dash.data
    assert b"No medicines yet" in dash.data
    assert b"No sales recorded yet" in dash.data
    assert "₹0.00".encode("utf-8") in dash.data


def test_safe_migration_preserves_legacy_users_table(tmp_path):
    db_file = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute(
        """
        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            full_name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "INSERT INTO users (full_name, email, password_hash, role, is_active, created_at, updated_at) "
        "VALUES ('Legacy Admin', 'legacy@old.in', 'hash', 'ADMIN', 1, '2026-01-01', '2026-01-01')"
    )
    conn.commit()
    conn.close()

    database.init_db(db_file)
    conn = database.create_connection(db_file)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
    assert "phone" in cols
    assert "must_change_password" in cols
    legacy_row = conn.execute("SELECT full_name FROM users WHERE email = 'legacy@old.in'").fetchone()
    assert legacy_row["full_name"] == "Legacy Admin"
    settings = database.get_pharmacy_settings(conn)
    assert settings["pharmacy_name"] == "PharmaGuard Pharmacy"
    conn.close()


# =========================================================================
# 2. Authentication, Rate Limiting, Staff Management & Profile
# =========================================================================

def test_unauthorized_access_redirects_to_login(client):
    for route in ("/", "/medicines/", "/suppliers/", "/batches/", "/expiry/", "/stock/", "/sales/pos", "/reports/", "/staff/", "/profile/", "/settings/"):
        resp = client.get(route)
        assert resp.status_code == 302
        assert "/login" in resp.headers["Location"]


def test_login_invalid_rate_limit_valid_and_logout(client, login_as):
    for _ in range(5):
        bad = login_as("admin@test.local", "WrongPass!1")
        assert b"Invalid email address or password" in bad.data

    # 6th attempt hits rate limiter with HTTP 429
    limited = client.post("/login", data={"email": "admin@test.local", "password": "WrongPass!1"})
    assert limited.status_code == 429
    assert b"Too many failed sign-in attempts" in limited.data

    # Different IP bypasses that key and logs in cleanly
    from routes.auth import reset_rate_limit_store
    reset_rate_limit_store()
    good = login_as("admin@test.local", "AdminPass!123")
    assert good.status_code == 200
    assert b"Dashboard" in good.data

    logout = client.post("/logout", follow_redirects=True)
    assert logout.status_code == 200
    assert b"Sign in to your account" in logout.data


def test_staff_creation_forced_password_change_deactivation_and_last_admin_guard(app, client, login_as, test_db_path):
    login_as("admin@test.local", "AdminPass!123")

    # Cannot deactivate the last active admin
    conn = database.create_connection(test_db_path)
    admin_id = conn.execute("SELECT id FROM users WHERE email = 'admin@test.local'").fetchone()["id"]
    conn.close()
    guard = client.post(f"/staff/{admin_id}/toggle-status", follow_redirects=True)
    assert b"Cannot deactivate the last active administrator" in guard.data

    # Duplicate email prevention
    dup = client.post(
        "/staff/add",
        data={
            "full_name": "Dup Staff",
            "email": "pharm@test.local",
            "phone": "+91 98111 22222",
            "role": "PHARMACIST",
            "password": "TempPassword!1",
            "confirm_password": "TempPassword!1",
        },
        follow_redirects=True,
    )
    assert b"already exists" in dup.data

    # Create new pharmacist account (must_change_password = 1)
    created = client.post(
        "/staff/add",
        data={
            "full_name": "Rohan Kapoor",
            "email": "rohan@test.local",
            "phone": "+91 98111 33333",
            "role": "PHARMACIST",
            "password": "TempPassword!1",
            "confirm_password": "TempPassword!1",
        },
        follow_redirects=True,
    )
    assert b"Rohan Kapoor" in created.data

    # Log in as Rohan using a separate client and verify forced password change
    staff_client = app.test_client()
    first_login = staff_client.post(
        "/login",
        data={"email": "rohan@test.local", "password": "TempPassword!1"},
        follow_redirects=True,
    )
    assert b"Change Password" in first_login.data
    blocked_nav = staff_client.get("/")
    assert blocked_nav.status_code == 302
    assert "/profile/change-password" in blocked_nav.headers["Location"]

    # Change temporary password -> gains full pharmacist access
    changed = staff_client.post(
        "/profile/change-password",
        data={
            "current_password": "TempPassword!1",
            "new_password": "NewStrongPass!9",
            "confirm_password": "NewStrongPass!9",
        },
        follow_redirects=True,
    )
    assert changed.status_code == 200
    assert b"Your password has been updated" in changed.data
    assert staff_client.get("/").status_code == 200

    # Admin deactivates Rohan -> existing authenticated session is immediately invalidated!
    conn = database.create_connection(test_db_path)
    rohan_id = conn.execute("SELECT id FROM users WHERE email = 'rohan@test.local'").fetchone()["id"]
    conn.close()
    client.post(f"/staff/{rohan_id}/toggle-status", follow_redirects=True)

    kicked = staff_client.get("/", follow_redirects=True)
    assert b"Sign in to your account" in kicked.data


def test_profile_update_requires_current_password_and_settings_reflect_on_invoice(client, login_as, test_db_path, seed_basic_catalog):
    login_as("admin@test.local", "AdminPass!123")

    # Wrong current password rejected
    bad_pw = client.post(
        "/profile/",
        data={
            "full_name": "Updated Admin",
            "email": "admin@test.local",
            "phone": "+91 90000 11111",
            "current_password": "WrongPassword!1",
        },
        follow_redirects=True,
    )
    assert b"correct current password" in bad_pw.data

    # Valid update succeeds
    good_upd = client.post(
        "/profile/",
        data={
            "full_name": "Dr. Ananya Admin",
            "email": "admin@test.local",
            "phone": "+91 90000 11111",
            "current_password": "AdminPass!123",
        },
        follow_redirects=True,
    )
    assert b"Your profile has been updated" in good_upd.data
    assert b"Dr. Ananya Admin" in good_upd.data

    # Configure Pharmacy Settings and verify invoice + CSV display them
    client.post(
        "/settings/",
        data={
            "pharmacy_name": "Sunrise Care Pharmacy",
            "address": "45 MG Road, Bengaluru",
            "contact_number": "+91 80444 55555",
            "email": "billing@sunrisecare.in",
        },
        follow_redirects=True,
    )

    _insert_batch(
        test_db_path,
        medicine_id=seed_basic_catalog["medicine_id"],
        supplier_id=seed_basic_catalog["supplier_id"],
        batch_number="SET-01",
        mfg_date=seed_basic_catalog["mfg_date"],
        expiry_date=seed_basic_catalog["future_180"],
        purchased_qty=10,
        admin_id=seed_basic_catalog["admin_id"],
    )
    inv_resp = client.post(
        "/sales/checkout",
        data={
            "submission_token": "tok-settings-inv",
            "cart_json": json.dumps([{"medicine_id": seed_basic_catalog["medicine_id"], "quantity": 2}]),
        },
        follow_redirects=True,
    )
    assert b"Sunrise Care Pharmacy" in inv_resp.data
    assert b"45 MG Road, Bengaluru" in inv_resp.data

    csv_resp = client.get("/reports/export?type=inventory")
    assert b"Sunrise Care Pharmacy" in csv_resp.data


def test_pharmacist_permissions_enforced_on_backend(client, login_as, test_db_path, seed_basic_catalog):
    login_as("pharm@test.local", "PharmPass!123")

    # Cannot access admin-only routes
    assert client.get("/medicines/add").status_code == 403
    assert client.get("/suppliers/add").status_code == 403
    assert client.get("/staff/").status_code == 403
    assert client.get("/settings/").status_code == 403
    assert client.post("/stock/adjust", data={"batch_id": 1, "new_quantity": 5, "reason": "x"}).status_code == 403

    # Can add a medicine batch
    resp = client.post(
        "/batches/add",
        data={
            "medicine_id": seed_basic_catalog["medicine_id"],
            "supplier_id": seed_basic_catalog["supplier_id"],
            "batch_number": "PH-100",
            "manufacturing_date": seed_basic_catalog["mfg_date"],
            "expiry_date": seed_basic_catalog["future_180"],
            "purchased_quantity": "20",
            "purchase_price": "12.50",
            "received_date": seed_basic_catalog["today"].isoformat(),
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"PH-100" in resp.data

    conn = database.create_connection(test_db_path)
    batch_id = conn.execute("SELECT id FROM medicine_batches WHERE batch_number = 'PH-100'").fetchone()["id"]
    conn.close()

    q_resp = client.post(
        f"/batches/{batch_id}/status",
        data={"new_status": "QUARANTINED", "reason": "Damaged seal"},
        follow_redirects=True,
    )
    assert b"transitioned from ACTIVE to QUARANTINED" in q_resp.data

    r_resp = client.post(
        f"/batches/{batch_id}/status",
        data={"new_status": "ACTIVE", "reason": "Try release"},
        follow_redirects=True,
    )
    assert b"not permitted" in r_resp.data


# =========================================================================
# 3. Core Inventory, Expiry, FEFO, Rollback & Persistence Tests
# =========================================================================

def test_medicine_creation_and_duplicate_prevention(client, login_as):
    login_as("admin@test.local", "AdminPass!123")
    resp = client.post(
        "/medicines/add",
        data={
            "name": "Dolo 650",
            "generic_name": "Paracetamol",
            "strength": "650 mg",
            "dosage_form": "Tablet",
            "category": "Antipyretic",
            "manufacturer": "Micro Labs",
            "selling_price": "32.50",
            "reorder_level": "20",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Dolo 650" in resp.data

    dup = client.post(
        "/medicines/add",
        data={
            "name": "  dolo   650 ",
            "generic_name": "Paracetamol",
            "strength": " 650   MG",
            "dosage_form": "tablet",
            "category": "Antipyretic",
            "manufacturer": "MICRO   LABS",
            "selling_price": "35.00",
            "reorder_level": "15",
        },
        follow_redirects=True,
    )
    assert b"Duplicate medicine detected" in dup.data


def test_batch_rejects_invalid_dates_quantities_and_expired(client, login_as, seed_basic_catalog):
    login_as("admin@test.local", "AdminPass!123")
    base = {
        "medicine_id": seed_basic_catalog["medicine_id"],
        "supplier_id": seed_basic_catalog["supplier_id"],
        "batch_number": "BAD-01",
        "manufacturing_date": seed_basic_catalog["future_180"],
        "expiry_date": seed_basic_catalog["future_30"],
        "purchased_quantity": "10",
        "purchase_price": "10.00",
        "received_date": seed_basic_catalog["today"].isoformat(),
    }
    r1 = client.post("/batches/add", data=base, follow_redirects=True)
    assert b"Manufacturing date must be strictly before expiry date" in r1.data

    r2 = client.post(
        "/batches/add",
        data={**base, "batch_number": "BAD-02", "manufacturing_date": seed_basic_catalog["mfg_date"], "expiry_date": seed_basic_catalog["future_90"], "purchased_quantity": "0"},
        follow_redirects=True,
    )
    assert b"greater than zero" in r2.data

    r3 = client.post(
        "/batches/add",
        data={**base, "batch_number": "BAD-03", "manufacturing_date": seed_basic_catalog["mfg_date"], "expiry_date": seed_basic_catalog["past_date"]},
        follow_redirects=True,
    )
    assert b"Already-expired batches cannot be added" in r3.data


def test_batch_locks_after_adjustment_and_blocks_direct_qty_edit(client, login_as, test_db_path, seed_basic_catalog):
    batch_id = _insert_batch(
        test_db_path, medicine_id=seed_basic_catalog["medicine_id"], supplier_id=seed_basic_catalog["supplier_id"],
        batch_number="LOCK-01", mfg_date=seed_basic_catalog["mfg_date"], expiry_date=seed_basic_catalog["future_180"],
        purchased_qty=20, admin_id=seed_basic_catalog["admin_id"],
    )
    adjust_batch_stock(test_db_path, batch_id=batch_id, new_quantity=18, reason="Breakage", user_id=seed_basic_catalog["admin_id"])

    login_as("admin@test.local", "AdminPass!123")
    r_qty = client.post(f"/batches/{batch_id}/edit", data={"batch_number": "LOCK-01", "available_quantity": "50"}, follow_redirects=True)
    assert b"Available quantity cannot be edited directly" in r_qty.data

    r_locked = client.post(
        f"/batches/{batch_id}/edit",
        data={"batch_number": "LOCK-01", "expiry_date": seed_basic_catalog["future_90"]},
        follow_redirects=True,
    )
    assert b"batch is locked" in r_locked.data.lower()


@pytest.mark.parametrize(
    "days_offset,expected",
    [(-1, "EXPIRED"), (0, "CRITICAL"), (30, "CRITICAL"), (31, "WARNING"), (60, "WARNING"), (61, "UPCOMING"), (90, "UPCOMING"), (91, "SAFE")],
)
def test_expiry_classification_boundaries(days_offset: int, expected: str):
    ref = database.today_ist()
    exp_iso = (ref + timedelta(days=days_offset)).isoformat()
    assert classify_expiry(exp_iso, ref) == expected


def test_status_transitions_and_final_zeroing(test_db_path, seed_basic_catalog):
    b_id = _insert_batch(
        test_db_path, medicine_id=seed_basic_catalog["medicine_id"], supplier_id=seed_basic_catalog["supplier_id"],
        batch_number="TR-01", mfg_date=seed_basic_catalog["mfg_date"], expiry_date=seed_basic_catalog["future_180"],
        purchased_qty=25, admin_id=seed_basic_catalog["admin_id"],
    )
    with pytest.raises(InventoryError):
        transition_batch_status(test_db_path, batch_id=b_id, new_status="DISPOSED", reason="Skip", user_id=seed_basic_catalog["admin_id"], user_role="ADMIN")
    transition_batch_status(test_db_path, batch_id=b_id, new_status="QUARANTINED", reason="Inspect", user_id=seed_basic_catalog["admin_id"], user_role="ADMIN")
    res = transition_batch_status(test_db_path, batch_id=b_id, new_status="DISPOSED", reason="Failed QA", user_id=seed_basic_catalog["admin_id"], user_role="ADMIN")
    assert res["new_quantity"] == 0
    with pytest.raises(InventoryError):
        transition_batch_status(test_db_path, batch_id=b_id, new_status="ACTIVE", reason="Reopen", user_id=seed_basic_catalog["admin_id"], user_role="ADMIN")


def test_low_stock_and_out_of_stock_detection(test_db_path, seed_basic_catalog):
    assert classify_stock_status(0, 15) == "OUT OF STOCK"
    assert classify_stock_status(15, 15) == "LOW STOCK"
    assert classify_stock_status(16, 15) == "IN STOCK"
    _insert_batch(
        test_db_path, medicine_id=seed_basic_catalog["medicine_id"], supplier_id=seed_basic_catalog["supplier_id"],
        batch_number="EXP-ONLY", mfg_date=seed_basic_catalog["mfg_date"], expiry_date=seed_basic_catalog["past_date"],
        purchased_qty=50, admin_id=seed_basic_catalog["admin_id"],
    )
    conn = database.create_connection(test_db_path)
    meds = get_medicines_with_stock(conn, include_inactive=False)
    conn.close()
    assert meds[0]["sellable_stock"] == 0
    assert meds[0]["stock_status"] == "OUT OF STOCK"


def test_fefo_sale_across_batches_exact_split_and_duplicate_block(test_db_path, seed_basic_catalog):
    today = seed_basic_catalog["today"]
    med_id = seed_basic_catalog["medicine_id"]
    sup_id = seed_basic_catalog["supplier_id"]

    exp_id = _insert_batch(
        test_db_path, medicine_id=med_id, supplier_id=sup_id, batch_number="EXP-SKIP",
        mfg_date=seed_basic_catalog["mfg_date"], expiry_date=(today - timedelta(days=1)).isoformat(),
        purchased_qty=100, admin_id=seed_basic_catalog["admin_id"],
    )
    batch_b = _insert_batch(
        test_db_path, medicine_id=med_id, supplier_id=sup_id, batch_number="BATCH-B",
        mfg_date=seed_basic_catalog["mfg_date"], expiry_date=(today + timedelta(days=120)).isoformat(),
        purchased_qty=30, admin_id=seed_basic_catalog["admin_id"],
    )
    batch_a = _insert_batch(
        test_db_path, medicine_id=med_id, supplier_id=sup_id, batch_number="BATCH-A",
        mfg_date=seed_basic_catalog["mfg_date"], expiry_date=(today + timedelta(days=20)).isoformat(),
        purchased_qty=10, admin_id=seed_basic_catalog["admin_id"],
    )

    result = process_sale(
        test_db_path, user_id=seed_basic_catalog["admin_id"],
        items=[{"medicine_id": med_id, "quantity": 15}], submission_token="tok-fefo-1",
    )
    assert result["total_items"] == 15
    assert result["total_amount_paise"] == 15 * 2500

    conn = database.create_connection(test_db_path)
    assert conn.execute("SELECT available_quantity FROM medicine_batches WHERE id = ?", (exp_id,)).fetchone()[0] == 100
    assert conn.execute("SELECT available_quantity FROM medicine_batches WHERE id = ?", (batch_a,)).fetchone()[0] == 0
    assert conn.execute("SELECT available_quantity FROM medicine_batches WHERE id = ?", (batch_b,)).fetchone()[0] == 25
    conn.close()

    with pytest.raises(DuplicateSubmissionError):
        process_sale(
            test_db_path, user_id=seed_basic_catalog["admin_id"],
            items=[{"medicine_id": med_id, "quantity": 15}], submission_token="tok-fefo-1",
        )


def test_rollback_on_insufficient_stock_and_concurrent_oversell(test_db_path, seed_basic_catalog):
    today = seed_basic_catalog["today"]
    med1 = seed_basic_catalog["medicine_id"]
    sup_id = seed_basic_catalog["supplier_id"]

    conn = database.create_connection(test_db_path)
    ts = database.now_timestamp()
    med2 = conn.execute(
        "INSERT INTO medicines (name, generic_name, strength, dosage_form, category, manufacturer, selling_price_paise, reorder_level, is_active, created_at, updated_at) "
        "VALUES ('Amox 500', 'Amoxicillin', '500 mg', 'Capsule', 'Antibiotic', 'Cipla', 5000, 10, 1, ?, ?)",
        (ts, ts),
    ).lastrowid
    conn.commit()
    conn.close()

    b1 = _insert_batch(test_db_path, medicine_id=med1, supplier_id=sup_id, batch_number="M1-OK", mfg_date=seed_basic_catalog["mfg_date"], expiry_date=(today + timedelta(days=60)).isoformat(), purchased_qty=10, admin_id=seed_basic_catalog["admin_id"])
    b2 = _insert_batch(test_db_path, medicine_id=med2, supplier_id=sup_id, batch_number="M2-SHORT", mfg_date=seed_basic_catalog["mfg_date"], expiry_date=(today + timedelta(days=60)).isoformat(), purchased_qty=3, admin_id=seed_basic_catalog["admin_id"])

    with pytest.raises(InsufficientStockError):
        process_sale(test_db_path, user_id=seed_basic_catalog["admin_id"], items=[{"medicine_id": med1, "quantity": 5}, {"medicine_id": med2, "quantity": 10}])

    conn = database.create_connection(test_db_path)
    assert conn.execute("SELECT available_quantity FROM medicine_batches WHERE id = ?", (b1,)).fetchone()[0] == 10
    assert conn.execute("SELECT available_quantity FROM medicine_batches WHERE id = ?", (b2,)).fetchone()[0] == 3
    conn.close()

    barrier = threading.Barrier(6)
    outcomes = {"ok": 0, "short": 0, "err": []}
    lock = threading.Lock()

    def worker(idx: int):
        try:
            barrier.wait()
            process_sale(test_db_path, user_id=seed_basic_catalog["admin_id"], items=[{"medicine_id": med1, "quantity": 4}], submission_token=f"conc-{idx}")
            with lock:
                outcomes["ok"] += 1
        except InsufficientStockError:
            with lock:
                outcomes["short"] += 1
        except Exception as exc:
            with lock:
                outcomes["err"].append(str(exc))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert outcomes["err"] == []
    assert outcomes["ok"] == 2
    assert outcomes["short"] == 4


def test_real_end_to_end_workflow_and_restart_persistence(client, login_as, test_db_path):
    from app import create_app

    login_as("admin@test.local", "AdminPass!123")
    client.post(
        "/suppliers/add",
        data={"company_name": "RealMed Logistics", "contact_person": "Vikram", "phone": "+91 98200 11223", "email": "orders@realmed.in", "address": "Pune"},
        follow_redirects=True,
    )
    client.post(
        "/medicines/add",
        data={"name": "Azee 500", "generic_name": "Azithromycin", "strength": "500 mg", "dosage_form": "Tablet", "category": "Antibiotic", "manufacturer": "Cipla", "selling_price": "120.00", "reorder_level": "10"},
        follow_redirects=True,
    )
    today = database.today_ist()
    client.post(
        "/batches/add",
        data={"medicine_id": 1, "supplier_id": 1, "batch_number": "AZ-REAL-1", "manufacturing_date": (today - timedelta(days=30)).isoformat(), "expiry_date": (today + timedelta(days=180)).isoformat(), "purchased_quantity": "20", "purchase_price": "80.00", "received_date": today.isoformat()},
        follow_redirects=True,
    )
    sale_resp = client.post(
        "/sales/checkout",
        data={"submission_token": "e2e-tok-1", "cart_json": json.dumps([{"medicine_id": 1, "quantity": 5, "price": 1}])},
        follow_redirects=True,
    )
    assert "₹600.00".encode("utf-8") in sale_resp.data

    restarted = create_app(
        {
            "TESTING": True, "APP_ENV": "production", "WTF_CSRF_ENABLED": False,
            "SECRET_KEY": "restart-secret", "INITIAL_SETUP_TOKEN": "tok",
            "DATABASE_PATH": str(test_db_path), "DATABASE_DIR": str(test_db_path.parent),
            "DATABASE_FILENAME": test_db_path.name,
        }
    )
    with restarted.app_context():
        conn = database.get_db()
        assert conn.execute("SELECT available_quantity FROM medicine_batches WHERE batch_number = 'AZ-REAL-1'").fetchone()[0] == 15
        assert conn.execute("SELECT total_amount_paise FROM sales").fetchone()[0] == 60000


def test_admin_recovery_cli_and_cleanup_backup(app, test_db_path):
    runner = app.test_cli_runner()

    # Reset admin password via local CLI command (creates backup & verifies role)
    res_pw = runner.invoke(
        args=["reset-admin-password", "--email", "admin@test.local"],
        input="RecoveredPass!9\nRecoveredPass!9\n",
    )
    assert res_pw.exit_code == 0
    assert "Password reset successfully" in res_pw.output

    # Verify recovered password logs in cleanly
    c = app.test_client()
    ok = c.post(
        "/login",
        data={"email": "admin@test.local", "password": "RecoveredPass!9"},
        follow_redirects=True,
    )
    assert ok.status_code == 200
    assert b"Dashboard" in ok.data

    # Refuse to reset non-admin account via reset-admin-password
    res_non_admin = runner.invoke(
        args=["reset-admin-password", "--email", "pharm@test.local"],
        input="RecoveredPass!9\nRecoveredPass!9\n",
    )
    assert res_non_admin.exit_code != 0
    assert "not ADMIN" in res_non_admin.output

    # Cancelling cleanup-demo-data leaves all accounts untouched
    res_cancel = runner.invoke(args=["cleanup-demo-data"], input="NO\n")
    assert "Cancelled" in res_cancel.output
    conn = database.create_connection(test_db_path)
    assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 2
    conn.close()

    # Confirming cleanup-demo-data creates backup and clears accounts so /setup opens
    res_clean = runner.invoke(args=["cleanup-demo-data"], input="CLEANUP\n")
    assert res_clean.exit_code == 0
    assert "Backup created successfully" in res_clean.output
    backups = list((test_db_path.parent / "backups").glob("*.db"))
    assert len(backups) >= 1
    conn = database.create_connection(test_db_path)
    assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
    conn.close()
