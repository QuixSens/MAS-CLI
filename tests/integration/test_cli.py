"""Every documented CLI command, through the real entry point (and once
through watch.ps1), against an isolated data directory."""

import json
import os
import subprocess
import time
import unittest

from tests.helpers import NO_WINDOW, ROOT, TrackerEnv
from tests.unit.test_ingest import Spool

PY = ROOT / "vendor" / "python" / "python.exe"
ENTRY = ROOT / "src" / "watchtracker_main.py"


class Cli(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = TrackerEnv("cli")
        t0 = int(time.time() * 1000) - 7_200_000
        sp = Spool(cls.env, t0=t0)
        s1 = sp.session(r"D:\Movies\Paprika (2006).mkv", dur=100.0)
        sp.play(s1, 0, 40, dur=100.0)
        sp.end(s1, "quit", 40, 100)
        sp.bye()
        sp2 = Spool(cls.env, src="anime-sh", launcher="anime-sh", t0=t0 + 600_000)
        s2 = sp2.session("http://127.0.0.1:1/x.m3u8", dur=60.0,
                         ident={"src": "anime-sh", "anilist": 21, "episode": 1, "title": "One Piece"})
        sp2.play(s2, 0, 60, dur=60.0)
        sp2.end(s2, "eof", 60, 60)
        sp2.bye()
        cls.env.conn.close()
        cls.osenv = os.environ.copy()
        cls.osenv["WATCHTRACKER_DATA_DIR"] = str(cls.env.paths.data)

    @classmethod
    def tearDownClass(cls):
        import shutil
        shutil.rmtree(cls.env.dir, ignore_errors=True)

    def watch(self, *args, ok=True, ps=False):
        if ps:
            cmd = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "watch.ps1"), *args]
        else:
            cmd = [str(PY), "-s", "-E", str(ENTRY), *args]
        p = subprocess.run(cmd, env=self.osenv, capture_output=True, timeout=180, creationflags=NO_WINDOW)
        out = p.stdout.decode("utf-8", "replace")
        if ok:
            self.assertEqual(p.returncode, 0, f"{args}: {out}\n{p.stderr.decode('utf-8', 'replace')}")
        return out

    def test_commands(self):
        out = self.watch("status")
        self.assertIn("2 sessions", out)
        out = self.watch("history")
        self.assertIn("Paprika", out)
        self.assertIn("One Piece", out)
        self.assertIn("Paprika", self.watch("history", "--incomplete"))
        self.assertNotIn("Paprika", self.watch("history", "--type", "anime"))
        self.assertIn("Paprika", self.watch("history", "--type", "movie"))
        self.assertIn("eof", self.watch("history", "--sessions"))
        out = self.watch("resume")
        self.assertIn("Paprika", out)
        self.assertIn("00:40", out)
        rows = json.loads(self.watch("search", "paprika", "--json"))
        mid = rows[0]["id"]
        self.assertIn("watched intervals: 00:00-00:40", self.watch("media", "show", str(mid)))
        self.watch("media", "edit", str(mid), "--title", "Paprika", "--year", "2006")
        self.watch("media", "tag", str(mid), "--add", "kon", "favourite")
        self.watch("media", "note", str(mid), "dream", "film")
        self.watch("watchlist", "add", "Perfect", "Blue", "--note", "next")
        wl = json.loads(self.watch("watchlist", "list", "--json"))
        self.assertEqual(wl[0]["title"], "Perfect Blue")
        self.watch("watchlist", "remove", str(wl[0]["id"]))
        st = json.loads(self.watch("stats", "--json"))
        self.assertEqual((st["sessions"], st["completions"]), (2, 1))
        self.assertIn("Period: month", self.watch("stats", "--period", "month"))
        self.assertIn("Exported", self.watch("export", "--format", "json"))
        self.assertIn("Exported", self.watch("export", "--format", "csv"))
        out = self.watch("backup")
        path = out.split("Backup written: ")[1].splitlines()[0].strip()
        self.assertIn("Restored", self.watch("restore", path, "--yes"))
        self.watch("pending")
        self.assertIn("Recomputed", self.watch("rebuild"))
        self.watch("sync", "--dry-run")
        self.assertIn("2 sessions", self.watch("status", ps=True))     # through watch.ps1
        self.watch("media", "mark", str(mid))
        self.assertIn("removed 1 manual", self.watch("media", "mark", str(mid), "--unwatched"))
        anime_id = json.loads(self.watch("search", "one piece", "--json"))[0]["id"]
        out = self.watch("history", "remove", str(anime_id), "--yes", "--keep-app")
        self.assertIn("Removed 1 session(s)", out)
        self.assertNotIn("One Piece", self.watch("history"))
        out = self.watch("media", "show", "99999", ok=False)
        self.assertNotIn("Traceback", out)


if __name__ == "__main__":
    unittest.main()
