"""Search across providers without the bridge: slow providers, the cache, cooldowns and release
fallback, with only the bridge's answers faked."""

from __future__ import annotations

import asyncio
import os
import time
import unittest
from unittest import mock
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

    async def test_a_listing_survives_a_restart_of_the_bridge(self):
        asked = []

        def releases(args):
            asked.append(args)
            if len(asked) == 1:
                raise VideoError("the bridge stopped", 503, "bridge_stopped")
            return [release("a.mkv", 1080)]

        v = service({"releases": releases})
        v._last_filename = lambda *_: None
        r = await v.releases("dudefilms", "/series/x/", 1, 3)
        self.assertEqual([x["filename"] for x in r["items"]], ["a.mkv"])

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

    def test_each_site_settles_on_an_address_that_serves_it(self):
        # 2026-12-08: the list named new5.moviesdrive.cyou, which answered 302 to itself; new6 served the site.
        # KMMovies is in no list: its old address redirects to the new one. A list may also name google.com.
        from watchtracker.adapters import moviebox as adapter
        pages = {"https://new5.moviesdrive.cyou/": (302, "https://new5.moviesdrive.cyou/", ""),
                 "https://new6.moviesdrive.cyou/": (200, "", "<title>MoviesDrive</title>"),
                 "https://new17.hdhub4u.cl/": (200, "", "<title>HDHub4u</title>"),
                 "https://new10.movies4u.garden/": (302, "https://new10.movies4u.garden/", ""),   # nothing serves it
                 "https://kmmovies.autos/": (301, "https://kmmovies.casa/", ""),
                 "https://kmmovies.casa/": (200, "", "<title>KMMovies</title>"),
                 "https://new3.dudefilms.tours/": (302, "https://www.google.com/", ""),           # sent off the site
                 "https://dudefilms.tours/": (200, "", "dudefilms")}
        probe = lambda url, timeout: pages.get(url)
        healed = adapter.heal_hub_urls({"MOVIEBOX_MOVIESDRIVE_URL": "https://new5.moviesdrive.cyou/",
                                        "MOVIEBOX_HDHUB4U_URL": "https://new17.hdhub4u.cl/",
                                        "MOVIEBOX_MOVIES4U_URL": "https://new10.movies4u.garden/",
                                        "MOVIEBOX_KMMOVIES_URL": "https://kmmovies.autos/",
                                        "MOVIEBOX_DUDEFILMS_URL": "https://new3.dudefilms.tours/"}, probe=probe,
                                       more={"MOVIEBOX_DUDEFILMS_URL": ["https://dudefilms.tours/"]})
        self.assertEqual(healed, {"MOVIEBOX_MOVIESDRIVE_URL": "https://new6.moviesdrive.cyou/",
                                  "MOVIEBOX_HDHUB4U_URL": "https://new17.hdhub4u.cl/",
                                  "MOVIEBOX_MOVIES4U_URL": "https://new10.movies4u.garden/",
                                  "MOVIEBOX_KMMOVIES_URL": "https://kmmovies.casa/",
                                  "MOVIEBOX_DUDEFILMS_URL": "https://dudefilms.tours/"})

    def test_a_landing_page_without_a_sitemap_is_not_the_site(self):
        # 2026-12-09: 1vegamovies.shop says "Vegamovies" but is a signpost; its sitemap is a 404.
        from watchtracker import hubdomains
        pages = {"https://1vegamovies.shop/": (200, "", "<title>Vegamovies | Get all latest updates</title>"),
                 "https://1vegamovies.shop/sitemap.xml": (404, "", ""),
                 "https://1vegamovies.shop/sitemap_index.xml": (404, "", ""),
                 "https://new2.zinkmovies.casa/": (200, "", "<title>ZinkMovies</title>"),     # Rank Math: index only
                 "https://new2.zinkmovies.casa/sitemap.xml": (404, "", ""),
                 "https://new2.zinkmovies.casa/sitemap_index.xml": (200, "", "<sitemapindex/>"),
                 "https://vegamoviez.cv/": (200, "", "<title>Vegamovies</title>"),
                 "https://vegamoviez.cv/sitemap.xml": (301, "https://vegamoviez.cv/sitemap_index.xml", "")}
        probe = lambda url, timeout: pages.get(url)
        self.assertEqual(hubdomains.settle("MOVIEBOX_VEGAMOVIES_URL", ["https://1vegamovies.shop/", "https://vegamoviez.cv/"],
                                           probe_fn=probe), "https://vegamoviez.cv/")
        self.assertEqual(hubdomains.settle("MOVIEBOX_ZINKMOVIES_URL", ["https://new2.zinkmovies.casa/"], probe_fn=probe),
                         "https://new2.zinkmovies.casa/")
        self.assertFalse(hubdomains._no_sitemap("https://new2.zinkmovies.casa/", 5, probe))
        self.assertTrue(hubdomains._no_sitemap("https://1vegamovies.shop/", 5, probe))
        # The site's own host is named "vegamoviez": the list entry and the built-in address both count.
        self.assertEqual(hubdomains.from_list({"vegamovies": "https://vegamoviez.cv"}),
                         {"MOVIEBOX_VEGAMOVIES_URL": "https://vegamoviez.cv/"})

    def test_a_bad_connection_does_not_replace_the_address_that_worked(self):
        # Nothing answers (the viewer's connection is down): the last good address stays, not the list's.
        from watchtracker import hubdomains
        var = "MOVIEBOX_MOVIESDRIVE_URL"
        lists = ["https://new5.moviesdrive.cyou/", "https://new6.moviesdrive.cyou/"]
        dead = lambda url, timeout: None
        self.assertEqual(hubdomains.settle_all({var: lists}, probe_fn=dead, keep={var: lists[1]}), {var: lists[1]})
        self.assertEqual(hubdomains.settle_all({var: lists}, probe_fn=dead), {var: lists[0]})

    def test_the_file_hosts_addresses_come_from_the_lists(self):
        from watchtracker import hubdomains
        listed = hubdomains.from_list({"hubcloud": "https://hubcloud.mov", "vcloud": "https://evil.example"})
        self.assertEqual(listed, {"MOVIEBOX_HUBCLOUD_URL": "https://hubcloud.mov/"})
        got = hubdomains.file_hosts_from([{}, listed], {"MOVIEBOX_VCLOUD_URL": "https://vcloud.old/"})
        self.assertEqual(got, {"MOVIEBOX_HUBCLOUD_URL": "https://hubcloud.mov/", "MOVIEBOX_VCLOUD_URL": "https://vcloud.old/",
                               "MOVIEBOX_GDFLIX_URL": "https://new11.gdflix.io/"})

    def test_a_filtered_dns_answer_is_asked_again_publicly(self):
        from unittest import mock
        from watchtracker import hubdomains
        with mock.patch("socket.gethostbyname_ex", return_value=("restricted.rpz.airtelspam.com", [], ["13.127.247.216"])), \
                mock.patch.object(hubdomains, "_doh", return_value=["104.21.1.1"]) as doh:
            self.assertEqual(hubdomains.resolve("kmmovies.autos"), ["104.21.1.1"])
            doh.assert_called_once()
        with mock.patch("socket.gethostbyname_ex", return_value=("x.example", [], ["172.67.1.1"])), \
                mock.patch.object(hubdomains, "_doh", side_effect=AssertionError("network")):
            self.assertEqual(hubdomains.resolve("x.example"), ["172.67.1.1"])

    def test_candidates_come_from_both_lists_the_last_good_and_the_built_in_one(self):
        from watchtracker import hubdomains
        c = hubdomains.candidates_from([{"MOVIEBOX_MOVIESDRIVE_URL": "https://new5.moviesdrive.cyou/"}, {}],
                                       {"MOVIEBOX_MOVIESDRIVE_URL": "https://new6.moviesdrive.cyou/"})
        self.assertEqual(c["MOVIEBOX_MOVIESDRIVE_URL"], ["https://new5.moviesdrive.cyou/", "https://new6.moviesdrive.cyou/",
                                                         "https://new1.moviesdrive.cyou/"])
        self.assertEqual(c["MOVIEBOX_KMMOVIES_URL"], ["https://kmmovies.autos/"])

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

    async def test_a_slow_file_host_does_not_bench_the_release(self):
        def play(args):
            raise VideoError("too slow", 502, args["release_id"])

        for code, down in (("timeout", False), ("no_stream", True)):
            v = self.setup([release("a.mkv", 1080, code)], play)
            await self.start(v, self.job(), "a.mkv")
            self.assertEqual(v.is_down("hdhub4u", "a.mkv"), down, code)

    async def test_after_two_hub_failures_moviebox_is_tried_first(self):
        # 2026-12-12: all four tries went to hub sites sharing one file host; MovieBox's copy was never asked.
        def play(args):
            if args["release_id"].startswith("f"):
                raise VideoError("dead", 502, "no_stream")
            return {"pid": 5, "title": "X"}

        v = self.setup([release(f"f{i}.mkv", 1080) for i in range(6)], play)
        job = self.job()
        listing = v._fallback_candidates

        async def with_moviebox(j):
            mine = v._shape_release("moviebox", "9", 0, 0, release("mb.mkv", 1080), 1)
            return [*await listing(j), ("moviebox", mine)]
        v._fallback_candidates = with_moviebox
        await self.start(v, job, "f0.mkv")
        self.assertEqual(job._tried[-1], "moviebox|mb.mkv")
        self.assertLessEqual(len(job._tried), 3)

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

    def test_a_phone_streams_a_file_of_sensible_size(self):
        with mock.patch.dict(os.environ, {"WATCHWEB_PLATFORM": "android-phone"}):
            g = mb.grade_release
            remux = g("fourkhdhub", "Film 1080p BluRay REMUX", 1080, 30_000_000_000)
            bluray = g("fourkhdhub", "Film 1080p BluRay x264", 1080, 12_000_000_000)
            web = g("movies4u", "Film 1080p WEB-DL", 1080, 2_500_000_000)
            small = g("movies4u", "Film 1080p WEB-DL x265", 1080, 1_500_000_000)
            uhd = g("fourkhdhub", "Film 2160p WEB-DL HDR", 2160, 20_000_000_000)
            hd = g("movies4u", "Film 720p WEB-DL", 720, 1_000_000_000)
        order = sorted([remux, uhd, hd, small, bluray, web], key=lambda x: x["rank"], reverse=True)
        self.assertEqual(order, [web, small, bluray, remux, uhd, hd])

    def test_a_tv_streams_what_its_line_carries(self):
        # Dune: Part Two's versions (2026-12-18); the 69.7 GB 4K remux stalled after 11 s on a 12 Mbit/s line.
        saved = dict(mb._line)
        try:
            with mock.patch.dict(os.environ, {"WATCHWEB_PLATFORM": "android-tv"}):
                def rank_at(bps):
                    mb._line.update(bps=bps, path=None)
                    g = mb.grade_release
                    vs = {"4k-remux": g("fourkhdhub", "Dune 2160p UHD BluRay REMUX DV", 2160, 69_700_000_000),
                          "1080-remux": g("fourkhdhub", "Dune 1080p BluRay REMUX", 1080, 32_300_000_000),
                          "4k-bluray": g("fourkhdhub", "Dune 2160p BluRay DV x265", 2160, 36_300_000_000),
                          "1080-bluray-265": g("fourkhdhub", "Dune 1080p BluRay 10bit x265", 1080, 8_700_000_000),
                          "4k-web": g("vegamovies", "Dune 2160p AMZN WEB-DL x265", 2160, 20_400_000_000),
                          "1080-web": g("hdhub4u", "Dune 1080p WEB-DL", 1080, 9_300_000_000)}
                    return sorted(vs, key=lambda k: vs[k]["rank"], reverse=True)
                self.assertEqual(rank_at(12_000_000)[:2], ["1080-bluray-265", "1080-web"])
                self.assertEqual(rank_at(None)[0], "1080-bluray-265")             # not measured yet: 12 Mbit/s
                self.assertEqual(rank_at(40_000_000)[:2], ["1080-remux", "1080-bluray-265"])  # a fast line: as on a computer
                self.assertEqual(rank_at(1_000_000)[0], "1080-bluray-265")       # nothing fits: the smallest
        finally:
            mb._line.clear(); mb._line.update(saved)

    def test_the_line_speed_is_kept(self):
        import tempfile
        from pathlib import Path
        saved = dict(mb._line)
        try:
            with tempfile.TemporaryDirectory() as d:
                p = Path(d) / "web" / "line.json"
                mb._line.update(bps=None, path=None, saved=0.0, saved_bps=None)
                mb.set_line_store(p)
                mb.note_line_speed(20_000_000)
                mb._line.update(bps=None, saved_bps=None)
                mb.set_line_store(p)
                self.assertEqual(mb._line["bps"], 20_000_000)
                mb.note_line_speed(50)                                          # nonsense is ignored
                self.assertEqual(mb._line["bps"], 20_000_000)
        finally:
            mb._line.clear(); mb._line.update(saved)


if __name__ == "__main__":
    unittest.main()


class EpisodeTitledFiles(unittest.IsolatedAsyncioTestCase):
    """MovieBox names Panchayat's files after their episodes ("Case-Mukadma S04E01"): not another show's files.
    Its "The Night Manager" id served "Zakhm" files for every episode: those are."""

    def svc(self, names):
        def releases(args):
            n = names(args["episode"])
            return [{"release_id": f"r{args['episode']}", "filename": f"{n} S04E{args['episode']:02d} 1080p hevc",
                     "quality": "1080p", "resolution": 1080}]
        v = service({"releases": releases})
        v._titles[("moviebox", "9")] = "Panchayat S1-S5"

        async def wanted(*a):
            return None
        v._wanted = wanted
        return v

    async def test_names_that_change_per_episode_are_episode_titles(self):
        v = self.svc(lambda e: {1: "Case-Mukadma", 2: "Neeyat", 3: "Jaanch"}.get(e, "x"))
        r = await v.releases("moviebox", "9", 4, 1)
        self.assertIsNone(r["items"][0]["other_title"])
        self.assertEqual(r["items"][0]["rank"][0], 1)

    async def test_a_name_on_every_episode_is_another_title(self):
        v = self.svc(lambda e: "Zakhm")
        r = await v.releases("moviebox", "9", 4, 2)
        self.assertEqual(r["items"][0]["other_title"], "Zakhm")


class EpisodesFromThePlayer(unittest.IsolatedAsyncioTestCase):
    """2026-12-08: a finished episode just closed the player; Next / the episode list did nothing for MovieBox titles."""

    def setUp(self):
        from unittest import mock
        from watchtracker import player_ctl
        self.sent, self.goto = [], None

        def request(pipe, command, timeout=0):
            self.sent.append(command)
            if command[:2] == ["get_property", "user-data/wt/goto"]:
                if self.goto is None:
                    self.job.state = "ended"           # the player quit (at the end of the file)
                    raise player_ctl.PlayerUnreachable("mpv refused: property unavailable")
                return self.goto
            return None
        p = mock.patch.object(player_ctl, "request", side_effect=request)
        p.start()
        self.addCleanup(p.stop)

        def details(args):
            return {"seasons": [{"number": 4, "episodes": [{"number": e} for e in (1, 2, 3)]},
                                {"number": 5, "episodes": [{"number": 1}]}]}
        self.v = service({"details": details})
        self.v._titles[("moviesdrive", "/series/panchayat/")] = "Panchayat"
        self.v.session_eof = lambda sid: True
        self.started = []
        self.v._start_episode = lambda job, target, playing: self.started.append((target, playing)) or \
            SimpleNamespace(state="playing")
        self.rel = SimpleNamespace(provider="hdhub4u", subject="/series/panchayat/", filename="Panchayat S04E03 1080p.mkv",
                                   info={"resolution": 1080, "tier": "WEB-DL"})

    def job(self, episode):
        self.job = Job(id="j1", kind="video", target={"video": {"provider": "moviesdrive", "subject": "/series/panchayat/",
                                                                "season": 4, "episode": episode, "identity": "x"}},
                       label="Panchayat", start=0.0, state="playing", pid=42, session_id="s1")
        return self.job

    async def test_the_end_of_a_season_plays_the_next_seasons_first_episode_in_the_same_quality(self):
        await self.v._episode_session(self.job(3), self.rel, 42)
        nav = next(c[2] for c in self.sent if c[:2] == ["set_property", "user-data/wt/nav"])
        self.assertEqual([i["label"] for i in nav["items"]], ["Episode 1", "Episode 2", "Episode 3", "Season 5, episode 1"])
        self.assertEqual(nav["current"], 3)
        (target, playing), = self.started
        self.assertEqual(target, (5, 1))
        self.assertEqual((playing["provider"], playing["resolution"], playing["exact"]), ("hdhub4u", 1080, False))

    async def test_an_episode_picked_in_the_player_is_played(self):
        self.goto = 1
        await self.v._episode_session(self.job(3), self.rel, 42)
        self.assertEqual(self.started[0][0], (4, 1))
        self.assertIn(["set_property", "pause", True], self.sent)      # held until the new one plays

    async def test_closed_before_the_end_nothing_follows(self):
        self.v.session_eof = lambda sid: False
        await self.v._episode_session(self.job(2), self.rel, 42)
        self.assertEqual(self.started, [])
