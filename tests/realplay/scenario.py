"""The control matrix: every control of the player, exercised through REAL window input and verified against mpv's own state.

A control passes only when mpv's property changed the way the control promises (pause really flipped, time-pos really moved,
aid/sid really switched, the audio filter really is in `af`, ...). Merely "the click was delivered" is not a pass.

Statuses:  PASS | FAIL | N/A (the source genuinely cannot do it - with the reason) | UNVERIFIED (could not be exercised here)
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
import traceback
from pathlib import Path

from tests.realplay.rp import Run

PASS, FAIL, NA, UNV = "PASS", "FAIL", "N/A", "UNVERIFIED"


class NotApplicable(Exception):
    pass


class Unverified(Exception):
    pass


class Matrix:
    def __init__(self, source: str, run: Run, data_dir: Path | None = None, log_file: Path | None = None):
        self.source, self.r, self.ip, self.w = source, run, run.ipc, run.win
        self.rows: list[dict] = []
        self.data_dir = data_dir
        self.log_file = log_file
        self.skip = 10

    # ------------------------------------------------------------------ plumbing
    def record(self, control, status, detail=""):
        self.rows.append({"source": self.source, "control": control, "status": status, "detail": detail})
        print(f"  [{status:10s}] {control}: {detail}", flush=True)

    def check(self, control, fn):
        try:
            detail = fn()
            self.record(control, PASS, detail or "")
        except NotApplicable as e:
            self.record(control, NA, str(e))
        except Unverified as e:
            self.record(control, UNV, str(e))
        except AssertionError as e:
            self.record(control, FAIL, str(e))
        except Exception as e:  # noqa: BLE001 - a crash in a check is a failed check, with the cause
            self.record(control, FAIL, f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=3)}")
        finally:
            self.recover()

    def alive(self):
        return self.ip.get("pid") is not None and not self.ip.dead

    def recover(self):
        """Leave the player in a neutral state for the next check: menus closed, help/stats off, pointer parked on the picture."""
        try:
            for _ in range(3):
                st = self.ui_state()
                if st.get("menu") == "true" or st.get("help") == "true":
                    self.w.key("ESC")
                else:
                    break
            if self.ui_state().get("info") == "true":
                self.w.key("i")
            if self.ip.get("fullscreen"):
                self.ip.set("fullscreen", False)
                time.sleep(0.8)
            self.ip.set("speed", 1.0)
            self.ip.set("sub-delay", 0.0)
            self.park()
        except Exception:  # noqa: BLE001
            pass

    def park(self):
        W, H = self.size()
        self.w.move(W // 2, int(H * 0.35))
        time.sleep(0.15)

    def size(self):
        return self.r.size()

    def ui_state(self):
        n = len(self.ip.logs)
        self.ip.cmd("script-message-to", "wt_player", "wt-state")
        end = time.time() + 3
        out = {}
        while time.time() < end:
            lines = [l for l in self.ip.logs[n:] if "STATE " in l]
            if len(lines) >= 2:
                for l in lines:
                    out.update(dict(re.findall(r"(\w+)=(\S+)", l.split("STATE ", 1)[1])))
                return out
            time.sleep(0.05)
        return out

    def settle(self, timeout=10.0):
        """Wait until mpv has finished seeking / rebuffering and the position is readable."""
        end = time.time() + timeout
        ok = 0
        while time.time() < end:
            if self.ip.get("seeking") is False and not self.ip.get("paused-for-cache") and self.ip.get("time-pos") is not None:
                ok += 1
                if ok >= 3:
                    return self.ip.get("time-pos")
            else:
                ok = 0
            time.sleep(0.15)
        raise AssertionError("playback did not settle after the action")

    def pause(self, v=True):
        self.ip.set("pause", v)
        time.sleep(0.3)
        self.settle()

    def pos(self):
        return self.ip.get("time-pos")

    def dur(self):
        return self.ip.get("duration")

    def wait_for(self, pred, what, timeout=8.0, step=0.15):
        end = time.time() + timeout
        v = None
        while time.time() < end:
            v = pred()
            if v:
                return v
            time.sleep(step)
        raise AssertionError(f"{what} did not happen")

    def near(self, got, want, tol, what):
        assert got is not None and abs(got - want) <= tol, f"{what}: expected {want:.1f} +/- {tol}, mpv says {got}"

    def tracks(self, kind):
        return [t for t in (self.ip.get("track-list") or []) if t.get("type") == kind]

    def menu_hits(self):
        return {k: v for k, v in self.r.hits(wake=False).items() if k.startswith("menu-") and k != "menu-panel"}

    def open_menu(self, button, ensure=None):
        for attempt in range(3):          # a real pointer can be nudged between press and release: try again, like a person would
            self.r.hits()                                   # wake the controls
            self.r.click_id(button)
            time.sleep(0.5)
            hits = self.r.hits(wake=False)
            if "menu-panel" in hits:
                return hits
        raise AssertionError(f"clicking {button!r} did not open a menu (3 attempts)")

    def pick(self, label_start):
        for attempt in range(6):          # a long menu scrolls: wheel over it, like a person, until the row shows
            hits = self.r.hits(wake=False)
            for k, v in sorted(hits.items(), key=lambda kv: kv[1]["y0"]):
                if k.startswith("menu-") and (v.get("label") or "").startswith(label_start):
                    self.w.click((v["x0"] + v["x1"]) / 2, (v["y0"] + v["y1"]) / 2)
                    time.sleep(0.4)
                    return v
            panel = hits.get("menu-panel")
            if not panel:
                break
            self.w.wheel((panel["x0"] + panel["x1"]) / 2, (panel["y0"] + panel["y1"]) / 2, -2)
            time.sleep(0.4)
        raise AssertionError(f"menu has no row starting {label_start!r} (rows: {[v.get('label') for k, v in hits.items() if k.startswith('menu-')]})")

    def step_click(self, label_start, plus=True, reset=False):
        hits = self.r.hits(wake=False)
        for k, v in hits.items():
            if k.startswith("step-") and (v.get("label") or "").startswith(label_start):
                is_reset = k.startswith("step-reset-")
                is_plus = k.endswith("-2") and not is_reset
                if (reset and is_reset) or (not reset and not is_reset and is_plus == plus):
                    self.w.click((v["x0"] + v["x1"]) / 2, (v["y0"] + v["y1"]) / 2)
                    time.sleep(0.35)
                    return
        raise AssertionError(f"no stepper {label_start!r}")

    def close_menu(self):
        for _ in range(3):
            if self.ui_state().get("menu") == "true":
                self.w.key("ESC")
                time.sleep(0.3)

    # ------------------------------------------------------------------ the checks
    def transport(self):
        def key_toggle():
            self.pause(False)
            before = self.ip.get("pause")
            self.w.key("SPACE"); time.sleep(0.5)
            assert self.ip.get("pause") is True, "SPACE did not pause"
            p1 = self.pos(); time.sleep(0.8); p2 = self.pos()
            assert abs(p2 - p1) < 0.1, f"position kept moving while 'paused' ({p1} -> {p2})"
            self.w.key("SPACE"); time.sleep(0.5)
            assert self.ip.get("pause") is False, "SPACE did not resume"
            p3 = self.pos(); time.sleep(1.0); assert self.pos() > p3 + 0.5, "position does not advance after resume"
            return "pause freezes the position, resume advances it"
        self.check("Play/pause (Space)", key_toggle)

        def k_key():
            self.pause(False)
            self.w.key("k"); time.sleep(0.4)
            assert self.ip.get("pause") is True
            self.w.key("k"); time.sleep(0.4)
            assert self.ip.get("pause") is False
        self.check("Play/pause (K)", k_key)

        def button():
            self.pause(False)
            self.r.hits(); self.r.click_id("play"); time.sleep(0.5)
            assert self.ip.get("pause") is True, "play button did not pause"
            self.r.click_id("play"); time.sleep(0.5)
            assert self.ip.get("pause") is False, "play button did not resume"
        self.check("Play/pause (button)", button)

        def picture():
            self.pause(False)
            W, H = self.size()
            self.w.click(W // 2, int(H * 0.35)); time.sleep(0.5)
            assert self.ip.get("pause") is True, "click on the picture did not pause"
            self.w.click(W // 2, int(H * 0.35)); time.sleep(0.6)
            assert self.ip.get("pause") is False, "click on the picture did not resume"
        self.check("Play/pause (click picture)", picture)

    def seeking(self):
        can = self.ip.get("seekable")
        def need():
            if not can:
                raise NotApplicable("source is not seekable")
        d = self.dur()

        def keyseek(label, key, delta):
            def f():
                need()
                self.pause(True)
                self.ip.cmd("seek", min(max(30, (d or 600) * 0.3), (d or 600) - 60), "absolute+exact"); self.settle()
                p0 = self.pos()
                self.w.key(key); time.sleep(0.4); p1 = self.settle()
                self.near(p1, p0 + delta, 1.0, f"{label}")
                return f"{p0:.1f}s -> {p1:.1f}s"
            self.check(label, f)
        keyseek("Seek +5 s (Right)", "RIGHT", 5)
        keyseek("Seek -5 s (Left)", "LEFT", -5)
        keyseek("Seek forward (L)", "l", self.skip)
        keyseek("Seek back (J)", "j", -self.skip)

        def buttons(btn, delta):
            def f():
                need()
                self.pause(True)
                self.ip.cmd("seek", min(max(30, (d or 600) * 0.3), (d or 600) - 60), "absolute+exact"); self.settle()
                p0 = self.pos()
                self.r.hits(); self.r.click_id(btn); time.sleep(0.4); p1 = self.settle()
                self.near(p1, p0 + delta, 1.0, btn)
                return f"{p0:.1f}s -> {p1:.1f}s"
            return f
        self.check("Seek forward (button)", buttons("fwd10", self.skip))
        self.check("Seek back (button)", buttons("back10", -self.skip))

        def bar_click():
            need()
            assert d, "no duration: no seek bar fraction"
            self.pause(True)
            sk = self.r.hits()["seek"]; y = (sk["y0"] + sk["y1"]) / 2
            for frac in (0.25, 0.7):
                self.w.click(sk["x0"] + (sk["x1"] - sk["x0"]) * frac, y); time.sleep(0.4); p = self.settle()
                self.near(p, d * frac, max(3.0, d * 0.006), f"seek bar click at {int(frac * 100)} %")
            return "25 % and 70 % land where clicked"
        self.check("Seek bar (click)", bar_click)

        def bar_drag():
            need()
            self.pause(True)
            sk = self.r.hits()["seek"]; y = (sk["y0"] + sk["y1"]) / 2
            self.w.drag(sk["x0"] + (sk["x1"] - sk["x0"]) * 0.2, y, sk["x0"] + (sk["x1"] - sk["x0"]) * 0.55, y); time.sleep(0.4); p = self.settle()
            self.near(p, d * 0.55, max(3.0, d * 0.006), "drag to 55 %")
            return f"dragged to {p:.1f}s of {d:.0f}s"
        self.check("Seek bar (drag)", bar_drag)

        def paused_seek():
            need()
            self.pause(True)
            self.ip.cmd("seek", min(max(30, (d or 600) * 0.3), (d or 600) - 60), "absolute+exact"); self.settle()
            p0 = self.pos()
            self.w.key("RIGHT"); self.w.key("RIGHT"); time.sleep(0.6); p1 = self.settle()
            self.near(p1, p0 + 10, 1.5, "two Right presses while paused")
            assert self.ip.get("pause") is True, "seeking while paused resumed playback"
        self.check("Seek while paused", paused_seek)

        def unseekable():
            if can:
                raise NotApplicable("the source is seekable")
            hits = self.r.hits()
            assert "seek" not in hits and "fwd10" not in hits, "an unseekable stream still shows seek controls"
        if not can:
            self.check("Seek controls hidden for an unseekable stream", unseekable)

    def volume(self):
        def keys():
            self.ip.set("mute", False); self.ip.set("volume", 50); time.sleep(0.2)
            self.w.key("UP"); time.sleep(0.3)
            assert self.ip.get("volume") == 55, f"Up: volume {self.ip.get('volume')}"
            self.w.key("DOWN"); self.w.key("DOWN"); time.sleep(0.3)
            assert self.ip.get("volume") == 45, f"Down x2: volume {self.ip.get('volume')}"
        self.check("Volume (Up/Down)", keys)

        def wheel():
            self.ip.set("volume", 50); time.sleep(0.2)
            W, H = self.size()
            self.w.wheel(W // 2, int(H * 0.35), 1); time.sleep(0.3)
            assert self.ip.get("volume") == 55, f"wheel up: volume {self.ip.get('volume')}"
            self.w.wheel(W // 2, int(H * 0.35), -1); time.sleep(0.3)
            assert self.ip.get("volume") == 50, f"wheel down: volume {self.ip.get('volume')}"
        self.check("Volume (mouse wheel)", wheel)

        def mute_key():
            self.ip.set("mute", False)
            self.w.key("m"); time.sleep(0.3)
            assert self.ip.get("mute") is True, "M did not mute"
            self.w.key("m"); time.sleep(0.3)
            assert self.ip.get("mute") is False, "M did not unmute"
        self.check("Mute (M)", mute_key)

        def mute_btn():
            self.ip.set("mute", False)
            self.r.hits(); self.r.click_id("mute"); time.sleep(0.4)
            assert self.ip.get("mute") is True, "mute button did not mute"
            self.r.click_id("mute"); time.sleep(0.4)
            assert self.ip.get("mute") is False, "mute button did not unmute"
        self.check("Mute (button)", mute_btn)

        def slider():
            self.ip.set("mute", False); self.ip.set("volume", 100)
            hh = self.r.hits()
            m = hh["mute"]
            self.w.move((m["x0"] + m["x1"]) / 2, (m["y0"] + m["y1"]) / 2); time.sleep(1.0)
            vs = self.r.hits(wake=False).get("vol-slider")
            assert vs, "volume slider not on screen"
            self.w.click(vs["x0"] + (vs["x1"] - vs["x0"]) * 0.4, (vs["y0"] + vs["y1"]) / 2); time.sleep(0.5)
            v = self.ip.get("volume")
            assert 45 <= v <= 60, f"slider click at 40 % gave volume {v} (expected ~52)"
            return f"volume {v}"
        self.check("Volume slider (click)", slider)

        def slider_drag():
            self.ip.set("volume", 100)
            hh = self.r.hits(); m = hh["mute"]
            self.w.move((m["x0"] + m["x1"]) / 2, (m["y0"] + m["y1"]) / 2); time.sleep(1.0)
            vs = self.r.hits(wake=False)["vol-slider"]
            y = (vs["y0"] + vs["y1"]) / 2
            self.w.drag(vs["x0"] + (vs["x1"] - vs["x0"]) * 0.8, y, vs["x0"] + (vs["x1"] - vs["x0"]) * 0.3, y); time.sleep(0.4)
            v = self.ip.get("volume")
            assert 32 <= v <= 46, f"drag to 30 % gave volume {v} (expected ~39)"
            return f"volume {v}"
        self.check("Volume slider (drag)", slider_drag)

        def max_vol():
            self.ip.set("volume", 128)
            self.w.key("UP"); self.w.key("UP"); self.w.key("UP"); time.sleep(0.3)
            assert self.ip.get("volume") <= 130, "volume exceeded the 130 % ceiling"
        self.check("Volume ceiling", max_vol)
        self.ip.set("volume", 100)

    def audio(self):
        tl = self.tracks("audio")

        def menu():
            if not tl:
                raise NotApplicable("no audio track in this source")
            self.open_menu("audio")
            rows = [v for k, v in sorted(self.menu_hits().items(), key=lambda kv: kv[1]["y0"])]
            names = [r.get("label") for r in rows]
            assert len(rows) >= len(tl), f"menu lists {len(rows)} rows for {len(tl)} tracks: {names}"
            if len(tl) > 1:
                for i, t in enumerate(tl):
                    self.open_menu("audio") if self.ui_state().get("menu") != "true" else None
                    rows = [v for k, v in sorted(self.menu_hits().items(), key=lambda kv: kv[1]["y0"])]
                    r = rows[i]
                    self.w.click((r["x0"] + r["x1"]) / 2, (r["y0"] + r["y1"]) / 2); time.sleep(0.8)
                    sel = [x for x in self.tracks("audio") if x.get("selected")]
                    assert sel and sel[0]["id"] == t["id"], f"picked audio row {i} ({names[i]}) but mpv selected {[x['id'] for x in sel]}"
                    self.park(); time.sleep(0.3)
                return f"{len(tl)} tracks, each selectable: {names}"
            return f"single track listed: {names[:1]}"
        self.check("Audio track (menu)", menu)

        def key():
            if len(tl) < 2:
                raise NotApplicable(f"{len(tl)} audio track: nothing to cycle to")
            self.ip.set("aid", tl[0]["id"]); time.sleep(0.3)
            self.w.key("a"); time.sleep(0.6)
            sel = [x for x in self.tracks("audio") if x.get("selected")]
            assert sel and sel[0]["id"] == tl[1]["id"], f"A selected {[x['id'] for x in sel]}, wanted {tl[1]['id']}"
            return f"{tl[0]['id']} -> {tl[1]['id']}"
        self.check("Audio track (A)", key)

        def delay():
            if not tl:
                raise NotApplicable("no audio track")
            self.ip.set("audio-delay", 0.0)
            self.open_menu("audio")
            self.step_click("Audio delay", plus=True); assert abs(self.ip.get("audio-delay") - 0.1) < 1e-6, f"audio-delay {self.ip.get('audio-delay')}"
            self.step_click("Audio delay", plus=False); self.step_click("Audio delay", plus=False)
            assert abs(self.ip.get("audio-delay") + 0.1) < 1e-6, f"audio-delay {self.ip.get('audio-delay')}"
            self.step_click("Audio delay", reset=True); assert abs(self.ip.get("audio-delay")) < 1e-6, "audio delay not reset"
        self.check("Audio delay (menu)", delay)

    def subtitles(self):
        tl = self.tracks("sub")

        def menu():
            if not tl:
                self.open_menu("subs")
                labels = [v.get("label") for v in self.menu_hits().values()]
                self.close_menu()
                return f"no subtitle tracks: menu offers only {labels}"
            self.open_menu("subs")
            for i, t in enumerate(tl):
                if self.ui_state().get("menu") != "true":
                    self.open_menu("subs")
                rows = [v for k, v in sorted(self.menu_hits().items(), key=lambda kv: kv[1]["y0"])]
                r = rows[i + 1]        # row 0 is "Off"
                self.w.click((r["x0"] + r["x1"]) / 2, (r["y0"] + r["y1"]) / 2); time.sleep(0.7)
                sel = [x for x in self.tracks("sub") if x.get("selected")]
                assert sel and sel[0]["id"] == t["id"], f"picked subtitle row {i + 1} but mpv selected {[x['id'] for x in sel]}"
                self.park(); time.sleep(0.3)
            self.open_menu("subs"); self.pick("Off"); time.sleep(0.5)
            assert self.ip.get("sid") in (False, "no", None), f"'Off' left sid={self.ip.get('sid')}"
            return f"{len(tl)} track(s) selectable, Off works"
        self.check("Subtitle track (menu)", menu)

        def key():
            if not tl:
                raise NotApplicable("no subtitle track")
            self.ip.set("sid", "no"); time.sleep(0.3)
            seen = []
            for _ in range(len(tl) + 1):
                self.w.key("c"); time.sleep(0.5)
                seen.append(self.ip.get("sid"))
            ids = [t["id"] for t in tl]
            assert seen[:len(tl)] == ids, f"C cycled {seen}, expected {ids} then off"
            assert seen[-1] in (False, "no", None), f"C did not come back to Off ({seen})"
            return f"C cycles {seen}"
        self.check("Subtitle track (C)", key)

        def delay_keys():
            self.ip.set("sub-delay", 0.0)
            self.w.key("z"); time.sleep(0.3)
            assert abs(self.ip.get("sub-delay") + 0.1) < 1e-6, f"Z: sub-delay {self.ip.get('sub-delay')}"
            self.w.key("x"); self.w.key("x"); time.sleep(0.3)
            assert abs(self.ip.get("sub-delay") - 0.1) < 1e-6, f"X x2: sub-delay {self.ip.get('sub-delay')}"
        self.check("Subtitle sync (Z/X)", delay_keys)

        def delay_menu():
            self.ip.set("sub-delay", 0.0)
            self.open_menu("subs")
            self.step_click("Sync", plus=True); self.step_click("Sync", plus=True)
            assert abs(self.ip.get("sub-delay") - 0.2) < 1e-6, f"+ + : sub-delay {self.ip.get('sub-delay')}"
            self.step_click("Sync", plus=False)
            assert abs(self.ip.get("sub-delay") - 0.1) < 1e-6, f"- : sub-delay {self.ip.get('sub-delay')}"
            self.step_click("Sync", reset=True)
            assert abs(self.ip.get("sub-delay")) < 1e-6, "reset"
        self.check("Subtitle sync (menu)", delay_menu)

        def style():
            self.open_menu("subs"); self.pick("Caption style")
            self.pick("Yellow"); time.sleep(0.4)
            col = str(self.ip.get("sub-color")).upper()
            assert col.endswith("FFE066"), f"Yellow preset: sub-color {col}"
            self.pick("Boxed"); time.sleep(0.4)
            assert self.ip.get("sub-border-style") == "background-box", f"Boxed preset: sub-border-style {self.ip.get('sub-border-style')}"
            self.pick("Streaming"); time.sleep(0.4)
            assert self.ip.get("sub-border-style") == "outline-and-shadow"
            s0 = self.ip.get("sub-scale")
            self.step_click("Size", plus=True); time.sleep(0.3)
            assert self.ip.get("sub-scale") > s0, f"Size +: sub-scale {s0} -> {self.ip.get('sub-scale')}"
            self.step_click("Size", plus=False); self.step_click("Size", plus=False); time.sleep(0.3)
            assert self.ip.get("sub-scale") < s0, f"Size -: sub-scale {self.ip.get('sub-scale')}"
            self.step_click("Size", plus=True)
            ov0 = self.ip.get("sub-ass-override")
            self.pick("Keep the file"); time.sleep(0.3)
            ov1 = self.ip.get("sub-ass-override")
            assert ov0 != ov1, f"'keep the file's own styling' toggle did not change sub-ass-override ({ov0})"
            self.pick("Keep the file"); time.sleep(0.3)
            return "presets, size and the styling toggle change mpv's subtitle properties"
        self.check("Caption style (presets/size/toggle)", style)

        def pos():
            self.open_menu("subs"); self.pick("Caption style")
            before = self.persisted().get("sub", {}).get("pos")
            self.step_click("Position", plus=False); time.sleep(1.2)
            after = self.persisted().get("sub", {}).get("pos")
            assert before is not None and after == max(0, before - 1) or before == 0, f"Position -: saved pos {before} -> {after}"
            self.step_click("Position", plus=True); time.sleep(0.8)
        self.check("Caption position", pos)

    def persisted(self):
        f = self.data_dir / "mpv" / "wt-player.json"
        try:
            return json.loads(f.read_text("utf-8"))
        except (OSError, ValueError):
            return {}

    def speed(self):
        def keys():
            self.ip.set("speed", 1.0)
            self.w.key("]"); time.sleep(0.3)
            assert abs(self.ip.get("speed") - 1.25) < 1e-6, f"]: speed {self.ip.get('speed')}"
            self.w.key("["); self.w.key("["); time.sleep(0.3)
            assert abs(self.ip.get("speed") - 0.75) < 1e-6, f"[ [: speed {self.ip.get('speed')}"
            self.w.key("BS"); time.sleep(0.3)
            assert self.ip.get("speed") == 1.0, f"Backspace: speed {self.ip.get('speed')}"
        self.check("Speed ([ ] Backspace)", keys)

        def menu():
            self.open_menu("speed")
            self.pick("1.5x"); time.sleep(0.5)
            assert abs(self.ip.get("speed") - 1.5) < 1e-6, f"menu 1.5x: speed {self.ip.get('speed')}"
            p1 = self.pos(); time.sleep(2.0); p2 = self.pos()
            if not self.ip.get("pause"):
                assert 2.3 <= p2 - p1 <= 4.0, f"at 1.5x two seconds advanced the position by {p2 - p1:.2f} s"
            self.open_menu("speed"); self.pick("0.5x"); time.sleep(0.4)
            assert abs(self.ip.get("speed") - 0.5) < 1e-6
            self.open_menu("speed"); self.pick("Normal"); time.sleep(0.4)
            assert self.ip.get("speed") == 1.0
            self.open_menu("speed"); self.step_click("Fine tune", plus=True); time.sleep(0.3)
            assert abs(self.ip.get("speed") - 1.05) < 1e-6, f"fine tune +: speed {self.ip.get('speed')}"
            self.step_click("Fine tune", reset=True); assert self.ip.get("speed") == 1.0
            return "menu speeds change playback rate; position advances at that rate"
        self.check("Speed (menu)", menu)

    def display(self):
        def fs():
            self.ip.set("fullscreen", False); time.sleep(0.8)
            W0, H0 = self.size()
            self.w.key("f"); time.sleep(1.5)
            assert self.ip.get("fullscreen") is True, "F did not enter fullscreen"
            W1, H1 = self.size()
            assert W1 > W0 and H1 > H0, f"fullscreen did not change the output size ({W0}x{H0} -> {W1}x{H1})"
            self.w.key("ESC"); time.sleep(1.2)
            assert self.ip.get("fullscreen") is False, "Esc did not leave fullscreen"
            return f"{W0}x{H0} -> {W1}x{H1} -> back"
        self.check("Fullscreen (F / Esc)", fs)

        def fsbtn():
            self.ip.set("fullscreen", False); time.sleep(0.8)
            self.r.hits(); self.r.click_id("fs"); time.sleep(1.5)
            assert self.ip.get("fullscreen") is True, "fullscreen button did not enter"
            self.w.move(*[v // 2 for v in self.size()]); time.sleep(0.4)
            self.r.hits(); self.r.click_id("fs"); time.sleep(1.5)
            assert self.ip.get("fullscreen") is False, "fullscreen button did not leave"
        self.check("Fullscreen (button)", fsbtn)

        def dbl():
            self.ip.set("fullscreen", False); self.pause(False); time.sleep(0.8)
            W, H = self.size()
            pause0 = self.ip.get("pause")
            self.w.double_click(W // 2, int(H * 0.35)); time.sleep(1.5)
            fsv = self.ip.get("fullscreen")
            self.ip.set("fullscreen", False); time.sleep(0.8)
            assert fsv is True, "double-click did not toggle fullscreen"
            assert self.ip.get("pause") == pause0, "double-click left playback paused/resumed"
        self.check("Fullscreen (double-click)", dbl)

        def picture():
            self.open_menu("settings"); self.pick("Picture")
            self.pick("Zoom"); time.sleep(0.4)
            assert self.ip.get("panscan") == 1.0, f"Zoom: panscan {self.ip.get('panscan')}"
            self.pick("Stretch"); time.sleep(0.4)
            assert self.ip.get("keepaspect") is False and self.ip.get("panscan") == 0.0, f"Stretch: keepaspect {self.ip.get('keepaspect')} panscan {self.ip.get('panscan')}"
            self.pick("Fit"); time.sleep(0.4)
            assert self.ip.get("keepaspect") is True and self.ip.get("panscan") == 0.0, "Fit did not restore the picture"
            return "fit / zoom / stretch change panscan and keepaspect"
        self.check("Picture: fit / zoom / stretch", picture)

        def ontop():
            self.ip.set("ontop", False)
            self.w.key("t"); time.sleep(0.4)
            assert self.ip.get("ontop") is True, "T did not keep the window on top"
            self.w.key("t"); time.sleep(0.4)
            assert self.ip.get("ontop") is False
        self.check("Keep on top (T)", ontop)

    def sound(self):
        graph_has = {"balanced": "acompressor", "dialogue": "highpass", "night": "ratio", "cinema": "alimiter", "music": "alimiter"}

        def af():
            return [f for f in (self.ip.get("af") or []) if f.get("label") == "wtsound"]

        def profiles():
            if not self.tracks("audio"):
                raise NotApplicable("no audio track to process")
            self.pause(False)
            src_ch = (self.ip.get("audio-params") or {}).get("channel-count")
            out = []
            for pid in ("original", "balanced", "dialogue", "night", "cinema", "music", "custom"):
                self.open_menu("sound")
                title = {"dialogue": "Dialogue boost", "night": "Night mode"}.get(pid, pid.capitalize())
                self.pick(title); time.sleep(1.2)
                f = af()
                if pid == "original":
                    assert not f, f"'Original' left a filter in the chain: {f}"
                else:
                    assert f and f[0].get("enabled"), f"profile {pid}: no enabled 'wtsound' filter in af ({self.ip.get('af')})"
                    g = f[0]["params"]["graph"]
                    if pid in graph_has:
                        assert graph_has[pid] in g, f"profile {pid}: graph lacks {graph_has[pid]!r}: {g}"
                # audio really flows through it
                p1 = self.pos(); time.sleep(1.5); p2 = self.pos()
                assert p2 is not None and p1 is not None and p2 - p1 > 0.8, f"profile {pid}: playback stalled ({p1} -> {p2})"
                ao = self.ip.get("audio-out-params") or {}
                assert ao.get("samplerate"), f"profile {pid}: no audio output parameters ({ao})"
                # (audio-out-params is the DEVICE format - a stereo device always shows 2 - so the layout is judged from the graph)
                if f:
                    g = f[0]["params"]["graph"]
                    if pid == "cinema":
                        assert "pan=" not in g and "channel_layouts" not in g, f"cinema must keep the surround layout but the graph downmixes: {g}"
                    elif pid in ("balanced", "dialogue", "night", "music") and src_ch and src_ch > 2:
                        assert "pan=stereo" in g, f"profile {pid} on a {src_ch}-channel source must downmix with pan: {g}"
                out.append(f"{pid}:{ao.get('channels')}")
                self.close_menu(); self.park()
            return f"source {src_ch} ch; " + ", ".join(out)
        self.check("Sound profiles (menu, all seven)", profiles)

        def key():
            if not self.tracks("audio"):
                raise NotApplicable("no audio track")
            self.ip.set("af", [])
            self.open_menu("sound"); self.pick("Original"); self.close_menu(); self.park()
            self.w.key("e"); time.sleep(0.9)
            assert af() and af()[0].get("enabled"), "E from Original did not enable a profile"
            return "E cycles to the next profile"
        self.check("Sound profile (E)", key)

        def reapply():
            """The profile is re-applied when the audio format changes (an HLS audio switch), not left stale."""
            tl = self.tracks("audio")
            if len(tl) < 2:
                raise NotApplicable("one audio track: no format change to follow")
            self.open_menu("sound"); self.pick("Dialogue"); self.close_menu(); self.park()
            self.ip.set("aid", tl[1]["id"]); time.sleep(1.5)
            f = af()
            assert f and f[0].get("enabled"), "after switching audio track the sound profile is gone"
            self.ip.set("aid", tl[0]["id"]); time.sleep(1.0)
        self.check("Sound profile survives audio-track switch", reapply)
        try:
            self.open_menu("sound"); self.pick("Balanced"); self.close_menu(); self.park()
        except Exception:  # noqa: BLE001
            pass

    def panels(self):
        def stats():
            self.w.key("i"); time.sleep(0.6)
            assert self.ui_state().get("info") == "true", "I did not open the statistics panel"
            self.w.key("i"); time.sleep(0.4)
            assert self.ui_state().get("info") == "false"
            self.open_menu("settings"); self.pick("Playback statistics"); time.sleep(0.4)
            assert self.ui_state().get("info") == "true", "settings menu did not open statistics"
            self.close_menu(); self.w.key("i"); time.sleep(0.3)
            assert self.ui_state().get("info") == "false"
        self.check("Statistics panel (I / menu)", stats)

        def help_():
            self.w.key("?"); time.sleep(0.5)
            assert self.ui_state().get("help") == "true", "? did not show the shortcut list"
            self.w.key("SPACE"); time.sleep(0.4)
            assert self.ui_state().get("help") == "false", "a key did not close the shortcut list"
            assert self.ip.get("pause") in (False, True)
        self.check("Keyboard shortcut sheet (?)", help_)

        def menu_keys():
            self.w.key("TAB"); time.sleep(0.5)
            assert self.ui_state().get("menu") == "true", "Tab did not open the menu"
            p = self.pos()
            self.w.key("DOWN"); self.w.key("ENTER"); time.sleep(0.5)
            assert int(self.ui_state().get("menu_depth", "0")) >= 1, "Enter did not open a submenu"
            self.w.key("ESC"); time.sleep(0.3)
            assert int(self.ui_state().get("menu_depth", "0")) == 1, "Esc did not go back one level"
            self.w.key("ESC"); time.sleep(0.3)
            assert self.ui_state().get("menu") == "false", "Esc did not close the menu"
            self.w.key("MBTN_RIGHT") if False else None
            self.w.click(*[v // 2 for v in self.size()], right=True); time.sleep(0.5)
            assert self.ui_state().get("menu") == "true", "right-click did not open the menu"
            self.w.click(*[v // 2 for v in self.size()], right=True); time.sleep(0.5)
            assert self.ui_state().get("menu") == "false", "right-click did not close the menu"
        self.check("Menu: Tab / arrows / Enter / Esc / right-click", menu_keys)

        def shot():
            d = Path(tempfile.mkdtemp(prefix="rp-shot-"))
            self.ip.set("screenshot-dir", str(d))
            self.w.key("s"); time.sleep(2.0)
            files = list(d.glob("*"))
            assert files and files[0].stat().st_size > 1000, f"S produced no screenshot in {d}"
            return f"{files[0].name}, {files[0].stat().st_size} bytes"
        self.check("Screenshot (S)", shot)

        def frame():
            self.pause(True)
            p0 = self.pos()
            self.w.key("."); time.sleep(0.5)
            p1 = self.pos()
            assert p1 is not None and p1 > p0, f"frame step did not advance ({p0} -> {p1})"
            self.w.key(","); time.sleep(0.6)
            assert self.pos() < p1, "frame back-step did not go back"
        self.check("Frame step (. ,)", frame)

    def timer(self):
        def menu():
            self.open_menu("settings"); self.pick("Sleep timer")
            self.pick("15 minutes"); time.sleep(0.4)
            st = self.ui_state()
            left = float(st.get("sleep_left", "nan"))
            assert 850 < left <= 901, f"15 minutes: sleep_left {st.get('sleep_left')}"
            if self.data_dir:
                time.sleep(1.0)
                saved = self.persisted().get("sleep")
                assert saved and saved.get("until", 0) > time.time() + 800, f"timer not persisted for the next episode: {saved}"
            self.open_menu("settings"); self.pick("Sleep timer"); self.pick("End of")
            assert self.ui_state().get("sleep_left") == "none"       # end-of-episode mode has no countdown
            self.open_menu("settings"); self.pick("Sleep timer"); self.pick("Off"); time.sleep(0.3)
            assert self.ui_state().get("sleep_left") == "none"
            if self.data_dir:
                time.sleep(1.0)
                assert not self.persisted().get("sleep"), "Off did not clear the saved timer"
            return "15 min counts down from ~900 s, is saved for the next episode, Off clears it"
        self.check("Sleep timer (menu, persistence)", menu)

        def fires_hidden():
            self.pause(False); self.ip.set("volume", 80); time.sleep(0.2)
            self.ip.cmd("script-message-to", "wt_player", "wt-sleep", "3")
            W, H = self.size()
            self.w.move(W - 3, 3)                      # pointer parked in a corner: controls fade out, nothing is "interacted with"
            time.sleep(6.5)
            assert self.ip.get("pause") is True, "the sleep timer did not pause playback while the controls were hidden"
            assert self.ip.get("volume") == 80, f"volume not restored after the fade-out ({self.ip.get('volume')})"
            self.pause(False)
        self.check("Sleep timer fires with controls hidden", fires_hidden)

        def eoe():
            d = self.dur()
            if not d or not self.ip.get("seekable"):
                raise NotApplicable("needs a seekable source with a known duration")
            self.pause(False)
            self.open_menu("settings"); self.pick("Sleep timer"); self.pick("End of"); self.close_menu(); self.park()
            self.ip.cmd("seek", d - 6, "absolute+exact"); time.sleep(0.5)
            self.wait_for(lambda: self.ip.get("pause") is True, "end-of-item sleep pause", timeout=14)
            assert self.alive(), "the player quit instead of pausing at the end"
            pos = self.pos()
            assert pos >= d - 3, f"paused at {pos}, not at the end ({d})"
            self.ip.cmd("seek", d * 0.4, "absolute+exact"); self.settle()      # resuming at the very end would (rightly) end the file
            return f"paused at {pos:.1f}s of {d:.1f}s; player still open"
        self.check("Sleep timer: end of episode/movie", eoe)

    def episodes(self, expect_nav: bool, kind: str):
        """Episode navigation present/absent exactly as the source supports it. Returns True if a Next control exists."""
        hits = self.r.hits()
        have_next = "next" in hits
        def presence():
            if expect_nav:
                assert have_next or "prev" in hits or "episodes" in hits, f"navigation expected for {kind} but there is no next/prev/episodes control"
            else:
                assert not (have_next or "prev" in hits or "episodes" in hits), f"controls for episode navigation shown where there is none: {[k for k in ('next', 'prev', 'episodes') if k in hits]}"
            return "navigation controls " + ("present" if expect_nav else "absent (no dead buttons)")
        self.check("Episode controls match what the source offers", presence)
        return have_next

    def skip_chapters(self):
        chs = self.ip.get("chapter-list") or []
        def f():
            titles = [(c.get("title") or "").lower() for c in chs]
            if not any(re.search(r"opening|^op$|intro|recap|ending|^ed$|credits|outro", t) for t in titles):
                raise NotApplicable(f"no intro/recap/credits chapter in this source (chapters: {len(chs)}: {titles[:4]})")
            op = next(c for c in chs if re.search(r"opening|^op$|intro|recap", (c.get("title") or "").lower()))
            idx = chs.index(op)
            end = chs[idx + 1]["time"]
            self.pause(False)
            self.ip.cmd("seek", op["time"] + 3, "absolute+exact"); self.settle(); time.sleep(0.5)
            hits = self.r.hits()
            assert "skip" in hits, f"no 'Skip intro' offer inside the {op['title']!r} chapter ({sorted(hits)})"
            self.r.click_id("skip"); time.sleep(1.0); p = self.settle()
            assert p >= end - 0.5, f"Skip intro left position {p:.1f} before the end of the chapter ({end:.1f})"
            return f"'{op['title']}' skipped to {p:.1f}s"
        self.check("Skip intro / recap", f)

        def chnav():
            if len(chs) < 2:
                raise NotApplicable("fewer than two chapters")
            self.pause(True)
            self.ip.cmd("seek", chs[0]["time"] + 1, "absolute+exact"); self.settle()
            self.w.key("PGDWN"); time.sleep(0.6); p = self.settle()
            assert abs(p - chs[1]["time"]) < 1.5, f"Page Down went to {p:.1f}, chapter 2 starts {chs[1]['time']:.1f}"
            self.open_menu("settings"); self.pick("Chapters")
            self.pick(chs[0].get("title") or "Chapter 1"); time.sleep(0.6); p = self.settle()
            assert p < chs[1]["time"] - 0.5, f"chapter menu did not jump back to chapter 1 ({p:.1f})"
        self.check("Chapter navigation (PgDn, menu)", chnav)

        def credits():
            cr = [c for c in chs if re.search(r"ending|^ed$|credits|outro", (c.get("title") or "").lower())]
            if not cr:
                raise NotApplicable("no credits chapter in this source")
            self.pause(False)
            self.ip.cmd("seek", cr[0]["time"] + 2, "absolute+exact"); self.settle(); time.sleep(0.5)
            hits = self.r.hits()
            assert "skip" in hits, f"no 'Skip credits' offer in the {cr[0]['title']!r} chapter"
            return "offer shown"
        self.check("Skip credits (offer)", credits)

    def upnext(self, nav: bool):
        d = self.dur()

        def f():
            if not nav:
                self.pause(False)
                if not d:
                    raise NotApplicable("no duration")
                self.ip.cmd("seek", d - 25, "absolute+exact"); self.settle(); time.sleep(0.8)
                hits = self.r.hits()
                assert "upnext" not in hits, "an 'Up next' card appeared where there is no next item"
                return "no card (no next item), as it should be"
            self.pause(False)
            self.ip.cmd("seek", d - 25, "absolute+exact"); self.settle(); time.sleep(0.8)
            hits = self.r.hits()
            assert "upnext" in hits and "upnext-cancel" in hits, f"no 'Up next' card with Play now / Stay in the last 30 s ({sorted(hits)})"
            self.r.click_id("upnext-cancel"); time.sleep(0.5)
            assert self.ui_state().get("autonext_off") == "true", "Stay did not cancel the autoplay"
            hits = self.r.hits()
            assert "upnext-cancel" not in hits, "Stay button still offered after cancelling"
            self.wait_for(lambda: self.ip.get("pause") is True, "hold at the end after Stay", timeout=40)
            assert self.alive(), "the player closed at the end although autoplay was cancelled (Stay)"
            assert self.ui_state().get("held") == "true"
            return "countdown card, Stay cancels it and the player holds at the end"
        self.check("Autoplay countdown / Stay", f)
