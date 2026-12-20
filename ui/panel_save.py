"""
MoziToolKit UI Panels for Minecraft Save Containers.
Provides dedicated inspection and model refresh cards in 3D Viewport sidebar
and Object Properties tabs.
"""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Optional

import bpy

from ..i18n import tr

from ..operators.common import draw_meshing_options
from ..operators.mesh.meshing_props import schedule_deferred_meshing_props_init
from ..operators.save.properties import (
    get_save_properties,
    schedule_deferred_save_props_init,
)
from ..operators.save.utils import (
    is_save_child_object,
    is_save_root_container,
    resolve_save_container,
)
from ..utils.system.save_registry import get_save_registry
from ..utils.system import get_prefs
from .common import draw_online_access_warning, draw_vanilla_pack_warning


def _draw_save_container_ui(layout: bpy.types.UILayout, context: bpy.types.Context):
    """Draws dedicated inspection and refresh UI for Minecraft Save containers."""
    draw_vanilla_pack_warning(
        layout,
        get_prefs(context),
        "Configure a Vanilla Client JAR in Preferences to enable save refresh.",
    )
    draw_online_access_warning(
        layout,
        "Offline save import works normally, but online player head skin downloads require 'Allow Online Access' in Preferences > System > Network.",
        alert=False,
        separator=True,
    )

    active_obj = getattr(context, "object", None) or getattr(context, "active_object", None)
    if not active_obj:
        layout.label(text=tr("No active object"), icon='INFO')
        return

    from ..utils.world.hierarchy import resolve_hierarchy

    hctx = resolve_hierarchy(active_obj)
    root_obj, mesh_obj, cloud_obj = resolve_save_container(active_obj)
    target = root_obj or mesh_obj
    if not target or not hasattr(target, "get"):
        layout.label(text=tr("No Minecraft Save container found"), icon='INFO')
        return

    from ..bridge.config_validation import sanitize_dimension, sanitize_int_vec3_property

    save_uuid = str(target.get("mozi_save_uuid") or target.get("mtk:container_id") or "")
    world_name = str(target.get("mtk_world_name", "Minecraft World"))
    mc_version = str(target.get("mtk_mc_version", "Unknown"))
    dimension = sanitize_dimension(target.get("mtk_dimension", "overworld"), name="mtk_dimension")
    min_coord = list(sanitize_int_vec3_property("mtk_min_coord", target.get("mtk_min_coord", (-64, -64, -64)), (-64, -64, -64)))
    max_coord = list(sanitize_int_vec3_property("mtk_max_coord", target.get("mtk_max_coord", (64, 320, 64)), (64, 320, 64)))
    last_refreshed_ts = target.get("mtk_last_refreshed")
    props = get_save_properties(target, ensure_synced=False)
    if props is not None and not getattr(props, "is_initialized", False):
        schedule_deferred_save_props_init(target)

    # 1. Container Hierarchy Card
    box_hier = layout.box()
    if root_obj and active_obj != root_obj:
        row = box_hier.row(align=True)
        if getattr(active_obj, "type", "") == 'EMPTY':
            child_icon = 'EMPTY_AXIS'
        elif active_obj in hctx.point_clouds:
            child_icon = 'POINTCLOUD_DATA'
        else:
            child_icon = 'MESH_DATA'
        row.label(text=f"{tr('Child')}: {active_obj.name}", icon=child_icon)

        row_p = box_hier.row(align=True)
        row_p.label(text=f"{tr('Parent Container')}: {root_obj.name}", icon='EMPTY_AXIS')
        op_sel = row_p.operator("mozi.sync_select_root", text=tr("Select Parent"), icon='RESTRICT_SELECT_OFF')
        op_sel.container_name = root_obj.name
    else:
        name_str = root_obj.name if root_obj else (active_obj.name if active_obj else "")
        row = box_hier.row(align=True)
        row.label(text=f"{tr('Save Container')}: {name_str}", icon='EMPTY_AXIS')

        mesh_count = len(hctx.child_meshes)
        cloud_count = len(hctx.point_clouds)
        m_name = (
            f"{mesh_count} regions"
            if mesh_count > 1
            else (mesh_obj.name if mesh_obj else tr("None"))
        )
        c_name = (
            f"{cloud_count} regions"
            if cloud_count > 1
            else (cloud_obj.name if cloud_obj else tr("None"))
        )
        row_sub = box_hier.row(align=True)
        row_sub.scale_y = 0.85
        row_sub.label(text=f"Mesh: {m_name} | Cloud: {c_name}")

    # 2. World & Selection Info Card
    box_world = layout.box()
    box_world.label(text=tr("World Metadata"), icon='WORLD')

    col_meta = box_world.column(align=True)
    row_m1 = col_meta.row(align=True)
    row_m1.label(text=f"{tr('Level Name')}: {world_name}")
    row_m1.label(text=f"{tr('Version')}: {mc_version}")

    row_m2 = col_meta.row(align=True)
    row_m2.label(text=f"{tr('World Dimension')}: {dimension}")

    # AABB Bounds & Volume (Current Model Geometry)
    dx = abs(max_coord[0] - min_coord[0]) + 1
    dy = abs(max_coord[1] - min_coord[1]) + 1
    dz = abs(max_coord[2] - min_coord[2]) + 1
    vol = dx * dy * dz

    box_bounds = layout.box()
    row_b_head = box_bounds.row(align=True)
    row_b_head.label(text=tr("3D Selection Bounds"), icon='SNAP_INCREMENT')
    if props and props.is_dirty:
        row_b_head.label(text=tr("Pending Changes (Unsaved)"), icon='COLOR')

    col_b = box_bounds.column(align=True)
    col_b.label(text=f"Min: ({min_coord[0]}, {min_coord[1]}, {min_coord[2]})")
    col_b.label(text=f"Max: ({max_coord[0]}, {max_coord[1]}, {max_coord[2]})")
    col_b.label(text=f"{tr('Size')}: {dx} × {dy} × {dz} ({vol:,} {tr('blocks')})", icon='INFO')

    all_meshes = hctx.child_meshes if hctx.child_meshes else ([mesh_obj] if mesh_obj else [])
    if all_meshes:
        v_cnt = sum(
            len(m.data.vertices)
            for m in all_meshes
            if getattr(m, "data", None) is not None and hasattr(m.data, "vertices")
        )
        p_cnt = sum(
            len(m.data.polygons)
            for m in all_meshes
            if getattr(m, "data", None) is not None and hasattr(m.data, "polygons")
        )
        col_b.label(text=f"{tr('Geometry')}: {v_cnt:,} {tr('vertices')}, {p_cnt:,} {tr('faces')}")

    # 3. Re-mesh & Selection Settings (aligned with File Browser import sidebar)
    reg = get_save_registry()
    is_valid = reg.is_path_valid(save_uuid)
    world_path = reg.get_world_dir(save_uuid)

    meshing_props = getattr(target, "mozi_meshing", None)
    if meshing_props is not None and not getattr(meshing_props, "is_initialized", False):
        schedule_deferred_meshing_props_init(target)

    save_dirty = bool(props and props.is_dirty)
    meshing_dirty = bool(meshing_props and getattr(meshing_props, "is_dirty", False))
    any_dirty = save_dirty or meshing_dirty

    if props is not None:
        box_edit = layout.box()
        row_head = box_edit.row(align=True)
        row_head.label(text=tr("Re-mesh & Selection Settings"), icon='MOD_REMESH')
        if any_dirty:
            row_head.label(text=tr("Modified"), icon='COLOR')

        box_edit.prop(props, "use_selector_ui", text=tr("Use 3D Selector UI"), icon='VIEW3D')

        if props.use_selector_ui:
            col_hint = box_edit.column(align=True)
            col_hint.scale_y = 0.85
            col_hint.label(text=tr("Selection bounds and meshing options are configured per container inside the 3D Selector."))
            col_hint.label(text=tr("Uncheck to enter dimension, coordinates, and meshing options manually."))
            try:
                from ..bridge.selector import is_selector_available
                if not is_selector_available():
                    row_warn = box_edit.row(align=True)
                    row_warn.alert = True
                    row_warn.label(text=tr("mtk-selector binary not found; uncheck for manual input"), icon='ERROR')
            except Exception:
                pass
            if is_valid and world_path:
                row_selector = box_edit.row(align=True)
                row_selector.scale_y = 1.2
                row_selector.operator("mozi.open_save_selector", text=tr("Open 3D Selector"), icon='VIEW3D')
        else:
            col_s = box_edit.column(align=True)

            # Dimension selection
            box_dim = col_s.box()
            box_dim.label(text=tr("Dimension"), icon='WORLD')
            box_dim.prop(props, "dimension", text="")

            # Bounds configuration
            box_coords = col_s.box()
            box_coords.label(text=tr("3D Selection Bounds (Blocks)"), icon='SNAP_INCREMENT')
            col_bounds = box_coords.column(align=True)
            col_bounds.prop(props, "min_coord", text=tr("Min Coordinate"))
            col_bounds.prop(props, "max_coord", text=tr("Max Coordinate"))

            # Dynamic size preview for new settings
            cur_dx = abs(props.max_coord[0] - props.min_coord[0]) + 1
            cur_dy = abs(props.max_coord[1] - props.min_coord[1]) + 1
            cur_dz = abs(props.max_coord[2] - props.min_coord[2]) + 1
            cur_vol = cur_dx * cur_dy * cur_dz
            box_coords.label(
                text=f"{tr('Configured Size')}: {cur_dx} × {cur_dy} × {cur_dz} ({cur_vol:,} {tr('blocks')})",
                icon='INFO',
            )

            # Yefira selection reload helper button
            if is_valid and world_path and (world_path / "yefira_selection.json").is_file():
                row_yef = box_coords.row(align=True)
                row_yef.operator("mozi.save_load_yefira_selection", text=tr("Load Yefira Selection"), icon='IMPORT')

            # Meshing & Shading Options (SSOT bound to target.mozi_meshing)
            if meshing_props is not None:
                draw_meshing_options(
                    col_s,
                    meshing_props,
                    compact=False,
                    in_box=True,
                    show_force=False,
                    show_origin_centered=True,
                )

            # Dirty notice and reset button
            if any_dirty:
                box_notice = col_s.box()
                box_notice.alert = True
                box_notice.label(text=tr("Settings modified. Refresh to rebuild mesh."), icon='INFO')
                if save_dirty:
                    row_reset = box_notice.row(align=True)
                    row_reset.operator("mozi.save_reset_settings", text=tr("Reset to Current Model"), icon='LOOP_BACK')

    # 4. Actions & Local Link Card
    box_act = layout.box()

    if is_valid and world_path:
        row_status = box_act.row(align=True)
        row_status.label(text=f"{tr('Local Link')}: {world_path.name}", icon='FILE_FOLDER')

        if last_refreshed_ts:
            try:
                refreshed_str = datetime.datetime.fromtimestamp(float(last_refreshed_ts)).strftime("%Y-%m-%d %H:%M")
            except Exception:
                refreshed_str = str(last_refreshed_ts)
            row_status.label(text=f"{tr('Last Refreshed')}: {refreshed_str}", icon='TIME')

        # Action Buttons
        col_actions = box_act.column(align=True)
        col_actions.scale_y = 1.2
        if any_dirty:
            col_actions.alert = True
            refresh_text = f"{tr('Apply & Refresh Model')} *"
        else:
            refresh_text = tr("Refresh Model")
        col_actions.operator("mozi.refresh_save_mesh", text=refresh_text, icon='FILE_REFRESH')

        row_relink = box_act.row(align=True)
        op_relink = row_relink.operator("mozi.relink_save_folder", text=tr("Relink Save Folder..."), icon='FOLDER_REDIRECT')
        op_relink.target_uuid = save_uuid
    else:
        # Warning: unlinked or path moved
        box_warn = box_act.column(align=True)
        box_warn.alert = True
        box_warn.label(text=tr("Local Save Unlinked or Path Moved"), icon='ERROR')
        box_warn.label(text=tr("Link your local Minecraft save folder to enable model refresh."))

        col_warn_action = box_warn.column(align=True)
        col_warn_action.scale_y = 1.2
        op_relink = col_warn_action.operator("mozi.relink_save_folder", text=tr("Link Local Save Folder..."), icon='FILE_FOLDER')
        op_relink.target_uuid = save_uuid


class MOZI_PT_save_container_data(bpy.types.Panel):
    """Minecraft Save container panel in Object Data tab (for Empty root containers)."""

    bl_label = "Minecraft World Save"
    bl_idname = "MOZI_PT_save_container_data"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "data"

    @classmethod
    def poll(cls, context):
        active = getattr(context, "object", None) or getattr(context, "active_object", None)
        return is_save_root_container(active)

    def draw(self, context):
        _draw_save_container_ui(self.layout, context)


class MOZI_PT_save_container_object(bpy.types.Panel):
    """Minecraft Save container panel in Object Properties tab (for Root container and child sections)."""

    bl_label = "Minecraft World Save"
    bl_idname = "MOZI_PT_save_container_object"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "object"

    @classmethod
    def poll(cls, context):
        active = getattr(context, "object", None) or getattr(context, "active_object", None)
        if not active:
            return False
        return is_save_root_container(active) or is_save_child_object(active)

    def draw(self, context):
        _draw_save_container_ui(self.layout, context)


class MOZI_PT_view3d_save_container(bpy.types.Panel):
    """Minecraft Save container panel in 3D Viewport sidebar (Mozi tab)."""

    bl_label = "Minecraft World Save"
    bl_idname = "MOZI_PT_view3d_save_container"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Mozi"
    bl_options = {"DEFAULT_CLOSED"}

    @classmethod
    def poll(cls, context):
        return True

    def draw(self, context):
        active = getattr(context, "active_object", None)
        is_save = bool(active and (is_save_root_container(active) or is_save_child_object(active)))
        if is_save:
            # _draw_save_container_ui draws the warning itself.
            _draw_save_container_ui(self.layout, context)
        else:
            draw_vanilla_pack_warning(
                self.layout,
                get_prefs(context),
                "Configure a Vanilla Client JAR in Preferences to enable save import and refresh.",
            )
            draw_online_access_warning(
                self.layout,
                "Offline save import works normally, but online player head skin downloads require 'Allow Online Access' in Preferences > System > Network.",
                alert=False,
                separator=True,
            )
            box = self.layout.box()
            box.label(text=tr("Minecraft World Save (.mca)"), icon='WORLD')
            col = box.column(align=True)
            col.scale_y = 0.85
            col.label(text=tr("Import raw Minecraft worlds or inspect save containers."))
            col.label(text=tr("No Minecraft Save container selected."))
            row_imp = box.row(align=True)
            row_imp.scale_y = 1.2
            row_imp.operator("mozi.import_minecraft_save", text=tr("Import Minecraft Save (.mca / level.dat)"), icon='IMPORT')


PANEL_CLASSES = (
    MOZI_PT_save_container_data,
    MOZI_PT_save_container_object,
    MOZI_PT_view3d_save_container,
)


def register():
    if not bpy:
        return
    for cls in PANEL_CLASSES:
        try:
            bpy.utils.register_class(cls)
        except ValueError:
            pass


def unregister():
    if not bpy:
        return
    for cls in reversed(PANEL_CLASSES):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
