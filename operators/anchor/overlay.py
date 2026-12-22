"""
Lightweight Cross-Backend 3D Viewport Anchor Overlay (`gpu` module, OpenGL / Metal / Vulkan safe).

Draws only passive visual aids around the temporary Anchor Helper Empty:
- A camera-facing filled amber center dot (`UNIFORM_COLOR` + `TRIS`) at the effective preview anchor
- A muted origin marker + antialiased tether line (`POLYLINE_UNIFORM_COLOR`) connecting the
  container's current committed origin to the preview anchor

Zero mouse interception: all viewport interaction is handled natively by Blender on the Empty.
"""

from __future__ import annotations

import logging
import math
from typing import Any, Optional, Tuple

import bpy
from bpy_extras import view3d_utils
import gpu
from gpu_extras.batch import batch_for_shader
from mathutils import Vector

from ...bridge.meshing_options import mc_to_blender_local
from .properties import (
    get_anchor_edit_state,
    resolve_effective_container_anchor,
    resolve_editing_container,
)

logger = logging.getLogger("MoziToolKit.Operators.Anchor.Overlay")

_DRAW_HANDLE: Optional[Any] = None
_UNIFORM_SHADER: Optional[Any] = None
_POLYLINE_SHADER: Optional[Any] = None


def _get_uniform_shader():
    global _UNIFORM_SHADER
    if _UNIFORM_SHADER is None:
        _UNIFORM_SHADER = gpu.shader.from_builtin("UNIFORM_COLOR")
    return _UNIFORM_SHADER


def _get_polyline_shader():
    global _POLYLINE_SHADER
    if _POLYLINE_SHADER is None:
        try:
            _POLYLINE_SHADER = gpu.shader.from_builtin("POLYLINE_UNIFORM_COLOR")
        except Exception:
            _POLYLINE_SHADER = False
    return _POLYLINE_SHADER or None


def _preview_world_position(root_obj: bpy.types.Object, preview_anchor_mc: Tuple[float, float, float]) -> Vector:
    locked = resolve_effective_container_anchor(root_obj)
    local = Vector(mc_to_blender_local(preview_anchor_mc, locked))
    return root_obj.matrix_world @ local


def _screen_scale_world(context: bpy.types.Context, world_pos: Vector, base_px: float = 8.0) -> float:
    """Computes a world-space radius corresponding to ~`base_px` pixels at `world_pos`."""
    region = getattr(context, "region", None)
    rv3d = getattr(context, "region_data", None)
    if region is None or rv3d is None:
        return 0.15
    p0 = view3d_utils.location_3d_to_region_2d(region, rv3d, world_pos)
    if p0 is None:
        return 0.15
    view_inv = rv3d.view_matrix.inverted()
    right = view_inv.col[0].xyz.normalized()
    p1 = view3d_utils.location_3d_to_region_2d(region, rv3d, world_pos + right)
    if p1 is None:
        return 0.15
    px_per_unit = (p1 - p0).length
    if px_per_unit < 1e-4:
        return 0.15
    return max(0.03, min(15.0, base_px / px_per_unit))


def _draw_billboard_disc(
    context: bpy.types.Context,
    center: Vector,
    radius_px: float,
    color: Tuple[float, float, float, float],
    segments: int = 16,
) -> None:
    """Draws a camera-facing filled disc using pure `TRIS` (identical across OpenGL / Metal / Vulkan)."""
    rv3d = getattr(context, "region_data", None)
    if rv3d is None:
        return
    view_inv = rv3d.view_matrix.inverted()
    right = view_inv.col[0].xyz.normalized()
    up = view_inv.col[1].xyz.normalized()
    r = _screen_scale_world(context, center, base_px=radius_px)

    verts: list[Tuple[float, float, float]] = [(center.x, center.y, center.z)]
    for i in range(segments):
        ang = (2.0 * math.pi * i) / segments
        pt = center + (right * math.cos(ang) + up * math.sin(ang)) * r
        verts.append((pt.x, pt.y, pt.z))

    indices = [(0, i, (i % segments) + 1) for i in range(1, segments + 1)]
    shader = _get_uniform_shader()
    batch = batch_for_shader(shader, "TRIS", {"pos": verts}, indices=indices)
    shader.bind()
    shader.uniform_float("color", color)
    batch.draw(shader)


def _draw_tether_line(
    context: bpy.types.Context,
    p0: Vector,
    p1: Vector,
    color: Tuple[float, float, float, float],
    width: float = 2.0,
) -> None:
    """Draws a cross-backend antialiased line using `POLYLINE_UNIFORM_COLOR` (fallback `UNIFORM_COLOR`)."""
    verts = [(p0.x, p0.y, p0.z), (p1.x, p1.y, p1.z)]
    region = getattr(context, "region", None)
    poly_shader = _get_polyline_shader()
    if poly_shader is not None and region is not None:
        batch = batch_for_shader(poly_shader, "LINES", {"pos": verts})
        poly_shader.bind()
        poly_shader.uniform_float("viewportSize", (float(region.width), float(region.height)))
        poly_shader.uniform_float("lineWidth", float(width))
        poly_shader.uniform_float("color", color)
        batch.draw(poly_shader)
        return

    shader = _get_uniform_shader()
    batch = batch_for_shader(shader, "LINES", {"pos": verts})
    shader.bind()
    shader.uniform_float("color", color)
    batch.draw(shader)


def _draw_anchor_overlay() -> None:
    context = bpy.context
    if context is None:
        return
    state = get_anchor_edit_state(context)
    if state is None or not state.is_editing or not getattr(state, "show_overlay", True):
        return
    root_obj = resolve_editing_container(context)
    if root_obj is None:
        return

    try:
        preview_mc = (
            float(state.preview_anchor_mc[0]),
            float(state.preview_anchor_mc[1]),
            float(state.preview_anchor_mc[2]),
        )
        anchor_world = _preview_world_position(root_obj, preview_mc)
        curr_origin_world = root_obj.matrix_world.translation

        prev_blend = gpu.state.blend_get()
        prev_depth = gpu.state.depth_test_get()
        gpu.state.blend_set("ALPHA")
        gpu.state.depth_test_set("NONE")
        try:
            # 1. Tether line & subtle ghost marker when preview has moved away from committed origin
            if (anchor_world - curr_origin_world).length > 1e-4:
                _draw_tether_line(context, curr_origin_world, anchor_world, (1.0, 0.78, 0.22, 0.85), width=2.2)
                _draw_billboard_disc(context, curr_origin_world, radius_px=4.5, color=(0.82, 0.82, 0.82, 0.55))

            # 2. High-contrast target dot (dark halo + bright amber core) at exact effective anchor
            _draw_billboard_disc(context, anchor_world, radius_px=8.5, color=(0.08, 0.08, 0.08, 0.72))
            _draw_billboard_disc(context, anchor_world, radius_px=5.5, color=(1.0, 0.72, 0.10, 0.98))
        finally:
            gpu.state.blend_set(prev_blend)
            gpu.state.depth_test_set(prev_depth)
    except Exception as exc:
        logger.debug("Anchor viewport overlay draw skipped: %s", exc)


def is_overlay_registered() -> bool:
    return _DRAW_HANDLE is not None


def register_overlay() -> None:
    global _DRAW_HANDLE
    if _DRAW_HANDLE is not None:
        return
    try:
        _DRAW_HANDLE = bpy.types.SpaceView3D.draw_handler_add(
            _draw_anchor_overlay, (), "WINDOW", "POST_VIEW"
        )
    except Exception as exc:
        logger.debug("Failed registering anchor viewport overlay: %s", exc)
        _DRAW_HANDLE = None


def unregister_overlay() -> None:
    global _DRAW_HANDLE, _UNIFORM_SHADER, _POLYLINE_SHADER
    if _DRAW_HANDLE is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(_DRAW_HANDLE, "WINDOW")
        except Exception:
            pass
        _DRAW_HANDLE = None
    _UNIFORM_SHADER = None
    _POLYLINE_SHADER = None
