"""WP-T: the TV tracker (tvtracker.py) writes what watchtracker.lua writes.

Part 1 drives `TvTracker` with C1 events on a manual clock (fast, deterministic) and reads the result back
through the REAL Ingestor and library functions: sessions, positions, segments, viewing time, completion,
resume point and identity - for play / pause / seek / speed / buffering / end / quit / replaced / error /
crash, and for anime-sh and MovieBox identities.

Part 2 plays the same scripted viewing twice, once in the bundled mpv (vendor\\mpv\\mpv.exe, headless, the real
watchtracker.lua, driven over its IPC pipe) and once through the native-player path (FakePlayerHost ->
on_player_event -> TvTracker), each into its own database, and compares the ingested rows field by field.
"""

from __future__ import annotations

import base64
import json
import os
import threading
import time
import unittest
from unittest import mock

from tests.helpers import MEDIA, MPV, Mpv, TrackerEnv, approx
from watchtracker import library as lib
from watchtracker.ingest import Ingestor
from watchtracker.tvtracker import (FORMAT, ManualClock, TvTracker, default_spool_dir, sanitize_locator)

LIVE = lambda pid, started: True      # noqa: E731 - the test process stands in for a running player process
DEAD = lambda pid, started: False     # noqa: E731


def token(ident: dict) -> str:
    """What anime-sh's identity_option() puts after watchtracker-identity=."""
    raw = json.dumps(ident, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


ANIME = {"src": "anime-sh", "anilist": 9101, "title": "Tick Tock Show", "episode": 3, "episodes": 12, "year": 2020,
         "format": "TV", "provider": "fakeprov", "aliases": ["TTS"]}


class Sim:
    """A scripted player: one C1 event stream into a tracker, on a manual clock."""

    def __init__(self, tracker: TvTracker, clock: ManualClock, item="item1", dur=30.0, start=0.0, url=None,
                 known_start=True, **tracking):
        self.t, self.clock, self.item, self.dur, self.pos = tracker, clock, item, dur, float(start)
        self.speed, self.paused, self.buffering = 1.0, False, False
        self.url = url or "http://127.0.0.1:1/stream/index.m3u8?token=SECRET"
        self.session = tracker.start_session(item, url=self.url, title="A Title", start_s=start if known_start else None,
                                             **tracking)

    def ev(self, kind, **kw):
        self.t.handle_event({"ev": kind, "item_id": self.item, **kw})

    def opened(self, position=False, tracks=None):
        kw = {"duration_s": self.dur, "tracks": tracks or []}
        if position:
            kw["position_s"] = self.pos
        self.ev("opened", **kw)

    def tick(self):
        self.ev("tick", position_s=self.pos, duration_s=self.dur, paused=self.paused, buffering=self.buffering,
                speed=self.speed)

    def play(self, seconds, step=1.0):
        n = int(round(seconds / step))
        for _ in range(n):
            self.clock.advance(step)
            if not self.paused and not self.buffering:
                self.pos = min(self.dur, self.pos + step * self.speed)
            self.tick()

    def pause(self):
        self.paused = True
        self.ev("pause", position_s=self.pos)

    def resume(self):
        self.paused = False
        self.ev("resume", position_s=self.pos)

    def seek(self, to):
        frm, self.pos = self.pos, float(to)
        self.ev("seek", from_s=frm, to_s=self.pos)

    def set_speed(self, x):
        self.speed = x
        self.ev("speed", speed=x)

    def end(self):
        self.pos = self.dur
        self.ev("ended", position_s=self.pos, duration_s=self.dur)

    def close(self, reason="quit"):
        self.ev("closed", reason=reason, position_s=self.pos, duration_s=self.dur)


class TvTrackerCase(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv("tv-tracker")
        self.clock = ManualClock()
        self.tracker = TvTracker(self.env.paths.spool, clock=self.clock)
        self.ing = Ingestor(self.env.conn, self.env.paths, self.env.cfg, alive=LIVE, crash_grace_ms=0)

    def tearDown(self):
        self.tracker.close()
        self.env.close()

    def sim(self, **kw):
        return Sim(self.tracker, self.clock, **kw)

    def ingest(self, closed=True):
        if closed:
            self.tracker.close()
        self.ing.run_once()

    def sessions(self):
        return self.env.all("SELECT * FROM playback_session ORDER BY started_at, id")

    def one_session(self):
        rows = self.sessions()
        self.assertEqual(len(rows), 1, [dict(r) for r in rows])
        return rows[0]

    def segments(self, sid):
        return [(r[0], r[1], r[2]) for r in self.env.all(
            "SELECT seg_index, start_pos, end_pos FROM session_segment WHERE session_id=? ORDER BY seg_index", (sid,))]

    def spool_lines(self):
        files = list(self.env.paths.spool.glob("*.jsonl")) + list(self.env.paths.spool.glob("archive/*/*.jsonl"))
        self.assertEqual(len(files), 1, files)
        return [json.loads(x) for x in files[0].read_text(encoding="utf-8").splitlines()]


class SpoolFormat(TvTrackerCase):
    def test_lines_have_the_lua_shape(self):
        s = self.sim(identity=token(ANIME))
        s.opened()
        s.play(5)
        s.pause()
        s.clock.advance(2)
        s.resume()
        s.play(3)
        s.seek(20)
        s.play(2)
        s.set_speed(2.0)
        s.play(2)
        s.end()
        self.tracker.close()
        lines = self.spool_lines()
        kinds = [x["t"] for x in lines]
        self.assertEqual(kinds[0], "instance")
        self.assertEqual(kinds[1:3], ["start", "load"])
        self.assertEqual(kinds[-1], "bye")
        for k in ("play", "cp", "pause", "unpause", "seek", "speed", "eofr", "end"):
            self.assertIn(k, kinds, k)
        self.assertEqual({x["fmt"] for x in lines}, {FORMAT})
        self.assertEqual([x["seq"] for x in lines], list(range(1, len(lines) + 1)))       # per-instance seq
        self.assertEqual(len({x["iid"] for x in lines}), 1)
        self.assertTrue(all(x["wa"] is True and isinstance(x["w"], int) for x in lines))
        ws = [x["w"] for x in lines]
        self.assertEqual(ws, sorted(ws))
        inst, start = lines[0], lines[1]
        self.assertEqual((inst["pid"], inst["src"], inst["interval"]), (os.getpid(), "tv", 1.0))
        self.assertEqual((start["src"], start["launcher"], start["stripped"]), ("anime-sh", "anime-sh", True))
        self.assertEqual(start["path"], "http://127.0.0.1:1/stream/index.m3u8")         # token query dropped
        self.assertEqual(start["ident"]["anilist"], 9101)
        self.assertEqual(start["ident"]["aliases"], ["TTS"])
        load = lines[2]
        self.assertEqual((load["dur"], load["title"], load["net"], load["filename"]), (30.0, "A Title", True, "index.m3u8"))
        cps = [x for x in lines if x["t"] == "cp"]
        for cp in cps:
            self.assertTrue({"sid", "pos", "dur", "spd", "p", "pfc", "act", "med"} <= set(cp), cp)
        self.assertTrue(any(cp.get("sg") for cp in cps))
        sg = next(cp["sg"] for cp in cps if cp.get("sg"))
        self.assertTrue(all(isinstance(x, list) and len(x) == 3 for x in sg))
        eofr = next(x for x in lines if x["t"] == "eofr")
        end = next(x for x in lines if x["t"] == "end")
        self.assertEqual((end["reason"], end["loaded"], end["pos"], end["dur"]), ("eof", True, 30.0, 30.0))
        self.assertEqual(eofr["pos"], 30.0)
        seek = next(x for x in lines if x["t"] == "seek")
        self.assertEqual((seek["from"], seek["to"]), (8.0, 20.0))

    def test_checkpoints_one_per_second_while_playing(self):
        s = self.sim()
        s.opened()
        s.play(10)
        s.close()
        self.tracker.close()
        cps = [x for x in self.spool_lines() if x["t"] == "cp"]
        # play + 10 ticks (+ the final one at close): roughly one a second, never more
        self.assertGreaterEqual(len(cps), 10)
        self.assertLessEqual(len(cps), 13)

    def test_idle_player_writes_nothing_new(self):
        s = self.sim()
        s.opened()
        s.play(3)
        s.pause()
        n = len(self.spool_lines())
        s.clock.advance(1)
        s.tick()
        s.clock.advance(1)
        s.tick()
        self.assertEqual(len(self.spool_lines()), n)             # paused, nothing changed: no checkpoints
        self.tracker.close()

    def test_file_per_instance_and_spool_env(self):
        with mock.patch.dict(os.environ, {"WATCHTRACKER_SPOOL_DIR": str(self.env.dir / "other")}):
            self.assertEqual(default_spool_dir(self.env.paths), self.env.dir / "other")
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WATCHTRACKER_SPOOL_DIR", None)
            self.assertEqual(default_spool_dir(self.env.paths), self.env.paths.spool)
        a = self.sim(item="a")
        a.opened()
        a.play(2)
        a.close()
        b = self.sim(item="b")
        b.opened()
        b.play(2)
        b.close()
        self.tracker.close()
        files = list(self.env.paths.spool.glob("*.jsonl"))
        self.assertEqual(len(files), 1)                           # two items, one instance, one file
        self.assertIn(f"-{os.getpid()}-", files[0].name)
        other = TvTracker(self.env.paths.spool, clock=self.clock)
        Sim(other, self.clock, item="c").opened()
        other.close()
        self.assertEqual(len(list(self.env.paths.spool.glob("*.jsonl"))), 2)

    def test_sanitize_matches_the_lua_rules(self):
        self.assertEqual(sanitize_locator("https://User:pw@Host.example/a/b.m3u8?token=x&v=3#frag"),
                         ("https://host.example/a/b.m3u8?v=3", True))
        self.assertEqual(sanitize_locator("https://h/x"), ("https://h/x", False))
        self.assertEqual(sanitize_locator(r"D:\Movies\a.mkv"), (r"D:\Movies\a.mkv", False))


class Scenarios(TvTrackerCase):
    def test_play_to_the_end_is_a_completion(self):
        s = self.sim(identity=token(ANIME), dur=20.0)
        s.opened()
        s.play(20)
        s.end()
        self.ingest()
        r = self.one_session()
        self.assertEqual((r["state"], r["end_reason"], r["reached_eof"], r["source_app"], r["launcher"]),
                         ("ended", "eof", 1, "anime-sh", "anime-sh"))
        self.assertEqual(r["completed"], 1)
        approx(self, r["active_seconds"], 20, 1.0, "viewing time")
        approx(self, r["media_seconds"], 20, 1.0, "media time")
        self.assertEqual(self.segments(r["id"])[0][1], 0.0)
        approx(self, self.segments(r["id"])[0][2], 20, 0.5, "segment end")
        m = self.env.one("SELECT m.identity_key, mp.latest_completed, mp.completion_count, mp.resume_position"
                         " FROM media m JOIN media_progress mp ON mp.media_id=m.id WHERE m.id=?", (r["media_id"],))
        self.assertEqual((m[0], m[1], m[2]), ("anilist:9101:e3", 1, 1))

    def test_quit_midway_sets_the_resume_point(self):
        s = self.sim(identity=token(ANIME), dur=100.0)
        s.opened()
        s.play(30)
        s.close("quit")
        self.ingest()
        r = self.one_session()
        self.assertEqual((r["state"], r["end_reason"], r["completed"]), ("ended", "quit", 0))
        approx(self, r["last_position"], 30, 1.0)
        p = self.env.one("SELECT resume_position, latest_completed FROM media_progress WHERE media_id=?", (r["media_id"],))
        approx(self, p[0], 30, 1.0, "resume position")
        self.assertEqual(p[1], 0)

    def test_pause_time_is_not_viewing_time(self):
        s = self.sim(dur=100.0)
        s.opened()
        s.play(10)
        s.pause()
        for _ in range(8):                             # eight seconds paused, ticks still arriving
            s.clock.advance(1)
            s.tick()
        s.resume()
        s.play(5)
        s.close()
        self.ingest()
        r = self.one_session()
        approx(self, r["active_seconds"], 15, 1.0, "active")
        approx(self, r["media_seconds"], 15, 1.0, "media")
        self.assertEqual(r["pause_count"], 1)
        self.assertEqual(len(self.segments(r["id"])), 1)
        approx(self, self.segments(r["id"])[0][2], 15, 0.5)

    def test_buffering_is_not_viewing_time(self):
        s = self.sim(dur=100.0)
        s.opened()
        s.play(6)
        s.buffering = True
        s.ev("tick", position_s=s.pos, duration_s=s.dur, paused=False, buffering=True, speed=1.0)
        for _ in range(5):
            s.clock.advance(1)
            s.tick()
        s.buffering = False
        s.clock.advance(0.001)
        s.tick()
        s.play(4)
        s.close()
        self.ingest()
        r = self.one_session()
        approx(self, r["active_seconds"], 10, 1.0, "active excludes the stall")
        approx(self, r["media_seconds"], 10, 1.0)
        kinds = [x["t"] for x in self.spool_lines()]
        self.assertEqual((kinds.count("stall"), kinds.count("unstall")), (1, 1))

    def test_seek_splits_the_segment_and_skipped_content_is_not_seen(self):
        s = self.sim(dur=120.0)
        s.opened()
        s.play(10)                     # 0 -> 10
        s.seek(60)                     # forward 50 s
        s.play(10)                     # 60 -> 70
        s.seek(5)                      # back
        s.play(5)                      # 5 -> 10
        s.close()
        self.ingest()
        r = self.one_session()
        self.assertEqual(r["seek_count"], 2)
        segs = self.segments(r["id"])
        self.assertEqual(len(segs), 3, segs)
        for (idx, a, b), (ea, eb) in zip(segs, [(0, 10), (60, 70), (5, 10)]):
            approx(self, a, ea, 0.5, f"segment {idx} start")
            approx(self, b, eb, 0.5, f"segment {idx} end")
        approx(self, r["media_seconds"], 25, 1.5)
        approx(self, r["active_seconds"], 25, 1.5)
        self.assertEqual(r["max_natural_position"], max(b for _, _, b in segs))
        cov = self.env.one("SELECT coverage_seconds FROM media_progress WHERE media_id=?", (r["media_id"],))[0]
        approx(self, cov, 20, 1.5, "coverage = 0-10 and 60-70 (5-10 again adds nothing)")

    def test_speed_change(self):
        s = self.sim(dur=200.0)
        s.opened()
        s.play(5)
        s.set_speed(2.0)
        s.play(10)                     # 20 s of media in 10 s
        s.set_speed(1.0)
        s.play(5)
        s.close()
        self.ingest()
        r = self.one_session()
        approx(self, r["active_seconds"], 20, 1.0)
        approx(self, r["media_seconds"], 30, 1.5)
        self.assertEqual(len([x for x in self.spool_lines() if x["t"] == "speed"]), 2)
        self.assertEqual(len(self.segments(r["id"])), 1)               # speeding up is not a jump

    def test_resume_start_position_and_first_tick_play(self):
        s = self.sim(dur=100.0, start=40.0)
        s.opened()                      # no position in `opened`: the requested start (40) is where `play` is
        s.play(4)
        s.close()
        s0 = self.sim(item="zero", dur=100.0, start=40.0, known_start=False)
        s0.opened()                     # nor a requested start: `play` waits for the first tick
        s0.play(3)
        s0.close()
        s2 = self.sim(item="two", dur=100.0, start=70.0)
        s2.opened(position=True)
        s2.play(2)
        s2.close()
        self.ingest()
        r, r0, r2 = self.sessions()
        self.assertEqual(r["start_position"], 40.0)
        approx(self, r["last_position"], 44, 0.5)
        self.assertEqual(r0["start_position"], 41.0)              # the first tick (41) was the first position known
        self.assertEqual(r2["start_position"], 70.0)              # `opened` carried it

    def test_error_before_opening_is_a_failed_session(self):
        s = self.sim(identity=token(ANIME))
        s.ev("error", code="404", message="HTTP 404 for http://127.0.0.1:1/x?token=SECRET", position_s=0)
        s.close("error")                 # the player says closed afterwards; nothing more is written
        self.ingest()
        r = self.one_session()
        self.assertEqual((r["state"], r["end_reason"]), ("failed", "error"))
        self.assertIsNone(r["first_play_at"])
        self.assertIsNone(r["media_id"])
        end = next(x for x in self.spool_lines() if x["t"] == "end")
        self.assertEqual(end["loaded"], False)
        self.assertEqual(len([x for x in self.spool_lines() if x["t"] == "end"]), 1)

    def test_replaced_item_ends_with_replaced_and_the_new_one_starts(self):
        a = self.sim(item="a", identity=token({**ANIME, "episode": 1}), dur=100.0)
        a.opened()
        a.play(12)
        a.close("replaced")
        b = self.sim(item="b", identity=token({**ANIME, "episode": 2}), dur=100.0)
        b.opened()
        b.play(6)
        b.close("quit")
        self.ingest()
        rows = self.sessions()
        self.assertEqual([(r["end_reason"], r["state"]) for r in rows], [("replaced", "ended"), ("quit", "ended")])
        keys = [self.env.one("SELECT identity_key FROM media WHERE id=?", (r["media_id"],))[0] for r in rows]
        self.assertEqual(keys, ["anilist:9101:e1", "anilist:9101:e2"])
        approx(self, rows[0]["last_position"], 12, 1.0)

    def test_crash_keeps_the_last_checkpoint_and_nothing_after(self):
        s = self.sim(identity=token(ANIME), dur=100.0)
        s.opened()
        s.play(20)
        # the app dies here: no `closed`, no `bye`; the process is gone
        self.ing = Ingestor(self.env.conn, self.env.paths, self.env.cfg, alive=DEAD, crash_grace_ms=0)
        self.ing.run_once()
        r = self.one_session()
        self.assertEqual((r["state"], r["end_reason"]), ("crashed", "crash"))
        approx(self, r["last_position"], 20, 1.0)
        approx(self, r["active_seconds"], 20, 1.0)
        inst = self.env.one("SELECT status FROM player_instance")[0]
        self.assertEqual(inst, "crashed")
        p = self.env.one("SELECT resume_position FROM media_progress WHERE media_id=?", (r["media_id"],))
        approx(self, p[0], 20, 1.0)

    def test_close_of_the_app_ends_open_items_with_quit_and_bye(self):
        s = self.sim(identity=token(ANIME), dur=100.0)
        s.opened()
        s.play(8)
        self.tracker.close()             # shutdown while playing
        self.ing.run_once()
        r = self.one_session()
        self.assertEqual((r["state"], r["end_reason"]), ("ended", "quit"))
        self.assertEqual(self.env.one("SELECT status FROM player_instance")[0], "closed")
        self.assertEqual(self.spool_lines()[-1]["t"], "bye")

    def test_a_lost_opened_event_is_recovered_from_a_tick(self):
        s = self.sim(dur=60.0)
        s.play(5)
        s.close()
        self.ingest()
        r = self.one_session()
        self.assertEqual(r["state"], "ended")
        approx(self, r["last_position"], 5, 1.0)


class Identities(TvTrackerCase):
    def test_anime_sh_identity_resolves_like_mpv(self):
        s = self.sim(identity=token(ANIME), dur=1400.0)
        s.opened()
        s.play(10)
        s.close()
        self.ingest()
        r = self.one_session()
        parent = self.env.one("SELECT identity_key FROM media WHERE id=(SELECT parent_id FROM media WHERE id=?)",
                              (r["media_id"],))[0]
        self.assertEqual(parent, "anilist:9101")
        ident = json.loads(r["identity_json"])
        self.assertEqual((ident["src"], ident["episode"], ident["title"]), ("anime-sh", 3, "Tick Tock Show"))
        self.assertEqual((r["locator_kind"], r["locator"]), ("url", "http://127.0.0.1:1/"))   # only where it came from

    def test_bad_identity_is_flagged_like_mpv(self):
        s = self.sim(identity="@@@not-base64@@@")
        s.opened()
        s.play(3)
        s.close()
        self.ingest()
        n = self.env.one("SELECT COUNT(*) FROM identity_flag WHERE kind='bad-identity'")[0] \
            if self.env.one("SELECT name FROM sqlite_master WHERE name='identity_flag'") else None
        start = next(x for x in self.spool_lines() if x["t"] == "start")
        self.assertIn("ident_raw", start)
        if n is not None:
            self.assertEqual(n, 1)

    def test_moviebox_movie_and_episode(self):
        mb = {"provider": "moviebox", "subject_id": "9000000000000000001", "season": 0, "episode": 0}
        meta = {"title": "Night Harbor", "stype": 1, "release_year": "2021"}
        s = self.sim(item="m", moviebox=mb, meta=meta, dur=3600.0, url="http://cdn.example/files/night.mp4?sig=ZZ")
        s.opened()
        s.play(20)
        s.close()
        ep = {"provider": "moviebox", "subject_id": "9000000000000000002", "season": 1, "episode": 2}
        e = self.sim(item="e", moviebox=ep, meta={"title": "Lantern Street", "stype": 2, "release_year": "2019"}, dur=2700.0)
        e.opened()
        e.play(15)
        e.close()
        self.ingest()
        rows = self.sessions()
        self.assertEqual([(r["source_app"], r["launcher"], r["state"]) for r in rows],
                         [("moviebox", "moviebox", "ended")] * 2)
        keys = [self.env.one("SELECT identity_key FROM media WHERE id=?", (r["media_id"],))[0] for r in rows]
        self.assertEqual(keys, ["moviebox:moviebox:9000000000000000001",
                                "moviebox:moviebox:9000000000000000002:s1e2"])
        title = self.env.one("SELECT title, kind FROM media WHERE id=?", (rows[0]["media_id"],))
        self.assertEqual((title[0], title[1]), ("Night Harbor", "movie"))
        kinds = [x["t"] for x in self.spool_lines()]
        self.assertEqual(kinds[:4], ["instance", "start", "load", "meta"])      # meta right after load, as in the Lua
        meta_ev = next(x for x in self.spool_lines() if x["t"] == "meta")
        self.assertEqual((meta_ev["title"], meta_ev["stype"], meta_ev["release_year"]), ("Night Harbor", 1, "2021"))
        start = next(x for x in self.spool_lines() if x["t"] == "start")
        self.assertEqual(start["ident"], {"src": "moviebox", "provider": "moviebox",
                                          "subject_id": "9000000000000000001", "season": 0, "episode": 0})
        self.assertEqual(start["path"], "http://cdn.example/files/night.mp4")

    def test_untracked_identity_is_a_plain_url_session(self):
        s = self.sim(dur=50.0, url="https://example.org/video.mp4")
        s.opened()
        s.play(5)
        s.close()
        self.ingest()
        r = self.one_session()
        self.assertEqual((r["source_app"], r["launcher"], r["locator_kind"]), ("tv", "tv-app", "url"))
        self.assertIsNotNone(r["media_id"])


# ---------------------------------------------------------------------------- mpv vs the native-player path

STEPS_EOF = [("play", 1.5), ("seek", 52.0), ("play", 10.0)]       # plays out at 60 s: end of file, completion
STEPS = [("play", 3.0), ("pause",), ("wait", 1.5), ("resume",), ("play", 2.0), ("seek", 30.0), ("play", 3.0),
         ("speed", 2.0), ("play", 2.0), ("speed", 1.0), ("seek", 8.0), ("play", 2.0), ("quit",)]


class MpvVersusTv(unittest.TestCase):
    """Same viewing, two players, two databases: the rows must agree."""

    @classmethod
    def setUpClass(cls):
        from tests.web.video_fakes import FakeCdn
        cls.cdn = FakeCdn(MEDIA / "cdn")
        cls.url = f"{cls.cdn.base}/files/night-720.mp4"                       # 60 s H.264 + AAC
        cls.ident = {**ANIME, "anilist": 9201, "title": "Equivalence Show", "episode": 1}

    @classmethod
    def tearDownClass(cls):
        cls.cdn.close()

    def setUp(self):
        self.a = TrackerEnv("tv-vs-mpv-a")
        self.b = TrackerEnv("tv-vs-mpv-b")

    def tearDown(self):
        self.a.close()
        self.b.close()

    # -- mpv side
    def run_mpv(self, steps=STEPS):
        env = self.a.env()
        mpv = Mpv(self.url, env, extra=["--force-media-title=Equivalence Show", "--keep-open=no", "--idle=no",
                                        f"--script-opts-append=watchtracker-identity={token(self.ident)}"])
        try:
            mpv.wait_playing()
            for step in steps:
                op = step[0]
                if op == "play":
                    time.sleep(step[1])
                elif op == "wait":
                    time.sleep(step[1])
                elif op == "pause":
                    mpv.set("pause", True)
                elif op == "resume":
                    mpv.set("pause", False)
                elif op == "seek":
                    mpv.command("seek", step[1], "absolute+exact")
                elif op == "speed":
                    mpv.set("speed", step[1])
                elif op == "quit":
                    mpv.quit()
            mpv.wait(30)                       # after the last step mpv is gone (quit, or played out)
        finally:
            if mpv.proc.poll() is None:
                mpv.kill()

    # -- native-player side (the real path: host.open -> player thread -> on_player_event -> TvTracker)
    def run_tv(self, steps=STEPS):
        from watchweb.tvplayer import FakePlayerHost

        def script(p):
            for step in steps:
                op = step[0]
                if op == "play":
                    p.play(step[1])
                elif op == "wait":
                    p.play(step[1])
                elif op == "pause":
                    p.pause()
                elif op == "resume":
                    p.resume()
                elif op == "seek":
                    p.seek(step[1])
                elif op == "speed":
                    p.speed(step[1])
                elif op == "quit":
                    p.quit()

        host = FakePlayerHost(duration=60.0, spool_dir=self.b.paths.spool)
        host.scripts.append(script)

        async def go():
            h = host.open({"url": self.url, "title": "Equivalence Show"}, {"identity": token(self.ident)})
            async for ev in h.events():
                pass
            await host.aclose()
        import asyncio
        asyncio.run(go())

    def rows(self, env):
        s = env.all("SELECT * FROM playback_session")
        self.assertEqual(len(s), 1, [dict(x) for x in s])
        s = s[0]
        segs = [(r[0], r[1], r[2]) for r in env.all(
            "SELECT seg_index, start_pos, end_pos FROM session_segment WHERE session_id=? ORDER BY seg_index", (s["id"],))]
        ev = [r[0] for r in env.all("SELECT kind FROM session_event WHERE session_id=? AND kind NOT IN ('title') "
                                    "ORDER BY seq", (s["id"],))]
        m = env.one("SELECT m.identity_key, m.kind, mp.resume_position, mp.coverage_seconds, mp.completion_count,"
                    " mp.latest_completed, mp.total_active_seconds FROM media m JOIN media_progress mp ON mp.media_id=m.id"
                    " WHERE m.id=?", (s["media_id"],))
        return s, segs, ev, m

    def test_same_viewing_same_rows(self):
        self.compare(STEPS, "quit", completed=0)

    def test_played_out_same_rows(self):
        self.compare(STEPS_EOF, "eof", completed=0)     # reached the end by skipping: coverage rule says no completion

    def compare(self, steps, end_reason, completed):
        errors = []

        def guard(fn):
            def run():
                try:
                    fn()
                except Exception as e:  # noqa: BLE001
                    errors.append(e)
            return run
        t1 = threading.Thread(target=guard(lambda: self.run_mpv(steps)))
        t2 = threading.Thread(target=guard(lambda: self.run_tv(steps)))
        t1.start()
        t2.start()
        t1.join(120)
        t2.join(120)
        self.assertEqual(errors, [])
        for env in (self.a, self.b):
            Ingestor(env.conn, env.paths, env.cfg, alive=DEAD, crash_grace_ms=0).run_once()
        (sa, ga, ea, ma), (sb, gb, eb, mb) = self.rows(self.a), self.rows(self.b)

        # exact agreement
        for col in ("state", "end_reason", "completed", "reached_eof", "pause_count", "seek_count", "source_app",
                    "launcher", "locator_kind", "locator", "identity_json", "is_rewatch", "paused"):
            self.assertEqual(sa[col], sb[col], col)
        self.assertEqual(ea, eb, "the discrete events (start/load/play/pause/unpause/speed/seek/end) agree in order")
        self.assertEqual((ma[0], ma[1], ma[4], ma[5]), (mb[0], mb[1], mb[4], mb[5]))
        self.assertEqual(ma[0], "anilist:9201:e1")
        self.assertEqual((sa["end_reason"], sa["completed"]), (end_reason, completed))
        self.assertEqual(len(ga), len(gb), (ga, gb))
        if steps is STEPS:
            self.assertEqual(len(ga), 3, ga)                  # 0-5 (pause does not split), 30-36, 8-10: a seek closes one
        # agreement within timing tolerance (mpv reports every frame, the native path every second)
        tol = {"active_seconds": 1.5, "media_seconds": 2.0, "last_position": 1.5, "start_position": 1.0,
               "duration": 0.6, "max_natural_position": 1.5, "speed": 0.0}
        for col, t in tol.items():
            va, vb = sa[col], sb[col]
            self.assertIsNotNone(va, f"mpv {col}")
            self.assertIsNotNone(vb, f"tv {col}")
            self.assertLessEqual(abs(va - vb), t, f"{col}: mpv {va} vs tv {vb}")
        for (ia, a0, a1), (ib, b0, b1) in zip(ga, gb):
            self.assertEqual(ia, ib)
            self.assertLessEqual(abs(a0 - b0), 1.2, f"segment {ia} start {a0} vs {b0}")
            self.assertLessEqual(abs(a1 - b1), 1.5, f"segment {ia} end {a1} vs {b1}")
        for i in (2, 3):
            self.assertLessEqual(abs((ma[i] or 0) - (mb[i] or 0)), 2.0, f"progress column {i}: {ma[i]} vs {mb[i]}")
        if os.environ.get("WT_SHOW_COMPARISON"):
            for col in ("state", "end_reason", "active_seconds", "media_seconds", "last_position", "start_position",
                        "max_natural_position", "duration", "seek_count", "pause_count"):
                print(f"  {col:22} mpv={sa[col]!r:22} tv={sb[col]!r}")
            print("  segments mpv", ga)
            print("  segments tv ", gb)
            print("  progress mpv", tuple(ma))
            print("  progress tv ", tuple(mb))
            print("  events", ea)


if __name__ == "__main__":
    unittest.main()


class LostScreen(TvTrackerCase):
    """The player is this process on a phone: a session whose `end` never came must not stay "Now playing"."""

    def test_open_session_stays_active(self):
        s = self.sim()
        s.opened()
        s.play(4)
        s.pause()
        self.ing.GHOST_QUIET_MS = -60_000                 # the manual clock runs a few seconds ahead of now
        self.ingest(closed=False)
        self.assertEqual(self.one_session()["state"], "active")

    def test_session_the_tracker_no_longer_has_is_closed_at_its_checkpoint(self):
        s = self.sim()
        s.opened()
        s.play(4)
        s.pause()
        self.tracker.session("item1").done = True        # the screen went away; its `closed` never arrived
        self.ing.GHOST_QUIET_MS = -60_000                 # the manual clock runs a few seconds ahead of now
        self.ingest(closed=False)
        row = self.one_session()
        self.assertNotEqual(row["state"], "active")
        self.assertAlmostEqual(row["last_position"], 4.0, delta=1.01)

    def test_recent_session_waits(self):
        s = self.sim()
        s.opened()
        s.play(2)
        self.tracker.session("item1").done = True
        self.ingest(closed=False)                         # nothing heard for less than two minutes: not yet
        self.assertEqual(self.one_session()["state"], "active")
