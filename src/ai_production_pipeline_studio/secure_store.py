from __future__ import annotations

import base64
import ctypes
import json
import os
import secrets
import tempfile
from pathlib import Path
from typing import ClassVar


def protect_text(value: str) -> str:
    """Encrypt text for the current Windows user and return it as base64."""
    return base64.b64encode(_dpapi_transform(value.encode("utf-8"), protect=True)).decode("ascii")


def unprotect_text(value: str) -> str:
    """Reverse protect_text; raises OSError or ValueError for unreadable data."""
    return _dpapi_transform(base64.b64decode(value, validate=True), protect=False).decode("utf-8")


class CredentialStore:
    """Persist local credentials encrypted with the current Windows user DPAPI."""

    _description: ClassVar[str] = "AI Production Pipeline Studio credentials"

    def __init__(self, path: Path) -> None:
        if os.name != "nt":
            raise OSError("CredentialStore requires Windows DPAPI.")
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def get_secret(self, name: str) -> str | None:
        values = self._read()
        return values.get(name)

    def set_secret(self, name: str, value: str) -> None:
        if not name or not value:
            raise ValueError("Credential name and value must be non-empty.")
        values = self._read()
        values[name] = value
        serialized = json.dumps(values, ensure_ascii=True).encode("utf-8")
        self._write_encrypted(serialized)

    def get_or_create_secret(self, name: str) -> str:
        existing = self.get_secret(name)
        if existing:
            return existing
        value = secrets.token_urlsafe(32)
        self.set_secret(name, value)
        return value

    def _read(self) -> dict[str, str]:
        if not self.path.exists():
            return {}
        try:
            decrypted = _dpapi_transform(self.path.read_bytes(), protect=False)
            payload = json.loads(decrypted)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OSError(f"Could not read encrypted credentials at {self.path}: {exc}") from exc
        if not isinstance(payload, dict) or any(
            not isinstance(name, str) or not isinstance(value, str)
            for name, value in payload.items()
        ):
            raise ValueError("Encrypted credential store has an invalid data format.")
        return payload

    def _write_encrypted(self, plaintext: bytes) -> None:
        encrypted = _dpapi_transform(plaintext, protect=True)
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=self.path.parent,
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                delete=False,
            ) as temporary_file:
                temporary_path = Path(temporary_file.name)
                temporary_file.write(encrypted)
            os.replace(temporary_path, self.path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.c_uint32),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def _dpapi_transform(data: bytes, *, protect: bool) -> bytes:
    if os.name != "nt":
        raise OSError("Windows DPAPI is not available on this platform.")
    if not data:
        raise ValueError("DPAPI input cannot be empty.")
    source_buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source_blob = _DataBlob(
        len(data),
        ctypes.cast(source_buffer, ctypes.POINTER(ctypes.c_ubyte)),
    )
    destination_blob = _DataBlob()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    flags = 0x1
    if protect:
        crypt32.CryptProtectData.argtypes = [
            ctypes.POINTER(_DataBlob),
            ctypes.c_wchar_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(_DataBlob),
        ]
        crypt32.CryptProtectData.restype = ctypes.c_int
        succeeded = crypt32.CryptProtectData(
            ctypes.byref(source_blob),
            CredentialStore._description,
            None,
            None,
            None,
            flags,
            ctypes.byref(destination_blob),
        )
    else:
        crypt32.CryptUnprotectData.argtypes = [
            ctypes.POINTER(_DataBlob),
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(_DataBlob),
        ]
        crypt32.CryptUnprotectData.restype = ctypes.c_int
        succeeded = crypt32.CryptUnprotectData(
            ctypes.byref(source_blob),
            None,
            None,
            None,
            None,
            flags,
            ctypes.byref(destination_blob),
        )
    if not succeeded:
        error = ctypes.get_last_error()
        raise OSError(error, "Windows DPAPI credential operation failed.")
    try:
        return ctypes.string_at(destination_blob.pbData, destination_blob.cbData)
    finally:
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        kernel32.LocalFree(ctypes.cast(destination_blob.pbData, ctypes.c_void_p))
