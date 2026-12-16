from __future__ import annotations

import hashlib
import sqlite3
from calendar import monthrange
from datetime import date, datetime, timedelta
from decimal import Decimal

REPORTED_VACCINATION_STATUS = "Reported elsewhere (date unknown)"


def password_hash(password: str) -> str:
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


def authenticate(con: sqlite3.Connection, username: str, password: str) -> sqlite3.Row | None:
    return con.execute(
        "SELECT * FROM users WHERE username=? AND password_hash=? AND active=1",
        (username, password_hash(password)),
    ).fetchone()


def pediatric_age(dob_text: str, at: date | None = None) -> str:
    if not dob_text:
        return ""
    dob = date.fromisoformat(dob_text)
    today = at or date.today()
    if dob > today:
        return ""
    days = (today - dob).days
    if days < 31:
        return f"{days} {'Day' if days == 1 else 'Days'}"
    months = (today.year - dob.year) * 12 + today.month - dob.month
    if today.day < dob.day:
        months -= 1
    if months < 24:
        return f"{months} {'Month' if months == 1 else 'Months'}"
    years = months // 12
    remaining = months % 12
    if remaining:
        return f"{years} {'Year' if years == 1 else 'Years'} {remaining} {'Month' if remaining == 1 else 'Months'}"
    return f"{years} {'Year' if years == 1 else 'Years'}"


def money(cents: int) -> str:
    return f"\u20b9{cents / 100:,.2f}"


def normalize_indian_mobile(value: str) -> str:
    digits = "".join(ch for ch in value if ch.isdigit())
    if len(digits) == 10:
        return "+91" + digits
    if len(digits) == 12 and digits.startswith("91"):
        return "+" + digits
    return "+" + digits if digits else ""


def recommended_vaccine_date(dob: date, age: int, unit: str) -> date:
    if age < 0:
        raise ValueError("Recommended age cannot be negative.")
    if unit == "Days":
        return dob + timedelta(days=age)
    if unit == "Weeks":
        return dob + timedelta(weeks=age)
    months = age * (12 if unit == "Years" else 1)
    if unit not in ("Months", "Years"):
        raise ValueError(f"Unsupported vaccine age unit: {unit}")
    total_months = dob.year * 12 + dob.month - 1 + months
    year, month_index = divmod(total_months, 12)
    month = month_index + 1
    day = min(dob.day, monthrange(year, month)[1])
    return date(year, month, day)


def vaccination_due_status(
    due_date: date,
    as_of: date | None = None,
    due_end: date | None = None,
    registration_date: date | None = None,
) -> str:
    today = as_of or date.today()
    if due_end is not None and due_end < due_date:
        raise ValueError("Vaccine window end cannot be before its start.")
    if registration_date is not None and (due_end or due_date) < registration_date:
        return "Past"
    if today < due_date:
        return "Upcoming"
    if due_end is not None and today <= due_end:
        return "Due"
    if due_date < today:
        return "Overdue"
    return "Due"


def format_vaccine_window(start: str | None, end: str | None = None) -> str:
    if not start:
        return "-"
    start_date = date.fromisoformat(start).strftime("%d-%m-%Y")
    if end and end != start:
        end_date = date.fromisoformat(end).strftime("%d-%m-%Y")
        return f"{start_date} to {end_date}"
    return start_date


def format_vaccine_age(age: int | None, age_max: int | None, unit: str | None) -> str:
    if age is None or unit is None:
        return "-"
    if age == 0 and unit == "Days":
        return "Birth"
    age_unit = unit.lower()
    if age == 1 and age_max is None and age_unit.endswith("s"):
        age_unit = age_unit[:-1]
    age_range = f"{age}-{age_max}" if age_max is not None else str(age)
    return f"{age_range} {age_unit}"


def vaccination_record_status(location: str, actual_date: str | None) -> str:
    if location == "Elsewhere" and actual_date is None:
        return REPORTED_VACCINATION_STATUS
    if actual_date is None:
        raise ValueError("An in-clinic vaccination requires an administration date.")
    return "Completed"
