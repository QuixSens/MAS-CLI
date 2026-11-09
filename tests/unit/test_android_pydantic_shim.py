"""The Android pydantic shim must behave like the real pydantic on anime-sh's config.

Each case runs the same loader twice in subprocesses - once with the real pydantic from
envs\\anime-sh, once with android\\python-shims first on sys.path - and compares the results
(resolved config, or the failing field locations and error types)."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DRIVER = ROOT / "tests" / "unit" / "_android_shim_driver.py"


def run_driver(mode, cfg, env_extra=None, extra_args=()):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("ANIME_SH_")}
    home = tempfile.mkdtemp(prefix="shim-", dir=str(ROOT / "tmp")) if (ROOT / "tmp").is_dir() else tempfile.mkdtemp()
    env["ANIME_SH_HOME"] = home
    env.update(env_extra or {})
    p = subprocess.run([sys.executable, "-s", str(DRIVER), mode, cfg or "-", *extra_args], env=env,
                       capture_output=True, text=True, timeout=120)
    if p.returncode != 0:
        raise AssertionError(f"driver failed ({mode}): {p.stderr[-800:]}")
    return json.loads(p.stdout.strip().splitlines()[-1])


class ShimMatchesPydantic(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not (ROOT / "envs" / "anime-sh" / "anime_sh").is_dir():
            raise unittest.SkipTest("envs\\anime-sh is not installed")
        real = run_driver("real", None)
        if "import_error" in real:
            raise unittest.SkipTest("real pydantic is not importable on this interpreter: " + real["import_error"])
        assert real["pydantic_file"].startswith("envs/anime-sh/pydantic/"), real["pydantic_file"]
        shim = run_driver("shim", None)
        assert shim["pydantic_file"].startswith("android/python-shims/pydantic/"), shim
        cls.tmp = tempfile.TemporaryDirectory()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def toml(self, text):
        p = Path(self.tmp.name) / f"c{abs(hash(text))}.toml"
        p.write_text(text, encoding="utf-8")
        return str(p)

    def both(self, cfg, env=None):
        r = run_driver("real", cfg, env)
        s = run_driver("shim", cfg, env)
        self.assertNotIn("import_error", s, s)
        return r, s

    def same_ok(self, cfg, env=None):
        r, s = self.both(cfg, env)
        self.assertTrue(r["ok"], r)
        self.assertEqual(s["ok"], True, s)
        for k in ("dump", "types", "fields", "ann"):
            self.assertEqual(r[k], s[k], k)
        return json.loads(s["dump"])

    def same_error(self, cfg, env=None):
        r, s = self.both(cfg, env)
        self.assertFalse(r["ok"], r)
        self.assertFalse(s["ok"], s)
        self.assertEqual(r["locs"], s["locs"])
        return s

    # -- valid ------------------------------------------------------------
    def test_no_config_file(self):
        d = self.same_ok(None)
        self.assertEqual(d["providers"]["parallel"], 5)
        self.assertEqual(d["ui"]["theme"], "midnight")

    def test_missing_file_path(self):
        self.same_ok(str(Path(self.tmp.name) / "nope.toml"))

    def test_typical_config(self):
        d = self.same_ok(self.toml('''
[player]
args = ["--cache=yes", "--hwdec=auto"]
[playback]
quality = "1080p"
audio = "dub"
auto_next = false
skip_outro = true
[providers]
parallel = 3
preferred = ["anizone"]
disabled = ["x", "y"]
timeout_s = 10
hianime_base = "https://example.org"
[resolvers]
disabled = ["generic"]
[ui]
density = "compact"
episodes = "list"
[downloads]
dir = "/sdcard/x"
'''))
        self.assertEqual(d["providers"]["timeout_s"], 10.0)

    def test_lax_number_coercion(self):
        d = self.same_ok(self.toml("[providers]\nparallel = 4.0\ntimeout_s = 2\nmatch_timeout_s = 1.5\n"))
        self.assertIsInstance(d["providers"]["parallel"], int)

    def test_unknown_keys_and_sections_are_ignored(self):
        self.same_ok(self.toml('[providers]\nparallel = 2\nbogus = 1\n[nonsense]\nx = 1\n'))

    def test_env_overrides_file_and_nested(self):
        cfg = self.toml('[playback]\nquality = "480p"\n[providers]\nparallel = 2\n')
        d = self.same_ok(cfg, {"ANIME_SH_PLAYBACK__QUALITY": "720p", "ANIME_SH_PROVIDERS__PARALLEL": "7",
                               "ANIME_SH_PROVIDERS__PREFERRED": '["a","b"]',
                               "ANIME_SH_DOWNLOADS__DIR": "/dl", "ANIME_SH_PLAYBACK__AUTO_NEXT": "false",
                               "ANIME_SH_UNRELATED_THING": "1"})
        self.assertEqual(d["playback"]["quality"], "720p")
        self.assertEqual(d["providers"]["parallel"], 7)
        self.assertEqual(d["providers"]["preferred"], ["a", "b"])
        self.assertIs(d["playback"]["auto_next"], False)

    def test_env_lowercase_and_whole_section_json(self):
        d = self.same_ok(None, {"anime_sh_ui__theme": "midnight", "ANIME_SH_PLAYBACK": '{"quality": "worst"}'})
        self.assertEqual(d["playback"]["quality"], "worst")

    # -- invalid ------------------------------------------------------------
    def test_ge_violation(self):
        self.same_error(self.toml("[providers]\nparallel = 0\n"))

    def test_gt_violation(self):
        self.same_error(self.toml("[providers]\ntimeout_s = 0\n"))

    def test_several_errors_at_once(self):
        s = self.same_error(self.toml('[providers]\nparallel = -1\ntimeout_s = -2\n[ui]\ntheme = "drakula"\n'
                                      'density = "huge"\nepisodes = "wall"\n'))
        self.assertEqual(s["cause"], "ValidationError")

    def test_wrong_types(self):
        self.same_error(self.toml('[playback]\nauto_next = "maybe"\nquality = 5\n[providers]\nparallel = "abc"\n'
                                  'preferred = "notalist"\n[player]\nname = 7\n'))

    def test_fractional_int_rejected(self):
        self.same_error(self.toml("[providers]\nparallel = 2.5\n"))

    def test_section_not_a_table(self):
        self.same_error(self.toml('player = "mpv"\n'))

    def test_invalid_env_value(self):
        self.same_error(None, {"ANIME_SH_PROVIDERS__PARALLEL": "0"})

    # -- set_config_value (the 'anime config set' path) ----------------------------
    def set_both(self, key, value):
        out = []
        for mode in ("real", "shim"):
            p = Path(self.tmp.name) / f"set-{mode}.toml"
            p.write_text('[providers]\nparallel = 2\n', encoding="utf-8")
            out.append(run_driver(mode, str(p), None, ("set", key, value)))
        return out

    def test_set_value_ok(self):
        for key, value in (("providers.parallel", "4"), ("ui.density", "compact"), ("player.args", "--a,--b"),
                           ("playback.auto_next", "no")):
            r, s = self.set_both(key, value)
            self.assertEqual((r["ok"], r["typed"], r["file"]), (s["ok"], s["typed"], s["file"]), key)

    def test_set_value_invalid(self):
        for key, value in (("providers.parallel", "0"), ("ui.theme", "drakula"), ("providers.timeout_s", "-1")):
            r, s = self.set_both(key, value)
            self.assertFalse(r["ok"], key)
            self.assertFalse(s["ok"], key)
            self.assertEqual(r["locs"], s["locs"], key)


if __name__ == "__main__":
    unittest.main()
