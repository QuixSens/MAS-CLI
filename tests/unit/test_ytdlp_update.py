"""watchtracker.ytdlp: the self-updating YouTube extractor. No network: GitHub is replaced by fakes."""

import hashlib
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from watchtracker import ytdlp
from watchtracker.paths import Paths


class Fake:
    """GitHub as the updater sees it: a latest tag, a checksum list and release files."""

    def __init__(self):
        self.latest = "2026.12.12"
        self.files = {}                      # version -> bytes
        self.wrong_sum = False
        self.offline = False

    def publish(self, version):
        self.latest = version
        self.files[version] = f"yt-dlp {version}".encode()

    def latest_version(self):
        if self.offline:
            raise OSError("no network")
        return self.latest

    def expected_sha256(self, version, asset=ytdlp.ASSET):
        data = b"tampered" if self.wrong_sum else self.files[version]
        return hashlib.sha256(data).hexdigest()

    def download(self, url, dest):
        version = url.split("/download/")[1].split("/")[0]
        dest.write_bytes(self.files[version])
        return hashlib.sha256(self.files[version]).hexdigest()


class Updater(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.paths = Paths(root=root, data=root / "data")
        self.gh = Fake()
        self.gh.publish("2026.12.12")
        for name, fn in (("latest_version", self.gh.latest_version), ("expected_sha256", self.gh.expected_sha256),
                         ("_download", self.gh.download), ("_runs", lambda p, v: True),
                         ("ensure_js_runtime", lambda p: True)):
            patcher = mock.patch.object(ytdlp, name, fn)
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def version(self):
        return ytdlp.program(self.paths)[1]

    def test_nothing_installed_uses_the_pinned_copy(self):
        self.assertEqual(self.version(), "pinned")

    def test_install_then_keep_the_previous_for_rollback(self):
        self.assertEqual(ytdlp.check(self.paths), "installed")
        self.assertEqual(self.version(), "2026.12.12")
        self.gh.publish("2026.12.20")
        self.assertEqual(ytdlp.check(self.paths), "installed")
        st = ytdlp.load_state(self.paths)
        self.assertEqual((st["current"]["version"], st["previous"]["version"]), ("2026.12.20", "2026.12.12"))
        self.assertTrue((ytdlp.home(self.paths) / "2026.12.12" / ytdlp.ASSET).is_file())   # kept, not overwritten
        self.assertEqual(ytdlp.check(self.paths), "current")

    def test_only_two_versions_stay(self):
        for v in ("2026.12.12", "2026.12.20", "2026.12.28"):
            self.gh.publish(v)
            ytdlp.check(self.paths)
        kept = sorted(d.name for d in ytdlp.home(self.paths).iterdir() if d.is_dir() and d.name[0].isdigit())
        self.assertEqual(kept, ["2026.12.20", "2026.12.28"])

    def test_checksum_mismatch_is_not_installed(self):
        self.gh.wrong_sum = True
        self.assertEqual(ytdlp.check(self.paths), "checksum")
        self.assertEqual(self.version(), "pinned")
        self.assertFalse((ytdlp.home(self.paths) / "2026.12.12").exists())

    def test_a_download_that_does_not_run_is_not_installed(self):
        with mock.patch.object(ytdlp, "_runs", lambda p, v: False):
            self.assertEqual(ytdlp.check(self.paths), "broken")
        self.assertEqual(self.version(), "pinned")

    def test_daily_timing_and_offline_retry_within_the_hour(self):
        self.assertTrue(ytdlp.due(self.paths))
        ytdlp.check(self.paths)
        self.assertFalse(ytdlp.due(self.paths))
        self.assertTrue(ytdlp.due(self.paths, now=time.time() + ytdlp.CHECK_EVERY_S + 1))
        self.gh.offline = True
        st = ytdlp.load_state(self.paths)
        st["checked_at"] = 0
        ytdlp._save_state(self.paths, st)
        self.assertEqual(ytdlp.check(self.paths), "offline")
        self.assertFalse(ytdlp.due(self.paths))
        self.assertTrue(ytdlp.due(self.paths, now=time.time() + ytdlp.RETRY_OFFLINE_S + 1))

    def test_a_version_that_keeps_failing_is_rolled_back(self):
        ytdlp.check(self.paths)
        ytdlp.report_success(self.paths, "2026.12.12")
        self.gh.publish("2026.12.20")
        ytdlp.check(self.paths)
        with mock.patch.object(ytdlp.threading, "Thread"):           # no background check in the test
            ytdlp.report_failure(self.paths, "2026.12.20", "resolve")
            self.assertEqual(self.version(), "2026.12.20")             # one failure: could be the video
            self.assertEqual(ytdlp.report_failure(self.paths, "2026.12.20", "resolve"), "rolled_back")
        self.assertEqual(self.version(), "2026.12.12")
        self.assertIn("2026.12.20", ytdlp.load_state(self.paths)["bad"])
        self.assertEqual(ytdlp.check(self.paths), "current")           # the bad one is not taken again
        self.gh.publish("2026.12.28")
        self.assertEqual(ytdlp.check(self.paths), "installed")         # a newer one is
        self.assertEqual(self.version(), "2026.12.28")

    def test_no_rollback_when_the_previous_never_worked(self):
        ytdlp.check(self.paths)
        self.gh.publish("2026.12.20")
        ytdlp.check(self.paths)
        with mock.patch.object(ytdlp.threading, "Thread"):
            for _ in range(3):
                self.assertNotEqual(ytdlp.report_failure(self.paths, "2026.12.20"), "rolled_back")
        self.assertEqual(self.version(), "2026.12.20")

    def test_a_failure_asks_for_a_check_but_not_too_often(self):
        with mock.patch.object(ytdlp.threading, "Thread") as th:
            self.assertEqual(ytdlp.report_failure(self.paths, "pinned"), "checking")
            self.assertEqual(th.call_count, 1)
            ytdlp.check(self.paths, "failure")                          # what that thread runs
            self.assertEqual(ytdlp.report_failure(self.paths, "2026.12.12"), "waiting")
            self.assertEqual(th.call_count, 1)

    def test_manual_rollback(self):
        self.assertFalse(ytdlp.rollback(self.paths))
        ytdlp.check(self.paths)
        self.gh.publish("2026.12.20")
        ytdlp.check(self.paths)
        self.assertTrue(ytdlp.rollback(self.paths))
        self.assertEqual(self.version(), "2026.12.12")

    def test_mpv_args_name_the_program_and_engine(self):
        ytdlp.check(self.paths)
        with mock.patch.object(ytdlp, "js_runtime", lambda p: "deno:C:\\deno.exe"):
            args = ytdlp.mpv_args(self.paths)
        self.assertTrue(args[0].startswith("--script-opts-append=ytdl_hook-ytdl_path="))
        self.assertIn(str(ytdlp.home(self.paths) / "2026.12.12"), args[0])
        self.assertEqual(args[1], "--ytdl-raw-options-append=js-runtimes=deno:C:\\deno.exe")


if __name__ == "__main__":
    unittest.main()
