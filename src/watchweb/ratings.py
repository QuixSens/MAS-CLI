"""The Custom Weighted Score: one approximate 0-10 number from three sources' ratings.

This is a personal comparison aid, not a rating any of the three services
publishes or endorses. The three numbers do not measure the same thing:
Letterboxd and IMDb are averages of members' star / 1-10 ratings, while the
Rotten Tomatoes Tomatometer is the SHARE of critics' reviews that are positive
(a 90 % film is one nine in ten critics liked, not one rated 9/10). Putting
them on one scale is a convenience, so the result is labelled approximate and
every contribution is shown next to it.

Rules:
  * each source is normalised to 0-10: Letterboxd (out of 5) x 2, IMDb as is,
    Tomatometer percentage / 10;
  * WEIGHTS below are the only place the weighting is defined;
  * a missing source is left out - never counted as zero - and the weights of
    the sources that are present are scaled up to sum to 100 %
    (e.g. no Tomatometer: Letterboxd 62.5 %, IMDb 37.5 %);
  * fewer than MIN_SOURCES sources: no score - one source alone would only be
    that source's own rating rescaled, presented as if it were a blend. The
    Rotten Tomatoes audience score and TMDB's user score are shown separately
    and never stand in for the Tomatometer (or anything else);
  * Letterboxd's rating is shown through Letterboxd's own embed, which this site
    cannot read, so it counts only if a permitted source ever carries the number
    (in practice it is listed as missing).
"""

from __future__ import annotations

# The weighting. Change it here; nothing else in the code knows these numbers.
WEIGHTS: dict[str, float] = {
    "letterboxd": 0.50,
    "imdb": 0.30,
    "rt_tomatometer": 0.20,
}

MIN_SOURCES = 2                      # a "blend" of one rating is not shown

LABELS = {"letterboxd": "Letterboxd", "imdb": "IMDb", "rt_tomatometer": "Rotten Tomatoes Tomatometer"}


def normalise(key: str, rating: dict | None) -> float | None:
    """A source rating ({"value", "scale"}) on 0-10, or None when it is unavailable or malformed."""
    if not rating or rating.get("value") is None:
        return None
    try:
        value, scale = float(rating["value"]), float(rating.get("scale") or 0)
    except (TypeError, ValueError):
        return None
    expected = {"letterboxd": 5.0, "imdb": 10.0, "rt_tomatometer": 100.0}.get(key)
    if expected is None or scale != expected or not 0 <= value <= scale:
        return None                     # never guess what an unexpected scale means
    return {"letterboxd": value * 2, "imdb": value, "rt_tomatometer": value / 10}[key]


def weighted(ratings: dict[str, dict | None], weights: dict[str, float] | None = None,
             min_sources: int = MIN_SOURCES) -> dict:
    """The score, how each available source contributed, and which ones were missing."""
    weights = WEIGHTS if weights is None else weights
    present = {k: normalise(k, ratings.get(k)) for k in weights}
    used = {k: v for k, v in present.items() if v is not None and weights[k] > 0}
    missing = [k for k in weights if k not in used]
    total = sum(weights[k] for k in used)
    contributions = []
    score = None
    if len(used) >= max(min_sources, 1) and total > 0:
        score = 0.0
        for k, v in used.items():
            eff = weights[k] / total
            score += v * eff
            contributions.append({"key": k, "label": LABELS.get(k, k), "normalised": round(v, 2),
                                  "weight": weights[k], "effective_weight": round(eff, 4),
                                  "points": round(v * eff, 2)})
    return {
        "score": None if score is None else round(score, 1),
        "scale": 10,
        "approximate": True,
        "contributions": contributions,
        "missing": [{"key": k, "label": LABELS.get(k, k), "weight": weights[k]} for k in missing],
        "weights": dict(weights),
        "min_sources": min_sources,
        "sources_used": len(used),
        "explanation": (
            "A custom comparison number, not an official rating of Letterboxd, IMDb or Rotten Tomatoes. "
            "Letterboxd (out of 5, doubled) and IMDb (out of 10) are average audience ratings; the Tomatometer is "
            "the percentage of critics' reviews that are positive, divided by 10 here - a share of positive "
            "reviews, not an average score - so the result is only approximate. Missing ratings are left out and "
            "the remaining weights are scaled up to 100 %; they are never counted as zero. "
            f"At least {min_sources} ratings are needed for a score. Letterboxd's rating appears in Letterboxd's own "
            "embedded chart, which this site cannot read, so it is normally not counted."),
    }
