"""
Operators for Voxel Point Cloud Management, Mask Modifier Visibility,
and User-Driven Carving.
"""

from __future__ import annotations

import logging
import bpy
from bpy.props import BoolProperty

logger = logging.getLogger("MoziToolKit.Operators.VoxelCloud")

from ..utils.point_cloud import (
    get_associated_parent_mesh,
    get_associated_voxel_cloud,
    is_voxel_cloud_visible,
    set_voxel_cloud_visibility,
)
from ..utils.system import register_menu_item


def _resolve_world_and_cloud_set(context):
    """Resolves (root, world_mesh_obj, primary_cloud, all_clouds) from current context selection."""
    from ..utils.world.hierarchy import resolve_hierarchy
    from ..utils.world.regions import get_region_coord, iter_world_cloud_children

    ctx = resolve_hierarchy(context)
    all_clouds = iter_world_cloud_children(ctx.root) if ctx.root is not None else []
    if not all_clouds and ctx.point_cloud is not None:
        all_clouds = [ctx.point_cloud]

    # If the user selected a specific region mesh or region cloud, match its corresponding cloud
    active = getattr(context, "active_object", None) if context is not None else None
    primary_cloud = ctx.point_cloud
    if active is not None and all_clouds:
        if active in all_clouds:
            primary_cloud = active
        else:
            active_coord = get_region_coord(active)
            if active_coord is not None:
                for c in all_clouds:
                    if get_region_coord(c) == active_coord:
                        primary_cloud = c
                        break
    if primary_cloud is None and all_clouds:
        primary_cloud = all_clouds[0]

    return ctx.root, ctx.primary_mesh, primary_cloud, all_clouds


def _resolve_world_and_cloud_objects(context):
    """Resolves (world_mesh_obj, voxel_cloud_obj) from current context selection."""
    _, primary_mesh, primary_cloud, _ = _resolve_world_and_cloud_set(context)
    return primary_mesh, primary_cloud


def _enter_carve_mode(
    context: Any,
    world_obj: Optional[bpy.types.Object],
    cloud_obj: bpy.types.Object,
    report_fn: Optional[Any] = None,
) -> bool:
    """Safely transitions active selection to cloud_obj and enters Edit Mode."""
    # 1. Exit any other edit mode cleanly
    if getattr(context, "mode", "OBJECT") != "OBJECT":
        try:
            if hasattr(bpy.ops, "object") and hasattr(bpy.ops.object, "mode_set"):
                bpy.ops.object.mode_set(mode="OBJECT")
        except Exception:
            pass

    # 2. Ensure cloud is unmasked and visible (never hide on carve enter!)
    set_voxel_cloud_visibility(cloud_obj, True)

    # 3. Focus active selection onto the cloud object
    if hasattr(context, "view_layer") and hasattr(context.view_layer, "objects"):
        context.view_layer.objects.active = cloud_obj
        if hasattr(cloud_obj, "select_set"):
            cloud_obj.select_set(True)
        if world_obj and world_obj != cloud_obj and hasattr(world_obj, "select_set"):
            world_obj.select_set(False)

    # 4. Switch to Edit Mode
    try:
        if hasattr(bpy.ops, "object") and hasattr(bpy.ops.object, "mode_set"):
            bpy.ops.object.mode_set(mode="EDIT")
    except Exception as e:
        logger.debug("Could not switch mode to EDIT on voxel cloud: %s", e)

    # 5. Set mesh select mode to Vertex only
    if hasattr(context, "tool_settings") and hasattr(context.tool_settings, "mesh_select_mode"):
        context.tool_settings.mesh_select_mode = (True, False, False)

    # 6. Enable X-Ray in 3D viewport for easy interior voxel box selection
    if hasattr(context, "space_data") and hasattr(context.space_data, "shading"):
        context.space_data.shading.show_xray = True

    if report_fn:
        report_fn(
            {"INFO"},
            f"Entered Voxel Carve Mode on '{cloud_obj.name}'. Delete vertices, then click Rebuild.",
        )
    return True


def _exit_carve_mode(
    context: Any,
    world_obj: Optional[bpy.types.Object],
    cloud_obj: bpy.types.Object,
    report_fn: Optional[Any] = None,
) -> bool:
    """Safely exits Edit Mode and restores active selection to world_obj."""
    if getattr(context, "mode", "OBJECT") != "OBJECT":
        try:
            if hasattr(bpy.ops, "object") and hasattr(bpy.ops.object, "mode_set"):
                bpy.ops.object.mode_set(mode="OBJECT")
        except Exception:
            pass

    # Restore focus to world mesh
    if world_obj and hasattr(context, "view_layer") and hasattr(context.view_layer, "objects"):
        context.view_layer.objects.active = world_obj
        if hasattr(world_obj, "select_set"):
            world_obj.select_set(True)
        if hasattr(cloud_obj, "select_set"):
            cloud_obj.select_set(False)

    if report_fn:
        report_fn(
            {"INFO"},
            f"Exited Voxel Carve Mode. Click 'Rebuild Voxel Mesh' to apply changes.",
        )
    return True


@register_menu_item(views=["object", "mesh"], label="Toggle Voxel Point Cloud Visibility")
class MOZI_OT_toggle_voxel_cloud(bpy.types.Operator):
    """Toggle visibility of the associated voxel storage point cloud using the Mask modifier."""

    bl_idname = "mozi.toggle_voxel_cloud"
    bl_label = "Toggle Voxel Point Cloud Visibility"
    bl_options = {"REGISTER", "UNDO"}

    action: bpy.props.EnumProperty(
        name="Action",
        description="Action to perform on point cloud visibility",
        items=[
            ("TOGGLE", "Toggle", "Toggle visibility between shown and hidden"),
            ("SHOW", "Show", "Force show voxel point cloud (unmask)"),
            ("HIDE", "Hide", "Force hide voxel point cloud (mask)"),
        ],
        default="TOGGLE",
    )

    @classmethod
    def poll(cls, context):
        _, _, _, all_clouds = _resolve_world_and_cloud_set(context)
        return len(all_clouds) > 0

    def execute(self, context):
        root_obj, world_obj, primary_cloud, all_clouds = _resolve_world_and_cloud_set(context)
        if not all_clouds:
            self.report({"WARNING"}, "No associated Voxel Point Cloud found for active object.")
            return {"CANCELLED"}

        action = getattr(self, "action", "TOGGLE")
        currently_visible = any(is_voxel_cloud_visible(c) for c in all_clouds)
        if action == "SHOW":
            new_state = True
        elif action == "HIDE":
            new_state = False
        else:
            new_state = not currently_visible

        # If hiding clouds while currently editing one in 3D viewport, exit cleanly to Object Mode
        if not new_state and getattr(context, "mode", "OBJECT") != "OBJECT":
            active = getattr(context, "active_object", None)
            if active in all_clouds:
                _exit_carve_mode(context, world_obj or root_obj, active)

        for c_obj in all_clouds:
            set_voxel_cloud_visibility(c_obj, new_state)

        count = len(all_clouds)
        label = f"'{primary_cloud.name}'" if count == 1 else f"{count} region voxel clouds"
        if new_state:
            self.report({"INFO"}, f"Voxel Cloud {label} now visible (Mask unmasked).")
        else:
            self.report({"INFO"}, f"Voxel Cloud {label} now masked and hidden.")

        return {"FINISHED"}


class MOZI_OT_carve_voxel_cloud(bpy.types.Operator):
    """
    Enter or exit Edit Mode on the associated voxel storage point cloud
    for direct vertex selection and carving deletion.
    """

    bl_idname = "mozi.carve_voxel_cloud"
    bl_label = "Carve Voxel Point Cloud"
    bl_description = "Enter or exit Edit Mode on the voxel point cloud to select and delete blocks"
    bl_options = {"REGISTER", "UNDO"}

    action: bpy.props.EnumProperty(
        name="Action",
        description="Carve mode action to perform",
        items=[
            ("TOGGLE", "Toggle", "Toggle between entering and exiting carve mode"),
            ("ENTER", "Enter", "Enter carve edit mode"),
            ("EXIT", "Exit", "Exit carve edit mode back to object mode"),
        ],
        default="TOGGLE",
    )

    @classmethod
    def poll(cls, context):
        _, _, cloud_obj, _ = _resolve_world_and_cloud_set(context)
        return cloud_obj is not None

    def execute(self, context):
        root_obj, world_obj, cloud_obj, all_clouds = _resolve_world_and_cloud_set(context)
        if cloud_obj is None:
            self.report({"WARNING"}, "No associated Voxel Point Cloud found for active object.")
            return {"CANCELLED"}

        active = getattr(context, "active_object", None)
        is_currently_carving = (
            getattr(context, "mode", "OBJECT") == "EDIT_MESH"
            and active in all_clouds
        )

        action = getattr(self, "action", "TOGGLE")
        if action == "ENTER":
            target_enter = True
        elif action == "EXIT":
            target_enter = False
        else:
            target_enter = not is_currently_carving

        if target_enter:
            # In Region mode, ALWAYS unmask & select ALL region clouds so Blender's multi-object
            # Edit Mode lets the user carve seamlessly across the entire world.
            if len(all_clouds) > 1:
                if getattr(context, "mode", "OBJECT") != "OBJECT":
                    try:
                        bpy.ops.object.mode_set(mode="OBJECT")
                    except Exception:
                        pass
                for obj in list(getattr(context, "selected_objects", [])):
                    try:
                        obj.select_set(False)
                    except Exception:
                        pass
                for c_obj in all_clouds:
                    set_voxel_cloud_visibility(c_obj, True)
                    if hasattr(c_obj, "select_set"):
                        c_obj.select_set(True)
                if hasattr(context, "view_layer") and hasattr(context.view_layer, "objects"):
                    context.view_layer.objects.active = cloud_obj
                try:
                    bpy.ops.object.mode_set(mode="EDIT")
                except Exception as exc:
                    logger.debug("Could not switch to multi-object EDIT mode on region clouds: %s", exc)
                if hasattr(context, "tool_settings") and hasattr(context.tool_settings, "mesh_select_mode"):
                    context.tool_settings.mesh_select_mode = (True, False, False)
                if hasattr(context, "space_data") and hasattr(context.space_data, "shading"):
                    context.space_data.shading.show_xray = True
                self.report(
                    {"INFO"},
                    f"Entered Voxel Carve Mode on all {len(all_clouds)} region clouds. Delete vertices, then click Rebuild.",
                )
            else:
                _enter_carve_mode(context, world_obj, cloud_obj, report_fn=self.report)
        else:
            _exit_carve_mode(context, world_obj or root_obj, active or cloud_obj, report_fn=self.report)

        return {"FINISHED"}


OPERATOR_CLASSES = (
    MOZI_OT_toggle_voxel_cloud,
    MOZI_OT_carve_voxel_cloud,
)
