"""Local media for the real-playback matrix: a 'movie' with the features real files have (two audio languages, one of them 5.1,
two subtitle tracks - SRT and styled ASS - and chapters named like an anime/series file) and a two-episode series folder.
Generated once with the project's ffmpeg into tests\\media (cached)."""
from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FFMPEG = ROOT / "vendor" / "ffmpeg" / "ffmpeg.exe"
MEDIA = ROOT / "tests" / "media"
NO_WINDOW = 0x08000000

SRT = """1
00:00:02,000 --> 00:00:06,000
First line of dialogue

2
00:00:10,000 --> 00:00:14,000
Second line, a little later

3
00:01:00,000 --> 00:01:04,000
A minute in
"""

ASS = """[Script Info]
ScriptType: v4.00+
PlayResX: 1280
PlayResY: 720

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,48,&H0000FFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,40,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:03.00,0:00:07.00,Default,,0,0,0,,Styled yellow line
"""

CHAPTERS = """;FFMETADATA1
[CHAPTER]
TIMEBASE=1/1000
START=0
END=20000
title=Opening
[CHAPTER]
TIMEBASE=1/1000
START=20000
END=150000
title=Episode
[CHAPTER]
TIMEBASE=1/1000
START=150000
END=180000
title=Ending
"""


def _run(cmd):
    subprocess.run(cmd, check=True, creationflags=NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def movie() -> Path:
    """matrix-movie.mkv: 3 min 1280x720; audio 1 = English stereo, audio 2 = Japanese 5.1; subs: English SRT, English ASS; chapters."""
    out = MEDIA / "matrix-movie.mkv"
    if out.exists() and out.stat().st_size > 0:
        return out
    MEDIA.mkdir(parents=True, exist_ok=True)
    (MEDIA / "matrix.srt").write_text(SRT, "utf-8")
    (MEDIA / "matrix.ass").write_text(ASS, "utf-8")
    (MEDIA / "matrix.ffmeta").write_text(CHAPTERS, "utf-8")
    tmp = out.with_name("matrix-movie.part.mkv")
    d = 180
    _run([str(FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
          "-f", "lavfi", "-i", f"testsrc2=size=1280x720:rate=25:duration={d}",
          "-f", "lavfi", "-i", f"sine=frequency=330:sample_rate=48000:duration={d}",
          "-f", "lavfi", "-i", f"sine=frequency=550:sample_rate=48000:duration={d}",
          "-i", str(MEDIA / "matrix.srt"), "-i", str(MEDIA / "matrix.ass"), "-i", str(MEDIA / "matrix.ffmeta"),
          "-filter_complex", "[2:a]pan=5.1|FL=c0|FR=c0|FC=c0|LFE=c0|BL=c0|BR=c0[a51]",
          "-map", "0:v", "-map", "1:a", "-map", "[a51]", "-map", "3", "-map", "4", "-map_metadata", "5",
          "-c:v", "libx264", "-preset", "ultrafast", "-g", "50", "-pix_fmt", "yuv420p",
          "-c:a:0", "aac", "-b:a:0", "64k", "-c:a:1", "aac", "-b:a:1", "192k",
          "-c:s:0", "srt", "-c:s:1", "ass",
          "-metadata:s:a:0", "language=eng", "-metadata:s:a:0", "title=English stereo",
          "-metadata:s:a:1", "language=jpn", "-metadata:s:a:1", "title=Japanese 5.1",
          "-metadata:s:s:0", "language=eng", "-metadata:s:s:1", "language=eng", "-metadata:s:s:1", "title=Signs",
          str(tmp)])
    tmp.replace(out)
    return out


def episodes() -> list[Path]:
    """Two 'episodes' of a local series, named the way files are (Show.S01E01.mkv), 150 s each, with chapters."""
    outs = []
    for n in (1, 2):
        out = MEDIA / f"Matrix Show.S01E0{n}.mkv"
        if not (out.exists() and out.stat().st_size > 0):
            tmp = out.with_name(out.stem + ".part.mkv")
            _run([str(FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
                  "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=25:duration=150",
                  "-f", "lavfi", "-i", f"sine=frequency={300 + 100 * n}:sample_rate=48000:duration=150",
                  "-c:v", "libx264", "-preset", "ultrafast", "-g", "50", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "64k", str(tmp)])
            tmp.replace(out)
        outs.append(out)
    return outs
