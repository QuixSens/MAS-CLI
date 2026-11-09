"""Downloads (watchweb.downloads): ranged and range-less hosts, dropped connections, restart listing."""

from __future__ import annotations

import http.server
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from watchweb import downloads as dl

BODY = bytes(range(256)) * 4096 * 3          # 3 MiB


class _Host(http.server.BaseHTTPRequestHandler):
    ranges = True              # honour Range (else always send the whole file, like Skydrop's Google URL)
    drop_after = None          # bytes after which the first answer is cut off
    served = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        start = 0
        rng = self.headers.get("Range")
        if self.ranges and rng and rng.startswith("bytes="):
            start = int(rng[6:].split("-")[0])
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(BODY) - 1}/{len(BODY)}")
        else:
            self.send_response(200)
        body = BODY[start:]
        self.send_header("Content-Type", "video/x-matroska")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        cut = type(self).drop_after
        if cut is not None:
            type(self).drop_after = None
            self.wfile.write(body[:cut])
            self.wfile.flush()
            self.connection.shutdown(2)
            return
        type(self).served.append(start)
        self.wfile.write(body)


def serve(ranges: bool, drop_after=None):
    handler = type("H", (_Host,), {"ranges": ranges, "drop_after": drop_after, "served": []})
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, handler, f"http://127.0.0.1:{srv.server_address[1]}/file.mkv"


def wait(d, states=("complete", "failed", "cancelled"), timeout=20):
    end = time.time() + timeout
    while d.state not in states and time.time() < end:
        time.sleep(0.05)
    return d.state


class DownloadsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self._retry = dl.time.sleep
        dl.time.sleep = lambda s: None         # no back-off waits in tests
        self.addCleanup(setattr, dl.time, "sleep", self._retry)

    def start(self, mgr, url, release="Race 2 - 1080p REMUX"):
        return mgr.start(provider="kmmovies", subject="/film/race-2-2013/", season=0, episode=0, title="Race 2",
                         release=release, url=url, headers=[], filename=release)

    def test_a_dropped_connection_resumes_with_a_range(self):
        srv, h, url = serve(ranges=True, drop_after=1_000_000)
        self.addCleanup(srv.shutdown)
        d = self.start(dl.Downloads(self.root), url)
        self.assertEqual(wait(d), "complete", d.error)
        self.assertEqual(d.path.read_bytes(), BODY)
        self.assertTrue(d.seekable_source)
        self.assertGreater(h.served[-1], 0)            # the second answer started where the first stopped

    def test_a_host_without_ranges_is_read_past_what_is_saved(self):
        srv, h, url = serve(ranges=False, drop_after=1_000_000)
        self.addCleanup(srv.shutdown)
        d = self.start(dl.Downloads(self.root), url)
        self.assertEqual(wait(d), "complete", d.error)
        self.assertEqual(d.path.read_bytes(), BODY)
        self.assertFalse(d.seekable_source)

    def test_finished_downloads_are_listed_after_a_restart(self):
        srv, _h, url = serve(ranges=True)
        self.addCleanup(srv.shutdown)
        d = self.start(dl.Downloads(self.root), url)
        self.assertEqual(wait(d), "complete")
        side = json.loads(d.path.with_name(d.path.name + ".json").read_text(encoding="utf-8"))
        self.assertEqual(side["state"], "complete")
        again = dl.Downloads(self.root).list("kmmovies", "/film/race-2-2013/")
        self.assertEqual([(x["state"], x["playable"], x["done_bytes"]) for x in again], [("complete", True, len(BODY))])

    def test_starting_the_same_release_twice_reuses_it_and_delete_removes_the_files(self):
        srv, _h, url = serve(ranges=True)
        self.addCleanup(srv.shutdown)
        mgr = dl.Downloads(self.root)
        d = self.start(mgr, url)
        self.assertIs(self.start(mgr, url), d)
        wait(d)
        self.assertTrue(mgr.cancel(d.id, delete=True))
        self.assertFalse(d.path.exists())
        self.assertEqual(mgr.list(), [])

    def test_file_names_are_safe(self):
        self.assertEqual(dl.safe_name('Race 2 – 1080p: "REMUX" <30 GB>?'), "Race 2 – 1080p REMUX 30 GB")
        self.assertEqual(dl.safe_name("..."), "video")


if __name__ == "__main__":
    unittest.main()
