"""The real server process, started the way Start-Web starts it, against an
isolated data directory: loopback-only binding, one instance, launcher
start/status/stop."""

import json
import os
import socket
import subprocess
import time
import unittest
import urllib.error
import urllib.request

import psutil

from tests.helpers import NO_WINDOW, ROOT, TrackerEnv

PY = ROOT / "vendor" / "python" / "python.exe"
ENTRY = ROOT / "src" / "watchweb_main.py"


def lan_ips() -> list[str]:
    ips = set()
    for addrs in psutil.net_if_addrs().values():
        for a in addrs:
            if a.family == socket.AF_INET and not a.address.startswith("127."):
                ips.add(a.address)
    return sorted(ips)


class Server(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = TrackerEnv("web-server")
        cls.osenv = {**os.environ, "WATCHTRACKER_DATA_DIR": str(cls.env.paths.data),
                     "PYTHONPYCACHEPREFIX": str(ROOT / "cache" / "pycache")}

    @classmethod
    def tearDownClass(cls):
        cls.run_cli("stop")
        cls.env.close()

    @classmethod
    def run_cli(cls, *args, timeout=60):
        p = subprocess.run([str(PY), "-s", "-E", str(ENTRY), *args], env=cls.osenv, capture_output=True,
                           timeout=timeout, creationflags=NO_WINDOW)
        return p.returncode, p.stdout.decode("utf-8", "replace")

    def test_start_bind_single_instance_stop(self):
        rc, out = self.run_cli("start", "--browser", "none")
        self.assertEqual(rc, 0, out)
        info = json.loads((self.env.paths.run / "web.json").read_text(encoding="utf-8"))
        self.assertEqual(info["host"], "127.0.0.1")
        port, pid = info["port"], info["pid"]
        self.assertIn(f"http://127.0.0.1:{port}/", out)
        link = out.strip().splitlines()[-1].strip()
        self.assertTrue(link.startswith(f"http://127.0.0.1:{port}/launch?t="))

        # Every listening socket of the server process is on 127.0.0.1.
        # Windows 11 build 26300 + psutil report a listening socket as status "NONE" (no remote address); accept both.
        listening = [c.laddr for c in psutil.Process(pid).net_connections(kind="inet")
                     if c.status == psutil.CONN_LISTEN or (c.status == psutil.CONN_NONE and not c.raddr)]
        self.assertTrue(listening)
        self.assertEqual({a.ip for a in listening}, {"127.0.0.1"})
        # Not reachable on any other interface of this machine.
        for ip in lan_ips():
            s = socket.socket()
            s.settimeout(1.5)
            try:
                self.assertNotEqual(s.connect_ex((ip, port)), 0, ip)
            finally:
                s.close()

        # The printed link works once and yields a session; the API answers.
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())
        with opener.open(link, timeout=10) as r:
            self.assertEqual(r.status, 200)
        with opener.open(f"http://127.0.0.1:{port}/api/v1/session", timeout=10) as r:
            self.assertEqual(json.loads(r.read())["ok"], True)
        with self.assertRaises(urllib.error.HTTPError) as e:
            opener.open(link, timeout=10)
        self.assertEqual(e.exception.code, 403)

        # One instance: a second server refuses to start; `start` reuses the running one.
        rc2, _ = self.run_cli("serve", timeout=30)
        self.assertEqual(rc2, 3)
        rc3, out3 = self.run_cli("start", "--browser", "none")
        self.assertEqual(rc3, 0)
        self.assertIn(f"(pid {pid})", out3)
        self.assertEqual(self.run_cli("status")[0], 0)

        rc4, out4 = self.run_cli("stop")
        self.assertEqual(rc4, 0, out4)
        deadline = time.time() + 10
        while psutil.pid_exists(pid) and time.time() < deadline:
            time.sleep(0.2)
        self.assertFalse(psutil.pid_exists(pid))
        self.assertFalse((self.env.paths.run / "web.json").exists())
        self.assertEqual(self.run_cli("status")[0], 1)


if __name__ == "__main__":
    unittest.main()
