"""
Live Sync Blender status-bar progress reporter state machine.

Owns the single active / pending-close `BlenderProgressReporter` instance and its
delayed-close timer so overlapping baseline and delta `WORLD_MESH_READY` ticks
never drop `rep.close()` and leave stale text in the Blender status bar.
"""

from __future__ import annotations

from typing import Optional

import bpy

_progress_reporter = None
_pending_close_reporter = None
_delayed_close_callback = None


def _cancel_delayed_close_timer() -> None:
    global _delayed_close_callback
    if _delayed_close_callback is not None:
        if bpy is not None and hasattr(bpy.app, "timers") and bpy.app.timers.is_registered(_delayed_close_callback):
            try:
                bpy.app.timers.unregister(_delayed_close_callback)
            except Exception:
                pass
        _delayed_close_callback = None


def has_active_progress_reporter() -> bool:
    """Returns True if a progress reporter is currently active or awaiting delayed close."""
    return _progress_reporter is not None or _pending_close_reporter is not None


def get_progress_reporter(title: str = "Mozi Live Sync"):
    """Returns (or lazily starts) the singleton Live Sync BlenderProgressReporter."""
    global _progress_reporter, _pending_close_reporter
    _cancel_delayed_close_timer()
    if _progress_reporter is None and _pending_close_reporter is not None:
        _progress_reporter = _pending_close_reporter
        _pending_close_reporter = None
    if _progress_reporter is None:
        from ...utils.progress import BlenderProgressReporter

        _progress_reporter = BlenderProgressReporter(bpy.context, title=title)
        _progress_reporter.start()
    else:
        _progress_reporter.title = title
    return _progress_reporter


def finish_progress_message(message: str) -> None:
    """Updates the currently active reporter (if any) to 100% with a final message."""
    if _progress_reporter is not None:
        _progress_reporter.update(_progress_reporter.total, _progress_reporter.total, message=message)


def close_progress_reporter(delay_sec: float = 0.0) -> None:
    """Closes the active/pending reporter immediately or schedules a delayed close."""
    global _progress_reporter, _pending_close_reporter, _delayed_close_callback
    _cancel_delayed_close_timer()

    if _progress_reporter is not None:
        rep = _progress_reporter
        _progress_reporter = None
        if _pending_close_reporter is not None and _pending_close_reporter is not rep:
            _pending_close_reporter.close()
            _pending_close_reporter = None
    elif _pending_close_reporter is not None:
        rep = _pending_close_reporter
    else:
        return

    if delay_sec > 0 and bpy is not None and hasattr(bpy.app, "timers"):
        _pending_close_reporter = rep

        def _delayed_close() -> Optional[float]:
            global _pending_close_reporter, _delayed_close_callback
            _delayed_close_callback = None
            target = _pending_close_reporter
            _pending_close_reporter = None
            if target is not None:
                target.close()
            return None

        _delayed_close_callback = _delayed_close
        bpy.app.timers.register(_delayed_close, first_interval=delay_sec)
    else:
        _pending_close_reporter = None
        rep.close()
