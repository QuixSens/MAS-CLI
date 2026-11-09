"""android_host.start()/stop() boot path under Python 3.11 with the pydantic shims (envs\\android-py311).

Skipped when that venv (or web\\dist) is not there. The driver runs in a subprocess with a scratch
files dir; the server takes an OS-chosen port, never 47615."""

import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY311 = ROOT / "envs" / "android-py311" / "Scripts" / "python.exe"
DRIVER = ROOT / "tests" / "unit" / "_android_boot_driver.py"


@unittest.skipUnless(PY311.exists() and (ROOT / "web" / "dist" / "index.html").exists(),
                     "envs\\android-py311 or web\\dist missing")
class AndroidBoot(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        p = subprocess.run([str(PY311), "-s", str(DRIVER)], capture_output=True, text=True, timeout=180)
        line = [ln for ln in p.stdout.splitlines() if ln.startswith("REPORT ")]
        assert line, p.stdout[-1500:] + p.stderr[-1500:]
        cls.rep = json.loads(line[-1][7:])

    def test_booted(self):
        self.assertNotIn("error", self.rep, self.rep.get("error"))
        self.assertEqual(self.rep["python"][:4], "3.11")
        self.assertEqual(sorted(self.rep["info_keys"]), ["launcher_secret", "port", "root"])
        self.assertTrue(self.rep["root_ok"])

    def test_http_flow(self):
        s = self.rep["steps"]
        self.assertEqual(s["GET /"][0], 200)
        self.assertTrue(s["GET /"][2])
        self.assertEqual(s["POST /_launcher/token"], [200, True])
        self.assertEqual(s["token with wrong secret"], [403])
        self.assertEqual(s["GET /launch"][0], 303)
        self.assertTrue(s["GET /launch"][2])                   # session cookie
        self.assertEqual(s["GET /api/v1/session"][0], 200)
        self.assertEqual(s["GET /api/v1/anime/status"][0], 200)
        self.assertTrue(s["GET /api/v1/anime/status"][1]["available"])
        self.assertEqual(s["session without cookie"], [401])

    def test_lifecycle(self):
        r = self.rep
        self.assertTrue(r["status"]["running"])
        self.assertTrue(r["status"]["ingester"]["running"])
        self.assertTrue(r["start_twice_same_port"])
        self.assertFalse(r["stopped_running"])
        self.assertTrue(r["port_closed_after_stop"])
        self.assertTrue(r["web_json_removed"])
        self.assertTrue(r["daemon_files_removed"])
        self.assertFalse(r["ingester_thread_left"])
        self.assertTrue(r["restart_ok"])


if __name__ == "__main__":
    unittest.main()
