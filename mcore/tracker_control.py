"""Manual operator pause shared by workers and the independent monitor."""
import os
from pathlib import Path

PAUSE_FILE = Path(os.environ.get('MCORE_TRACKER_PAUSE_FILE', '/etc/mcore/jackett.pause'))


def paused():
    return PAUSE_FILE.exists()


class TrackerPaused(ValueError):
    def __init__(self):
        super().__init__('Tracker requests manually paused')


def check():
    if paused():
        raise TrackerPaused()
