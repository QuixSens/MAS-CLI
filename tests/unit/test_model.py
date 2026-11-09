import unittest

from tests import helpers  # noqa: F401  (puts src on sys.path)
from watchtracker.model import (evaluate_completion, fmt_clock, merge_intervals, resume_target)
from watchtracker.parse import normalize_title, parse_name, parse_path
from watchtracker.sanitize import locator_kind, redact_text, sanitize_url


class Intervals(unittest.TestCase):
    def test_merge_overlap_and_adjacency(self):
        self.assertEqual(merge_intervals([(0, 10), (5, 12), (12.5, 20), (30, 40)]),
                         [(0.0, 20.0), (30.0, 40.0)])

    def test_seek_gap_is_not_bridged(self):
        # watched 0-10, jumped to 30, watched 30-35: 10-30 is not covered
        self.assertEqual(merge_intervals([(0, 10), (30, 35)]), [(0.0, 10.0), (30.0, 35.0)])

    def test_rewatch_does_not_double_count(self):
        self.assertEqual(merge_intervals([(0, 100), (0, 100), (20, 50)]), [(0.0, 100.0)])

    def test_bad_values_are_ignored(self):
        self.assertEqual(merge_intervals([(None, 3), (float("nan"), 2), (5, 2)]), [(2.0, 5.0)])


class Completion(unittest.TestCase):
    def ev(self, segs, *, dur=100.0, eof=False, reason="quit", cycle=None):
        return evaluate_completion(duration=dur, session_segments=segs, cycle_segments=cycle or segs,
                                   reached_eof=eof, end_reason=reason, threshold=0.9, min_coverage=0.5)

    def test_stop_at_30_89_90_100(self):
        self.assertFalse(self.ev([(0, 30)]).completed)
        self.assertFalse(self.ev([(0, 89)]).completed)
        r = self.ev([(0, 90)])
        self.assertTrue(r.completed)
        self.assertEqual(r.basis, "threshold")
        r = self.ev([(0, 100)], eof=True, reason="eof")
        self.assertTrue(r.completed)
        self.assertEqual(r.basis, "eof")

    def test_seek_to_end_is_not_completion(self):
        r = self.ev([(0, 5), (95, 100)], eof=True, reason="eof")
        self.assertFalse(r.completed)
        self.assertIn("only 10%", r.note)
        r = self.ev([(0, 5), (91, 93)])
        self.assertFalse(r.completed)

    def test_credits_skip_still_completes(self):
        r = self.ev([(0, 85), (95, 96)])
        self.assertTrue(r.completed)

    def test_two_sittings_complete_on_second(self):
        r = self.ev([(60, 100)], eof=True, reason="eof", cycle=[(0, 60), (60, 100)])
        self.assertTrue(r.completed)

    def test_unknown_duration_never_completes(self):
        r = evaluate_completion(duration=None, session_segments=[(0, 500)], cycle_segments=[(0, 500)],
                                reached_eof=True, end_reason="eof", threshold=0.9, min_coverage=0.5)
        self.assertFalse(r.completed)
        self.assertIn("duration is unknown", r.note)

    def test_resume_policy(self):
        self.assertEqual(resume_target(1234.4, True, "restart"), 0.0)
        self.assertEqual(resume_target(1234.4, True, "keep"), 1234.4)
        self.assertEqual(resume_target(1122.5, False, "restart"), 1122.5)

    def test_clock_rounds_to_nearest_second(self):
        self.assertEqual(fmt_clock(1122.4), "18:42")
        self.assertEqual(fmt_clock(1122.6), "18:43")
        self.assertEqual(fmt_clock(3725), "1:02:05")


class Names(unittest.TestCase):
    def test_movie_with_year(self):
        p = parse_name("Inception.2010.1080p.BluRay.x264-GROUP")
        self.assertEqual((p.title, p.year, p.kind), ("Inception", 2010, "movie"))

    def test_year_in_title_is_kept(self):
        p = parse_name("Blade Runner 2049 (2017) 2160p")
        self.assertEqual((p.title, p.year), ("Blade Runner 2049", 2017))

    def test_sxxeyy(self):
        p = parse_name("The.Office.US.S02E05.720p.WEB-DL")
        self.assertEqual((p.title, p.season, p.episode, p.kind, p.category),
                         ("The Office US", 2, 5.0, "episode", "tv"))

    def test_remake_years_stay_distinct(self):
        a, b = parse_name("Dune (1984)"), parse_name("Dune (2021)")
        self.assertEqual(a.title, b.title)
        self.assertNotEqual(a.year, b.year)

    def test_fansub_anime(self):
        p = parse_name("[SubsPlease] Sousou no Frieren - 05 (1080p) [ABCD1234]")
        self.assertEqual((p.title, p.episode, p.category), ("Sousou no Frieren", 5.0, "anime"))

    def test_folder_context(self):
        p = parse_path(r"D:\TV\Breaking Bad\Season 2\Episode 03.mkv")
        self.assertEqual((p.title, p.season, p.episode), ("Breaking Bad", 2, 3.0))

    def test_unicode_title(self):
        p = parse_name("Amélie (2001)")
        self.assertEqual(p.title, "Amélie")
        self.assertEqual(normalize_title(p.title), "amelie")

    def test_nothing_to_parse(self):
        p = parse_name("VID_20240101_123456")
        self.assertEqual(p.kind, "video")
        self.assertLess(p.confidence, 0.7)


class Urls(unittest.TestCase):
    def test_tokens_removed(self):
        u, removed = sanitize_url("https://user:pw@CDN.example.com/v/abc.m3u8?token=s3cr3t&Expires=1&v=xyz#frag")
        self.assertEqual(u, "https://cdn.example.com/v/abc.m3u8?v=xyz")
        self.assertTrue(removed)

    def test_signed_path_segment_redacted(self):
        u, removed = sanitize_url("https://h.example/" + "A" * 64 + "/seg.ts")
        self.assertIn("<redacted>", u)
        self.assertTrue(removed)

    def test_clean_url_is_replayable(self):
        u, removed = sanitize_url("https://www.youtube.com/watch?v=abc123")
        self.assertFalse(removed)
        self.assertEqual(u, "https://www.youtube.com/watch?v=abc123")

    def test_redact_text(self):
        t = redact_text("failed https://x.example/a.mp4?sig=SECRET and av://lavfi:testsrc")
        self.assertNotIn("SECRET", t)
        self.assertIn("av://lavfi:testsrc", t)

    def test_locator_kinds(self):
        self.assertEqual(locator_kind(r"D:\Movies\a b.mkv"), "file")
        self.assertEqual(locator_kind(r"\\nas\share\x.mkv"), "file")
        self.assertEqual(locator_kind("https://a/b"), "url")
        self.assertEqual(locator_kind("av://lavfi:testsrc"), "other")
        self.assertEqual(locator_kind("relative.mkv"), "file")


if __name__ == "__main__":
    unittest.main()
