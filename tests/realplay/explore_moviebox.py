"""Exploration: a real MovieBox movie / series episode in a real window, controls via real window messages."""
import sys, time, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.realplay.session import Site
from tests.realplay.rp import Run
from tests.mpvui.driver import sync_config

sync_config()
kind = sys.argv[1] if len(sys.argv) > 1 else "movie"
query = sys.argv[2] if len(sys.argv) > 2 else ("interstellar" if kind == "movie" else "breaking bad")
site = Site("rp-mb")
def api(path):
    r = site.c.get(path)
    return r.json()
try:
    hits = api(f"/api/v1/video/search?provider=moviebox&q={query}")["items"]
    pick = next(h for h in hits if h["type"] == ("movie" if kind == "movie" else "series"))
    print("title", pick["title"], pick["subject"])
    subject = pick["subject"]
    if kind == "series":
        t = api(f"/api/v1/video/title?provider=moviebox&subject={subject}")
        subject = next((d["subject"] for d in t["dubs"] if "original" in d["label"].lower()), subject)
        rel = api(f"/api/v1/video/releases?provider=moviebox&subject={subject}&season=1&episode=1")
    else:
        rel = api(f"/api/v1/video/releases?provider=moviebox&subject={subject}&season=0&episode=0")
    print("releases", [(x["quality"], x["dash"], x["captions"], x["host"]) for x in rel["items"]])
    cand = next((x for x in rel["items"] if not x["dash"]), rel["items"][0])
    cap = None
    if cand["captions"]:
        caps = api(f"/api/v1/video/captions?release={cand['release_id']}")["items"]
        print("captions", [c["name"] for c in caps][:8])
        cap = next((c for c in caps if "english" in c["name"].lower()), caps[0] if caps else None)
    jid, pipe, pid = site.play_moviebox_release(cand["release_id"], cap["caption_id"] if cap else None)
    print("job", jid, pipe, pid)
    r = Run(pipe, pid=pid)
    ip, w = r.ipc, r.win
    ip.wait("duration", lambda v: v is not None, 90)
    time.sleep(4)
    W, H = r.size()
    print("window", W, H, "format", ip.get("file-format"), "dur", ip.get("duration"), "seekable", ip.get("seekable"), "partial", ip.get("partially-seekable"), "demuxer", ip.get("current-demuxer"))
    print("chapters", ip.get("chapter-list"))
    for t in ip.get("track-list") or []:
        print("track", {k: t.get(k) for k in ("id", "type", "lang", "title", "codec", "external", "selected", "demux-channel-count", "demux-w", "demux-h")})
    print("audio-params", ip.get("audio-params"))
    print("af", ip.get("af"))
    print("cache", ip.get("demuxer-cache-state"))
    def st(label):
        print(f"{label:22s} pause={ip.get('pause')} pos={ip.get('time-pos')} vol={ip.get('volume')} mute={ip.get('mute')} speed={ip.get('speed')} sid={ip.get('sid')} aid={ip.get('aid')} seeking={ip.get('seeking')}")
    st("start")
    hits = r.hits()
    print("controls", sorted(hits))
    for hid in ("play", "play", "fwd10", "back10"):
        r.click_id(hid); time.sleep(1.5); st("click " + hid)
    sk = r.hits()["seek"]; y = (sk["y0"] + sk["y1"]) / 2
    w.click(sk["x0"] + (sk["x1"] - sk["x0"]) * 0.5, y); time.sleep(4); st("seekbar 50%")
    print("  expected", (ip.get("duration") or 0) * 0.5)
    w.key("RIGHT"); time.sleep(2.5); st("RIGHT")
    w.key("LEFT"); time.sleep(2.5); st("LEFT")
    w.key("c"); time.sleep(0.8); st("c")
    w.key("a"); time.sleep(0.8); st("a")
    w.key("e"); time.sleep(0.8); print("af", ip.get("af"))
    w.key("]"); time.sleep(0.5); st("]")
    w.key("BS"); time.sleep(0.5)
    w.key("i"); time.sleep(1.0)
    print("cache after", ip.get("demuxer-cache-state"))
    print("---- errors", r.errors())
    print("\n".join(l for l in ip.logs if "[wt_player]" in l or "[watchtracker]" in l or "[ffmpeg]" in l)[-2500:])
    ip.cmd("quit")
    time.sleep(1)
    print(site.logfile.read_text("utf-8")[-3000:] if site.logfile.exists() else "NO LOG FILE")
finally:
    time.sleep(2)
    site.close()
