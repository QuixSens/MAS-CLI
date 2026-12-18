"""YouTube (desktop, through yt-dlp): playlists read as shows, plays recorded as their episodes and resumed through the
website, followed shows' new episodes from the RSS feeds. No network: yt-dlp and the feeds are faked."""

from __future__ import annotations

import asyncio
import contextlib
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import TrackerEnv
from watchtracker import actions, identity, works
from watchtracker.db import transaction
from watchtracker.paths import Paths
from watchweb import youtube as yt

A, B, C, D = "JWbnEt3xuos", "zW-fcAGzEew", "gIwgSpEg6ZY", "Ab0123456_-"
LIST = "PLTB0eCoUXErb7pV0Sj1hXWrxerSZX1qgh"


class Episodes(unittest.TestCase):
    def test_numbers_and_names_from_titles(self):
        eps = yt.parse_episodes("Kota Factory", [
            {"id": B, "title": "Kota Factory - S01 E02 - Assembly Line", "duration": 1826},
            {"id": A, "title": "Kota Factory -  S01 E01 - Inventory", "duration": 2863},
            {"id": C, "title": "Kota Factory | Official Trailer"},
            {"id": D, "title": "[Private video]"},
        ])
        self.assertEqual([(e["id"], e["season"], e["episode"], e["name"]) for e in eps],
                         [(A, 1, 1, "Inventory"), (B, 1, 2, "Assembly Line"), (C, 1, 3, "Official Trailer")])

    def test_unnumbered_lists_go_by_position(self):
        eps = yt.parse_episodes("Vlogs", [{"id": A, "title": "Day in Goa"}, {"id": B, "title": "Episode 7 - Back home"},
                                          {"id": C, "title": "Monsoon"}])
        self.assertEqual([(e["id"], e["episode"]) for e in eps], [(A, 1), (B, 2), (C, 3)])

    def test_episode_word_forms(self):
        eps = yt.parse_episodes("CID", [{"id": A, "title": "CID - Episode 1 | The Case"}, {"id": B, "title": "CID Ep. 2 - Mystery"}])
        self.assertEqual([(e["episode"], e["name"]) for e in eps], [(1, "The Case"), (2, "Mystery")])


class Tracking(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv("youtube")
        self.addCleanup(self.env.close)

    def resolve(self, ident, dur=1800):
        with transaction(self.env.conn):
            mid, how = identity.resolve_session(self.env.conn, identity=ident, locator=f"https://www.youtube.com/watch?v={ident['video']}",
                                                locator_abs=None, stripped=False, duration=dur, media_title=None)
            works.sync(self.env.conn, [mid])
        self.assertEqual(how, "youtube")
        return mid

    def test_an_episode_of_a_followed_show_and_its_resume_route(self):
        mid = self.resolve({"src": "youtube", "video": A, "title": "Kota Factory - S01 E01 - Inventory", "list": LIST,
                            "show": "Kota Factory", "season": 1, "episode": 1})
        r = self.env.one("SELECT * FROM media WHERE id=?", (mid,))
        self.assertEqual((r["kind"], r["category"], r["title"], r["season_number"], r["episode_number"], r["identity_key"]),
                         ("episode", "tv", "Kota Factory", 1, 1, f"youtube:{A}"))
        parent = self.env.one("SELECT * FROM media WHERE id=?", (r["parent_id"],))
        self.assertEqual((parent["kind"], parent["identity_key"]), ("series", f"youtube:list:{LIST}"))
        plan = actions.resume_plan(self.env.conn, self.env.cfg, mid)
        self.assertEqual((plan.route, plan.target), ("youtube", A))
        self.assertEqual(self.resolve({"src": "youtube", "video": A, "list": LIST, "show": "Kota Factory", "episode": 1}), mid)

    def test_a_single_video(self):
        mid = self.resolve({"src": "youtube", "video": B, "title": "A talk"})
        r = self.env.one("SELECT * FROM media WHERE id=?", (mid,))
        self.assertEqual((r["kind"], r["title"], r["parent_id"]), ("video", "A talk", None))
        self.assertEqual(actions.resume_plan(self.env.conn, self.env.cfg, mid).route, "youtube")

    def test_a_bad_id_is_not_a_youtube_record(self):
        with transaction(self.env.conn):
            mid = identity.resolve_youtube(self.env.conn, {"video": "x'; drop"})
        self.assertFalse(self.env.one("SELECT identity_key FROM media WHERE id=?", (mid,))[0].startswith("youtube:"))


FEED = f"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015">
<entry><yt:videoId>{D}</yt:videoId></entry><entry><yt:videoId>{B}</yt:videoId></entry></feed>""".encode()


class Following(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.paths = Paths(root=root, data=root / "data")
        images = mock.Mock(register=lambda u, *a: f"/img/{u}" if u else None)
        self.env = TrackerEnv("youtube-follow")
        self.addCleanup(self.env.close)
        self.y = yt.YouTube(self.paths, self.env.cfg, jobs=None, images=images,
                            ro=lambda: contextlib.nullcontext(self.env.conn), transport=lambda url: FEED)
        self.listing = {"title": "Kota Factory", "channel": "TVF", "entries": [
            {"id": A, "title": "Kota Factory - S01 E01 - Inventory"}, {"id": B, "title": "Kota Factory - S01 E02 - Assembly Line"}]}
        patcher = mock.patch.object(yt.YouTube, "_list", lambda s, target, *extra: self.listing)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_new_episodes_come_from_the_feed_until_the_show_is_opened(self):
        run = asyncio.run
        run(self.y.follow(LIST, True))
        self.assertEqual(run(self.y.following())["items"][0]["new"], 0)        # just followed: nothing new yet
        store = self.y._load()
        store["follows"][LIST]["checked"] = 0                                  # an hour later
        self.y._save(store)
        item = run(self.y.following())["items"][0]
        self.assertEqual((item["title"], item["new"]), ("Kota Factory", 1))   # D is new, B was listed
        self.listing["entries"].append({"id": D, "title": "Kota Factory - S01 E03 - Optimization"})
        page = run(self.y.show(LIST))
        self.assertTrue(page["following"])
        self.assertEqual([e["episode"] for e in page["episodes"]], [1, 2, 3])
        self.assertEqual(run(self.y.following())["items"][0]["new"], 0)       # opened: seen
        run(self.y.follow(LIST, False))
        self.assertEqual(run(self.y.following())["items"], [])


class Captions(unittest.TestCase):
    def test_kept_once_and_a_refused_track_gives_way_to_the_next(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = yt.YouTube.__new__(yt.YouTube)
            svc.paths = mock.Mock(cache=Path(tmp))
            subs = [{"url": "https://x/en", "lang": "en", "default": True},
                    {"url": "https://x/hi", "lang": "hi", "default": False}]

            def fetch(url):
                if url.endswith("/en"):
                    raise OSError("429 Too Many Requests")
                return b"WEBVTT"

            with mock.patch.object(yt, "_download", side_effect=fetch) as get:
                got = svc._captions_here("abc", subs)
                self.assertEqual([("hi", True)], [(s["lang"], s["default"]) for s in got])
                self.assertEqual(b"WEBVTT", Path(got[0]["path"]).read_bytes())
                self.assertNotIn("url", got[0])
                svc._captions_here("abc", subs[1:])
                self.assertEqual(2, get.call_count)          # the kept file is not fetched again


class Sign_in_kept(unittest.TestCase):
    LINES = ".youtube.com\tTRUE\t/\tTRUE\t1900000000\t%s\t%s\n"

    def make(self, tmp):
        svc = yt.YouTube.__new__(yt.YouTube)
        svc.cookie_file = Path(tmp) / "youtube-cookies.txt"
        svc._settings_now = lambda: {}
        svc.cookie_file.write_text(self.LINES % ("LOGIN_INFO", "a") + self.LINES % ("__Secure-3PSID", "a") + self.LINES % ("SIDCC", "old"))
        return svc

    def test_what_youtube_renewed_is_taken_over(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = self.make(tmp)
            copy = svc._jar("play")
            time.sleep(0.05)
            copy.write_text(self.LINES % ("LOGIN_INFO", "a") + self.LINES % ("__Secure-3PSID", "a") + self.LINES % ("SIDCC", "new"))
            svc._jar("ask")
            self.assertIn("\tnew\n", svc.cookie_file.read_text())

    def test_the_phone_puts_a_refused_sign_in_aside_too(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = self.make(tmp)
            svc._restricted = {"abc"}
            svc.take_handoff = lambda: None
            svc._phone_argv = lambda video, signed_in=False: []
            svc._extract = mock.Mock(side_effect=yt.Unavailable("Sign in to confirm your age"))
            with self.assertRaises(yt.Unavailable):
                svc._phone_extract("abc")
            self.assertFalse(svc.signed_in())

    def test_an_ended_sign_in_is_put_aside(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = self.make(tmp)
            self.assertTrue(svc.signed_in())
            svc._end_sign_in()
            self.assertFalse(svc.signed_in())
            self.assertEqual(yt.AGE_SIGN_IN_FAILED, svc._sign_in_message("never"))
            svc.set_cookies(self.LINES % ("LOGIN_INFO", "b") + self.LINES % ("SID", "b"))
            self.assertTrue(svc.signed_in())

    def test_a_copy_that_was_signed_out_is_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = self.make(tmp)
            copy = svc._jar("play")
            time.sleep(0.05)
            copy.write_text(self.LINES % ("VISITOR_INFO1_LIVE", "x"))
            svc._jar("ask")
            text = svc.cookie_file.read_text()
            self.assertIn("LOGIN_INFO", text)
            self.assertNotIn("VISITOR", text)


class PhoneRequest(unittest.TestCase):
    """What the phone's player screen is given for a YouTube video."""
    UA = {"User-Agent": "Mozilla/5.0 (visionOS)"}

    def test_the_hls_playlist_and_captions(self):
        info = {"formats": [
            {"protocol": "https", "url": "https://v/18", "vcodec": "avc1", "acodec": "mp4a", "height": 360},
            {"protocol": "m3u8_native", "url": "https://v/96", "manifest_url": "https://m/master.m3u8", "vcodec": "avc1",
             "http_headers": self.UA}],
            "subtitles": {"en": [{"ext": "json3", "url": "https://c/en.json3"}, {"ext": "vtt", "url": "https://c/en.vtt?fmt=vtt", "name": "English"}]},
            "automatic_captions": {"en": [{"ext": "vtt", "url": "https://c/auto-en", "name": "English (auto)"}],
                                   "hi": [{"ext": "vtt", "url": "https://c/auto-hi", "name": "Hindi"}]}}
        r = yt.native_request(info, "Kota Factory · S1 E1 · Inventory", 61.5, f"youtube:{LIST}", True)
        self.assertEqual((r["url"], r["mime"], r["headers"], r["start_s"], r["may_continue"]),
                         ("https://m/master.m3u8", "application/x-mpegURL", self.UA, 61.5, True))
        self.assertEqual([(c["lang"], c["url"], c["format"]) for c in r["subtitles"]],
                         [("en", "https://c/en.vtt?fmt=vtt", "vtt"), ("hi", "https://c/auto-hi", "vtt")])

    def test_without_a_playlist_the_best_file_with_sound(self):
        info = {"formats": [
            {"protocol": "https", "url": "https://v/18", "vcodec": "avc1", "acodec": "mp4a", "height": 360},
            {"protocol": "https", "url": "https://v/137", "vcodec": "avc1", "acodec": "none", "height": 1080}]}
        r = yt.native_request(info, "A talk", 0, "youtube:x", False)
        self.assertEqual((r["url"], r["mime"], r["subtitles"]), ("https://v/18", None, []))
        with self.assertRaises(LookupError):
            yt.native_request({"formats": [{"protocol": "https", "url": "u", "vcodec": "avc1", "acodec": "none"}]}, "x", 0, "s", False)


if __name__ == "__main__":
    unittest.main()


CHANNEL = "UCNApqoVYJbYSrni4YsbXzyQ"
CHANNEL_FEED = f"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015"
 xmlns:media="http://search.yahoo.com/mrss/"><title>TVF</title><author><name>TVF</name></author>
<entry><yt:videoId>{A}</yt:videoId><title>Old one</title><link rel="alternate" href="https://www.youtube.com/watch?v={A}"/>
 <published>2026-12-01T10:00:00+00:00</published><media:group><media:community><media:statistics views="1200"/></media:community></media:group></entry>
<entry><yt:videoId>{B}</yt:videoId><title>New one</title><link rel="alternate" href="https://www.youtube.com/watch?v={B}"/>
 <published>2026-12-14T10:00:00+00:00</published></entry>
<entry><yt:videoId>{C}</yt:videoId><title>A short</title><link rel="alternate" href="https://www.youtube.com/shorts/{C}"/>
 <published>2026-12-15T10:00:00+00:00</published></entry>
</feed>""".encode()


class Subscriptions(Following):
    def test_takeout_import_channels_and_their_pages(self):
        y = self.y
        y._get = lambda url: CHANNEL_FEED
        takeout = f"Channel Id,Channel Url,Channel Title\n{CHANNEL},http://www.youtube.com/channel/{CHANNEL},The Viral Fever\n"
        with mock.patch.object(yt.YouTube, "_fill_avatars", mock.AsyncMock()):
            self.assertEqual(y.import_subscriptions(takeout), {"added": 1, "channels": 1})
            self.assertEqual(y.import_subscriptions(takeout)["added"], 0)          # again: nothing new, no duplicate
            got = asyncio.run(y.subscriptions())
        ch = got["channels"][0]
        self.assertEqual((ch["channel"], ch["title"], ch["latest"][:10]), (CHANNEL, "The Viral Fever", "2026-12-14"))
        self.assertIn(ch["new"], (0, 1))                       # 1 only while the feed's 12-14 upload is under a week old
        self.assertNotIn("videos", got)                        # no all-channels list of uploads any more
        self.listing = {"title": "Uploads", "playlist_count": 45, "entries": [{"id": B, "title": "b", "duration": 60},
                                                                               {"id": A, "title": "a"}] * 15}
        pg = asyncio.run(y.channel(CHANNEL, 0))
        self.assertTrue(pg["more"])                            # 30 of 45: a next page exists
        self.assertEqual(pg["total"], 45)
        self.listing = {"title": "Uploads", "playlist_count": 45, "entries": [{"id": A, "title": "a"}] * 15}
        self.assertFalse(asyncio.run(y.channel(CHANNEL, 1))["more"])      # 15 left: the last page
        with self.assertRaises(yt.Unavailable):
            asyncio.run(y.channel("UC" + "x" * 22))
        y.unsubscribe(CHANNEL)
        with mock.patch.object(yt.YouTube, "_fill_avatars", mock.AsyncMock()):
            self.assertEqual(asyncio.run(y.subscriptions())["channels"], [])

    def test_avatar_is_the_square_picture(self):
        d = {"thumbnails": [{"id": "0", "width": 1060, "height": 175, "url": "https://yt3.googleusercontent.com/b=s0-k"},
                            {"id": "7", "width": 900, "height": 900, "url": "https://yt3.googleusercontent.com/a=s900-c-k-c0x00ffffff-no-rj"}]}
        self.assertEqual(yt.avatar_of(d), "https://yt3.googleusercontent.com/a=s240-c-k-c0x00ffffff-no-rj")
        self.assertIsNone(yt.avatar_of({"thumbnails": []}))


class SponsorBlock(unittest.TestCase):
    def test_segments_of_this_video_merged_and_labelled(self):
        rows = [{"videoID": "other", "segments": [{"category": "sponsor", "segment": [1, 50]}]},
                {"videoID": A, "segments": [{"category": "sponsor", "segment": [30.5, 60]},
                                            {"category": "selfpromo", "segment": [59.8, 75]},
                                            {"category": "interaction", "segment": [300, 310]},
                                            {"category": "music_offtopic", "segment": [400, 500]},
                                            {"category": "sponsor", "segment": [10, 10.4]}]}]
        self.assertEqual(yt.parse_skips(rows, A), [{"start": 30.5, "end": 75.0, "label": "Sponsor"},
                                                   {"start": 300.0, "end": 310.0, "label": "Reminder"}])

    def test_off_or_unreachable_is_simply_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            y = yt.YouTube(Paths(root=root, data=root / "data"), None, None, None, None, transport=mock.Mock(side_effect=OSError("down")))
            self.assertEqual(y.skips(A), [])
            y.set_settings(False)
            y._get = mock.Mock()
            self.assertEqual(y.skips(A), [])
            y._get.assert_not_called()


class EmbedScreen(unittest.TestCase):
    """YouTube's frame in the page as a screen: its events become the same spool lines as any player's."""

    def test_events_are_tracked_and_commands_come_back(self):
        import json
        from watchweb.tvplayer import WebPlayerHost

        async def go(spool):
            host = WebPlayerHost(spool_dir=spool)
            h = host.open({"url": f"https://www.youtube.com/watch?v={A}", "title": "Kota Factory · S1 E1", "start_s": 0},
                          {"identity": {"src": "youtube", "video": A, "title": "Inventory"}})
            item = h.item_id
            self.assertEqual(host.event({"ev": "opened", "item_id": item, "position_s": 0.0, "duration_s": 2863.0}),
                             {"alive": True, "cmds": []})
            host.event({"ev": "tick", "item_id": item, "position_s": 1.0, "paused": False})
            h.stop()                                         # Stop on the website: the page is told with its next event
            self.assertEqual(host.event({"ev": "tick", "item_id": item, "position_s": 2.0})["cmds"], [{"cmd": "stop"}])
            host.event({"ev": "closed", "item_id": item, "reason": "quit", "position_s": 2.0})
            await asyncio.sleep(0)
            self.assertFalse(h.alive)
            self.assertEqual(host.event({"ev": "tick", "item_id": item})["alive"], False)    # gone: the page closes
            await host.aclose()
            return [json.loads(line) for f in spool.glob("*.jsonl") for line in f.read_text(encoding="utf-8").splitlines()]
        with tempfile.TemporaryDirectory() as tmp:
            lines = asyncio.run(go(Path(tmp)))
        kinds = [x["t"] for x in lines]
        start = next(x for x in lines if x["t"] == "start")
        self.assertEqual(start["ident"]["video"], A)
        for k in ("instance", "start", "load", "play", "end"):
            self.assertIn(k, kinds)


class TitleSource(Following):
    """One place gives a video its name, so the player, the history and Home carry the same one from any page."""

    def test_title_from_a_listing_already_fetched_else_oembed(self):
        y = self.y
        asyncio.run(y.show(LIST))                                        # a playlist listing is now cached
        self.assertEqual(y.video_title(A), "Kota Factory - S01 E01 - Inventory")
        y._get = lambda url: b'{"title": "Someone keeps cloning Adobe apps"}'
        self.assertEqual(y.video_title("zzzzzzzzzzz"), "Someone keeps cloning Adobe apps")
        start, ident, label = y._prepare("zzzzzzzzzzz", None, "", None, False, None)
        self.assertEqual((ident["title"], label), ("Someone keeps cloning Adobe apps",) * 2)

    def test_old_rows_called_youtube_get_their_names(self):
        y = self.y
        y._get = lambda url: b'{"title": "TAKING REVENGE"}'
        with transaction(self.env.conn):
            mid = identity.upsert_media(self.env.conn, key=f"youtube:{D}", kind="video", category="other", title="YouTube",
                                        title_source="app", provenance="youtube")
        self.assertEqual(y.repair_titles(lambda: contextlib.nullcontext(self.env.conn)), 1)
        self.assertEqual(self.env.conn.execute("SELECT title FROM media WHERE id=?", (mid,)).fetchone()[0], "TAKING REVENGE")


class SyncAcrossDevices(unittest.TestCase):
    """Channels and followed shows travel with the history sync: newest change per id, removals included."""

    def setUp(self):
        from watchtracker import yt_sync
        self.ys = yt_sync
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pc, self.phone = Path(tmp.name) / "pc", Path(tmp.name) / "phone"

    def test_add_on_one_device_remove_on_the_other_without_duplicates(self):
        ys = self.ys
        d = ys.load(self.pc)
        ys.put(d, "subs", CHANNEL, {"title": "TVF", "avatar": "https://x/a", "added": 1})
        ys.put(d, "follows", LIST, {"title": "Kota Factory", "known": [A], "checked": 5})
        ys.save(self.pc, d)
        shared = ys.export(self.pc)
        self.assertNotIn("known", shared["follows"][LIST])             # what one device has seen stays with it
        self.assertEqual(ys.merge(self.phone, shared), 2)
        self.assertEqual(ys.merge(self.phone, shared), 0)              # the same file again: nothing changes
        p = ys.load(self.phone)
        self.assertEqual((list(p["subs"]), p["subs"][CHANNEL]["avatar"], list(p["follows"])), ([CHANNEL], "https://x/a", [LIST]))
        import time
        time.sleep(0.01)
        ys.drop(p, "subs", CHANNEL)
        ys.save(self.phone, p)
        self.assertEqual(ys.merge(self.pc, ys.export(self.phone)), 1)  # the removal arrives
        self.assertEqual(ys.load(self.pc)["subs"], {})
        self.assertEqual(ys.merge(self.pc, shared), 0)                 # and an older file does not bring it back
        d = ys.load(self.pc)
        time.sleep(0.01)
        ys.put(d, "subs", CHANNEL, {"title": "TVF"})                   # subscribed again later: wins over the removal
        ys.save(self.pc, d)
        self.assertEqual(ys.merge(self.phone, ys.export(self.pc)), 1)
        self.assertEqual(list(ys.load(self.phone)["subs"]), [CHANNEL])

    def test_old_records_without_a_time_count_from_when_they_were_added(self):
        ys = self.ys
        ys.save(self.pc, {"follows": {LIST: {"title": "K", "added": 1_700_000_000}}})      # from before `at` existed
        self.assertEqual(ys.export(self.pc)["follows"][LIST]["at"], 1_700_000_000_000)

    def test_history_pictures_exist_on_a_device_that_never_played_the_video(self):
        from watchweb.artwork import Artwork
        with tempfile.TemporaryDirectory() as tmp:
            a = Artwork(Path(tmp) / "a.json", mock.Mock(register=lambda u, *x: u))
            self.assertEqual(a.lookup(f"youtube:{A}")["poster"], f"https://i.ytimg.com/vi/{A}/hqdefault.jpg")
            self.assertIsNone(a.lookup(f"youtube:list:{LIST}"))


class AgeRestricted(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.y = yt.YouTube(Paths(root=root, data=root / "data"), None, None, None, None)

    def test_only_youtube_cookies_are_kept_and_only_a_signed_in_file_is_taken(self):
        def line(domain, name):
            return "\t".join([domain, "TRUE", "/", "TRUE", "0", name, "v"])
        with self.assertRaises(ValueError):
            self.y.set_cookies(line(".youtube.com", "VISITOR_INFO1_LIVE"))
        self.assertFalse(self.y.settings()["signed_in"])
        text = "\n".join(["# Netscape HTTP Cookie File", "#HttpOnly_" + line(".youtube.com", "__Secure-3PSID"),
                          line(".youtube.com", "LOGIN_INFO"),
                          line(".bank.example", "SID"), line(".notyoutube.com", "SID")])
        self.assertTrue(self.y.set_cookies(text)["signed_in"])
        saved = self.y.cookie_file.read_text(encoding="utf-8")
        self.assertIn("__Secure-3PSID", saved)
        self.assertNotIn("bank", saved)
        self.assertNotIn("notyoutube", saved)
        self.assertFalse(self.y.set_cookies("")["signed_in"])

    def test_a_session_youtube_has_ended_is_not_a_sign_in_and_is_never_written_over(self):
        self.y.cookie_file.parent.mkdir(parents=True)
        self.y.cookie_file.write_text(".youtube.com\tTRUE\t/\tTRUE\t0\t__Secure-3PSID\tv\n", encoding="utf-8")
        self.assertFalse(self.y.signed_in())
        jar = self.y._jar("play")
        jar.write_text("rewritten", encoding="utf-8")
        self.assertIn("3PSID", self.y.cookie_file.read_text(encoding="utf-8"))
        self.y.set_cookies("")
        self.assertFalse(jar.exists())

    def test_an_age_refusal_is_not_blamed_on_yt_dlp(self):
        with mock.patch.object(yt.ytdlp, "report_failure") as report:
            self.y._failed("2026.01.01", "ERROR: [youtube] x: Sign in to confirm your age.", "play")
            report.assert_not_called()

    def refused_play(self):
        job = mock.Mock(state="launching", id="j1", embed=None)
        self.y.jobs = mock.Mock(start_local=mock.Mock(return_value=job))
        self.y.web_host = mock.Mock()
        with mock.patch.object(self.y, "skips", return_value=[]), mock.patch.object(self.y, "age_restricted", return_value=True):
            self.y._start(A, None, None, 0.0, {"title": "A talk"}, "A talk")
            job._on_open_failed(2)
            for t in threading.enumerate():
                if t.name == "youtube-diagnose":
                    t.join(5)
        return job

    def test_without_a_sign_in_it_says_so_and_leaves_the_frame_alone(self):
        job = self.refused_play()
        self.assertEqual((job.state, job.message, job.embed), ("failed", yt.AGE_NEEDS_SIGN_IN, None))
        self.y.jobs.relaunch.assert_not_called()

    def test_with_a_sign_in_the_player_opens_again_with_it(self):
        self.y.cookie_file.parent.mkdir(parents=True)
        self.y.cookie_file.write_text(".youtube.com\tTRUE\t/\tTRUE\t0\tLOGIN_INFO\tv\n", encoding="utf-8")
        with mock.patch.object(self.y, "skips", return_value=[]):
            self.refused_play()
        extra = self.y.jobs.relaunch.call_args.kwargs["extra"]
        jar = self.y.cookie_file.with_name("youtube-cookies.play.txt")
        self.assertIn(f"--ytdl-raw-options-append=cookies={jar}", extra)
        first = self.y.jobs.start_local.call_args.kwargs["extra"]
        self.assertFalse(any("cookies=" in x for x in first))


class StartingSooner(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.paths = Paths(root=root, data=root / "data")
        self.y = yt.YouTube(self.paths, None, None, None, None)

    def test_a_prepared_answer_is_used_until_it_is_old(self):
        self.y.info_dir.mkdir(parents=True)
        f = self.y._info_file(A)
        f.write_text("{}", encoding="utf-8")
        self.assertEqual(self.y._prepared(A), f)
        old = time.time() - yt.INFO_TTL_S - 60
        os.utime(f, (old, old))
        self.assertIsNone(self.y._prepared(A))

    def test_an_age_restricted_video_is_remembered_and_never_prepared(self):
        self.y._remember_restricted(A)
        again = yt.YouTube(self.paths, None, None, None, None)
        self.assertIn(A, again._restricted)
        with mock.patch.object(yt.ytdlp, "command", return_value=["yt-dlp"]):
            self.assertEqual(again.prefetch(A), {"started": False})

    def test_a_slow_sponsorblock_does_not_hold_up_the_start(self):
        with mock.patch.object(yt, "SKIPS_WAIT_S", 0.05), mock.patch.object(self.y, "skips", lambda v: time.sleep(1) or [1]):
            started = time.time()
            self.assertEqual(self.y._skips_soon(A), [])
            self.assertLess(time.time() - started, 0.5)
