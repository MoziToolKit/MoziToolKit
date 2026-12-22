"""
Native Blender 3D Viewport Interactive Anchor Gizmo (`bpy.types.Gizmo` + `GizmoGroup` + `gpu`).

Renders a custom 3D anchor reticle at the temporary preview anchor position with native
hit-testing (`test_select`), ensuring zero conflict with Blender viewport orbit/pan/select.
Dragging updates `scene.mozi_anchor_edit.preview_anchor_mc` at 60fps with zero remeshing,
supporting MC axis constraints (`X` / `Y` / `Z`) and 1.0m / 0.5m Minecraft block grid snap.
"""

from __future__ import annotations

import logging
import math
from typing import Any, Optional, Tuple

import bpy
from bpy_extras import view3d_utils
import gpu
from gpu_extras.batch import batch_for_shader
from mathutils import Vector, geometry

from ...bridge.meshing_options import blender_local_to_mc, mc_to_blender_local
from .properties import (
    get_anchor_edit_state,
    resolve_effective_container_anchor,
    resolve_editing_container,
    snap_mc_anchor,
)

logger = logging.getLogger("MoziToolKit.Operators.Anchor.Gizmo")

_HIT_RADIUS_PX = 18.0
_SHADER_CACHE: Optional[Any] = None


def _get_uniform_color_shader():
    global _SHADER_CACHE
    if _SHADER_CACHE is None:
        _SHADER_CACHE = gpu.shader.from_builtin("UNIFORM_COLOR")
    return _SHADER_CACHE


def _preview_world_position(root_obj: bpy.types.Object, preview_anchor_mc: Tuple[float, float, float]) -> Vector:
    locked = resolve_effective_container_anchor(root_obj)
    local = Vector(mc_to_blender_local(preview_anchor_mc, locked))
    return root_obj.matrix_world @ local


def _screen_scale_world(context: bpy.types.Context, world_pos: Vector, base_px: float = 16.0) -> float:
    """Computes a world-space radius that stays visually consistent (~base_px) across zoom levels."""
    region = getattr(context, "region", None)
    rv3d = getattr(context, "region_data", None)
    if region is None or rv3d is None:
        return 0.5
    p0 = view3d_utils.location_3d_to_region_2d(region, rv3d, world_pos)
    if p0 is None:
        return 0.5
    view_inv = rv3d.view_matrix.inverted()
    right = view_inv.col[0].xyz.normalized()
    p1 = view3d_utils.location_3d_to_region_2d(region, rv3d, world_pos + right)
    if p1 is None:
        return 0.5
    px_per_unit = (p1 - p0).length
    if px_per_unit < 1e-4:
        return 0.5
    return max(0.15, min(20.0, base_px / px_per_unit))


def _octahedron_edges(center: Vector, r: float) -> list[Tuple[float, float, float]]:
    px = center + Vector((r, 0.0, 0.0))
    nx = center + Vector((-r, 0.0, 0.0))
    py = center + Vector((0.0, r, 0.0))
    ny = center + Vector((0.0, -r, 0.0))
    pz = center + Vector((0.0, 0.0, r))
    nz = center + Vector((0.0, 0.0, -r))
    pairs = (
        (pz, px), (pz, py), (pz, nx), (pz, ny),
        (nz, px), (nz, py), (nz, nx), (nz, ny),
        (px, py), (py, nx), (nx, ny), (ny, px),
    )
    verts: list[Tuple[float, float, float]] = []
    for a, b in pairs:
        verts.append((a.x, a.y, a.z))
        verts.append((b.x, b.y, b.z))
    return verts


def _circle_edges(center: Vector, r: float, segments: int = 24) -> list[Tuple[float, float, float]]:
    verts: list[Tuple[float, float, float]] = []
    for i in range(segments):
        a0 = (2.0 * math.pi * i) / segments
        a1 = (2.0 * math.pi * (i + 1)) / segments
        p0 = center + Vector((math.cos(a0) * r, math.sin(a0) * r, 0.0))
        p1 = center + Vector((math.cos(a1) * r, math.sin(a1) * r, 0.0))
        verts.append((p0.x, p0.y, p0.z))
        verts.append((p1.x, p1.y, p1.z))
    return verts


def _draw_lines(verts: list[Tuple[float, float, float]], color: Tuple[float, float, float, float], width: float = 2.0) -> None:
    if not verts:
        return
    shader = _get_uniform_color_shader()
    batch = batch_for_shader(shader, "LINES", {"pos": verts})
    gpu.state.line_width_set(width)
    shader.bind()
    shader.uniform_float("color", color)
    batch.draw(shader)


class MOZI_GT_world_anchor(bpy.types.Gizmo):
    """Interactive 3D Anchor reticle Gizmo rendered with Blender's native `gpu` module."""

    bl_idname = "MOZI_GT_world_anchor"

    def setup(self) -> None:
        self._drag_start_mc: Tuple[float, float, float] = (0.0, 0.0, 0.0)
        self._drag_start_world: Vector = Vector((0.0, 0.0, 0.0))
        self._drag_grab_offset: Vector = Vector((0.0, 0.0, 0.0))
        self._active_axis: str = "FREE"

    def _current_target_and_pos(self, context: bpy.types.Context) -> Tuple[Optional[bpy.types.Object], Optional[Any], Optional[Vector]]:
        state = get_anchor_edit_state(context)
        root_obj = resolve_editing_container(context)
        if state is None or root_obj is None:
            return None, None, None
        preview_mc = (
            float(state.preview_anchor_mc[0]),
            float(state.preview_anchor_mc[1]),
            float(state.preview_anchor_mc[2]),
        )
        return root_obj, state, _preview_world_position(root_obj, preview_mc)

    def draw(self, context: bpy.types.Context) -> None:
        root_obj, state, anchor_world = self._current_target_and_pos(context)
        if root_obj is None or state is None or anchor_world is None:
            return

        r = _screen_scale_world(context, anchor_world, base_px=15.0)
        axis_len = r * 2.1

        prev_blend = gpu.state.blend_get()
        prev_depth = gpu.state.depth_test_get()
        gpu.state.blend_set("ALPHA")
        gpu.state.depth_test_set("NONE")
        try:
            # 1. Subtle ghost marker + tether line from current committed origin to preview anchor
            curr_origin_world = root_obj.matrix_world.translation
            if (anchor_world - curr_origin_world).length > 1e-4:
                _draw_lines(
                    [
                        (curr_origin_world.x, curr_origin_world.y, curr_origin_world.z),
                        (anchor_world.x, anchor_world.y, anchor_world.z),
                    ],
                    (1.0, 0.78, 0.25, 0.75),
                    width=1.5,
                )
                _draw_lines(
                    _octahedron_edges(curr_origin_world, r * 0.45),
                    (0.75, 0.75, 0.75, 0.45),
                    width=1.0,
                )

            # 2. Active anchor octahedron & horizontal ground ring
            accent = (1.0, 0.85, 0.15, 1.0) if (self.is_highlight or self.is_modal) else (1.0, 0.55, 0.10, 0.95)
            _draw_lines(_octahedron_edges(anchor_world, r * 0.75), accent, width=2.5 if self.is_highlight else 2.0)
            _draw_lines(_circle_edges(anchor_world, r * 1.15), accent, width=1.5)

            # 3. Minecraft-oriented RGB axis crosshairs in container world orientation
            rot_basis = root_obj.matrix_world.to_3x3()
            # MC +X -> Blender +X; MC +Y (up) -> Blender +Z; MC +Z (south) -> Blender -Y
            mc_x_dir = (rot_basis @ Vector((1.0, 0.0, 0.0))).normalized() * axis_len
            mc_y_dir = (rot_basis @ Vector((0.0, 0.0, 1.0))).normalized() * axis_len
            mc_z_dir = (rot_basis @ Vector((0.0, -1.0, 0.0))).normalized() * axis_len

            active_axis = self._active_axis if self.is_modal else getattr(state, "axis_constraint", "FREE")
            x_col = (1.0, 0.28, 0.34, 1.0 if active_axis in ("FREE", "X") else 0.3)
            y_col = (0.42, 0.92, 0.26, 1.0 if active_axis in ("FREE", "Y") else 0.3)
            z_col = (0.24, 0.62, 1.0, 1.0 if active_axis in ("FREE", "Z") else 0.3)

            _draw_lines([(anchor_world.x, anchor_world.y, anchor_world.z), (anchor_world + mc_x_dir).to_tuple()], x_col, width=2.2)
            _draw_lines([(anchor_world.x, anchor_world.y, anchor_world.z), (anchor_world + mc_y_dir).to_tuple()], y_col, width=2.2)
            _draw_lines([(anchor_world.x, anchor_world.y, anchor_world.z), (anchor_world + mc_z_dir).to_tuple()], z_col, width=2.2)
        finally:
            gpu.state.line_width_set(1.0)
            gpu.state.blend_set(prev_blend)
            gpu.state.depth_test_set(prev_depth)

    def test_select(self, context: bpy.types.Context, location: Tuple[int, int]) -> int:
        root_obj, _state, anchor_world = self._current_target_and_pos(context)
        if root_obj is None or anchor_world is None:
            return -1
        region = getattr(context, "region", None)
        rv3d = getattr(context, "region_data", None)
        if region is None or rv3d is None:
            return -1
        pos_2d = view3d_utils.location_3d_to_region_2d(region, rv3d, anchor_world)
        if pos_2d is None:
            return -1
        dist = (Vector((float(location[0]), float(location[1]))) - pos_2d).length
        return 0 if dist <= _HIT_RADIUS_PX else -1

    def _ray_to_world_point(
        self,
        context: bpy.types.Context,
        mouse_xy: Tuple[int, int],
        root_obj: bpy.types.Object,
        axis_mode: str,
    ) -> Optional[Vector]:
        region = getattr(context, "region", None)
        rv3d = getattr(context, "region_data", None)
        if region is None or rv3d is None:
            return None
        ray_origin = view3d_utils.region_2d_to_origin_3d(region, rv3d, mouse_xy)
        ray_dir = view3d_utils.region_2d_to_vector_3d(region, rv3d, mouse_xy)

        if axis_mode in ("X", "Y", "Z"):
            rot_basis = root_obj.matrix_world.to_3x3()
            axis_local = {
                "X": Vector((1.0, 0.0, 0.0)),
                "Y": Vector((0.0, 0.0, 1.0)),
                "Z": Vector((0.0, -1.0, 0.0)),
            }[axis_mode]
            axis_world = (rot_basis @ axis_local).normalized()
            res = geometry.intersect_line_line(
                self._drag_start_world,
                self._drag_start_world + axis_world,
                ray_origin,
                ray_origin + ray_dir,
            )
            if res is None:
                return None
            return res[0]

        view_normal = rv3d.view_matrix.inverted().col[2].xyz.normalized()
        hit = geometry.intersect_line_plane(
            ray_origin,
            ray_origin + ray_dir,
            self._drag_start_world,
            view_normal,
        )
        return hit

    def invoke(self, context: bpy.types.Context, event: bpy.types.Event):
        root_obj, state, anchor_world = self._current_target_and_pos(context)
        if root_obj is None or state is None or anchor_world is None:
            return {"CANCELLED"}

        self._drag_start_mc = (
            float(state.preview_anchor_mc[0]),
            float(state.preview_anchor_mc[1]),
            float(state.preview_anchor_mc[2]),
        )
        self._drag_start_world = anchor_world.copy()
        self._active_axis = getattr(state, "axis_constraint", "FREE")

        mouse_xy = (event.mouse_region_x, event.mouse_region_y)
        hit = self._ray_to_world_point(context, mouse_xy, root_obj, self._active_axis)
        self._drag_grab_offset = (anchor_world - hit) if hit is not None else Vector((0.0, 0.0, 0.0))
        return {"RUNNING_MODAL"}

    def modal(self, context: bpy.types.Context, event: bpy.types.Event, tweak):
        root_obj = resolve_editing_container(context)
        state = get_anchor_edit_state(context)
        if root_obj is None or state is None:
            return {"CANCELLED"}

        if event.type in ("ESC", "RIGHTMOUSE") and event.value == "PRESS":
            state.preview_anchor_mc = self._drag_start_mc
            return {"CANCELLED"}

        if event.type == "LEFTMOUSE" and event.value == "RELEASE":
            return {"FINISHED"}

        # Live keyboard axis constraint toggle during drag (X / Y / Z, press again to unlock)
        if event.value == "PRESS" and event.type in ("X", "Y", "Z"):
            self._active_axis = "FREE" if self._active_axis == event.type else event.type
            self._drag_grab_offset = Vector((0.0, 0.0, 0.0))

        mouse_xy = (event.mouse_region_x, event.mouse_region_y)
        hit = self._ray_to_world_point(context, mouse_xy, root_obj, self._active_axis)
        if hit is not None:
            target_world = hit + self._drag_grab_offset
            local_pt = root_obj.matrix_world.inverted() @ target_world
            locked = resolve_effective_container_anchor(root_obj)
            mc_pt = blender_local_to_mc((local_pt.x, local_pt.y, local_pt.z), locked)

            base_snap = float(getattr(state, "snap_step", "1.0") or "0.0")
            # Holding Ctrl toggles snap temporarily (snaps to 0.5m when Free, or Free when snapping)
            if "SNAP" in tweak:
                effective_snap = 0.0 if base_snap > 0.0 else 1.0
            else:
                effective_snap = base_snap

            snapped = snap_mc_anchor(mc_pt, effective_snap)
            if self._active_axis == "X":
                snapped = (snapped[0], self._drag_start_mc[1], self._drag_start_mc[2])
            elif self._active_axis == "Y":
                snapped = (self._drag_start_mc[0], snapped[1], self._drag_start_mc[2])
            elif self._active_axis == "Z":
                snapped = (self._drag_start_mc[0], self._drag_start_mc[1], snapped[2])

            state.preview_anchor_mc = snapped
            if context.area is not None:
                context.area.tag_redraw()

        return {"RUNNING_MODAL"}


class MOZI_GGT_world_anchor(bpy.types.GizmoGroup):
    """Persistent 3D Viewport GizmoGroup hosting the interactive MTK World Anchor Gizmo."""

    bl_idname = "MOZI_GGT_world_anchor"
    bl_label = "MoziToolKit World Anchor Gizmo"
    bl_space_type = "VIEW_3D"
    bl_region_type = "WINDOW"
    bl_options = {"3D", "PERSISTENT"}

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        return resolve_editing_container(context) is not None

    def setup(self, context: bpy.types.Context) -> None:
        gz = self.gizmos.new(MOZI_GT_world_anchor.bl_idname)
        gz.use_draw_modal = True
        self._anchor_gizmo = gz

    def refresh(self, context: bpy.types.Context) -> None:
        root_obj = resolve_editing_container(context)
        if hasattr(self, "_anchor_gizmo") and self._anchor_gizmo is not None:
            self._anchor_gizmo.hide = root_obj is None


GIZMO_CLASSES = (
    MOZI_GT_world_anchor,
    MOZI_GGT_world_anchor,
)
