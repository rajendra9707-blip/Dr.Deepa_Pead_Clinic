from __future__ import annotations

import ctypes
import json
import os
from ctypes import wintypes
from pathlib import Path


class RememberedCredentialsError(Exception):
    pass


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_byte)),
    ]


def _credential_path() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        raise RememberedCredentialsError("Windows local application data directory is unavailable.")
    return Path(local_app_data) / "BabiesAndChildrensClinic" / "remembered-login.bin"


def _protect(data: bytes, decrypt: bool = False) -> bytes:
    if os.name != "nt":
        raise RememberedCredentialsError("Remembered sign-in is supported only on Windows.")

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    input_buffer = ctypes.create_string_buffer(data, len(data))
    input_blob = _DataBlob(
        len(data),
        ctypes.cast(input_buffer, ctypes.POINTER(ctypes.c_byte)),
    )
    output_blob = _DataBlob()
    description = ctypes.c_wchar_p()

    if decrypt:
        function = crypt32.CryptUnprotectData
        function.argtypes = [
            ctypes.POINTER(_DataBlob),
            ctypes.POINTER(ctypes.c_wchar_p),
            ctypes.POINTER(_DataBlob),
            wintypes.LPVOID,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(_DataBlob),
        ]
        function.restype = wintypes.BOOL
        succeeded = function(
            ctypes.byref(input_blob),
            ctypes.byref(description),
            None,
            None,
            None,
            0x1,
            ctypes.byref(output_blob),
        )
    else:
        function = crypt32.CryptProtectData
        function.argtypes = [
            ctypes.POINTER(_DataBlob),
            wintypes.LPCWSTR,
            ctypes.POINTER(_DataBlob),
            wintypes.LPVOID,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(_DataBlob),
        ]
        function.restype = wintypes.BOOL
        succeeded = function(
            ctypes.byref(input_blob),
            "Babies and Children's Clinic sign-in",
            None,
            None,
            None,
            0x1,
            ctypes.byref(output_blob),
        )

    if not succeeded:
        error = ctypes.WinError(ctypes.get_last_error())
        raise RememberedCredentialsError(f"Windows credential protection failed: {error}") from error

    try:
        return ctypes.string_at(output_blob.pbData, output_blob.cbData)
    finally:
        kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
        kernel32.LocalFree.restype = wintypes.HLOCAL
        kernel32.LocalFree(ctypes.cast(output_blob.pbData, wintypes.HLOCAL))
        if description:
            kernel32.LocalFree(ctypes.cast(description, wintypes.HLOCAL))


def save_remembered_credentials(username: str, password: str) -> None:
    try:
        path = _credential_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {"username": username, "password": password},
            ensure_ascii=False,
        ).encode("utf-8")
        encrypted = _protect(payload)
        temporary_path = path.with_suffix(".tmp")
        temporary_path.write_bytes(encrypted)
        os.replace(temporary_path, path)
    except OSError as exc:
        raise RememberedCredentialsError(f"Could not save the remembered sign-in: {exc}") from exc


def load_remembered_credentials() -> tuple[str, str] | None:
    try:
        path = _credential_path()
        if not path.exists():
            return None
        payload = _protect(path.read_bytes(), decrypt=True)
        credentials = json.loads(payload.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RememberedCredentialsError(f"Could not read the saved sign-in: {exc}") from exc
    username = credentials.get("username")
    password = credentials.get("password")
    if not isinstance(username, str) or not username or not isinstance(password, str) or not password:
        raise RememberedCredentialsError("The saved sign-in data is invalid.")
    return username, password


def clear_remembered_credentials() -> None:
    path = _credential_path()
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        raise RememberedCredentialsError(f"Could not clear the saved sign-in: {exc}") from exc
