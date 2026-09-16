"""Cache per-account database keys with current-user Windows DPAPI protection."""

import ctypes
from ctypes import wintypes
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from decrypt.windows.wecom_paths import data_dir
from decrypt.wxwork_crypto import PAGE_SZ, verify_key


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi(data, protect):
    """Use the Windows user's credentials, without machine scope or UI prompts."""
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    fn = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    fn.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.POINTER(_Blob),
                   ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    fn.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(data)
    source = _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    result = _Blob()
    if not fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        kernel.LocalFree(result.data)


def cache_path(account_dir):
    """Bind the cache to the canonical account directory, outside the repository."""
    identity = os.path.normcase(os.path.realpath(account_dir))
    name = hashlib.sha256(identity.encode("utf-8")).hexdigest() + ".dpapi"
    return Path(os.environ["LOCALAPPDATA"]) / "wecom-agent" / "keys" / name


def _read_page(account_dir):
    # Reading only page 1 avoids decrypting/copying a large database just to check a key.
    with open(Path(account_dir) / "message.db", "rb") as source:
        page = source.read(PAGE_SZ)
    if len(page) != PAGE_SZ:
        raise SystemExit("message.db is too short to validate its key.")
    return page


def _save(path, key):
    encrypted = _dpapi(key, protect=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Replace atomically so interrupted writes cannot truncate an existing valid cache.
    fd, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(encrypted)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _scan(account_dir, page):
    env = dict(os.environ, WECOM_DATA_DIR=str(account_dir), PYTHONUTF8="1")
    script = Path(__file__).with_name("find_key.ps1")
    # Scanner output contains a secret: capture it privately and never echo raw diagnostics.
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
            capture_output=True, encoding="utf-8", errors="replace", env=env,
            timeout=600, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        raise SystemExit("Key scan timed out; no cache was updated.") from None
    if result.returncode == 0:
        for candidate in re.findall(r"(?m)^KEY=([0-9a-fA-F]{32})\s*$", result.stdout):
            key = bytes.fromhex(candidate)
            if verify_key(key, page):
                return key
    # Keep useful failure categories without leaking captured keys or arbitrary process output.
    reason = "No matching key; check the selected account, login state and process permissions."
    if "NO_WXWORK_PROCESS" in result.stdout:
        reason = "Enterprise WeChat is not running. Start it and sign in."
    raise SystemExit(reason)


def get_key():
    """Validate cached keys on every call; scan only when absent, unreadable or stale."""
    account = data_dir()
    page = _read_page(account)
    path = cache_path(account)
    try:
        key = _dpapi(path.read_bytes(), protect=False)
    except OSError:
        key = None
    if key is not None and verify_key(key, page):
        print("[key] Cache validated; memory scan skipped.", file=sys.stderr)
        return key
    print("[key] Cache missing or invalid; scanning process memory...", file=sys.stderr, flush=True)
    key = _scan(account, page)
    # Recheck the current database in case the account database changed during the scan.
    if not verify_key(key, _read_page(account)):
        raise SystemExit("Database changed during key scanning; retry without using the old key.")
    _save(path, key)
    print("[key] Valid key saved with current-user DPAPI protection.", file=sys.stderr)
    return key
