"""My Drive: granting delete access rewrites only the Drive remote's scope (the sign-in itself is not run)."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from watchweb.mydrive import REMOTE, MyDrive


class DeleteAccess(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.d = MyDrive(root, root / "data", root / "logs")
        self.d.conf.parent.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, text):
        self.d.conf.write_text(text, encoding="utf-8")

    def test_read_only_sign_in_cannot_delete(self):
        self.write(f"[{REMOTE}]\ntype = drive\nscope = drive.readonly\ntoken = {{}}\n")
        self.assertTrue(self.d.connected())
        self.assertFalse(self.d.can_delete())

    def test_allow_delete_changes_only_this_remote(self):
        self.write(f"[other]\ntype = drive\nscope = drive.readonly\n\n"
                   f"[{REMOTE}]\ntype = drive\nscope = drive.readonly\nclient_id = x\ntoken = {{}}\n\n"
                   "[last]\nscope = drive.readonly\n")
        with mock.patch.object(MyDrive, "reconnect", return_value={"connecting": True}) as rc:
            self.d.allow_delete()
        rc.assert_called_once()
        text = self.d.conf.read_text(encoding="utf-8")
        self.assertTrue(self.d.can_delete())
        self.assertEqual(text.count("scope = drive.readonly"), 2)       # the other remotes are untouched
        self.assertIn("client_id = x", text)

    def test_delete_refuses_without_access(self):
        self.write(f"[{REMOTE}]\ntype = drive\nscope = drive.readonly\ntoken = {{}}\n")
        self.d._ids = {"abcdefghijkl": "Film (2026).mkv"}
        with self.assertRaises(Exception) as e:
            self.d.delete("abcdefghijkl", permanent=True)
        self.assertEqual(getattr(e.exception, "code", None), "drive_readonly")


if __name__ == "__main__":
    unittest.main()
