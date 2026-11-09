"""Controlled adapters between the canonical database and each app's own store.

Rules shared by every adapter:
  * the canonical database is the authority for combined history;
  * an app value is imported only when it is newer than anything the tracker
    observed for that title (plus a margin, because the app and the tracker
    observe the same playback a moment apart - that is one viewing, not two);
  * canonical progress is written back only when strictly newer than the
    app's own value, and only through the app's own storage format, while the
    launcher has not started the app yet (no concurrent writers);
  * app records are never deleted.
"""

SAME_OBSERVATION_MARGIN_MS = 120_000
