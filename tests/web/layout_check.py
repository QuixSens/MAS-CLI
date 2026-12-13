"""Every page, in an ordinary and in very wide windows: its blocks fill the page and leave the same space on both sides.

    vendor\\python\\python.exe -m tests.web.layout_check        (needs web\\dist; a scratch site, never the viewer's data)
"""

from __future__ import annotations

import json
import sys
import time

from tests.web.tv_nav_check import ROOT, Rig

PAGES = ["home", "continue", "history", "stats", "watchlist", "local", "drive", "downloads", "settings", "more", "movies", "series",
         "search", "anime", "anime/9001"]
WIDTHS = (1366, 1920, 2560, 3440)

# Blocks are stretched by the page (a column): one that asks to start at the left itself (a lone button) is left alone.
MEASURE = """(() => {
  const main = document.querySelector('main.content'), w = document.documentElement.clientWidth, bad = [];
  if (document.documentElement.scrollWidth > w + 1) bad.push('the page scrolls sideways');
  let n = 0;
  for (const el of main.children) {
    const cs = getComputedStyle(el), r = el.getBoundingClientRect();
    if (!r.width || ['absolute', 'fixed'].includes(cs.position) || cs.alignSelf === 'flex-start') continue;
    n++;
    if (Math.abs(r.left - (w - r.right)) > 2) bad.push(`${el.tagName}.${el.className}: ${Math.round(r.left)} left, ${Math.round(w - r.right)} right`);
  }
  return {n, bad};
})()"""


def main() -> int:
    rig, failed = Rig(ROOT / "web" / "dist"), 0
    try:
        rig.seed()
        rig.start_site()
        rig.start_browser(WIDTHS[0], 900, 1)
        rig.navigate(f"http://127.0.0.1:{rig.port}/#/home", wait=2.0)
        media = rig.cdp.ev("fetch('/api/v1/history?limit=1').then(r => r.json()).then(j => j.items[0].id)")
        for page in [*PAGES, f"media/{media}?raw=1"]:
            rig.cdp.ev(f"location.hash = {json.dumps('#/' + page)}")
            time.sleep(2.0)
            for width in WIDTHS:
                rig.cdp.call("Emulation.setDeviceMetricsOverride", width=width, height=900, deviceScaleFactor=1, mobile=False)
                time.sleep(0.3)
                got = rig.cdp.ev(MEASURE)
                bad = got["bad"] or ([] if got["n"] else ["nothing on the page"])
                failed += bool(bad)
                for b in bad:
                    print(f"FAIL {page} at {width}: {b}")
        print("failed" if failed else "ok", f"({len(PAGES) + 1} pages, {len(WIDTHS)} widths)")
        return 1 if failed else 0
    finally:
        rig.stop()


if __name__ == "__main__":
    sys.exit(main())
