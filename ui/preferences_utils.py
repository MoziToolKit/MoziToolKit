"""
Common utilities for MoziToolKit preferences, resource packs, and menu management.
"""

from __future__ import annotations

import bpy
from typing import Any, Optional

from ..utils.system import get_prefs


def _safe_get_prefs(self_or_context: Any = None) -> Optional[Any]:
    """Safely retrieves MoziToolKit addon preferences across operator/UI contexts."""
    if hasattr(self_or_context, "resource_packs"):
        return self_or_context
    if isinstance(self_or_context, bpy.types.Context):
        prefs = get_prefs(self_or_context)
        if prefs:
            return prefs
    if hasattr(self_or_context, "id_data") and hasattr(self_or_context.id_data, "resource_packs"):
        return self_or_context.id_data
    prefs = get_prefs(bpy.context)
    if prefs:
        return prefs
    return None


def refresh_ui_and_menus(context: Optional[bpy.types.Context] = None) -> None:
    """Forces redraw of all open Blender screens/areas."""
    if context is None:
        context = getattr(bpy, "context", None)
    wms = []
    wm = getattr(context, "window_manager", None) if context else None
    if wm is not None:
        wms = [wm]
    elif hasattr(bpy, "data") and hasattr(bpy.data, "window_managers"):
        wms = list(bpy.data.window_managers)

    for window_manager in wms:
        try:
            for window in window_manager.windows:
                for area in window.screen.areas:
                    area.tag_redraw()
        except Exception:
            pass


__all__ = ["_safe_get_prefs", "refresh_ui_and_menus"]
