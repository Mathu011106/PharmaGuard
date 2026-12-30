-- PharmaGuard Smart Pharmacy Inventory & Expiry Management System
-- SQLite Database Schema (8 tables)

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    full_name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    phone TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('ADMIN', 'PHARMACIST')),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    must_change_password INTEGER NOT NULL DEFAULT 0 CHECK (must_change_password IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pharmacy_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    pharmacy_name TEXT NOT NULL DEFAULT 'PharmaGuard Pharmacy',
    address TEXT NOT NULL DEFAULT '',
    contact_number TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS medicines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    generic_name TEXT NOT NULL,
    strength TEXT NOT NULL,
    dosage_form TEXT NOT NULL,
    category TEXT NOT NULL,
    manufacturer TEXT NOT NULL,
    selling_price_paise INTEGER NOT NULL CHECK (selling_price_paise >= 0),
    reorder_level INTEGER NOT NULL DEFAULT 10 CHECK (reorder_level >= 0),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_medicines_unique_identity
ON medicines (
    LOWER(TRIM(name)),
    LOWER(TRIM(strength)),
    LOWER(TRIM(dosage_form)),
    LOWER(TRIM(manufacturer))
);

CREATE INDEX IF NOT EXISTS idx_medicines_category ON medicines (category);
CREATE INDEX IF NOT EXISTS idx_medicines_active ON medicines (is_active);
CREATE INDEX IF NOT EXISTS idx_medicines_name ON medicines (name);

CREATE TABLE IF NOT EXISTS suppliers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company_name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    contact_person TEXT NOT NULL,
    phone TEXT NOT NULL,
    email TEXT NOT NULL,
    address TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_suppliers_active ON suppliers (is_active);

CREATE TABLE IF NOT EXISTS medicine_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    medicine_id INTEGER NOT NULL,
    supplier_id INTEGER NOT NULL,
    batch_number TEXT NOT NULL,
    manufacturing_date TEXT NOT NULL,
    expiry_date TEXT NOT NULL,
    purchased_quantity INTEGER NOT NULL CHECK (purchased_quantity > 0),
    available_quantity INTEGER NOT NULL CHECK (available_quantity >= 0),
    purchase_price_paise INTEGER NOT NULL CHECK (purchase_price_paise >= 0),
    received_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (
        status IN ('ACTIVE', 'QUARANTINED', 'RECALLED', 'RETURNED', 'DISPOSED')
    ),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (medicine_id) REFERENCES medicines(id) ON DELETE RESTRICT,
    FOREIGN KEY (supplier_id) REFERENCES suppliers(id) ON DELETE RESTRICT,
    CHECK (manufacturing_date < expiry_date)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_batches_unique_med_batch
ON medicine_batches (medicine_id, LOWER(TRIM(batch_number)));

CREATE INDEX IF NOT EXISTS idx_batches_medicine ON medicine_batches (medicine_id);
CREATE INDEX IF NOT EXISTS idx_batches_supplier ON medicine_batches (supplier_id);
CREATE INDEX IF NOT EXISTS idx_batches_expiry ON medicine_batches (expiry_date);
CREATE INDEX IF NOT EXISTS idx_batches_status ON medicine_batches (status);
CREATE INDEX IF NOT EXISTS idx_batches_fefo ON medicine_batches (medicine_id, status, expiry_date, id);

CREATE TABLE IF NOT EXISTS sales (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_number TEXT NOT NULL UNIQUE,
    submission_token TEXT UNIQUE,
    user_id INTEGER NOT NULL,
    sale_date TEXT NOT NULL,
    total_items INTEGER NOT NULL CHECK (total_items > 0),
    total_amount_paise INTEGER NOT NULL CHECK (total_amount_paise >= 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_sales_date ON sales (sale_date);
CREATE INDEX IF NOT EXISTS idx_sales_user ON sales (user_id);

CREATE TABLE IF NOT EXISTS sale_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sale_id INTEGER NOT NULL,
    medicine_id INTEGER NOT NULL,
    batch_id INTEGER NOT NULL,
    medicine_name_snapshot TEXT NOT NULL,
    batch_number_snapshot TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_price_paise INTEGER NOT NULL CHECK (unit_price_paise >= 0),
    line_total_paise INTEGER NOT NULL CHECK (line_total_paise >= 0),
    created_at TEXT NOT NULL,
    FOREIGN KEY (sale_id) REFERENCES sales(id) ON DELETE RESTRICT,
    FOREIGN KEY (medicine_id) REFERENCES medicines(id) ON DELETE RESTRICT,
    FOREIGN KEY (batch_id) REFERENCES medicine_batches(id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_sale_items_sale ON sale_items (sale_id);
CREATE INDEX IF NOT EXISTS idx_sale_items_medicine ON sale_items (medicine_id);
CREATE INDEX IF NOT EXISTS idx_sale_items_batch ON sale_items (batch_id);

CREATE TABLE IF NOT EXISTS stock_movements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL,
    movement_type TEXT NOT NULL CHECK (
        movement_type IN ('PURCHASE', 'SALE', 'ADJUSTMENT', 'STATUS_CHANGE')
    ),
    previous_quantity INTEGER NOT NULL CHECK (previous_quantity >= 0),
    new_quantity INTEGER NOT NULL CHECK (new_quantity >= 0),
    previous_status TEXT,
    new_status TEXT,
    reason TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    sale_id INTEGER,
    created_at TEXT NOT NULL,
    FOREIGN KEY (batch_id) REFERENCES medicine_batches(id) ON DELETE RESTRICT,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT,
    FOREIGN KEY (sale_id) REFERENCES sales(id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_movements_batch ON stock_movements (batch_id);
CREATE INDEX IF NOT EXISTS idx_movements_type ON stock_movements (movement_type);
CREATE INDEX IF NOT EXISTS idx_movements_created ON stock_movements (created_at);
CREATE INDEX IF NOT EXISTS idx_movements_sale ON stock_movements (sale_id);
