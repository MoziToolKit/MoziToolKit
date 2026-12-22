"""
Ephemeral scene-level state for interactive World Anchor editing via a temporary Helper Empty.
"""

from __future__ import annotations

import logging
from typing import Any, Optional, Tuple

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatVectorProperty, PointerProperty, StringProperty

from ...bridge.meshing_options import (
    read_container_anchor,
    resolve_bounds_bottom_center,
    sanitize_origin_anchor,
)

logger = logging.getLogger("MoziToolKit.Operators.Anchor.Properties")

ANCHOR_SNAP_ITEMS = (
    ("0.0", "Free", "Do not snap coordinates to Minecraft block increments"),
    ("1.0", "1.0 m (Block)", "Snap anchor to 1.0 m Minecraft block grid corners"),
    ("0.5", "0.5 m (Half Block)", "Snap anchor to 0.5 m half-block increments"),
)


def _tag_view3d_redraw(context: Any) -> None:
    wm = getattr(context, "window_manager", None) if context else None
    if wm is None:
        return
    for win in getattr(wm, "windows", ()):
        screen = getattr(win, "screen", None)
        if screen is None:
            continue
        for area in getattr(screen, "areas", ()):
            if area.type == "VIEW_3D":
                area.tag_redraw()


def _on_preview_updated(_self: Any, context: Any) -> None:
    from .helper import is_sync_guarded, sync_helper_from_preview

    if not is_sync_guarded():
        sync_helper_from_preview(context)
        from ...bridge.selector import notify_selector_host_state_changed

        notify_selector_host_state_changed(immediate=True)
    _tag_view3d_redraw(context)


def _on_snap_step_updated(_self: Any, context: Any) -> None:
    from .helper import apply_anchor_snap_override, sync_preview_from_helper

    ctx = context or getattr(bpy, "context", None)
    scene = getattr(ctx, "scene", None) if ctx is not None else None
    state = get_anchor_edit_state(ctx)
    if scene is not None and state is not None and state.is_editing:
        if not state.keep_user_snap:
            apply_anchor_snap_override(scene, state)
        sync_preview_from_helper(scene, snap_helper_location=True)
        from ...bridge.selector import notify_selector_host_state_changed

        notify_selector_host_state_changed(immediate=True)
    _tag_view3d_redraw(ctx)


def _on_keep_user_snap_updated(_self: Any, context: Any) -> None:
    from .helper import apply_anchor_snap_override, restore_user_snap, sync_preview_from_helper

    ctx = context or getattr(bpy, "context", None)
    scene = getattr(ctx, "scene", None) if ctx is not None else None
    state = get_anchor_edit_state(ctx)
    if scene is not None and state is not None and state.is_editing:
        if state.keep_user_snap:
            restore_user_snap(scene, state)
        else:
            apply_anchor_snap_override(scene, state)
        sync_preview_from_helper(scene, snap_helper_location=False)
    _tag_view3d_redraw(ctx)


def _on_overlay_updated(_self: Any, context: Any) -> None:
    _tag_view3d_redraw(context)


def snap_mc_anchor(
    anchor_mc: Tuple[float, float, float],
    snap_step: float,
) -> Tuple[float, float, float]:
    """Snaps a Minecraft world coordinate to `snap_step` increments when `snap_step > 0`."""
    safe = sanitize_origin_anchor(anchor_mc)
    if snap_step is None or snap_step <= 0.0:
        return safe
    return (
        round(safe[0] / snap_step) * snap_step,
        round(safe[1] / snap_step) * snap_step,
        round(safe[2] / snap_step) * snap_step,
    )


def resolve_effective_container_anchor(root_obj: Any) -> Tuple[float, float, float]:
    """Returns the locked `mtk:anchor_world` for `root_obj`, falling back to bounds bottom-center or origin."""
    locked = read_container_anchor(root_obj)
    if locked is not None:
        return locked
    if root_obj is not None and hasattr(root_obj, "get"):
        bounds = root_obj.get("mtk_bounds") or root_obj.get("mtk:bounds")
        if bounds is not None:
            bc = resolve_bounds_bottom_center(bounds)
            if bc is not None:
                return bc
        min_c = root_obj.get("mtk_min_coord")
        max_c = root_obj.get("mtk_max_coord")
        if min_c is not None and max_c is not None:
            bc = resolve_bounds_bottom_center((min_c, max_c))
            if bc is not None:
                return bc
    return (0.0, 0.0, 0.0)


class MOZI_PG_anchor_edit_state(bpy.types.PropertyGroup):
    """Temporary viewport preview state while editing an MTK container's world anchor."""

    is_editing: BoolProperty(  # type: ignore
        name="Edit Anchor",
        description="Enable interactive World Anchor editing using a temporary helper Empty",
        default=False,
        options={"SKIP_SAVE"},
        update=_on_overlay_updated,
    )

    target_container: StringProperty(  # type: ignore
        name="Target Container",
        description="Name of the MTK root container currently being edited",
        default="",
        options={"SKIP_SAVE"},
    )

    helper_object: StringProperty(  # type: ignore
        name="Anchor Helper Object",
        description="Name of the temporary Empty object representing the editable anchor",
        default="",
        options={"SKIP_SAVE", "HIDDEN"},
    )

    preview_anchor_mc: FloatVectorProperty(  # type: ignore
        name="Preview Anchor (MC)",
        description="Temporary Minecraft world coordinate [X, Y, Z] previewed by the anchor helper",
        size=3,
        subtype="XYZ",
        precision=3,
        default=(0.0, 0.0, 0.0),
        options={"SKIP_SAVE"},
        update=_on_preview_updated,
    )

    snap_step: EnumProperty(  # type: ignore
        name="Grid Snap",
        description="Minecraft block grid snap increment applied when overriding viewport snap",
        items=list(ANCHOR_SNAP_ITEMS),
        default="1.0",
        options={"SKIP_SAVE"},
        update=_on_snap_step_updated,
    )

    keep_user_snap: BoolProperty(  # type: ignore
        name="Keep User Snap Settings",
        description=(
            "Do not override Blender's current snap settings while editing the anchor "
            "(allows free float movement or your own vertex/face snapping)"
        ),
        default=False,
        options={"SKIP_SAVE"},
        update=_on_keep_user_snap_updated,
    )

    show_overlay: BoolProperty(  # type: ignore
        name="Show Guide Overlay",
        description="Draw a lightweight viewport dot and tether line between current origin and anchor helper",
        default=True,
        options={"SKIP_SAVE"},
        update=_on_overlay_updated,
    )

    compensate_in_place: BoolProperty(  # type: ignore
        name="Compensate in Place",
        description=(
            "Keep geometry visually stationary by moving container origin to the new anchor "
            "and inverse-compensating non-MTK children (lights, cameras, props)"
        ),
        default=True,
        options={"SKIP_SAVE"},
    )

    # Hidden internal backup fields for lossless snap & selection restoration
    saved_snap_json: StringProperty(  # type: ignore
        default="",
        options={"SKIP_SAVE", "HIDDEN"},
    )

    has_saved_snap: BoolProperty(  # type: ignore
        default=False,
        options={"SKIP_SAVE", "HIDDEN"},
    )

    prev_active_object: StringProperty(  # type: ignore
        default="",
        options={"SKIP_SAVE", "HIDDEN"},
    )


def get_anchor_edit_state(context: Optional[Any] = None) -> Optional[MOZI_PG_anchor_edit_state]:
    ctx = context or getattr(bpy, "context", None)
    scene = getattr(ctx, "scene", None) if ctx is not None else None
    return getattr(scene, "mozi_anchor_edit", None) if scene is not None else None


def resolve_editing_container(context: Optional[Any] = None) -> Optional[bpy.types.Object]:
    """Returns the live Blender Empty container currently targeted by Edit Anchor mode, if valid."""
    state = get_anchor_edit_state(context)
    if state is None or not state.is_editing or not state.target_container:
        return None
    obj = bpy.data.objects.get(state.target_container)
    if obj is None:
        return None
    return obj


def register() -> None:
    try:
        bpy.utils.register_class(MOZI_PG_anchor_edit_state)
    except ValueError:
        pass
    if not hasattr(bpy.types.Scene, "mozi_anchor_edit"):
        bpy.types.Scene.mozi_anchor_edit = PointerProperty(type=MOZI_PG_anchor_edit_state)


def unregister() -> None:
    if hasattr(bpy.types.Scene, "mozi_anchor_edit"):
        try:
            del bpy.types.Scene.mozi_anchor_edit
        except Exception:
            pass
    try:
        bpy.utils.unregister_class(MOZI_PG_anchor_edit_state)
    except (RuntimeError, ValueError):
        pass
