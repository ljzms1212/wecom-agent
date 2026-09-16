"""Resolve one Windows account directory for both key scanning and local queries."""

import os
from pathlib import Path
import sys
import winreg


def data_dir():
    """Honor an explicit account; otherwise inspect the current user's configured root."""
    explicit = os.environ.get("WECOM_DATA_DIR")
    if explicit:
        path = Path(explicit).expanduser()
        if not (path / "message.db").is_file():
            raise SystemExit("WECOM_DATA_DIR must point to an account Data directory containing message.db.")
        return str(path.resolve())

    root = Path.home() / "Documents" / "WXWork"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Tencent\WXWork") as key:
            configured, _ = winreg.QueryValueEx(key, "DataLocationPath")
        if isinstance(configured, str) and configured:
            root = Path(os.path.expandvars(configured))
    except OSError:
        pass  # Older installations may only use the default Documents directory.

    # Only live account Data directories qualify; never select a backup or the largest account.
    matches = sorted(p for p in root.glob("*/Data/message.db") if p.is_file())
    if not matches:
        raise SystemExit(f"NO_MESSAGE_DB: {root}; set WECOM_DATA_DIR to your account Data directory.")
    if len(matches) > 1:
        choices = "\n".join(str(p.parent) for p in matches)
        raise SystemExit("Multiple accounts found. Set WECOM_DATA_DIR to the intended account:\n" + choices)
    return str(matches[0].parent.resolve())


if __name__ == "__main__":
    try:
        print(os.path.join(data_dir(), "message.db"))
    except SystemExit as exc:
        # stdout avoids nested NativeCommandError wrappers in Windows PowerShell 5.1.
        print(str(exc))
        sys.exit(1)
