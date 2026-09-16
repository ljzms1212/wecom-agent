"""Check account selection without opening real databases or scanning process memory."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


@unittest.skipUnless(os.name == "nt", "Windows registry path resolution")
class WindowsPathsTests(unittest.TestCase):
    def setUp(self):
        from decrypt.windows import wecom_paths

        self.paths = wecom_paths
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        env = patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("WECOM_DATA_DIR", None)

    def account(self, name):
        data = self.root / name / "Data"
        data.mkdir(parents=True)
        (data / "message.db").touch()
        return data.resolve()

    def configured(self):
        return patch.object(self.paths.winreg, "QueryValueEx", return_value=(str(self.root), 1))

    def test_explicit_account_wins_over_registry(self):
        data = self.account("chosen")
        os.environ["WECOM_DATA_DIR"] = str(data)
        with patch.object(self.paths.winreg, "OpenKey") as registry:
            self.assertEqual(self.paths.data_dir(), str(data))
            registry.assert_not_called()

    def test_invalid_explicit_account_does_not_fall_back(self):
        self.account("other")
        os.environ["WECOM_DATA_DIR"] = str(self.root / "missing")
        with self.assertRaisesRegex(SystemExit, "WECOM_DATA_DIR"):
            self.paths.data_dir()

    def test_custom_root_excludes_backup_databases(self):
        data = self.account("chosen")
        self.account("chosen/Backup/snapshot")
        with patch.object(self.paths.winreg, "OpenKey"), self.configured():
            self.assertEqual(self.paths.data_dir(), str(data))

    def test_multiple_accounts_require_selection(self):
        self.account("first")
        self.account("second")
        with patch.object(self.paths.winreg, "OpenKey"), self.configured():
            with self.assertRaisesRegex(SystemExit, "Multiple accounts"):
                self.paths.data_dir()

    def test_default_documents_when_registry_missing(self):
        data = self.account("Documents/WXWork/chosen")
        with patch.object(self.paths.winreg, "OpenKey", side_effect=FileNotFoundError), patch.object(
            self.paths.Path, "home", return_value=self.root
        ):
            self.assertEqual(self.paths.data_dir(), str(data))
