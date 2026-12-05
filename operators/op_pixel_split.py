"""
Adaptive Pixel Split Operator for MoziToolKit.

High-performance pixel-density aware polygon subdivision backed strictly by Rust libmtk.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty, IntVectorProperty

from ..bridge.mesh import extract_mesh_data, inject_mesh_data
from ..bridge.subdivide import adaptive_pixel_split_mesh
from ..i18n import tr
from ..utils.mesh.core import (
    SELECTION_SCOPE_ITEMS,
    poll_edit_mesh,
    poll_mesh_object,
)
from ..bridge.diagnostics import format_timing
from ..utils.mesh.quadify import quadify_mesh
from ..utils.system.menu_registry import register_menu_item

import bmesh
import numpy as np

PIXEL_SPLIT_SOFT_LIMIT_PX = 128.0
PIXEL_SPLIT_HARD_LIMIT_PX = 512.0
PIXEL_SPLIT_HARD_LIMIT_EST_FACES = 2_000_000


def _get_material_active_image_size(material: Any) -> Optional[Tuple[int, int]]:
    """Resolves active/primary image texture size from a Material node tree."""
    if not material or not getattr(material, "node_tree", None):
        return None

    nodes = material.node_tree.nodes

    # 1. Active node in node editor (Blender's default active image texture)
    if nodes.active and nodes.active.type == "TEX_IMAGE" and nodes.active.image:
        img = nodes.active.image
        if img.size[0] > 0 and img.size[1] > 0:
            return (img.size[0], img.size[1])

    # 2. Principled BSDF Base Color connection
    for node in nodes:
        if node.type == "BSDF_PRINCIPLED":
            base_col_input = node.inputs.get("Base Color")
            if base_col_input and base_col_input.is_linked:
                for link in base_col_input.links:
                    from_node = link.from_node
                    if from_node.type == "TEX_IMAGE" and from_node.image:
                        img = from_node.image
                        if img.size[0] > 0 and img.size[1] > 0:
                            return (img.size[0], img.size[1])

    # 3. Any image texture node with valid image
    for node in nodes:
        if node.type == "TEX_IMAGE" and node.image:
            img = node.image
            if img.size[0] > 0 and img.size[1] > 0:
                return (img.size[0], img.size[1])

    return None


def _is_vertical_animation_strip(tex_w: int, tex_h: int, v_pixels: float) -> bool:
    """Matches `mtk_core::subdivide::grid::is_vertical_animation_strip`."""
    return tex_h > tex_w and (tex_h % tex_w == 0) and v_pixels > (tex_w * 1.5)


def _face_uv_pixel_span(
    uvs: List[Tuple[float, float]],
    tex_w: int,
    tex_h: int,
) -> Tuple[float, float]:
    """Computes effective (u_pixels, v_pixels) covered by one polygon in texture pixel space."""
    if not uvs or tex_w <= 0 or tex_h <= 0:
        return (1.0, 1.0)
    if len(uvs) >= 4:
        uv0, uv1, uv2, uv3 = uvs[0], uvs[1], uvs[2], uvs[3]
        px_u0 = math.hypot((uv1[0] - uv0[0]) * tex_w, (uv1[1] - uv0[1]) * tex_h)
        px_u1 = math.hypot((uv2[0] - uv3[0]) * tex_w, (uv2[1] - uv3[1]) * tex_h)
        px_v0 = math.hypot((uv3[0] - uv0[0]) * tex_w, (uv3[1] - uv0[1]) * tex_h)
        px_v1 = math.hypot((uv2[0] - uv1[0]) * tex_w, (uv2[1] - uv1[1]) * tex_h)
        u_pixels = 0.5 * (px_u0 + px_u1)
        v_pixels = 0.5 * (px_v0 + px_v1)
    else:
        us = [p[0] for p in uvs]
        vs = [p[1] for p in uvs]
        u_pixels = abs(max(us) - min(us)) * tex_w
        v_pixels = abs(max(vs) - min(vs)) * tex_h

    if _is_vertical_animation_strip(tex_w, tex_h, v_pixels):
        v_pixels = float(tex_w)
    return (u_pixels, v_pixels)


def _resolve_slot_resolutions(obj: Any, auto_resolution: bool, def_res: Tuple[int, int]) -> List[Tuple[int, int]]:
    slot_resolutions: List[Tuple[int, int]] = []
    for slot in getattr(obj, "material_slots", ()):
        res = _get_material_active_image_size(slot.material) if auto_resolution else None
        slot_resolutions.append(res if res is not None else def_res)
    return slot_resolutions


def _analyze_pixel_split_targets(
    op: Any,
    context: Any,
    target_objs: List[Any],
) -> Dict[str, Any]:
    """Estimates max UV-covered texture pixel span and output polygon count across target faces."""
    def_res = (max(1, int(op.manual_resolution[0])), max(1, int(op.manual_resolution[1])))
    ppf = float(op.pixels_per_face) if float(op.pixels_per_face) > 0.0 else 1.0
    max_sub = max(1, int(op.max_subdivisions))
    in_edit = (getattr(context, "mode", "") == "EDIT_MESH")
    active_obj = getattr(context, "active_object", None)

    target_faces_total = 0
    max_uv_span = 0.0
    worst_u_px = 0.0
    worst_v_px = 0.0
    worst_tex_res = def_res
    estimated_faces = 0

    def _accumulate(u_px: float, v_px: float, tex_w: int, tex_h: int) -> None:
        nonlocal max_uv_span, worst_u_px, worst_v_px, worst_tex_res, estimated_faces
        span = max(u_px, v_px)
        if span > max_uv_span:
            max_uv_span = span
            worst_u_px = u_px
            worst_v_px = v_px
            worst_tex_res = (tex_w, tex_h)
        cols = max(1, min(max_sub, int(round(u_px / ppf))))
        rows = max(1, min(max_sub, int(round(v_px / ppf))))
        estimated_faces += cols * rows

    for obj in target_objs:
        mesh = getattr(obj, "data", None)
        if mesh is None:
            continue
        slot_res = _resolve_slot_resolutions(obj, bool(op.auto_resolution), def_res)
        num_slots = len(slot_res)

        if getattr(mesh, "is_editmode", False) or (in_edit and obj == active_obj):
            bm = bmesh.from_edit_mesh(mesh)
            uv_layer = bm.loops.layers.uv.active
            faces = list(bm.faces)
            if not faces:
                continue
            if op.selection_scope in ("SELECTED", "LINKED"):
                selected = [f for f in faces if f.select]
                chosen = selected if selected else faces
            else:
                chosen = faces
            target_faces_total += len(chosen)
            for face in chosen:
                tex_w, tex_h = slot_res[face.material_index] if 0 <= face.material_index < num_slots else def_res
                if uv_layer is not None and face.loops:
                    uvs = [(float(lp[uv_layer].uv.x), float(lp[uv_layer].uv.y)) for lp in face.loops]
                else:
                    uvs = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
                u_px, v_px = _face_uv_pixel_span(uvs, tex_w, tex_h)
                _accumulate(u_px, v_px, tex_w, tex_h)
            continue

        num_polys = len(mesh.polygons)
        if num_polys == 0:
            continue

        if in_edit and op.selection_scope in ("SELECTED", "LINKED"):
            sel_mask = np.empty(num_polys, dtype=bool)
            mesh.polygons.foreach_get("select", sel_mask)
            if not np.any(sel_mask):
                sel_mask.fill(True)
        else:
            sel_mask = np.ones(num_polys, dtype=bool)

        selected_indices = np.flatnonzero(sel_mask)
        target_faces_total += int(selected_indices.size)
        if selected_indices.size == 0:
            continue

        poly_mats = np.empty(num_polys, dtype=np.int32)
        mesh.polygons.foreach_get("material_index", poly_mats)
        loop_starts = np.empty(num_polys, dtype=np.int32)
        loop_totals = np.empty(num_polys, dtype=np.int32)
        mesh.polygons.foreach_get("loop_start", loop_starts)
        mesh.polygons.foreach_get("loop_total", loop_totals)

        active_uv = mesh.uv_layers.active if hasattr(mesh, "uv_layers") else None
        if active_uv is None or len(mesh.loops) == 0 or len(active_uv.data) != len(mesh.loops):
            for f_idx in selected_indices:
                m_idx = int(poly_mats[f_idx])
                tex_w, tex_h = slot_res[m_idx] if 0 <= m_idx < num_slots else def_res
                _accumulate(float(tex_w), float(tex_h), tex_w, tex_h)
            continue

        uv_flat = np.empty(len(mesh.loops) * 2, dtype=np.float32)
        active_uv.data.foreach_get("uv", uv_flat)
        uv_2d = uv_flat.reshape(-1, 2)

        # Fast vectorized quad path
        sel_totals = loop_totals[selected_indices]
        if np.all(sel_totals == 4):
            sel_starts = loop_starts[selected_indices]
            uv0 = uv_2d[sel_starts]
            uv1 = uv_2d[sel_starts + 1]
            uv2 = uv_2d[sel_starts + 2]
            uv3 = uv_2d[sel_starts + 3]

            tex_dims = np.empty((selected_indices.size, 2), dtype=np.float32)
            sel_mats = poly_mats[selected_indices]
            for i, m_idx in enumerate(sel_mats):
                tw, th = slot_res[int(m_idx)] if 0 <= int(m_idx) < num_slots else def_res
                tex_dims[i, 0] = tw
                tex_dims[i, 1] = th

            tw_arr = tex_dims[:, 0]
            th_arr = tex_dims[:, 1]
            px_u0 = np.hypot((uv1[:, 0] - uv0[:, 0]) * tw_arr, (uv1[:, 1] - uv0[:, 1]) * th_arr)
            px_u1 = np.hypot((uv2[:, 0] - uv3[:, 0]) * tw_arr, (uv2[:, 1] - uv3[:, 1]) * th_arr)
            px_v0 = np.hypot((uv3[:, 0] - uv0[:, 0]) * tw_arr, (uv3[:, 1] - uv0[:, 1]) * th_arr)
            px_v1 = np.hypot((uv2[:, 0] - uv1[:, 0]) * tw_arr, (uv2[:, 1] - uv1[:, 1]) * th_arr)

            u_px_arr = 0.5 * (px_u0 + px_u1)
            v_px_arr = 0.5 * (px_v0 + px_v1)

            strip_mask = (th_arr > tw_arr) & (np.mod(th_arr, tw_arr) == 0) & (v_px_arr > tw_arr * 1.5)
            v_px_arr = np.where(strip_mask, tw_arr, v_px_arr)

            spans = np.maximum(u_px_arr, v_px_arr)
            worst_i = int(np.argmax(spans))
            if float(spans[worst_i]) > max_uv_span:
                max_uv_span = float(spans[worst_i])
                worst_u_px = float(u_px_arr[worst_i])
                worst_v_px = float(v_px_arr[worst_i])
                worst_tex_res = (int(tw_arr[worst_i]), int(th_arr[worst_i]))

            cols = np.clip(np.rint(u_px_arr / ppf).astype(np.int64), 1, max_sub)
            rows = np.clip(np.rint(v_px_arr / ppf).astype(np.int64), 1, max_sub)
            estimated_faces += int(np.sum(cols * rows))
        else:
            for f_idx in selected_indices:
                m_idx = int(poly_mats[f_idx])
                tex_w, tex_h = slot_res[m_idx] if 0 <= m_idx < num_slots else def_res
                start = int(loop_starts[f_idx])
                total = int(loop_totals[f_idx])
                uvs = [(float(uv_2d[start + k, 0]), float(uv_2d[start + k, 1])) for k in range(total)]
                u_px, v_px = _face_uv_pixel_span(uvs, tex_w, tex_h)
                _accumulate(u_px, v_px, tex_w, tex_h)

    return {
        "target_faces": target_faces_total,
        "max_uv_span": max_uv_span,
        "worst_u_px": worst_u_px,
        "worst_v_px": worst_v_px,
        "worst_tex_res": worst_tex_res,
        "estimated_faces": estimated_faces,
    }


@register_menu_item(views=["mesh"], label="Adaptive Pixel Split")
class MOZI_OT_adaptive_pixel_split(bpy.types.Operator):
    """Subdivide mesh quad faces according to texture pixel density backed strictly by Rust libmtk"""

    bl_idname = "mozi.adaptive_pixel_split"
    bl_label = "Adaptive Pixel Split"
    bl_options = {"REGISTER", "UNDO"}

    pixels_per_face: FloatProperty(
        name="Pixels Per Face",
        description="Target number of texture pixels per polygon edge (1.0 = 1 face per pixel)",
        default=1.0,
        min=0.1,
        max=64.0,
    )

    max_subdivisions: IntProperty(
        name="Max Subdivisions",
        description="Maximum subdivisions along each axis to prevent vertex explosion",
        default=64,
        min=1,
        max=256,
    )

    auto_resolution: BoolProperty(
        name="Auto Texture Resolution",
        description="Automatically inspect material active image texture sizes",
        default=True,
    )

    manual_resolution: IntVectorProperty(
        name="Manual Resolution",
        description="Fallback texture dimensions (Width, Height)",
        default=(16, 16),
        size=2,
        min=1,
    )

    selection_scope: EnumProperty(
        name="Selection Scope",
        description="Faces to process",
        items=SELECTION_SCOPE_ITEMS,
        default="SELECTED",
    )

    weld_dist: FloatProperty(
        name="Weld Distance",
        description="Distance threshold to weld adjacent subdivided boundary vertices",
        default=1e-4,
        min=0.0,
        max=1e-2,
    )

    quadify: BoolProperty(
        name="Convert to Quads",
        description=(
            "Merge coplanar triangle pairs produced by rotated/skewed UV slicing back into quads "
            "(preserves UVs, materials and pixel cell boundaries)"
        ),
        default=True,
    )

    confirm_step: IntProperty(
        name="Confirmation Step",
        description="Internal progressive confirmation step for high-pixel-span UV regions",
        default=0,
        min=0,
        max=3,
        options={"HIDDEN", "SKIP_SAVE"},
    )

    @classmethod
    def poll(cls, context):
        return poll_edit_mesh(context) or poll_mesh_object(context)

    def _resolve_target_objects(self, context) -> List[Any]:
        target_objs = [o for o in getattr(context, "selected_objects", ()) if o and o.type == "MESH"]
        active = getattr(context, "active_object", None)
        if not target_objs and active and active.type == "MESH":
            target_objs = [active]
        return target_objs

    def _check_hard_limit(self, stats: Dict[str, Any]) -> Optional[str]:
        max_span = float(stats.get("max_uv_span", 0.0))
        est_faces = int(stats.get("estimated_faces", 0))
        if max_span > PIXEL_SPLIT_HARD_LIMIT_PX:
            wu = int(round(stats.get("worst_u_px", 0.0)))
            wv = int(round(stats.get("worst_v_px", 0.0)))
            return (
                f"{tr('Adaptive Pixel Split blocked: UV-covered pixel span')} "
                f"({wu}×{wv} px) {tr('exceeds hard limit of')} {int(PIXEL_SPLIT_HARD_LIMIT_PX)} px."
            )
        if est_faces > PIXEL_SPLIT_HARD_LIMIT_EST_FACES:
            return (
                f"{tr('Adaptive Pixel Split blocked: estimated output')} "
                f"({est_faces:,} {tr('faces')}) {tr('exceeds hard limit of')} {PIXEL_SPLIT_HARD_LIMIT_EST_FACES:,}."
            )
        return None

    def draw(self, context):
        layout = self.layout
        stats = getattr(self, "_preflight_stats", None)
        if stats is None:
            stats = _analyze_pixel_split_targets(self, context, self._resolve_target_objects(context))
            self._preflight_stats = stats

        step = max(1, min(3, int(self.confirm_step) or 1))
        wu = int(round(stats.get("worst_u_px", 0.0)))
        wv = int(round(stats.get("worst_v_px", 0.0)))
        est = int(stats.get("estimated_faces", 0))

        warn = layout.box()
        warn.alert = True
        if step == 1:
            warn.label(
                text=f"[{tr('Confirm')} 1/3] {tr('High UV pixel coverage detected!')}",
                icon="ERROR",
            )
            col = warn.column(align=True)
            col.scale_y = 0.85
            col.label(text=f"{tr('Covered UV Span')}: ~{wu}×{wv} px | {tr('Estimated Output')}: ~{est:,} {tr('faces')}")
            col.label(text=tr("Recommended only for <= 128x128 pixel-art UV regions."))

            layout.prop(self, "pixels_per_face")
            layout.prop(self, "max_subdivisions")
            layout.prop(self, "auto_resolution")
            if not self.auto_resolution:
                layout.prop(self, "manual_resolution")
            layout.prop(self, "selection_scope")
            layout.prop(self, "weld_dist")
            layout.prop(self, "quadify")
        elif step == 2:
            warn.label(
                text=f"[{tr('Confirm')} 2/3] {tr('Are you sure you want to subdivide dense UV pixels?')}",
                icon="ERROR",
            )
            col = warn.column(align=True)
            col.scale_y = 0.85
            col.label(text=f"{tr('Covered UV Span')}: ~{wu}×{wv} px | {tr('Estimated Output')}: ~{est:,} {tr('faces')}")
            col.label(text=tr("This creates one polygon per texture pixel and may freeze Blender."))
        else:
            warn.label(
                text=f"[{tr('Final Confirm')} 3/3] {tr('Click OK to execute Adaptive Pixel Split.')}",
                icon="ERROR",
            )
            col = warn.column(align=True)
            col.scale_y = 0.85
            col.label(text=f"{tr('Covered UV Span')}: ~{wu}×{wv} px | {tr('Estimated Output')}: ~{est:,} {tr('faces')}")
            col.label(text=tr("Last warning before modifying mesh topology."))

    def invoke(self, context, event):
        target_objs = self._resolve_target_objects(context)
        if not target_objs:
            self.report({"WARNING"}, "No mesh objects selected.")
            return {"CANCELLED"}

        stats = _analyze_pixel_split_targets(self, context, target_objs)
        self._preflight_stats = stats

        hard_err = self._check_hard_limit(stats)
        if hard_err:
            self.report({"ERROR"}, hard_err)
            return {"CANCELLED"}

        if float(stats.get("max_uv_span", 0.0)) <= PIXEL_SPLIT_SOFT_LIMIT_PX:
            return self.execute(context)

        if self.confirm_step < 1:
            self.confirm_step = 1
        wm = getattr(context, "window_manager", None)
        if wm is not None and hasattr(wm, "invoke_props_dialog"):
            return wm.invoke_props_dialog(self, width=440)
        return self.execute(context)

    def execute(self, context):
        target_objs = self._resolve_target_objects(context)
        if not target_objs:
            self.report({"WARNING"}, "No mesh objects selected.")
            return {"CANCELLED"}

        stats = _analyze_pixel_split_targets(self, context, target_objs)
        hard_err = self._check_hard_limit(stats)
        if hard_err:
            self.report({"ERROR"}, hard_err)
            return {"CANCELLED"}

        if float(stats.get("max_uv_span", 0.0)) > PIXEL_SPLIT_SOFT_LIMIT_PX and int(self.confirm_step) < 3:
            if int(self.confirm_step) in (1, 2) and not getattr(bpy.app, "background", False):
                next_step = int(self.confirm_step) + 1
                next_kwargs = {
                    "pixels_per_face": float(self.pixels_per_face),
                    "max_subdivisions": int(self.max_subdivisions),
                    "auto_resolution": bool(self.auto_resolution),
                    "manual_resolution": tuple(int(v) for v in self.manual_resolution),
                    "selection_scope": str(self.selection_scope),
                    "weld_dist": float(self.weld_dist),
                    "quadify": bool(self.quadify),
                    "confirm_step": next_step,
                }
                if hasattr(bpy.app, "timers"):
                    def _reopen_confirm():
                        try:
                            bpy.ops.mozi.adaptive_pixel_split("INVOKE_DEFAULT", **next_kwargs)
                        except Exception:
                            pass
                        return None
                    bpy.app.timers.register(_reopen_confirm, first_interval=0.0)
                return {"CANCELLED"}

            wu = int(round(stats.get("worst_u_px", 0.0)))
            wv = int(round(stats.get("worst_v_px", 0.0)))
            self.report(
                {"WARNING"},
                f"{tr('Adaptive Pixel Split requires 3-step confirmation for UV pixel span')} "
                f"({wu}×{wv} px > {int(PIXEL_SPLIT_SOFT_LIMIT_PX)} px).",
            )
            return {"CANCELLED"}

        was_edit_mode = (context.mode == "EDIT_MESH")
        if was_edit_mode:
            try:
                bpy.ops.object.mode_set(mode="OBJECT")
            except Exception:
                pass

        total_in_faces = 0
        total_out_faces = 0
        total_quads_created = 0
        total_triangles_left = 0
        def_res = (int(self.manual_resolution[0]), int(self.manual_resolution[1]))

        try:
            for obj in target_objs:
                mesh = obj.data
                num_polys = len(mesh.polygons)
                if num_polys == 0:
                    continue

                total_in_faces += num_polys

                # 1. Determine face selection mask
                if was_edit_mode and self.selection_scope in ("SELECTED", "LINKED"):
                    sel_mask = np.empty(num_polys, dtype=bool)
                    mesh.polygons.foreach_get("select", sel_mask)
                    if not np.any(sel_mask):
                        sel_mask.fill(True)
                else:
                    sel_mask = np.ones(num_polys, dtype=bool)

                # 2. Resolve per-material slot image dimensions
                slot_resolutions: List[Optional[Tuple[int, int]]] = []
                for slot in obj.material_slots:
                    res = _get_material_active_image_size(slot.material) if self.auto_resolution else None
                    slot_resolutions.append(res if res is not None else def_res)

                poly_mats = np.empty(num_polys, dtype=np.int32)
                mesh.polygons.foreach_get("material_index", poly_mats)

                face_resolutions: List[Optional[Tuple[int, int]]] = []
                num_slots = len(slot_resolutions)
                for f_idx in range(num_polys):
                    if not sel_mask[f_idx]:
                        face_resolutions.append(None)  # Rust core skips subdivision, keeping original quad
                    else:
                        m_idx = poly_mats[f_idx]
                        if 0 <= m_idx < num_slots:
                            face_resolutions.append(slot_resolutions[m_idx])
                        else:
                            face_resolutions.append(def_res)

                # 3. Extract MeshData via accelerated zero-copy bridge
                mesh_data = extract_mesh_data(mesh)

                # 4. End-to-end adaptive subdivision and attribute interpolation in Rust
                subdivided = adaptive_pixel_split_mesh(
                    mesh_data,
                    face_resolutions=face_resolutions,
                    default_resolution=def_res,
                    pixels_per_face=float(self.pixels_per_face),
                    max_subdivisions=int(self.max_subdivisions),
                    weld_dist=float(self.weld_dist),
                )

                # 5. Inject back into Blender mesh with vectorized batch buffers
                import time
                t0_inj = time.perf_counter()
                inject_mesh_data(subdivided, mesh, update_topology=True, update_normals=True)
                mesh.update()
                inj_ms = (time.perf_counter() - t0_inj) * 1000.0

                try:
                    from ..bridge.diagnostics import append_stage_to_last_profile
                    append_stage_to_last_profile("blender_mesh_injection", inj_ms, getattr(subdivided, "vertex_count", None))
                except Exception:
                    pass

                # 6. Rotated/skewed slicing emits triangles; merge the coplanar pairs
                #    back into quads so extrusion/selection get editable topology.
                if self.quadify:
                    t0_quad = time.perf_counter()
                    quads_before, quads_after, tris_left = quadify_mesh(mesh)
                    quad_ms = (time.perf_counter() - t0_quad) * 1000.0
                    total_quads_created += max(0, quads_after - quads_before)
                    total_triangles_left += tris_left
                    try:
                        from ..bridge.diagnostics import append_stage_to_last_profile
                        append_stage_to_last_profile("blender_tris_to_quads", quad_ms, quads_after)
                    except Exception:
                        pass

                total_out_faces += getattr(subdivided, "face_count", len(mesh.polygons))

        finally:
            if was_edit_mode:
                try:
                    bpy.ops.object.mode_set(mode="EDIT")
                except Exception:
                    pass

        message = (
            f"Adaptive Pixel Split: {total_in_faces} face(s) -> {total_out_faces} subdivided face(s) "
            f"across {len(target_objs)} object(s) in "
            f"{format_timing(operation='Adaptive Pixel Split')}."
        )
        if self.quadify:
            message += f" Quads created: {total_quads_created}, triangles left: {total_triangles_left}."
        self.report({"INFO"}, message)
        return {"FINISHED"}


OPERATOR_CLASSES = (MOZI_OT_adaptive_pixel_split,)

