# PharmaGuard — Smart Pharmacy Inventory & Expiry Management System

> **Smart Stock. Safe Medicines. Smarter Pharmacy.**

PharmaGuard is a real-world, production-style pharmacy inventory, batch-expiry intelligence, and Point of Sale (POS) web application built with Python, Flask, SQLite, Bootstrap 5, Jinja2, and Chart.js. Every frontend library, icon, and font is bundled locally inside `static/vendor/` so the application runs **100% offline**.

---

## 1. Key Capabilities

- **One-Time First-Time Administrator Setup (`/setup`)**: When no administrator account exists, the application automatically redirects to the initial setup page protected by `INITIAL_SETUP_TOKEN` from `.env`. Once the first ADMIN is registered, public registration is permanently disabled.
- **Real User Authentication (`/login`)**: Email and password authentication against actual SQLite accounts using Werkzeug password hashing, Flask sessions, show/hide password toggles, CSRF protection, active-account enforcement on every request, and in-memory login rate limiting (5 failed attempts / 15 min).
- **Staff Management (`/staff/`, ADMIN only)**: Create pharmacist accounts (default `PHARMACIST` role), search/filter staff, edit details, activate/deactivate accounts (immediately invalidating active sessions), reset temporary passwords, and force password change on first login. Prevents deactivating or demoting the last active administrator.
- **My Profile (`/profile/`) & Change Password (`/profile/change-password`)**: Staff can view account details, update name/email/phone (requiring current password confirmation), and change passwords with strict strength validation.
- **Pharmacy Settings (`/settings/`, ADMIN only)**: Configure pharmacy name, address, contact number, and email in SQLite; automatically reflected on printable sales invoices and reports while retaining **PharmaGuard** as the application brand.
- **Empty Start — Zero Fake Data**: New installations start with zero medicines, zero suppliers, zero batches, zero sales, and polished empty-state action prompts.
- **Medicine, Supplier & Batch Management**: Duplicate prevention (`name + strength + dosage form + manufacturer`, ignoring case & whitespace), safe deactivation, batch date/quantity validation, rejection of already-expired/inactive additions, direct quantity edit protection, and automatic batch locking after any sale or adjustment.
- **Smart Expiry Intelligence Center (`/expiry/`)**: Dynamic `Asia/Kolkata` classification (`EXPIRED`, `CRITICAL` 0–30d, `WARNING` 31–60d, `UPCOMING` 61–90d, `SAFE` >90d), visual timeline bar, financial risk exposure, and role-checked status transitions.
- **FEFO Point of Sale (`/sales/pos`)**: Automatic First Expiry, First Out multi-batch deduction inside a single SQLite `BEGIN IMMEDIATE` transaction, backend INR/paise pricing, duplicate submission prevention, and printable snapshot invoices.
- **Reports & CSV Export (`/reports/`)**: Live `inventory`, `expired`, `near_expiry`, `low_stock`, `sales`, `supplier_purchases`, and `financial_loss` reports with date filters and UTF-8 CSV download.

## 2. Technology Stack

| Layer | Technology |
|---|---|
| Backend | Python (3.13 / 3.14), Flask 3.1.3 |
| Database | SQLite via Python built-in `sqlite3` (WAL mode, FK constraints, safe migrations) |
| Frontend | HTML5, CSS3, Vanilla JavaScript, Bootstrap 5.3.3, Bootstrap Icons 1.11.3, Jinja2 |
| Charts & Fonts | Chart.js 4.4.4, Inter (all served locally from `static/vendor/`) |
| Auth & Security | Flask Sessions, Werkzeug Password Hashing, Flask-WTF CSRF, Login Rate Limiting |
| Config & Timezone | `python-dotenv`, `zoneinfo` + `tzdata` (`Asia/Kolkata`) |
| Testing | Pytest 9.2.0 |

## 3. Database Schema (8 Tables)

1. **`users`** — `id`, `full_name`, `email` (unique), `phone`, `password_hash`, `role` (`ADMIN`/`PHARMACIST`), `is_active`, `must_change_password`, `created_at`, `updated_at`.
2. **`pharmacy_settings`** — Singleton row (`id = 1`) storing `pharmacy_name`, `address`, `contact_number`, `email`, `updated_at`.
3. **`medicines`** — Product catalog with `selling_price_paise` and **no stored quantity column**.
4. **`suppliers`** — Distributor records.
5. **`medicine_batches`** — Batch manufacturing/expiry dates, quantities, purchase price in paise, and status (`ACTIVE`, `QUARANTINED`, `RECALLED`, `RETURNED`, `DISPOSED`).
6. **`sales`** — Invoice header with unique `invoice_number` and `submission_token`.
7. **`sale_items`** — Batch-wise line items with frozen medicine name & unit price snapshots.
8. **`stock_movements`** — Immutable audit trail (`PURCHASE`, `SALE`, `ADJUSTMENT`, `STATUS_CHANGE`).

Safe additive migrations run automatically on startup via `database.init_db()` without dropping or recreating existing tables.

## 4. Role-Based Access Control

| Capability | ADMIN | PHARMACIST |
|---|---|---|
| Dashboard, Search, Notifications | Full | Full |
| Medicines & Suppliers | Create, Edit, View, Deactivate | View |
| Medicine Batches | Add, Edit, View | Add, View |
| Batch Status Transitions | Quarantine, Recall, Release, Return, Dispose | Quarantine eligible `ACTIVE` batches |
| Stock Adjustments | Yes | No (read-only) |
| Point of Sale & Sales History | Yes | Yes |
| Reports & CSV Export | Yes | Yes |
| Staff Management & Pharmacy Settings | Yes | No (`403 Forbidden`) |
| My Profile & Change Password | Yes | Yes |

## 5. First-Time Setup & Local Run (Windows PowerShell)

```powershell
py -3.14 -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

Generate two secure random values for `.env`:

```powershell
python -c "import secrets; print(secrets.token_hex(32))"
```

Update `.env`:
- `SECRET_KEY=<first-generated-hex-string>`
- `INITIAL_SETUP_TOKEN=<second-generated-hex-string>`

Start the application:

```powershell
python app.py
```

Open **http://localhost:5000** in your browser:
1. On a fresh database (no ADMIN account), you are redirected to **`/setup`**.
2. Enter your `INITIAL_SETUP_TOKEN` from `.env`, pharmacy name, full name, email, phone, and a strong password (8+ chars, uppercase, lowercase, digit, special character).
3. After setup completes, sign in at **`/login`** with your registered email and password.
4. Create pharmacist accounts inside **Staff Management**. Each newly created staff member must change their temporary password on their first login.

## 6. Cleaning Up an Existing Demo Database

If your existing `data/pharmaguard.db` contains earlier sample/demo records, run:

```powershell
flask --app app cleanup-demo-data
```

This command displays current record counts, requires typing `CLEANUP` to confirm, creates a timestamped SQLite backup under `data/backups/`, clears all accounts and inventory records, and resets `pharmacy_settings` so the next visit opens `/setup` cleanly. **Normal startup never deletes existing data.**

## 7. Additional CLI Commands

Create an administrator account manually from the terminal:

```powershell
flask --app app create-admin
```

Reset an existing administrator's password locally (creates a database backup first; no unauthenticated web reset endpoint exists):

```powershell
flask --app app reset-admin-password
```

The command prompts for the administrator email and a new strong password (hidden input with confirmation), re-activates the account if disabled, and clears any pending password-change flag.

## 8. Running Tests

```powershell
.\venv\Scripts\python.exe -m pytest -v
```

All tests execute against isolated temporary SQLite databases and never touch `data/pharmaguard.db`.
