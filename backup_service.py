"""Safe SQLite backups: daily automatic copies, kept to a fixed number.

Backups use SQLite's online backup API, so a copy taken while the clinic app
is saving a bill is still consistent. The preferred folder is inside Google
Drive for desktop (``G:\\My Drive``), which uploads it automatically; when that
folder is unavailable the backup is written next to the app instead, so
backups never stop silently.
"""
from __future__ import annotations

import sqlite3
from datetime import date, datetime
from pathlib import Path

from database import DATA_DIR, DB_PATH, connect

BACKUP_KEEP = 30
BACKUP_PREFIX = "ClinicBackup_"
BACKUP_FOLDER_NAME = "DeepaClinic Backups"
LOCAL_BACKUP_DIR = DATA_DIR / "Backups"


def google_drive_roots() -> list[Path]:
    """Usual "My Drive" locations created by Google Drive for desktop."""
    roots = [Path(f"{letter}:/My Drive") for letter in "GHIJKLMNOPQRSTUVWXYZ"]
    home = Path.home()
    roots += [home / "My Drive", home / "Google Drive" / "My Drive", home / "Google Drive"]
    return roots


def default_backup_dir() -> Path:
    for root in google_drive_roots():
        if root.is_dir():
            return root / BACKUP_FOLDER_NAME
    return LOCAL_BACKUP_DIR


def is_google_drive_path(path: str | Path) -> bool:
    text = str(path).replace("\\", "/").lower()
    return "/my drive" in text or "/google drive" in text


def _setting(con: sqlite3.Connection, key: str) -> str:
    row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row[0] if row and row[0] is not None else ""


def _set_setting(con: sqlite3.Connection, key: str, value: str) -> None:
    con.execute(
        "INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, value, datetime.now().isoformat(timespec="seconds")),
    )


def _read_settings(db_path: str | Path, *keys: str) -> list[str]:
    """Read settings without ever creating a database file; blanks if unavailable."""
    try:
        con = sqlite3.connect(f"{Path(db_path).resolve().as_uri()}?mode=rw", uri=True)
    except sqlite3.Error:
        return ["" for _ in keys]
    try:
        return [_setting(con, key) for key in keys]
    except sqlite3.Error:
        return ["" for _ in keys]
    finally:
        con.close()


def configured_backup_dir(db_path: str | Path = DB_PATH) -> Path:
    folder, = _read_settings(db_path, "backup_folder")
    return Path(folder) if folder else default_backup_dir()


def set_backup_dir(folder: str | Path, db_path: str | Path = DB_PATH) -> None:
    con = connect(db_path)
    try:
        _set_setting(con, "backup_folder", str(folder))
        con.commit()
    finally:
        con.close()


def last_backup(db_path: str | Path = DB_PATH) -> tuple[str, str]:
    """(ISO time, path) of the last successful backup, or empty strings."""
    last_at, last_path = _read_settings(db_path, "last_backup_at", "last_backup_path")
    return last_at, last_path


def _check_database(path: Path) -> None:
    con = sqlite3.connect(str(path))
    try:
        result = con.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise sqlite3.DatabaseError(f"integrity check failed: {result}")
        tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        missing = {"patients", "settings", "users"} - tables
        if missing:
            raise sqlite3.DatabaseError("not a clinic database (missing " + ", ".join(sorted(missing)) + ")")
    finally:
        con.close()


def backup_database(target_dir: str | Path, db_path: str | Path = DB_PATH, label: str = "") -> Path:
    """Write a verified copy of the database into ``target_dir`` and return its path."""
    target_dir = Path(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    name = f"{BACKUP_PREFIX}{stamp}{'_' + label if label else ''}.db"
    final = target_dir / name
    counter = 1
    while final.exists():
        final = target_dir / f"{BACKUP_PREFIX}{stamp}_{counter}{'_' + label if label else ''}.db"
        counter += 1
    partial = final.with_suffix(".partial")
    source = sqlite3.connect(str(db_path))
    try:
        destination = sqlite3.connect(str(partial))
        try:
            source.backup(destination)
            # A self-contained file: no -wal/-shm companions needed to read it.
            destination.execute("PRAGMA journal_mode = DELETE")
        finally:
            destination.close()
    finally:
        source.close()
    try:
        _check_database(partial)
        partial.replace(final)
    except Exception:
        partial.unlink(missing_ok=True)
        raise
    return final


def prune_backups(target_dir: str | Path, keep: int = BACKUP_KEEP) -> list[Path]:
    """Delete all but the newest ``keep`` regular backups; return what was removed."""
    target_dir = Path(target_dir)
    if not target_dir.is_dir():
        return []
    backups = sorted(
        (path for path in target_dir.glob(f"{BACKUP_PREFIX}*.db") if "_pre_restore" not in path.stem),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    removed = []
    for path in backups[keep:]:
        try:
            path.unlink()
            removed.append(path)
        except OSError:
            pass
    return removed


def record_backup(path: Path, db_path: str | Path = DB_PATH) -> None:
    con = connect(db_path)
    try:
        _set_setting(con, "last_backup_at", datetime.now().isoformat(timespec="seconds"))
        _set_setting(con, "last_backup_path", str(path))
        con.commit()
    finally:
        con.close()


def make_backup(db_path: str | Path = DB_PATH, label: str = "") -> tuple[Path, str]:
    """Back up to the configured folder, falling back to the local folder.

    Returns ``(backup path, warning)``; ``warning`` is empty when the configured
    folder was used.
    """
    preferred = configured_backup_dir(db_path)
    warning = ""
    try:
        path = backup_database(preferred, db_path, label)
        folder = preferred
    except (OSError, sqlite3.Error) as exc:
        if Path(preferred) == LOCAL_BACKUP_DIR:
            raise
        warning = (
            f"The backup folder {preferred} is not available ({exc}). "
            f"The backup was saved on this computer instead: {LOCAL_BACKUP_DIR}. "
            "If it is a Google Drive folder, make sure Google Drive for desktop is running and signed in."
        )
        path = backup_database(LOCAL_BACKUP_DIR, db_path, label)
        folder = LOCAL_BACKUP_DIR
    prune_backups(folder)
    record_backup(path, db_path)
    return path, warning


def run_daily_backup(db_path: str | Path = DB_PATH, today: date | None = None) -> tuple[Path | None, str]:
    """Back up once per day. Returns ``(path or None if already done today, warning)``."""
    today = today or date.today()
    last_at, _ = last_backup(db_path)
    if last_at[:10] == today.isoformat():
        return None, ""
    return make_backup(db_path)


def restore_database(backup_path: str | Path, db_path: str | Path = DB_PATH) -> Path:
    """Replace the live database contents with a backup; returns the safety copy.

    A safety copy of the current data is taken first. The restore goes through
    SQLite's backup API, so the live database's WAL files stay consistent.
    """
    backup_path = Path(backup_path)
    _check_database(backup_path)
    safety_dir = configured_backup_dir(db_path)
    try:
        safety = backup_database(safety_dir, db_path, "pre_restore")
    except (OSError, sqlite3.Error):
        safety = backup_database(LOCAL_BACKUP_DIR, db_path, "pre_restore")
    source = sqlite3.connect(str(backup_path))
    try:
        destination = sqlite3.connect(str(db_path))
        try:
            source.backup(destination)
        finally:
            destination.close()
    finally:
        source.close()
    return safety
