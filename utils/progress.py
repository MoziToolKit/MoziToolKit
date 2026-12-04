"""
MoziToolKit Blender UI Progress & Status Bar Manager.

Wraps Blender WindowManager progress bar and Workspace status text APIs
with robust RAII exception safety, preventing frozen progress indicators.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Generator, Optional

import bpy

from ..bridge.progress import ProgressReport
from ..i18n import format_backend_message, format_progress_title, tr

logger = logging.getLogger("MoziToolKit.Utils.Progress")


class BlenderProgressReporter:
    """
    Manages Blender's native status bar progress bar (`wm.progress_*`)
    and status text (`workspace.status_text_set`).
    """

    def __init__(
        self,
        context: Optional[bpy.types.Context] = None,
        total: int = 100,
        title: str = "MoziToolKit",
    ) -> None:
        self.context = context or (bpy.context if bpy is not None else None)
        self.total = max(1, total)
        self.title = title
        self._is_active = False
        self._workspace = getattr(self.context, "workspace", None) if self.context is not None else None

    def start(self, total: Optional[int] = None) -> None:
        """Initializes the window manager progress bar on a normalized 0..100 scale."""
        if self.context is None:
            return

        if total is not None and total > 0:
            self.total = total

        wm = getattr(self.context, "window_manager", None)
        if wm and hasattr(wm, "progress_begin"):
            try:
                wm.progress_begin(0, 100)
                self._is_active = True
            except Exception as e:
                logger.debug(f"Failed to begin window manager progress: {e}")

    def update(
        self,
        current: int,
        total: Optional[int] = None,
        message: str = "",
        percent: Optional[float] = None,
    ) -> None:
        """Updates the progress bar fill (0..100 normalized) and status bar description text."""
        if self.context is None:
            return

        if total is not None and total > 0:
            self.total = total

        if not self._is_active:
            self.start(self.total)

        if percent is not None:
            pct = max(0.0, min(100.0, float(percent)))
        else:
            raw_pct = (current / self.total * 100.0) if self.total > 0 else 0.0
            pct = max(0.0, min(100.0, raw_pct))

        wm = getattr(self.context, "window_manager", None)
        if wm and hasattr(wm, "progress_update"):
            try:
                wm.progress_update(int(round(pct)))
            except Exception:
                pass

        # Workspace status bar text update
        workspace = getattr(self.context, "workspace", None)
        if workspace is None and bpy is not None:
            workspace = getattr(bpy.context, "workspace", None)
        if workspace and hasattr(workspace, "status_text_set"):
            self._workspace = workspace
            translated_title = format_progress_title(self.title)
            if message:
                translated_msg = format_backend_message(message)
                ratio_str = f"({current}/{self.total}"
                if ratio_str in translated_msg:
                    text = f"{translated_title}: {translated_msg} ({pct:.0f}%)"
                else:
                    text = f"{translated_title}: {translated_msg} ({current}/{self.total}, {pct:.0f}%)"
            else:
                text = f"{translated_title} ({current}/{self.total}, {pct:.0f}%)"
            try:
                workspace.status_text_set(text)
            except Exception:
                pass

        # Trigger area redrawing for status bar & active windows
        self._tag_redraw()

    def _tag_redraw(self) -> None:
        """Forces viewport and status bar redraws to ensure the progress bar reflects immediately."""
        try:
            wm = getattr(self.context, "window_manager", None)
            if not wm and bpy is not None:
                wm = getattr(bpy.context, "window_manager", None)
            if wm:
                for win in getattr(wm, "windows", []):
                    screen = getattr(win, "screen", None)
                    if screen:
                        for area in getattr(screen, "areas", []):
                            if hasattr(area, "type") and area.type in ("STATUSBAR", "INFO", "VIEW_3D"):
                                area.tag_redraw()
        except Exception:
            pass

    def on_progress(self, report: ProgressReport) -> None:
        """Direct bridge callback matching ProgressCallback signature."""
        self.update(report.current, report.total, report.message, percent=report.percent)

    def close(self) -> None:
        """Terminates the progress report and clears status bar text."""
        wm = getattr(self.context, "window_manager", None) if self.context is not None else None
        if wm is None and bpy is not None:
            wm = getattr(bpy.context, "window_manager", None)
        if wm and hasattr(wm, "progress_end") and self._is_active:
            try:
                wm.progress_end()
            except Exception:
                pass

        # Clear status bar text on both captured and live workspaces so timer-driven
        # closes (where bpy.context.workspace may be None) never leave stale text behind.
        candidates = []
        if self.context is not None:
            candidates.append(getattr(self.context, "workspace", None))
        candidates.append(self._workspace)
        if bpy is not None:
            candidates.append(getattr(bpy.context, "workspace", None))

        seen_ids = set()
        for ws in candidates:
            if ws is None or id(ws) in seen_ids:
                continue
            seen_ids.add(id(ws))
            if hasattr(ws, "status_text_set"):
                try:
                    ws.status_text_set(None)
                except Exception:
                    pass

        self._tag_redraw()
        self._workspace = None
        self._is_active = False


@contextmanager
def blender_progress_scope(
    context: Optional[bpy.types.Context] = None,
    total: int = 100,
    title: str = "MoziToolKit",
) -> Generator[BlenderProgressReporter, None, None]:
    """
    Context manager ensuring progress bars and status bar texts are cleanly
    terminated even if an unhandled exception or user cancellation occurs.
    """
    reporter = BlenderProgressReporter(context=context, total=total, title=title)
    reporter.start()
    try:
        yield reporter
    finally:
        reporter.close()
