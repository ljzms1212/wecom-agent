"""Exercise encrypted caching with synthetic database pages, never a real account."""

import contextlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


@unittest.skipUnless(os.name == "nt", "Windows DPAPI")
class WindowsKeyCacheTests(unittest.TestCase):
    def setUp(self):
        from decrypt.windows import key_cache
        from decrypt import wxwork_crypto

        self.cache = key_cache
        self.crypto = wxwork_crypto
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.account = self.root / "account" / "Data"
        self.account.mkdir(parents=True)
        self.key = bytes(range(16))
        self.write_page(self.key)
        env = patch.dict(os.environ, {"WECOM_DATA_DIR": str(self.account), "LOCALAPPDATA": str(self.root)})
        env.start()
        self.addCleanup(env.stop)

    def write_page(self, key):
        page = bytearray(self.crypto.PAGE_SZ)
        page[:16] = self.crypto.SQLITE_HDR
        page[16:24] = bytes.fromhex("1000020200402020")
        page[100] = 0x0D
        (self.account / "message.db").write_bytes(self.crypto._encrypt_page1(key, page))

    def test_first_scan_then_reuse_encrypted_cache(self):
        with patch.object(self.cache, "_scan", return_value=self.key) as scan:
            self.assertEqual(self.cache.get_key(), self.key)
            self.assertEqual(self.cache.get_key(), self.key)
            scan.assert_called_once()
        encrypted = self.cache.cache_path(self.account).read_bytes()
        self.assertNotIn(self.key, encrypted)
        self.assertNotIn(self.key.hex().encode(), encrypted)
        self.assertEqual(self.cache._dpapi(encrypted, protect=False), self.key)

    def test_stale_key_is_refreshed(self):
        path = self.cache.cache_path(self.account)
        self.cache._save(path, self.key)
        new_key = bytes(range(16, 32))
        self.write_page(new_key)
        with patch.object(self.cache, "_scan", return_value=new_key) as scan:
            self.assertEqual(self.cache.get_key(), new_key)
            scan.assert_called_once()
        self.assertEqual(self.cache._dpapi(path.read_bytes(), protect=False), new_key)

    def test_corrupt_cache_is_refreshed(self):
        path = self.cache.cache_path(self.account)
        path.parent.mkdir(parents=True)
        path.write_bytes(b"invalid DPAPI data")
        with patch.object(self.cache, "_scan", return_value=self.key) as scan:
            self.assertEqual(self.cache.get_key(), self.key)
            scan.assert_called_once()

    def test_accounts_use_different_cache_files(self):
        self.assertNotEqual(self.cache.cache_path(self.account), self.cache.cache_path(self.root / "other"))

    def test_invalid_scan_result_is_not_saved(self):
        with patch.object(self.cache, "_scan", return_value=b"wrong key"):
            with self.assertRaises(SystemExit):
                self.cache.get_key()
        self.assertFalse(self.cache.cache_path(self.account).exists())

    def test_missing_database_does_not_trigger_scan(self):
        (self.account / "message.db").unlink()
        with patch.object(self.cache, "_scan") as scan:
            with self.assertRaises(SystemExit):
                self.cache.get_key()
            scan.assert_not_called()

    def test_scanner_output_is_captured_and_validated(self):
        output = "FOUND_KEYS:\nKEY=" + self.key.hex() + "\n"
        result = subprocess.CompletedProcess([], 0, output, "")
        with patch.object(self.cache.subprocess, "run", return_value=result) as run:
            key = self.cache._scan(self.account, self.cache._read_page(self.account))
        self.assertEqual(key, self.key)
        self.assertNotIn(self.key.hex(), repr(run.call_args.args))
        self.assertTrue(run.call_args.kwargs["capture_output"])
        self.assertEqual(run.call_args.kwargs["env"]["WECOM_DATA_DIR"], str(self.account))

    def test_failed_scan_does_not_echo_captured_secret(self):
        result = subprocess.CompletedProcess([], 1, "KEY=" + self.key.hex(), self.key.hex())
        with patch.object(self.cache.subprocess, "run", return_value=result):
            with self.assertRaises(SystemExit) as error:
                self.cache._scan(self.account, self.cache._read_page(self.account))
        self.assertNotIn(self.key.hex(), str(error.exception))

    def test_status_does_not_print_key(self):
        output = io.StringIO()
        with patch.object(self.cache, "_scan", return_value=self.key), contextlib.redirect_stderr(output):
            self.cache.get_key()
            self.cache.get_key()
        self.assertNotIn(self.key.hex(), output.getvalue())

    def test_mcp_uses_same_cache(self):
        import server

        self.cache._save(self.cache.cache_path(self.account), self.key)
        with patch.object(self.cache, "_scan") as scan:
            self.assertEqual(server._win_key(), self.key)
            scan.assert_not_called()

    def test_cli_resolves_cache_without_key_argument(self):
        from decrypt.windows import wecom_win

        self.cache._save(self.cache.cache_path(self.account), self.key)
        with patch.object(wecom_win.sys, "argv", ["wecom_win", "stats"]), patch.dict(
            wecom_win.CMDS, {"stats": lambda key, args: self.assertEqual((key, args), (self.key, []))}
        ), patch.object(self.cache, "_scan") as scan:
            wecom_win.main()
            scan.assert_not_called()
