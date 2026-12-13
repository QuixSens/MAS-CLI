"""Phone app updates through the Drive folder: publish on the PC, find, download and check on the phone."""
import http.server
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from watchtracker import app_update, sync_drive
from watchtracker.sync import SyncError


class FakeDrive:
    def __init__(self):
        self.files, self.cut = {}, 0

    def list(self):
        return {n: str(len(d)) for n, d in self.files.items()}

    def read(self, name):
        return self.files[name]

    def write(self, name, data):
        self.files[name] = data

    def delete(self, name):
        del self.files[name]

    def send_file(self, name, path, kind):
        self.files[name] = path.read_bytes()

    def fetch_file(self, name, path, size, progress=None):
        path.write_bytes(self.files[name])
        progress(size)


class AppUpdate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.drive = FakeDrive()
        self.apk = self.root / "a.apk"

    def publish(self, code, body=b"apk" * 1000):
        self.apk.write_bytes(body)
        return app_update.publish(self.drive, self.apk, "phone", code, f"v{code}")

    def phone(self, code):
        return app_update.Updater(SimpleNamespace(root=self.root), "phone", code, f"v{code}", self.drive)

    def settle(self, u):
        end = time.time() + 5
        while u.state in ("checking", "downloading") and time.time() < end:
            time.sleep(0.01)
        return u.status()

    def test_a_newer_version_is_found_downloaded_and_forgotten_once_installed(self):
        self.drive.files["0123456789ab.state.json.gz"] = b"history"
        self.publish(10)
        self.publish(11, b"new" * 1000)
        self.assertEqual(sorted(self.drive.files), ["0123456789ab.state.json.gz", "app-phone-11.apk", "app-phone.json"])
        u = self.phone(10)
        u.poll()
        st = self.settle(u)
        self.assertEqual((st["state"], st["latest"]["code"]), ("available", 11))
        there = self.drive.list
        with mock.patch.object(self.drive, "list", side_effect=[SyncError("gone for a moment", "offline"), there()]), \
                mock.patch.object(app_update.time, "sleep"):
            u.download()
            while u.state == "downloading":
                pass
        self.assertEqual(self.settle(u)["state"], "ready")
        self.assertEqual(u.file.read_bytes(), b"new" * 1000)
        again = self.phone(10)                                # the app was opened again before installing
        again.check()
        self.assertEqual(self.settle(again)["state"], "ready")
        new = self.phone(11)
        new.check()
        self.assertEqual((self.settle(new)["state"], new.status()["latest"], u.file.exists()), ("none", None, False))

    def test_an_older_or_equal_version_is_not_published(self):
        self.publish(10)
        with self.assertRaises(SyncError):
            self.publish(10)
        with self.assertRaises(SyncError):
            self.publish(9)

    def test_a_damaged_download_is_never_offered(self):
        self.publish(11)
        self.drive.files["app-phone-11.apk"] = b"bad" * 1000
        u = self.phone(10)
        u.check()
        self.settle(u)
        u.download()
        st = self.settle(u)
        self.assertEqual((st["state"], u.file.exists()), ("available", False))
        self.assertIn("damaged", st["error"])

    def test_nothing_published_or_no_network(self):
        u = self.phone(10)
        u.check()
        self.assertEqual(self.settle(u)["state"], "none")
        with self.assertRaises(SyncError):
            u.download()
        with mock.patch.object(self.drive, "list", side_effect=SyncError("no network", "offline")):
            u.check()
            st = self.settle(u)
        self.assertEqual((st["state"], st["error"]), ("none", "no network"))


class WholeFiles(unittest.TestCase):
    """sync_drive.send_file / fetch_file over real HTTP, with a connection that breaks half way."""

    def test_a_file_survives_dropped_connections(self):
        body = bytes(range(256)) * 4096 + b"tail"
        step = -(-len(body) // 4)
        seen = SimpleNamespace(up=None, ranges=[], puts=0)

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/session")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_PUT(self):
                seen.puts += 1
                data = self.rfile.read(int(self.headers["Content-Length"]))
                if seen.puts == 1:
                    self.connection.close()
                    return
                seen.up = data
                self.send_response(200)
                self.send_header("Content-Length", "12")
                self.end_headers()
                self.wfile.write(b'{"id":"new"}')

            def do_GET(self):
                at, to = map(int, self.headers["Range"][6:].split("-"))
                first = at % step == 0
                seen.ranges.append(at)
                self.send_response(206)
                self.send_header("Content-Length", str(to + 1 - at))
                self.end_headers()
                self.wfile.write(body[at:at + 1000] if first else body[at:to + 1])      # every piece breaks off once

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        base = f"http://127.0.0.1:{srv.server_port}"
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        src, dst = Path(tmp.name) / "a", Path(tmp.name) / "b"
        src.write_bytes(body)
        d = sync_drive.Drive({})
        with mock.patch.object(d, "_bearer", return_value="t"), mock.patch.object(sync_drive, "UPLOAD", base + "/up"), \
                mock.patch.object(sync_drive, "FILES", base + "/files"), mock.patch.object(sync_drive.time, "sleep"):
            d.send_file("app", src, "x/y")
            self.assertEqual((seen.up == body, seen.puts, d._ids["app"]), (True, 2, "new"))
            got = []
            d.fetch_file("app", dst, len(body), got.append)
        self.assertEqual(dst.read_bytes(), body)
        self.assertEqual(sorted(seen.ranges), sorted([i * step for i in range(4)] + [i * step + 1000 for i in range(4)]))
        self.assertEqual([p.name for p in Path(tmp.name).iterdir() if p.name.startswith("b")], ["b"])
        self.assertEqual(max(got), len(body))


if __name__ == "__main__":
    unittest.main()
