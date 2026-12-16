from __future__ import annotations

import os
import sqlite3
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path


APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
# The exe keeps its data next to itself. Running from source can point at the
# clinic's data folder with CLINIC_DATA_DIR (run_app.bat does this).
DATA_DIR = Path(os.environ["CLINIC_DATA_DIR"]) if os.environ.get("CLINIC_DATA_DIR") else APP_DIR
DB_PATH = DATA_DIR / "clinic.db"


def connect(db_path: str | Path = DB_PATH) -> sqlite3.Connection:
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA busy_timeout = 5000")
    con.execute("PRAGMA journal_mode = WAL")
    return con


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 username TEXT UNIQUE NOT NULL,
 password_hash TEXT NOT NULL,
 role TEXT NOT NULL CHECK(role IN ('admin','reception','pharmacist','doctor')),
 active INTEGER NOT NULL DEFAULT 1,
 created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
 key TEXT PRIMARY KEY,
 value TEXT NOT NULL,
 updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS patients (
 patient_id TEXT PRIMARY KEY,
 title TEXT,
 full_name TEXT NOT NULL,
 gender TEXT,
 date_of_birth TEXT,
 manual_age TEXT,
 guardian_name TEXT,
 mobile_number TEXT,
 alternate_mobile TEXT,
 address TEXT,
 allergies TEXT,
 registration_date TEXT NOT NULL,
 active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS communication_preferences (
 patient_id TEXT PRIMARY KEY,
 whatsapp_receipts INTEGER NOT NULL DEFAULT 1,
 vaccination_reminders INTEGER NOT NULL DEFAULT 1,
 birthday_wishes INTEGER NOT NULL DEFAULT 1,
 festival_greetings INTEGER NOT NULL DEFAULT 1,
 announcements INTEGER NOT NULL DEFAULT 1,
 promotional_messages INTEGER NOT NULL DEFAULT 0,
 instagram_links INTEGER NOT NULL DEFAULT 0,
 consent_updated_at TEXT,
 FOREIGN KEY(patient_id) REFERENCES patients(patient_id)
);
CREATE TABLE IF NOT EXISTS visits (
 visit_id TEXT PRIMARY KEY,
 patient_id TEXT NOT NULL,
 visit_date TEXT NOT NULL,
 visit_type TEXT NOT NULL,
 doctor_name TEXT,
 weight REAL,
 height REAL,
 temperature REAL,
 payment_status TEXT NOT NULL DEFAULT 'Not Paid',
 FOREIGN KEY(patient_id) REFERENCES patients(patient_id)
);
CREATE TABLE IF NOT EXISTS medicines (
 medicine_id INTEGER PRIMARY KEY AUTOINCREMENT,
 medicine_name TEXT UNIQUE NOT NULL,
 selling_price_cents INTEGER NOT NULL CHECK(selling_price_cents >= 0),
 available_quantity INTEGER NOT NULL CHECK(available_quantity >= 0),
 active_status INTEGER NOT NULL DEFAULT 1,
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stock_movements (
 movement_id INTEGER PRIMARY KEY AUTOINCREMENT,
 medicine_id INTEGER NOT NULL,
 quantity_change INTEGER NOT NULL,
 reason TEXT NOT NULL,
 reference_id TEXT,
 created_at TEXT NOT NULL,
 created_by TEXT,
 FOREIGN KEY(medicine_id) REFERENCES medicines(medicine_id)
);
CREATE TABLE IF NOT EXISTS consultation_bills (
 bill_number TEXT PRIMARY KEY,
 patient_id TEXT NOT NULL,
 visit_id TEXT,
 bill_date TEXT NOT NULL,
 fee_cents INTEGER NOT NULL,
 discount_cents INTEGER NOT NULL DEFAULT 0,
 total_cents INTEGER NOT NULL,
 payment_mode TEXT,
 payment_status TEXT,
 cancelled INTEGER NOT NULL DEFAULT 0,
 created_by TEXT,
 FOREIGN KEY(patient_id) REFERENCES patients(patient_id)
);
CREATE TABLE IF NOT EXISTS pharmacy_bills (
 bill_number TEXT PRIMARY KEY,
 patient_id TEXT NOT NULL,
 visit_id TEXT,
 bill_date TEXT NOT NULL,
 subtotal_cents INTEGER NOT NULL,
 discount_cents INTEGER NOT NULL DEFAULT 0,
 total_cents INTEGER NOT NULL,
 payment_mode TEXT,
 payment_status TEXT,
 cancelled INTEGER NOT NULL DEFAULT 0,
 created_by TEXT,
 FOREIGN KEY(patient_id) REFERENCES patients(patient_id)
);
CREATE TABLE IF NOT EXISTS pharmacy_bill_items (
 item_id INTEGER PRIMARY KEY AUTOINCREMENT,
 bill_number TEXT NOT NULL,
 medicine_id INTEGER,
 medicine_name TEXT NOT NULL,
 quantity INTEGER NOT NULL,
 unit_price_cents INTEGER NOT NULL,
 amount_cents INTEGER NOT NULL,
 FOREIGN KEY(bill_number) REFERENCES pharmacy_bills(bill_number)
);
CREATE TABLE IF NOT EXISTS vaccine_master (
 vaccine_id INTEGER PRIMARY KEY AUTOINCREMENT,
 vaccine_name TEXT NOT NULL,
 recommended_age INTEGER NOT NULL,
 recommended_age_max INTEGER,
 age_unit TEXT NOT NULL,
 dose_number INTEGER NOT NULL DEFAULT 1,
 booster INTEGER NOT NULL DEFAULT 0,
 interval_days INTEGER NOT NULL DEFAULT 0,
 routine INTEGER NOT NULL DEFAULT 1,
 display_order INTEGER NOT NULL DEFAULT 0,
 active_status INTEGER NOT NULL DEFAULT 1,
 notes TEXT
);
CREATE TABLE IF NOT EXISTS patient_vaccinations (
 record_id INTEGER PRIMARY KEY AUTOINCREMENT,
 patient_id TEXT NOT NULL,
 vaccine_id INTEGER,
 vaccine_name TEXT NOT NULL,
 dose_number INTEGER NOT NULL,
 proposed_due_date TEXT,
 proposed_due_end_date TEXT,
 approved_due_date TEXT,
 actual_date TEXT,
 status TEXT NOT NULL,
 location TEXT,
 remarks TEXT,
 updated_by TEXT,
 updated_at TEXT NOT NULL,
 FOREIGN KEY(patient_id) REFERENCES patients(patient_id)
);
CREATE TABLE IF NOT EXISTS message_templates (
 template_id INTEGER PRIMARY KEY AUTOINCREMENT,
 name TEXT NOT NULL,
 category TEXT NOT NULL,
 content TEXT NOT NULL,
 active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS communication_history (
 log_id INTEGER PRIMARY KEY AUTOINCREMENT,
 patient_id TEXT,
 guardian_mobile TEXT,
 category TEXT,
 content TEXT,
 sent_at TEXT,
 sending_mode TEXT,
 status TEXT,
 campaign_id TEXT,
 error_details TEXT
);
CREATE TABLE IF NOT EXISTS message_campaigns (
 campaign_id TEXT PRIMARY KEY,
 name TEXT NOT NULL,
 template_id INTEGER,
 message_content TEXT,
 target_audience TEXT,
 scheduled_at TEXT,
 status TEXT NOT NULL DEFAULT 'Draft',
 created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_logs (
 log_id INTEGER PRIMARY KEY AUTOINCREMENT,
 user_name TEXT,
 action TEXT NOT NULL,
 details TEXT,
 created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS migrations (
 version INTEGER PRIMARY KEY,
 applied_at TEXT NOT NULL
);
"""

IAP_2020_21_SCHEDULE = [
    ("BCG", 0, None, "Days", 1, 0),
    ("OPV", 0, None, "Days", 0, 0),
    ("Hepatitis B", 0, None, "Days", 1, 0),
    ("DTwP/DTaP", 6, None, "Weeks", 1, 0),
    ("IPV", 6, None, "Weeks", 1, 0),
    ("Hib", 6, None, "Weeks", 1, 0),
    ("Hepatitis B", 6, None, "Weeks", 2, 0),
    ("Rotavirus", 6, None, "Weeks", 1, 0),
    ("PCV", 6, None, "Weeks", 1, 0),
    ("DTwP/DTaP", 10, None, "Weeks", 2, 0),
    ("IPV", 10, None, "Weeks", 2, 0),
    ("Hib", 10, None, "Weeks", 2, 0),
    ("Hepatitis B", 10, None, "Weeks", 3, 0),
    ("Rotavirus", 10, None, "Weeks", 2, 0),
    ("PCV", 10, None, "Weeks", 2, 0),
    ("DTwP/DTaP", 14, None, "Weeks", 3, 0),
    ("IPV", 14, None, "Weeks", 3, 0),
    ("Hib", 14, None, "Weeks", 3, 0),
    ("Hepatitis B", 14, None, "Weeks", 4, 0),
    ("Rotavirus", 14, None, "Weeks", 3, 0),
    ("PCV", 14, None, "Weeks", 3, 0),
    ("Influenza (IIV)", 6, None, "Months", 1, 0),
    ("Influenza (IIV)", 7, None, "Months", 2, 0),
    ("Typhoid Conjugate Vaccine", 6, 9, "Months", 1, 0),
    ("MMR", 9, None, "Months", 1, 0),
    ("Meningococcal", 9, None, "Months", 1, 0),
    ("Hepatitis A", 12, None, "Months", 1, 0),
    ("Meningococcal", 12, None, "Months", 2, 0),
    ("Japanese Encephalitis", 12, None, "Months", 1, 0),
    ("Japanese Encephalitis", 13, None, "Months", 2, 0),
    ("MMR", 15, None, "Months", 2, 0),
    ("Varicella", 15, None, "Months", 1, 0),
    ("PCV", 15, None, "Months", 4, 1),
    ("DTwP/DTaP", 16, 18, "Months", 4, 1),
    ("Hib", 16, 18, "Months", 4, 1),
    ("IPV", 16, 18, "Months", 4, 1),
    ("Hepatitis A", 18, 19, "Months", 2, 0),
    ("Varicella", 18, 19, "Months", 2, 0),
    ("DTwP/DTaP", 4, 6, "Years", 5, 1),
    ("IPV", 4, 6, "Years", 5, 1),
    ("MMR", 4, 6, "Years", 3, 0),
    ("Tdap", 10, 12, "Years", 1, 0),
    ("HPV", 10, 12, "Years", 1, 0),
]


def init_db(db_path: str | Path = DB_PATH) -> sqlite3.Connection:
    con = connect(db_path)
    con.executescript(SCHEMA)
    history_columns = {row["name"] for row in con.execute("PRAGMA table_info(communication_history)")}
    for column in ("confirmed_sent_at", "confirmed_sent_by", "attachment_path"):
        if column not in history_columns:
            con.execute(f"ALTER TABLE communication_history ADD COLUMN {column} TEXT")
    if "recommended_age_max" not in {
        row["name"] for row in con.execute("PRAGMA table_info(vaccine_master)")
    }:
        con.execute("ALTER TABLE vaccine_master ADD COLUMN recommended_age_max INTEGER")
    if "proposed_due_end_date" not in {
        row["name"] for row in con.execute("PRAGMA table_info(patient_vaccinations)")
    }:
        con.execute("ALTER TABLE patient_vaccinations ADD COLUMN proposed_due_end_date TEXT")
    now = datetime.now().isoformat(timespec="seconds")
    defaults = {
        "doctor_name": "Dr. Deepa",
        "clinic_name": "Babies and Children's Clinic",
        "clinic_address": "H.No 6-3-609/117/1, 1st floor,\nBeside Dayanand School, Anand Nagar Colony,\nKhairatabad, Hyderabad, 500004",
        "clinic_phone": "+91 8125775323",
        "instagram_url": "",
        "doctor_qualifications": "",
        "doctor_registration": "",
        "new_consultation_fee_cents": "50000",
        "followup_consultation_fee_cents": "40000",
        "followup_window_days": "5",
        "low_stock_threshold": "5",
        "whatsapp_mode": "manual",
        "thermal_width": "80",
    }
    for key, value in defaults.items():
        con.execute("INSERT OR IGNORE INTO settings(key,value,updated_at) VALUES(?,?,?)", (key, value, now))

    schedule_key = "vaccine_schedule_iap_2020_21_imported"
    if not con.execute("SELECT 1 FROM settings WHERE key=?", (schedule_key,)).fetchone():
        source_note = "Source: user-provided IAP Recommended Immunization Schedule 2020-21 image."
        added = 0
        for order, entry in enumerate(IAP_2020_21_SCHEDULE, 1):
            vaccine_name, age, age_max, unit, dose, booster = entry
            existing = con.execute(
                "SELECT 1 FROM vaccine_master WHERE vaccine_name=? AND dose_number=?",
                (vaccine_name, dose),
            ).fetchone()
            if existing:
                continue
            con.execute(
                "INSERT INTO vaccine_master(vaccine_name,recommended_age,recommended_age_max,age_unit,"
                "dose_number,booster,interval_days,routine,display_order,active_status,notes) "
                "VALUES(?,?,?,?,?,?,0,1,?,1,?)",
                (vaccine_name, age, age_max, unit, dose, booster, order, source_note),
            )
            added += 1

        placeholder = con.execute(
            "SELECT vaccine_id FROM vaccine_master "
            "WHERE vaccine_name='1' AND active_status=1 AND COALESCE(notes,'')=''"
        ).fetchone()
        if placeholder:
            con.execute(
                "UPDATE vaccine_master SET active_status=0 WHERE vaccine_id=?",
                (placeholder["vaccine_id"],),
            )
            con.execute(
                "INSERT INTO audit_logs(user_name,action,details,created_at) VALUES(?,?,?,?)",
                ("system", "Vaccine placeholder deactivated",
                 "Deactivated the invalid vaccine name '1'; existing patient records were preserved.", now),
            )

        con.execute(
            "INSERT INTO settings(key,value,updated_at) VALUES(?,?,?)",
            (schedule_key, f"IAP 2020-21 imported; {added} entries added", now),
        )
        con.execute(
            "INSERT INTO audit_logs(user_name,action,details,created_at) VALUES(?,?,?,?)",
            ("system", "Vaccine schedule imported",
             f"Source: user-provided IAP 2020-21 image; {added} entries added; existing matching entries not overwritten.", now),
        )

    # Demo-only records: clearly seed only on empty database.
    if con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        import hashlib
        def ph(password: str) -> str:
            return hashlib.sha256(password.encode("utf-8")).hexdigest()
        con.execute("INSERT INTO users(username,password_hash,role,active,created_at) VALUES(?,?,?,?,?)",
                    ("admin", ph("admin123"), "admin", 1, now))
        con.execute("INSERT INTO users(username,password_hash,role,active,created_at) VALUES(?,?,?,?,?)",
                    ("reception", ph("reception123"), "reception", 1, now))

    if con.execute("SELECT COUNT(*) FROM medicines").fetchone()[0] == 0:
        demo = [
            ("Calpol 250 Syrup 60 mL", 9500, 20),
            ("Cetirizine Syrup 60 mL", 7200, 15),
            ("Saline Nasal Drops 10 mL", 4800, 25),
            ("Vitamin D Drops", 12000, 10),
        ]
        con.executemany(
            "INSERT INTO medicines(medicine_name,selling_price_cents,available_quantity,active_status,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?)",
            [(name, price, qty, 1, now, now) for name, price, qty in demo],
        )

    con.execute("INSERT OR IGNORE INTO migrations(version,applied_at) VALUES(1,?)", (now,))
    con.execute("INSERT OR IGNORE INTO migrations(version,applied_at) VALUES(2,?)", (now,))
    con.commit()
    return con


def next_sequence(con: sqlite3.Connection, table: str, prefix: str, column: str) -> str:
    """Generate a sequential identifier after inspecting the highest existing numeric suffix."""
    row = con.execute(f"SELECT {column} FROM {table} ORDER BY {column} DESC LIMIT 1").fetchone()
    num = 1
    if row:
        try:
            num = int(str(row[0]).rsplit("-", 1)[-1]) + 1
        except (ValueError, IndexError):
            num = 1
    return f"{prefix}-{num:06d}"


def audit(con: sqlite3.Connection, user: str, action: str, details: str = "") -> None:
    con.execute(
        "INSERT INTO audit_logs(user_name,action,details,created_at) VALUES(?,?,?,?)",
        (user, action, details, datetime.now().isoformat(timespec="seconds")),
    )

