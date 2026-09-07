"""Thread bridge: engine (background asyncio thread) -> Qt UI thread.

The executor's progress callback runs on the engine thread. Emitting a Qt
Signal is thread-safe and delivers to slots on the UI thread via a queued
connection, so widgets are only ever touched from the UI thread.
"""
from __future__ import annotations

from PySide6.QtCore import QObject, Signal


class EngineBridge(QObject):
    # payload dict: {type, item, index, status, counts, ...}
    event = Signal(dict)

