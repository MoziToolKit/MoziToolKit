"""
UV Editing and Utility Operators for MoziToolKit.
"""

from __future__ import annotations

import bpy
from bpy.props import FloatProperty, EnumProperty, BoolProperty
import numpy as np

from ..bridge import batch_analyze_transparent_faces
from ..bridge.uv import scale_mesh_uvs_inplace as rust_scale_mesh_uvs_inplace
from ..i18n import tr
from ..utils.mesh import (
    SELECTION_ACTION_ITEMS,
    SELECTION_SCOPE_ITEMS,
    apply_selection,
    bmesh_context,
    find_face_image,
    get_target_faces,
    is_external_mesh,
    poll_edit_mesh,
    set_select_mode,
    process_mesh_fluid_uv_repairs,
)
from ..utils.system import register_menu_item



@register_menu_item(views=["uv", "mesh"], label="Scale UV Faces")
class MOZI_OT_scale_uv(bpy.types.Operator):
    """Scale individual UV faces in place around their UV center"""

    bl_idname = "mozi.scale_uv"
    bl_label = "Scale UV Faces"
    bl_options = {"REGISTER", "UNDO"}

    scale_factor: FloatProperty(
        name="Scale Factor",
        description="Scale factor relative to face UV center",
        default=0.8,
        min=0.0,
        max=10.0,
        step=1,
        precision=3,
    )

    selection_scope: EnumProperty(
        name="Selection Scope",
        description="Which faces to scale",
        items=[
            ("AUTO", "Auto (Selected or All)", "Scale selected faces if any, otherwise all faces"),
            ("SELECTED", "Selected Only", "Scale only selected faces"),
            ("ALL", "All Faces", "Scale all faces"),
        ],
        default="AUTO",
    )

    @classmethod
    def poll(cls, context):
        return poll_edit_mesh(context)

    def execute(self, context):
        scaled_faces_count = 0
        with bmesh_context(context) as (obj, bm):
            uv_layer = bm.loops.layers.uv.verify()

            selected_faces = [f for f in bm.faces if f.select]
            if self.selection_scope == "SELECTED":
                target_faces = selected_faces
            elif self.selection_scope == "ALL":
                target_faces = list(bm.faces)
            else:  # AUTO
                target_faces = selected_faces if selected_faces else list(bm.faces)

            if not target_faces:
                self.report({"WARNING"}, "No faces available to scale UV.")
                return {"CANCELLED"}

            valid_faces = [f for f in target_faces if f.loops]
            if not valid_faces:
                self.report({"WARNING"}, "No faces available to scale UV.")
                return {"CANCELLED"}

            total_loops = sum(len(f.loops) for f in valid_faces)
            uvs_arr = np.empty(total_loops * 2, dtype=np.float32)
            starts_arr = np.empty(len(valid_faces), dtype=np.uint32)
            totals_arr = np.empty(len(valid_faces), dtype=np.uint32)

            cursor = 0
            for f_idx, face in enumerate(valid_faces):
                loops = face.loops
                n = len(loops)
                starts_arr[f_idx] = cursor
                totals_arr[f_idx] = n
                for loop in loops:
                    uv = loop[uv_layer].uv
                    uvs_arr[cursor * 2] = uv.x
                    uvs_arr[cursor * 2 + 1] = uv.y
                    cursor += 1

            scaled_faces_count = rust_scale_mesh_uvs_inplace(
                uvs_arr, starts_arr, totals_arr, self.scale_factor
            )

            cursor = 0
            for face in valid_faces:
                for loop in face.loops:
                    loop[uv_layer].uv.x = float(uvs_arr[cursor * 2])
                    loop[uv_layer].uv.y = float(uvs_arr[cursor * 2 + 1])
                    cursor += 1

        self.report({"INFO"}, f"Scaled UV for {scaled_faces_count} face(s) by factor {self.scale_factor:.3f}")
        return {"FINISHED"}


@register_menu_item(views=["mesh", "uv"], label="Select Transparent Faces")
class MOZI_OT_select_transparent_faces(bpy.types.Operator):
    """Select mesh faces mapped to transparent texture pixels"""

    bl_idname = "mozi.select_transparent_faces"
    bl_label = "Select Transparent Faces"
    bl_options = {"REGISTER", "UNDO"}

    alpha_threshold: FloatProperty(
        name="Alpha Threshold",
        description="Alpha threshold to consider transparent (<= threshold)",
        default=0.01,
        min=0.0,
        max=1.0,
        precision=3,
    )

    sample_mode: EnumProperty(
        name="Sample Mode",
        description="Sampling strategy for face transparency",
        items=[
            ("CENTER", "Center", "Sample alpha at the UV geometric center of the face"),
            ("ALL_CORNERS", "All Corners & Center", "Check corners and center (all must be transparent)"),
            ("AVERAGE", "Average", "Average alpha of face UV bounds/corners"),
        ],
        default="CENTER",
    )

    selection_mode: EnumProperty(
        name="Selection Action",
        description="How to modify the current face selection",
        items=SELECTION_ACTION_ITEMS,
        default="SET",
    )

    selection_scope: EnumProperty(
        name="Selection Scope",
        description="Filter which faces to check for transparency",
        items=SELECTION_SCOPE_ITEMS,
        default="ALL",
    )

    @classmethod
    def poll(cls, context):
        return poll_edit_mesh(context)

    def execute(self, context):
        set_select_mode(context, "FACE")

        transparent_faces_count = 0
        with bmesh_context(context, flush_selection=True) as (obj, bm):
            uv_layer = bm.loops.layers.uv.verify()
            target_faces = get_target_faces(bm, self.selection_scope)
            if not target_faces:
                self.report({"WARNING"}, "No faces found in specified selection scope.")
                return {"CANCELLED"}

            # Group faces by Image (cache material_index -> Image to avoid per-face node-tree walks)
            image_groups: dict[bpy.types.Image, list[tuple[bpy.types.BMFace, list[tuple[float, float]]]]] = {}
            mat_image_cache: dict[int, bpy.types.Image | None] = {}
            for face in target_faces:
                mat_idx = face.material_index
                if mat_idx not in mat_image_cache:
                    mat_image_cache[mat_idx] = find_face_image(face, obj, context)
                img = mat_image_cache[mat_idx]
                if not img or img.size[0] <= 0 or img.size[1] <= 0:
                    continue
                uvs = [(loop[uv_layer].uv.x, loop[uv_layer].uv.y) for loop in face.loops]
                if not uvs:
                    continue
                if img not in image_groups:
                    image_groups[img] = []
                image_groups[img].append((face, uvs))

            transparent_faces = []
            for img, face_data in image_groups.items():
                w, h = img.size[0], img.size[1]
                pixels = np.empty(w * h * 4, dtype=np.float32)
                img.pixels.foreach_get(pixels)
                faces_list = [fd[0] for fd in face_data]
                uvs_list = [fd[1] for fd in face_data]
                results = batch_analyze_transparent_faces(
                    uvs_list,
                    w,
                    h,
                    pixels,
                    mode=self.sample_mode,
                    threshold=self.alpha_threshold,
                    invert_y=False,
                )
                for face, is_trans in zip(faces_list, results):
                    if is_trans:
                        transparent_faces.append(face)

            transparent_faces_count = len(transparent_faces)
            apply_selection(bm.faces, transparent_faces, self.selection_mode)

        self.report({"INFO"}, f"Selected {transparent_faces_count} transparent face(s)")
        return {"FINISHED"}


@register_menu_item(views=["mesh", "uv"], label="Repair Fluid UV")
class MOZI_OT_repair_fluid_uv(bpy.types.Operator):
    """Repair inverted UV mapping on sloped fluid side faces"""

    bl_idname = "mozi.repair_fluid_uv"
    bl_label = "Repair Fluid UV"
    bl_options = {"REGISTER", "UNDO"}

    selection_scope: EnumProperty(
        name="Selection Scope",
        description="Faces to repair fluid UV on",
        items=[
            ("AUTO", "Auto (Selected or All)", "Repair selected faces if any, otherwise all faces in mesh"),
            ("SELECTED", "Selected Faces", "Only repair currently selected faces"),
            ("ALL", "All Faces", "Scan and repair all inverted fluid faces in mesh"),
        ],
        default="AUTO",
    )

    force: BoolProperty(
        name="Force Repair Slopes",
        description="Force swap top UV heights on slanted faces even if not strictly detected as inverted",
        default=False,
    )

    min_slope_threshold: FloatProperty(
        name="Min Slope Threshold",
        description="Minimum height difference between top two vertices to consider face as slanted",
        default=0.005,
        min=0.0,
        max=1.0,
        precision=4,
    )

    @classmethod
    def poll(cls, context):
        obj = getattr(context, "active_object", None)
        if not is_external_mesh(obj):
            if obj is not None and getattr(obj, "type", "") == "MESH" and hasattr(cls, "poll_message_set"):
                cls.poll_message_set(
                    tr("MTK-generated meshes do not need Fluid UV repair (use Rebuild Voxel Mesh instead).")
                )
            return False
        return True

    def draw(self, context):
        layout = self.layout
        warn = layout.box()
        warn.alert = True
        warn.label(text=tr("Legacy External Mesh Tool (jmc2obj)"), icon="ERROR")
        col = warn.column(align=True)
        col.scale_y = 0.85
        col.label(text=tr("MTK-generated and Mineways meshes do not require Fluid UV repair."))
        col.label(text=tr("Use only for inverted sloped fluid UVs from legacy exporters like jmc2obj."))

        layout.prop(self, "selection_scope")
        layout.prop(self, "force")
        layout.prop(self, "min_slope_threshold")

    def invoke(self, context, event):
        obj = getattr(context, "active_object", None)
        if not is_external_mesh(obj):
            self.report(
                {"WARNING"},
                tr("MTK-generated meshes do not need Fluid UV repair (use Rebuild Voxel Mesh instead)."),
            )
            return {"CANCELLED"}
        wm = getattr(context, "window_manager", None)
        if wm is not None and hasattr(wm, "invoke_props_dialog"):
            return wm.invoke_props_dialog(self, width=420)
        return self.execute(context)

    def execute(self, context):
        obj = context.active_object
        if not is_external_mesh(obj):
            self.report(
                {"WARNING"},
                tr("MTK-generated meshes do not need Fluid UV repair (use Rebuild Voxel Mesh instead)."),
            )
            return {"CANCELLED"}

        if context.mode == "EDIT_MESH":
            with bmesh_context(context) as (edit_obj, bm):
                uv_layer = bm.loops.layers.uv.verify()
                selected_faces = [f for f in bm.faces if f.select]

                if self.selection_scope == "SELECTED":
                    target_faces = selected_faces
                elif self.selection_scope == "ALL":
                    target_faces = list(bm.faces)
                else:  # AUTO
                    target_faces = selected_faces if selected_faces else list(bm.faces)

                if not target_faces:
                    self.report({"WARNING"}, "No faces available to repair fluid UV.")
                    return {"CANCELLED"}

                repaired_count = process_mesh_fluid_uv_repairs(
                    bm,
                    uv_layer=uv_layer,
                    target_faces=target_faces,
                    force=self.force,
                    min_slope_threshold=self.min_slope_threshold,
                )
        else:
            # Fast vectorized Object Mode path directly on mesh
            mesh = obj.data
            repaired_count = process_mesh_fluid_uv_repairs(
                mesh,
                force=self.force,
                min_slope_threshold=self.min_slope_threshold,
            )

        self.report({"INFO"}, f"Repaired fluid UV for {repaired_count} face(s)")
        return {"FINISHED"}


OPERATOR_CLASSES = (
    MOZI_OT_scale_uv,
    MOZI_OT_select_transparent_faces,
    MOZI_OT_repair_fluid_uv,
)
OPERATORS_CLASSES = OPERATOR_CLASSES

