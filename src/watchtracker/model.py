"""Pure calculations: viewed-interval coverage and the completion policy.

Three different numbers are tracked and never conflated:

  resume position   - the newest durable playback position (a timestamp);
  viewing time      - wall time spent actually playing (pauses, stalls and
                      seeks excluded), the `active_seconds` of each session;
  coverage          - the union of media-time intervals traversed by natural
                      playback. Seeking from 10:00 to 30:00 adds nothing
                      between them; rewatching adds nothing new either.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

# Consecutive segments separated by less than this are treated as touching
# (frame-boundary jitter around a pause or a tiny seek).
ADJACENCY_TOLERANCE_S = 1.0


def merge_intervals(intervals, tolerance: float = ADJACENCY_TOLERANCE_S) -> list[tuple[float, float]]:
    clean = []
    for a, b in intervals:
        if a is None or b is None:
            continue
        a, b = float(a), float(b)
        if not (math.isfinite(a) and math.isfinite(b)):
            continue
        if b < a:
            a, b = b, a
        clean.append((max(0.0, a), max(0.0, b)))
    clean.sort()
    merged: list[list[float]] = []
    for a, b in clean:
        if merged and a <= merged[-1][1] + tolerance:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [(a, b) for a, b in merged]


def clip_intervals(intervals, duration: float | None) -> list[tuple[float, float]]:
    if not duration or duration <= 0:
        return list(intervals)
    out = []
    for a, b in intervals:
        a2, b2 = max(0.0, a), min(duration, b)
        if b2 > a2:
            out.append((a2, b2))
    return out


def covered_seconds(intervals) -> float:
    return sum(b - a for a, b in intervals)


def valid_duration(duration) -> bool:
    return duration is not None and isinstance(duration, (int, float)) and math.isfinite(duration) and duration > 1.0


@dataclass
class CompletionResult:
    completed: bool
    basis: str | None          # "eof" | "threshold" | None
    note: str | None           # human explanation when not completed / uncertain
    coverage_ratio: float | None
    reach_ratio: float | None


def evaluate_completion(*, duration, session_segments, cycle_segments, reached_eof: bool,
                        end_reason: str | None, threshold: float, min_coverage: float) -> CompletionResult:
    """Decide whether a finished session completes the title.

    session_segments: natural segments of this session only.
    cycle_segments:   natural segments of every session of this title since
                      its last completion, including this one - so a film
                      watched in two sittings completes on the second.
    """
    if not valid_duration(duration):
        if reached_eof or end_reason == "eof":
            return CompletionResult(False, None,
                                    "playback reached the end, but the duration is unknown "
                                    "(live or unseekable stream); completion not determined",
                                    None, None)
        return CompletionResult(False, None, None, None, None)

    cyc = clip_intervals(merge_intervals(cycle_segments), duration)
    cov_ratio = covered_seconds(cyc) / duration
    ses = clip_intervals(merge_intervals(session_segments), duration)
    reach = max((b for _, b in ses), default=0.0)
    reach_ratio = reach / duration
    natural_eof = reached_eof or end_reason == "eof"

    if natural_eof:
        if cov_ratio >= min_coverage:
            return CompletionResult(True, "eof", None, cov_ratio, reach_ratio)
        return CompletionResult(
            False, None,
            f"the player reported end of file, but only {cov_ratio:.0%} of the content was "
            f"actually played (needs {min_coverage:.0%}), so it is not counted as watched",
            cov_ratio, reach_ratio)

    if reach_ratio >= threshold:
        if cov_ratio >= min_coverage:
            return CompletionResult(True, "threshold", None, cov_ratio, reach_ratio)
        return CompletionResult(
            False, None,
            f"playback reached {reach_ratio:.0%} but only {cov_ratio:.0%} was actually "
            f"played (needs {min_coverage:.0%})",
            cov_ratio, reach_ratio)

    return CompletionResult(False, None, None, cov_ratio, reach_ratio)


def resume_target(resume_position, latest_completed: bool, policy: str) -> float:
    if resume_position is None:
        return 0.0
    if latest_completed and policy == "restart":
        return 0.0
    return max(0.0, float(resume_position))


def fmt_clock(seconds) -> str:
    """Rounded to the nearest second, h:mm:ss."""
    if seconds is None:
        return "--:--"
    s = int(round(float(seconds)))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"


def fmt_duration(seconds) -> str:
    if seconds is None:
        return "-"
    s = int(round(float(seconds)))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h}h {m:02d}m"
    if m:
        return f"{m}m {sec:02d}s"
    return f"{sec}s"
