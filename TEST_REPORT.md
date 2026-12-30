# PharmaGuard — Test & Verification Report

**Date:** 2026-12-30  
**Environment:** Windows, Python 3.13.1 (dependencies are pure Python and compatible with Python 3.13 & 3.14)  
**Test Suite:** `tests/test_pharmaguard.py` (isolated temporary SQLite database per test)  
**Live App URL:** `http://localhost:5000` (`http://127.0.0.1:5000`)

---

## 1. Automated Pytest Results (Real-World Release)

Command executed:

```powershell
.\venv\Scripts\python.exe -m pytest -v
```

Result: **25 passed, 0 failed, 0 errors in 10.39s**

| # | Test Case | Status |
|---|---|---|
| 1 | `test_fresh_app_redirects_to_setup_and_blocks_bad_tokens` | PASSED |
| 2 | `test_first_time_admin_setup_disables_public_registration_and_shows_empty_dashboard` | PASSED |
| 3 | `test_safe_migration_preserves_legacy_users_table` | PASSED |
| 4 | `test_unauthorized_access_redirects_to_login` | PASSED |
| 5 | `test_login_invalid_rate_limit_valid_and_logout` | PASSED |
| 6 | `test_staff_creation_forced_password_change_deactivation_and_last_admin_guard` | PASSED |
| 7 | `test_profile_update_requires_current_password_and_settings_reflect_on_invoice` | PASSED |
| 8 | `test_pharmacist_permissions_enforced_on_backend` | PASSED |
| 9 | `test_medicine_creation_and_duplicate_prevention` | PASSED |
| 10 | `test_batch_rejects_invalid_dates_quantities_and_expired` | PASSED |
| 11 | `test_batch_locks_after_adjustment_and_blocks_direct_qty_edit` | PASSED |
| 12 | `test_expiry_classification_boundaries[-1-EXPIRED]` | PASSED |
| 13 | `test_expiry_classification_boundaries[0-CRITICAL]` | PASSED |
| 14 | `test_expiry_classification_boundaries[30-CRITICAL]` | PASSED |
| 15 | `test_expiry_classification_boundaries[31-WARNING]` | PASSED |
| 16 | `test_expiry_classification_boundaries[60-WARNING]` | PASSED |
| 17 | `test_expiry_classification_boundaries[61-UPCOMING]` | PASSED |
| 18 | `test_expiry_classification_boundaries[90-UPCOMING]` | PASSED |
| 19 | `test_expiry_classification_boundaries[91-SAFE]` | PASSED |
| 20 | `test_status_transitions_and_final_zeroing` | PASSED |
| 21 | `test_low_stock_and_out_of_stock_detection` | PASSED |
| 22 | `test_fefo_sale_across_batches_exact_split_and_duplicate_block` | PASSED |
| 23 | `test_rollback_on_insufficient_stock_and_concurrent_oversell` | PASSED |
| 24 | `test_real_end_to_end_workflow_and_restart_persistence` | PASSED |
| 25 | `test_admin_recovery_cli_and_cleanup_backup` | PASSED |

---

## 2. Database Migration & Cleanup Verification

- Existing `data/pharmaguard.db` was safely migrated without dropping or recreating any tables:
  - Added `phone` and `must_change_password` columns to `users`.
  - Created `pharmacy_settings` singleton table (`id = 1`).
  - Preserved all existing records intact (zero automatic deletion).
- Automatic demo account creation and sample data seeding are completely disabled.
- Provided `flask --app app cleanup-demo-data`, which creates a timestamped backup under `data/backups/` via SQLite's online backup API and requires typing `CLEANUP` before deleting existing records.
- Verified zero remaining references to `DEMO_ADMIN_EMAIL`, `DEMO_ADMIN_PASSWORD`, `DEMO_PHARMACIST_EMAIL`, `DEMO_PHARMACIST_PASSWORD`, `Development Mode`, `Local Demo`, or `reset-demo` in application source files and templates.
- Root cause confirmed on existing `data/pharmaguard.db`: two obsolete demo accounts (`admin@pharmaguard.local` and `pharmacist@pharmaguard.local`) still exist in `users`, preventing automatic redirect to `/setup` until cleared via `flask --app app cleanup-demo-data` (which creates a backup first and requires typing `CLEANUP`).
- Added `flask --app app reset-admin-password` for safe local terminal ADMIN recovery (with backup and role validation; no unauthenticated web endpoint).

---

## 3. Known Limitations

1. **Interactive Chrome visual check not executed:** Earlier Chrome browser verification could not attach because Chrome remote debugging (`DevToolsActivePort`) was not enabled on this machine. All new routes, forms, redirects, RBAC guards, rate limiting, invoices, and CSV exports were verified through Pytest and live HTTP startup checks.
2. **In-memory login rate limiter:** The login rate limiter tracks failed attempts in process memory (resets on server restart; suitable for single-process Flask deployments).
3. **Python version on host:** Python **3.13.1** is installed instead of Python **3.14**. All dependencies are pure Python and pinned in `requirements.txt`.
4. **Production WSGI server:** `python app.py` uses Flask's built-in server (`DEBUG=false`); use a WSGI server (e.g., Waitress) for external deployment.
