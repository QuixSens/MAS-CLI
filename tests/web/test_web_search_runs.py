"""Search across providers without the bridge: slow providers, the cache, cooldowns and release
fallback, with only the bridge's answers faked."""

from __future__ import annotations

import asyncio
import time
import unittest
from types import SimpleNamespace

from watchweb import moviebox as mb
from watchweb.jobs import Job
from watchweb.moviebox import Cooldowns, VideoError, VideoService


class FakeBridge:
    generation = 1

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    async def acall(self, op, timeout=45.0, **args):
        self.calls.append((op, args))
        answer = self.answers[args.get("provider")] if op == "search" else self.answers[op]
        if callable(answer):
            answer = answer(args)
        if isinstance(answer, tuple):
            await asyncio.sleep(answer[0])
            answer = answer[1]
        if isinstance(answer, VideoError):
            raise answer
        return answer


class FakeImages:
    def register(self, url, width=None):
        return None


def hit(title, subject="1", kind="movie"):
    return {"id": {"provider": "moviebox", "value": subject}, "title": title, "media_type": kind, "year": "2020"}


class _Service(VideoService):
    bridge = property(lambda self: self._bridge)


def service(answers):
    v = _Service.__new__(_Service)
    v.images, v.artwork = FakeImages(), None
    v.available = True
    v._bridge = FakeBridge(answers)
    v._lock = __import__("threading").Lock()
    v._searches, v._single_searches, v._groups, v._meta, v._titles = {}, {}, {}, {}, {}
    v._group_query, v._season_cache = {}, {}
    v._rel, v._cap, v._ids = {}, {}, __import__("itertools").count(1)
    v.cooldowns = Cooldowns()
    v._down = {}
    return v


def nothing(**over):
    return {p: [] for p in mb.PROVIDERS} | over


class SearchRuns(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._first = mb.SEARCH_FIRST_S
        mb.SEARCH_FIRST_S = 0.05
        self.addCleanup(setattr, mb, "SEARCH_FIRST_S", self._first)

    async def test_a_slow_provider_does_not_hold_up_the_others(self):
        v = service(nothing(moviebox=[hit("Dune")], dudefilms=(0.3, [])))
        started = time.monotonic()
        first = await v.search_all("dune")
        self.assertLess(time.monotonic() - started, 0.25)
        self.assertEqual([i["title"] for i in first["items"]], ["Dune"])
        self.assertEqual(first["pending"], ["dudefilms"])
        self.assertNotIn("dudefilms", first["sources"])

    async def test_asking_again_returns_what_has_arrived_without_new_requests(self):
        late = {"id": {"provider": "dudefilms", "value": "/dune/"}, "title": "Dune", "media_type": "movie", "year": "2020"}
        v = service(nothing(dudefilms=(0.1, [late])))
        await v.search_all("dune")
        calls = len(v._bridge.calls)
        await asyncio.sleep(0.15)
        again = await v.search_all("dune")
        self.assertEqual(again["pending"], [])
        self.assertEqual(len(again["items"]), 1)
        self.assertEqual(len(v._bridge.calls), calls)

    async def test_a_repeat_search_is_answered_from_the_cache_whatever_the_case(self):
        v = service(nothing(moviebox=[hit("Dune")]))
        await v.search_all("dune")
        calls = len(v._bridge.calls)
        again = await v.search_all("DUNE")
        self.assertEqual(len(v._bridge.calls), calls)
        self.assertEqual(len(again["items"]), 1)

    async def test_a_search_with_a_failure_is_repeated_sooner(self):
        v = service(nothing(dudefilms=VideoError("down", 502, "provider")))
        await v.search_all("dune")
        calls = len(v._bridge.calls)
        v._searches["dune"].started -= mb.SEARCH_FAILED_CACHE_S + 1
        await v.search_all("dune")
        self.assertGreater(len(v._bridge.calls), calls)

    async def test_a_provider_that_keeps_failing_is_skipped_and_reported(self):
        v = service(nothing(dudefilms=VideoError("down", 502, "provider")))
        for q in ("a", "b", "c"):
            r = await v.search_all(q)
            self.assertEqual(r["sources"]["dudefilms"]["code"], "provider")
        calls = sum(1 for _, a in v._bridge.calls if a.get("provider") == "dudefilms")
        r = await v.search_all("d")
        self.assertEqual(r["sources"]["dudefilms"]["code"], "cooling")
        self.assertEqual(sum(1 for _, a in v._bridge.calls if a.get("provider") == "dudefilms"), calls)

    async def test_no_hits_is_not_a_failure(self):
        v = service(nothing())
        for q in ("a", "b", "c", "d"):
            r = await v.search_all(q)
        self.assertEqual(r["sources"]["dudefilms"], "ok")


def show(provider, subject, title, year):
    return {"id": {"provider": provider, "value": subject}, "title": title, "media_type": "series", "year": year}


class TitlePageCopies(unittest.IsolatedAsyncioTestCase):
    """The Night Manager (2023): its title page listed only MovieBox and Movies4u."""

    def setUp(self):
        self._first = mb.SEARCH_FIRST_S
        mb.SEARCH_FIRST_S = 0.05
        self.addCleanup(setattr, mb, "SEARCH_FIRST_S", self._first)

    async def test_a_slow_source_joins_the_title_page_when_asked_again(self):
        v = service(nothing(moviebox=[show("moviebox", "35", "The Night Manager [Hindi]", "2023")],
                            movies4u=[show("movies4u", "/nm/", "The Night Manager", "2023")],
                            hdhub4u=(0.2, [show("hdhub4u", "/nm/", "The Night Manager", None)])))
        await v.search_all("night manager")          # the visitor opens the title before HDHub4u answers
        first = await v.copies("moviebox", "35")
        self.assertEqual(first["pending"], ["hdhub4u"])
        self.assertEqual({c["provider"] for c in first["items"]}, {"moviebox", "movies4u"})
        calls = len(v._bridge.calls)
        await asyncio.sleep(0.25)
        again = await v.copies("moviebox", "35")
        self.assertEqual(again["pending"], [])
        self.assertEqual({c["provider"] for c in again["items"]}, {"moviebox", "movies4u", "hdhub4u"})
        self.assertEqual(len(v._bridge.calls), calls)   # the cached run answered: no provider asked twice

    async def test_seasons_only_another_copy_has_reach_the_title_page(self):
        """Panchayat (2026-12-03): MovieBox listed Seasons 1-4, HDHub4u Season 5 too; S5 could not be picked."""
        def season(n, eps):
            return {"number": n, "episodes": [{"number": e, "title": None, "overview": None} for e in eps]}

        def details(args):
            if args["provider"] == "hdhub4u":
                return {"seasons": [season(4, [1, 2, 9]), season(5, [1, 2])]}
            raise VideoError("down")                       # a failing copy hides nothing else
        v = service(nothing(moviebox=[show("moviebox", "21", "Panchayat [Hindi] S4", "2025")],
                            hdhub4u=[show("hdhub4u", "/series/panchayat/", "Panchayat", "2020")],
                            dudefilms=[show("dudefilms", "/series/panchayat/", "Panchayat", "2020")],
                            details=details))
        await v.search_all("panchayat")
        r = await v.copy_seasons("moviebox", "21")
        self.assertEqual([(s["number"], [e["number"] for e in s["episodes"]]) for s in r["seasons"]],
                         [(4, [1, 2, 9]), (5, [1, 2])])
        asked = len(v._bridge.calls)
        await v.copy_seasons("moviebox", "21")
        self.assertEqual(len(v._bridge.calls), asked + 1)   # HDHub4u's answer is cached; only the failed one is asked again

    async def test_a_title_opened_from_history_is_searched_without_its_language_tag(self):
        def by_query(found):
            return lambda args: found if args["q"] == "The Night Manager" else []
        v = service(nothing(moviebox=lambda args: [show("moviebox", "35", "The Night Manager [Hindi]", "2023")],
                            hdhub4u=by_query([show("hdhub4u", "/nm/", "The Night Manager", None)]),
                            dudefilms=by_query([show("dudefilms", "/nm/", "The Night Manager", None)])))
        v._meta[("moviebox", "35")] = {"title": "The Night Manager [Hindi]", "year": 2023, "series": True}
        await asyncio.sleep(0)
        r = await v.copies("moviebox", "35")
        for _ in range(5):
            if not r["pending"]:
                break
            await asyncio.sleep(0.05)
            r = await v.copies("moviebox", "35")
        self.assertEqual({c["provider"] for c in r["items"]}, {"moviebox", "hdhub4u", "dudefilms"})
        self.assertTrue(all(a["q"] == "The Night Manager" for op, a in v._bridge.calls if op == "search"))


class DhindoraCopies(unittest.IsolatedAsyncioTestCase):
    """Dhindora (2026-11-28): the title page's sources must not depend on which audio was opened first or
    on a narrower search run since. Real listings: MovieBox has the original, its Hindi dub and an empty
    placeholder; the hub sites spell it the same way MovieBox does."""

    def setUp(self):
        self._first = mb.SEARCH_FIRST_S
        mb.SEARCH_FIRST_S = 0.05
        self.addCleanup(setattr, mb, "SEARCH_FIRST_S", self._first)

    def answers(self):
        wide = {"moviebox": [show("moviebox", "8482", "Dhindora [Hindi] S1-S2", "2021"),
                             show("moviebox", "5093", "Dhindora S1-S2", "2021"),
                             show("moviebox", "6315", "Dhindora", "2021")],
                "hdhub4u": [show("hdhub4u", "/series/dhindora/", "Dhindora", "2021")],
                "moviesdrive": [show("moviesdrive", "/series/dhindora/", "Dhindora", "2021")]}
        narrow = {"moviebox": [show("moviebox", "5093", "Dhindora S1-S2", "2021"),
                               show("moviebox", "8482", "Dhindora [Hindi] S1-S2", "2021")]}
        return {p: (lambda a, p=p: (narrow if "season" in a["q"].lower() else wide).get(p, [])) for p in mb.PROVIDERS}

    async def test_every_audio_sees_the_same_sources(self):
        v = service(self.answers())
        await v.search_all("Dhindhora")
        want = {("moviebox", "5093"), ("moviebox", "8482"), ("moviebox", "6315"), ("hdhub4u", "/series/dhindora/"),
                ("moviesdrive", "/series/dhindora/")}
        for subject in ("5093", "8482", "5093"):
            r = await v.copies("moviebox", subject)
            self.assertEqual({(c["provider"], c["subject"]) for c in r["items"]}, want, subject)

    async def test_a_narrower_search_does_not_shrink_a_known_group(self):
        v = service(self.answers())
        await v.search_all("Dhindhora")
        await v.search_all("Dhindhora Season 2")           # finds MovieBox's two listings only
        r = await v.copies("moviebox", "5093")
        self.assertIn(("moviesdrive", "/series/dhindora/"), {(c["provider"], c["subject"]) for c in r["items"]})
        self.assertEqual(len(v._groups[("moviebox", "5093")]), 5)     # the playback fallback walks all of them


class ReleaseCompleteness(unittest.IsolatedAsyncioTestCase):
    """A source that could not read everything says so (`incomplete`), so the page asks again."""

    async def test_the_bridge_reason_reaches_the_page_and_an_old_bare_list_still_works(self):
        rel = {"release_id": "r1", "filename": "Dhindora S02E01 – 2160p [3.09 GB]", "quality": "2160p", "resolution": 2160}
        v = service({"releases": {"items": [rel], "incomplete": "the catalog index is being refreshed"}})
        v._last_filename = lambda *_: None
        r = await v.releases("moviesdrive", "/series/dhindora/", 2, 1)
        self.assertEqual(r["incomplete"], "the catalog index is being refreshed")
        self.assertEqual([x["quality"] for x in r["items"]], ["2160p"])
        v._bridge.answers["releases"] = [rel]                 # an Android .so built before this change
        r = await v.releases("moviesdrive", "/series/dhindora/", 2, 1)
        self.assertIsNone(r["incomplete"])
        self.assertEqual(len(r["items"]), 1)

    async def test_every_listing_is_logged_with_its_outcome(self):
        v = service({"releases": {"items": [], "incomplete": "2 page(s) could not be read"}})
        v._last_filename = lambda *_: None
        with self.assertLogs("watchweb.moviebox", "INFO") as logs:
            await v.releases("movies4u", "/series/x/", 1, 3)
        line = next(m for m in logs.output if "op=releases" in m)
        self.assertIn("result=partial s1e3 n=0", line)
        self.assertIn("could not be read", line)


class HubDomains(unittest.TestCase):
    """The hub sites' current domains reach the bridge (2026-11-06: every built-in one was dead)."""

    def test_only_https_hosts_named_after_the_site_are_taken(self):
        from watchtracker.adapters import moviebox as adapter
        urls = adapter.hub_urls_from({"HDHUB4u": "https://new11.hdhub4u.cl", "movies4u": "https://new5.movies4u.garden/x",
                                      "moviesdrive": "http://new1.moviesdrive.cyou", "dudefilms": "https://evil.example",
                                      "4khdhub": "https://4khdhub.one:8443", "toonstream": "https://toonstream.vip"})
        self.assertEqual(urls, {"MOVIEBOX_HDHUB4U_URL": "https://new11.hdhub4u.cl/",
                                "MOVIEBOX_MOVIES4U_URL": "https://new5.movies4u.garden/"})

    def test_the_cached_list_fills_the_environment_but_an_explicit_override_wins(self):
        import json
        import os
        import tempfile
        from pathlib import Path
        from unittest import mock
        from watchtracker.adapters import moviebox as adapter
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            paths = SimpleNamespace(cache=root / "cache", tmp=root / "tmp", logs=root / "logs", apps_state=root / "state",
                                    mpv_exe=root / "mpv.exe", mpv_dir=root)
            adapter.hub_domains_path(paths).parent.mkdir(parents=True)
            adapter.hub_domains_path(paths).write_text(json.dumps(
                {"MOVIEBOX_HDHUB4U_URL": "https://new11.hdhub4u.cl/", "MOVIEBOX_MOVIES4U_URL": "https://new5.movies4u.garden/"}))
            with mock.patch.dict(os.environ, {"MOVIEBOX_MOVIES4U_URL": "https://mine.movies4u.test/"}):
                env = adapter.child_env(paths)
            self.assertEqual(env["MOVIEBOX_HDHUB4U_URL"], "https://new11.hdhub4u.cl/")
            self.assertEqual(env["MOVIEBOX_MOVIES4U_URL"], "https://mine.movies4u.test/")
            # A fresh cache is not fetched again.
            with mock.patch("urllib.request.urlopen", side_effect=AssertionError("network")):
                self.assertFalse(adapter.refresh_hub_domains(paths))


class SearchTitle(unittest.TestCase):
    def test_it_drops_what_the_sources_titles_lack(self):
        from watchtracker.works import search_title
        self.assertEqual(search_title("The Night Manager [Hindi] S1-S2"), "The Night Manager")
        self.assertEqual(search_title("Dune (2021)"), "Dune")
        self.assertEqual(search_title("Mission: Impossible (Hindi Dubbed)"), "Mission: Impossible")
        self.assertEqual(search_title("Spider-Man (Part 2)"), "Spider-Man (Part 2)")   # not a language tag


class CooldownClock(unittest.TestCase):
    def test_it_tries_again_after_the_wait_and_success_clears_it(self):
        now = [0.0]
        c = Cooldowns(after=2, seconds=100, clock=lambda: now[0])
        c.record("x", False)
        self.assertEqual(c.remaining("x"), 0)
        c.record("x", False)
        self.assertEqual(c.remaining("x"), 100)
        now[0] = 101
        self.assertEqual(c.remaining("x"), 0)
        c.record("x", True)
        c.record("x", False)
        self.assertEqual(c.remaining("x"), 0)


def release(name, resolution, rid=None):
    return {"release_id": rid or name, "filename": name, "quality": f"{resolution}p", "resolution": resolution}


class ReleaseFallback(unittest.IsolatedAsyncioTestCase):
    def job(self):
        return Job(id="j1", kind="video", target={"video": {"provider": "hdhub4u", "subject": "/x/", "season": 0,
                                                             "episode": 0, "identity": "k"}},
                   label="X", start=0.0, state="resolving")

    def setup(self, releases, play):
        v = service({"releases": releases, "play": play})
        v.jobs = SimpleNamespace(ensure_daemon=lambda: None, attach=lambda job, pid: setattr(job, "pid", pid))
        v.resume_for = lambda *_: None
        v._last_filename = lambda *_: None
        v.bridge_env = {}
        v.paths = None
        return v

    async def start(self, v, job, name):
        res = await v.releases("hdhub4u", "/x/", 0, 0)
        token = next(r["release_id"] for r in res["items"] if r["filename"] == name)
        await v._run(job, token, None, False)

    async def test_a_dead_release_moves_to_the_next_of_the_same_or_better_quality(self):
        plays = []

        def play(args):
            plays.append(args["release_id"])
            if len(plays) == 1:
                raise VideoError("link is dead", 502, "no_stream")
            return {"pid": 77, "title": "X"}

        v = self.setup([release("a-1080.mkv", 1080), release("b-720.mkv", 720), release("c-2160.mkv", 2160),
                        release("d-1080.mkv", 1080)],
                       lambda a: play(a))
        job = self.job()
        await self.start(v, job, "a-1080.mkv")
        self.assertEqual(job.state, "launching")
        self.assertEqual(job.pid, 77)
        self.assertEqual(job._tried, ["hdhub4u|a-1080.mkv", "hdhub4u|d-1080.mkv"])
        self.assertEqual(job.details[0]["provider"], "HDHub4u")
        self.assertIn("link is dead", job.details[0]["reason"])
        self.assertTrue(any(e["kind"] == "status" and "d-1080.mkv" in e["message"] for e in job.events))

    async def test_it_never_drops_quality_by_itself(self):
        def play(args):
            raise VideoError("link is dead", 502, "no_stream")

        v = self.setup([release("a-1080.mkv", 1080), release("b-720.mkv", 720)], lambda a: play(a))
        job = self.job()
        await self.start(v, job, "a-1080.mkv")
        self.assertEqual(job.state, "failed")
        self.assertEqual(job._tried, ["hdhub4u|a-1080.mkv"])
        self.assertTrue(any("lower-quality" in d["reason"] for d in job.details))

    async def test_attempts_are_limited(self):
        def play(args):
            raise VideoError("dead", 502, "no_stream")

        v = self.setup([release(f"f{i}.mkv", 1080) for i in range(8)], lambda a: play(a))
        job = self.job()
        await self.start(v, job, "f0.mkv")
        self.assertEqual(job.state, "failed")
        self.assertEqual(len(job._tried), mb.MAX_RELEASE_ATTEMPTS)

    async def test_errors_that_a_new_file_cannot_fix_do_not_walk(self):
        def play(args):
            raise VideoError("mpv is broken", 500, "player")

        v = self.setup([release("a.mkv", 1080), release("b.mkv", 1080)], lambda a: play(a))
        job = self.job()
        await self.start(v, job, "a.mkv")
        self.assertEqual(job.state, "failed")
        self.assertEqual(job._tried, ["hdhub4u|a.mkv"])

    async def test_it_falls_back_to_another_sources_copy_and_marks_the_dead_one_down(self):
        # The Night Manager (2023), 2026-11-08: Movies4u's 1080p was dead; MovieBox had a 1080p too.
        lists = {"hdhub4u": [release("m4u-1080.mkv", 1080), release("m4u-720.mkv", 720)],
                 "moviebox": [release("mb-1080.mp4", 1080), release("mb-480.mp4", 480)]}
        plays = []

        def play(args):
            plays.append(args["release_id"])
            if len(plays) == 1:
                raise VideoError("every mirror is down", 502, "no_stream")
            return {"pid": 78, "title": "X"}

        v = self.setup(lambda a: lists[a["provider"]], lambda a: play(a))
        v._groups[("hdhub4u", "/x/")] = [{"provider": "hdhub4u", "subject": "/x/"}, {"provider": "moviebox", "subject": "9"}]
        job = self.job()
        await self.start(v, job, "m4u-1080.mkv")
        self.assertEqual(job.state, "launching")
        self.assertEqual(job._tried, ["hdhub4u|m4u-1080.mkv", "moviebox|mb-1080.mp4"])
        self.assertTrue(any(e["kind"] == "status" and "on MovieBox" in e["message"] for e in job.events))
        # Listed again, the dead release says so and is not suggested.
        res = await v.releases("hdhub4u", "/x/", 0, 0)
        dead = next(r for r in res["items"] if r["filename"] == "m4u-1080.mkv")
        self.assertTrue(dead["down"])
        self.assertNotEqual(res["suggested"], dead["release_id"])


class Grading(unittest.TestCase):
    def test_how_releases_rank(self):
        g = mb.grade_release
        remux = g("fourkhdhub", "Show S01E01 1080p BluRay REMUX AVC DTS-HD MA", 1080, 12_000_000_000)
        web = g("movies4u", "Show S01E01 1080p WEB-DL", 1080, 1_500_000_000)
        mbx = g("moviebox", "Show 1080P", 1080, None)
        uhd = g("fourkhdhub", "Show 2160p WEB-DL HDR", 2160, 20_000_000_000)
        cam = g("dudefilms", "Film (2026) Hindi HQ-HDTC 1080p", 1080, 2_000_000_000)
        self.assertEqual((remux["tier"], web["tier"], cam["tier"]), ("REMUX", "WEB-DL", "Theatre recording"))
        self.assertTrue(cam["theatre"])
        self.assertFalse(g("x", "Cameraman (2020) 1080p WEB-DL", 1080, None)["theatre"])
        order = sorted([web, cam, mbx, uhd, remux], key=lambda x: x["rank"], reverse=True)
        self.assertEqual(order, [remux, uhd, web, mbx, cam])
        # A file naming another show (MovieBox's "The Night Manager" 2023 id serves "Zakhm") ranks last.
        self.assertEqual(mb.names_other_title("Zakhm S01E01 480p hevc", "The Night Manager"), "Zakhm")
        self.assertIsNone(mb.names_other_title("The.Night.Manager.S01.E01.720p.Hindi.WEB-DL.mkv", "The Night Manager"))
        self.assertIsNone(mb.names_other_title(" S01E01 1080p hevc", "The Night Manager"))
        self.assertIsNone(mb.names_other_title("Night Manager 2023 S01E01", "The Night Manager [Hindi]"))
        self.assertIsNone(mb.names_other_title("1080p [1.4GB/E]", "The Night Manager"))
        zakhm = g("moviebox", "Zakhm S01E01 1080p hevc", 1080, None, "The Night Manager")
        self.assertEqual((zakhm["other_title"], zakhm["rank"][0]), ("Zakhm", 0))
        self.assertEqual(mb.choose_release([dict(release("a", 1080), down=True, rank=web["rank"]),
                                            dict(release("b", 720), rank=g("x", "b 720p", 720, None)["rank"])])["filename"], "b")


if __name__ == "__main__":
    unittest.main()
