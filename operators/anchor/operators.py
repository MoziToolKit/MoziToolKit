"""
Blender operators for interactive World Anchor editing (via temporary Helper Empty)
and dual-mode "Apply as Center" commit.
"""

from __future__ import annotations

import logging
from typing import Optional

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatVectorProperty, StringProperty

from ...bridge.meshing_options import blender_local_to_mc, resolve_bounds_bottom_center
from ...utils.world.hierarchy import resolve_hierarchy
from .helper import (
    _sync_guard,
    apply_anchor_snap_override,
    cleanup_anchor_edit,
    spawn_anchor_helper,
    sync_helper_from_preview,
    sync_preview_from_helper,
)
from .properties import (
    _tag_view3d_redraw,
    get_anchor_edit_state,
    resolve_effective_container_anchor,
    resolve_editing_container,
)
from .recenter import apply_anchor_as_center

logger = logging.getLogger("MoziToolKit.Operators.Anchor.Operators")


def _resolve_target_root(context: bpy.types.Context, explicit_name: str = "") -> Optional[bpy.types.Object]:
    if explicit_name:
        obj = bpy.data.objects.get(explicit_name)
        if obj is not None:
            return obj
    hctx = resolve_hierarchy(context)
    if hctx.is_mtk and hctx.root is not None:
        return hctx.root
    return resolve_editing_container(context)


class MOZI_OT_anchor_begin_edit(bpy.types.Operator):
    """Enter World Anchor Edit mode by spawning and selecting a temporary Anchor Helper Empty"""

    bl_idname = "mozi.anchor_begin_edit"
    bl_label = "Edit World Anchor"
    bl_description = (
        "Spawn a temporary Anchor Helper Empty so you can move the container's Minecraft world "
        "anchor using native Blender controls (G, Move Gizmo, Snap)"
    )
    bl_options = {"REGISTER"}

    target_container: StringProperty(default="")  # type: ignore

    @classmethod
    def poll(cls, context):
        return _resolve_target_root(context) is not None

    def execute(self, context):
        root_obj = _resolve_target_root(context, self.target_container)
        state = get_anchor_edit_state(context)
        if root_obj is None or state is None:
            self.report({"WARNING"}, "Select a MoziToolKit world container first.")
            return {"CANCELLED"}

        # Clean up any active edit session before spawning a new helper
        if state.is_editing or state.helper_object:
            cleanup_anchor_edit(context=context, restore_selection=False)

        prev_active = getattr(context, "active_object", None)
        curr_anchor = resolve_effective_container_anchor(root_obj)

        with _sync_guard():
            state.prev_active_object = prev_active.name if prev_active is not None else root_obj.name
            state.target_container = root_obj.name
            state.preview_anchor_mc = curr_anchor

            # Snapshot and optionally override Blender's viewport snap settings
            if not state.keep_user_snap:
                apply_anchor_snap_override(context.scene, state)

            # Spawn and select temporary helper Empty under the container before activating edit state
            helper = spawn_anchor_helper(context, root_obj, curr_anchor)
            state.helper_object = helper.name
            state.is_editing = True

        _tag_view3d_redraw(context)
        from ...bridge.selector import notify_selector_host_state_changed

        notify_selector_host_state_changed(immediate=True)
        self.report(
            {"INFO"},
            f"Editing World Anchor for '{root_obj.name}' at MC ({curr_anchor[0]:.2f}, {curr_anchor[1]:.2f}, {curr_anchor[2]:.2f})",
        )
        return {"FINISHED"}


class MOZI_OT_anchor_cancel_edit(bpy.types.Operator):
    """Cancel World Anchor Edit mode, remove the temporary helper Empty, and restore snap settings"""

    bl_idname = "mozi.anchor_cancel_edit"
    bl_label = "Cancel Anchor Edit"
    bl_description = "Exit Anchor Edit mode without modifying the container and restore user snap settings"
    bl_options = {"REGISTER"}

    def execute(self, context):
        cleanup_anchor_edit(context=context, restore_selection=True)
        return {"FINISHED"}


class MOZI_OT_anchor_snap_preset(bpy.types.Operator):
    """Snap the temporary preview anchor & helper Empty to Bottom Center, MC Origin, or 3D Cursor"""

    bl_idname = "mozi.anchor_snap_preset"
    bl_label = "Snap Anchor Preset"
    bl_description = "Move the temporary anchor helper to a preset Minecraft world position"
    bl_options = {"REGISTER"}

    preset: EnumProperty(  # type: ignore
        name="Preset",
        items=[
            ("BOTTOM_CENTER", "Bottom Center", "Snap preview anchor to the container's bounds bottom-center"),
            ("WORLD_ORIGIN", "MC Origin [0, 0, 0]", "Snap preview anchor to Minecraft world origin [0, 0, 0]"),
            ("CURSOR", "3D Cursor", "Snap preview anchor to the current Blender 3D Cursor position"),
        ],
        default="BOTTOM_CENTER",
    )

    def execute(self, context):
        state = get_anchor_edit_state(context)
        root_obj = resolve_editing_container(context)
        if state is None or root_obj is None:
            self.report({"WARNING"}, "Anchor edit mode is not active.")
            return {"CANCELLED"}

        if self.preset == "WORLD_ORIGIN":
            state.preview_anchor_mc = (0.0, 0.0, 0.0)
        elif self.preset == "BOTTOM_CENTER":
            bounds = root_obj.get("mtk_bounds") or root_obj.get("mtk:bounds")
            if bounds is None and root_obj.get("mtk_min_coord") is not None and root_obj.get("mtk_max_coord") is not None:
                bounds = (root_obj.get("mtk_min_coord"), root_obj.get("mtk_max_coord"))
            bc = resolve_bounds_bottom_center(bounds)
            if bc is None:
                self.report({"WARNING"}, "Container has no recorded bounds for Bottom Center.")
                return {"CANCELLED"}
            state.preview_anchor_mc = bc
        elif self.preset == "CURSOR":
            cursor_world = context.scene.cursor.location
            local_pt = root_obj.matrix_world.inverted() @ cursor_world
            locked = resolve_effective_container_anchor(root_obj)
            state.preview_anchor_mc = blender_local_to_mc((local_pt.x, local_pt.y, local_pt.z), locked)

        sync_helper_from_preview(context)
        _tag_view3d_redraw(context)
        return {"FINISHED"}


class MOZI_OT_anchor_apply(bpy.types.Operator):
    """Apply the previewed Minecraft world coordinate as the container's origin center"""

    bl_idname = "mozi.anchor_apply"
    bl_label = "Apply as Center"
    bl_description = "Commit the new Minecraft world anchor as the container's local origin (0, 0, 0)"
    bl_options = {"REGISTER", "UNDO"}

    target_container: StringProperty(default="")  # type: ignore

    anchor_mc: FloatVectorProperty(  # type: ignore
        name="World Anchor (MC)",
        description="Target Minecraft world coordinate [X, Y, Z]",
        size=3,
        subtype="XYZ",
        default=(0.0, 0.0, 0.0),
    )

    use_explicit_anchor: BoolProperty(  # type: ignore
        default=False,
        options={"HIDDEN"},
    )

    compensate_in_place: BoolProperty(  # type: ignore
        name="Compensate in Place",
        description="Move container origin to keep meshes visually stationary and inverse-compensate non-MTK children",
        default=True,
    )

    use_explicit_compensate: BoolProperty(  # type: ignore
        default=False,
        options={"HIDDEN"},
    )

    @classmethod
    def poll(cls, context):
        return _resolve_target_root(context) is not None

    def execute(self, context):
        state = get_anchor_edit_state(context)
        root_obj = _resolve_target_root(context, self.target_container)
        if root_obj is None:
            self.report({"WARNING"}, "No target MoziToolKit container found.")
            return {"CANCELLED"}

        editing_this = bool(
            state is not None
            and state.is_editing
            and state.target_container == root_obj.name
        )

        if self.use_explicit_anchor:
            new_mc = (float(self.anchor_mc[0]), float(self.anchor_mc[1]), float(self.anchor_mc[2]))
        elif editing_this:
            # Flush any direct helper Empty translation into preview_anchor_mc before reading
            sync_preview_from_helper(context.scene, snap_helper_location=False)
            new_mc = (
                float(state.preview_anchor_mc[0]),
                float(state.preview_anchor_mc[1]),
                float(state.preview_anchor_mc[2]),
            )
        else:
            new_mc = (float(self.anchor_mc[0]), float(self.anchor_mc[1]), float(self.anchor_mc[2]))

        if self.use_explicit_compensate:
            compensate = bool(self.compensate_in_place)
        elif state is not None:
            compensate = bool(state.compensate_in_place)
        else:
            compensate = bool(self.compensate_in_place)

        # Clean up temporary helper Empty & restore user snap settings BEFORE shifting container
        if editing_this:
            cleanup_anchor_edit(context=context, restore_selection=True)

        res = apply_anchor_as_center(
            root_obj,
            new_mc,
            compensate_in_place=compensate,
            context=context,
        )

        _tag_view3d_redraw(context)

        na = res["new_anchor"]
        mode_tag = "in-place" if compensate else "re-centered"
        extra = f", compensated {res['compensated_children']} child(ren)" if res["compensated_children"] > 0 else ""
        self.report(
            {"INFO"},
            f"Applied World Anchor ({na[0]:.2f}, {na[1]:.2f}, {na[2]:.2f}) [{mode_tag}] to '{root_obj.name}'{extra}",
        )
        return {"FINISHED"}


OPERATOR_CLASSES = (
    MOZI_OT_anchor_begin_edit,
    MOZI_OT_anchor_cancel_edit,
    MOZI_OT_anchor_snap_preset,
    MOZI_OT_anchor_apply,
)
