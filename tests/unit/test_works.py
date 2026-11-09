"""One logical title across MovieBox-TUI providers (watchtracker.works).

  * the same film on MovieBox and 4KHDHub, and a MovieBox dub of it, are one work
  * a series is one work even though 4KHDHub reports its last air year
  * remakes, other films with the same name, films vs series, and titles that
    merely look alike stay apart; incompatible durations veto a match
  * a missing year needs duration evidence
  * nothing in the database changes; records keep their own identity
"""

from __future__ import annotations

import unittest

from tests.helpers import TrackerEnv
from watchtracker import identity
from watchtracker.db import transaction
from watchtracker.works import Title, Works, dubbed, same_work, work_title


class Rules(unittest.TestCase):
    def test_titles_normalise(self):
        self.assertEqual(work_title("Moana [Hindi]"), "moana")
        self.assertEqual(work_title("Spider-Man (Hindi Dubbed)"), "spider man")
        self.assertEqual(work_title("The Fantastic 4: First Steps (2025)"), "fantastic 4 first steps")
        self.assertEqual(work_title("Thunderbolts*"), "thunderbolts")
        self.assertEqual(work_title("Fast & Furious (Part 2)"), "fast and furious part 2")   # not a language tag
        # MovieBox search's season span ("Stranger Things S1-S5" is "Stranger Things" in its details)
        self.assertEqual(work_title("Stranger Things S1-S5"), "stranger things")
        self.assertEqual(work_title("Stranger Things [Hindi] S1-S5"), "stranger things")
        self.assertEqual(work_title("Stranger Things: Tales from '85 S1-S2"), "stranger things tales from 85")
        self.assertEqual(work_title("Game of Thrones S8"), "game of thrones")
        self.assertEqual(work_title("Aoashi Season 2"), "aoashi season 2")     # a work of its own (AniList)
        self.assertEqual(work_title("S1"), "s1")                               # a title, not a span

    def test_dubbed(self):
        self.assertTrue(dubbed("Stranger Things [Hindi] S1-S5"))
        self.assertTrue(dubbed("Spider-Man (Hindi Dubbed)"))
        self.assertFalse(dubbed("Stranger Things S1-S5"))
        self.assertFalse(dubbed("Fast & Furious (Part 2)"))

    def test_films(self):
        a = Title("movie", "Backrooms", 2026, "moviebox", 6628.8)
        self.assertTrue(same_work(a, Title("movie", "Backrooms", 2026, "fourkhdhub", 6640.9)))
        self.assertTrue(same_work(a, Title("movie", "Backrooms", 2026, "fourkhdhub")))           # never played there
        self.assertFalse(same_work(a, Title("movie", "Backrooms", 2026, "fourkhdhub", 5400)))    # other film
        self.assertFalse(same_work(Title("movie", "The Lion King", 1994, "moviebox"),
                                   Title("movie", "The Lion King", 2019, "fourkhdhub")))         # remake
        self.assertFalse(same_work(a, Title("series", "Backrooms", 2026, "fourkhdhub")))         # film vs series
        self.assertFalse(same_work(a, Title("movie", "Backroom", 2026, "fourkhdhub")))           # look-alike
        # one year apart, or a missing year: only with compatible known durations
        self.assertTrue(same_work(a, Title("movie", "Backrooms", 2025, "fourkhdhub", 6650)))
        self.assertFalse(same_work(Title("movie", "Backrooms", 2026, "moviebox"), Title("movie", "Backrooms", 2025, "fourkhdhub")))
        self.assertFalse(same_work(Title("movie", "Backrooms", None, "moviebox"), Title("movie", "Backrooms", 2026, "fourkhdhub")))
        self.assertTrue(same_work(Title("movie", "Backrooms", None, "moviebox", 6630), a))

    def test_series_last_air_year_on_4khdhub(self):
        mb = Title("series", "Game of Thrones", 2011, "moviebox", episodes={(1, 1): 3697.2})
        self.assertTrue(same_work(mb, Title("series", "Game of Thrones", 2019, "fourkhdhub", episodes={(1, 1): 3697.1})))
        self.assertTrue(same_work(mb, Title("series", "Game of Thrones", 2019, "fourkhdhub")))
        # an earlier 4KHDHub year, or two MovieBox years: different shows (The Office UK / US)
        self.assertFalse(same_work(Title("series", "The Office", 2005, "moviebox"), Title("series", "The Office", 2001, "fourkhdhub")))
        self.assertFalse(same_work(Title("series", "The Office", 2001, "moviebox"), Title("series", "The Office", 2005, "moviebox")))
        # the same episode at clearly different lengths vetoes it
        self.assertFalse(same_work(Title("series", "The Office", 2001, "moviebox", episodes={(1, 1): 1800}),
                                   Title("series", "The Office", 2013, "fourkhdhub", episodes={(1, 1): 1320})))


class Grouping(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv("works")
        self.addCleanup(self.env.close)

    def mb(self, provider, subject, title, year, *, dur=None, season=0, episode=0, stype=1):
        with transaction(self.env.conn):
            return identity.resolve_moviebox(self.env.conn, {
                "provider": provider, "subject_id": subject, "title": title, "release_year": str(year or ""),
                "stype": stype, "season": season, "episode": episode}, duration=dur)

    def test_groups_real_world_duplicates_without_touching_records(self):
        b1 = self.mb("moviebox", "359", "Backrooms", 2026, dur=6628.8)
        b2 = self.mb("fourkhdhub", "/backrooms-movie-7787/", "Backrooms", 2026, dur=6640.9)
        m1 = self.mb("moviebox", "624", "Moana", 2026, dur=6939.4)
        m2 = self.mb("moviebox", "784", "Moana", 2026, dur=6939.4)          # a dub: another subject id
        m3 = self.mb("fourkhdhub", "/moana-movie-8014/", "Moana", 2026, dur=6920.3)
        e1 = self.mb("moviebox", "203", "Game of Thrones", 2011, dur=3697.2, season=1, episode=1, stype=2)
        e2 = self.mb("fourkhdhub", "/game-of-thrones-series-487/", "Game of Thrones", 2019, dur=3697.1,
                     season=1, episode=1, stype=2)
        lone = self.mb("moviebox", "709", "Spider-Man: Brand New Day", 2026, dur=8700)
        before = self.env.all("SELECT * FROM media ORDER BY id")
        w = Works.load(self.env.conn)
        self.assertEqual(w.members(b2), sorted([b1, b2]))
        self.assertEqual(w.members(m3), sorted([m1, m2, m3]))
        s1, s2 = (self.env.one("SELECT parent_id FROM media WHERE id=?", (e,))[0] for e in (e1, e2))
        self.assertEqual(w.members(s1), sorted([s1, s2]))
        self.assertEqual(w.members(lone), [lone])
        row = lambda i: self.env.one("SELECT * FROM media WHERE id=?", (i,))       # noqa: E731
        self.assertEqual(w.item_key(row(e1)), w.item_key(row(e2)))
        self.assertEqual(w.show_key(row(e1)), w.show_key(row(s2)))
        self.assertNotEqual(w.item_key(row(b1)), w.item_key(row(m1)))
        self.assertEqual(w.item_key(row(lone)), f"w{lone}")
        # a title opened on another provider and never played there
        self.assertEqual(w.find(Title("movie", "Moana", 2026, "fourkhdhub")), sorted([m1, m2, m3]))
        self.assertEqual(w.find(Title("movie", "Moana", 2016, "fourkhdhub")), [])
        self.assertEqual([tuple(r) for r in self.env.all("SELECT * FROM media ORDER BY id")],
                         [tuple(r) for r in before])

    def test_non_moviebox_records_are_their_own_group(self):
        with transaction(self.env.conn):
            a = identity.resolve_anime_sh(self.env.conn, {"src": "anime-sh", "anilist": 5, "episode": 1, "title": "Moana"})
        self.mb("moviebox", "624", "Moana", 2026, dur=6939.4)
        w = Works.load(self.env.conn)
        r = self.env.one("SELECT * FROM media WHERE id=?", (a,))
        self.assertEqual(w.item_key(r), f"m{a}")
        self.assertEqual(w.show_key(r), f"m{r['parent_id']}")


if __name__ == "__main__":
    unittest.main()
