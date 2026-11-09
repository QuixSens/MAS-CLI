"""Local website for the watch tracker.

A thin layer over watchtracker: it reads through the library functions,
writes only through them (in their own transactions), and starts playback only
through watchtracker.launch / watchtracker.actions. It never records progress
itself - the mpv observer and the ingester remain the only progress writers.
"""

__version__ = "0.1.0"
