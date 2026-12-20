"""
Standalone Meshing & Shading Settings Panels (SSOT) in 3D Viewport Sidebar & Properties Editor.

Works uniformly for ALL voxel sources — Minecraft Save (.mca), .mtkscene packages,
Live Sync (Yefira) worlds, and standalone Voxel Point Clouds — regardless of whether
the user selects the Root Container, a sub-container, a region mesh, or a point cloud.

Follows the canonical 3-panel distribution used across MoziToolKit (`panel_biome`, `panel_save`,
`panel_sync`):
- `PROPERTIES / object`: Object Properties tab (any MTK object)
- `PROPERTIES / data`:   Object Data Properties tab (Empty Root Container)
- `VIEW_3D / UI`:        3D Viewport Sidebar (`Mozi` tab)
"""

from __future__ import annotations

import bpy

from ..i18n import tr
from ..operators.common import draw_meshing_options
from ..operators.mesh.meshing_props import (
    register as register_meshing_props,
    schedule_deferred_meshing_props_init,
    unregister as unregister_meshing_props,
)
from ..utils.world.hierarchy import resolve_hierarchy

_SOURCE_LABELS = {
    "SAVE": "Minecraft Save",
    "SCENE": "MTK Scene (.mtkscene)",
    "SYNC": "Live Sync (Yefira)",
}


def _resolve_meshing_target(context):
    """Returns `(target_obj, source_label, container_type)` for the active MTK selection."""
    hctx = resolve_hierarchy(context)
    if not hctx.is_mtk:
        return None, "", None
    target = hctx.root or hctx.primary_mesh or hctx.point_cloud
    if target is None:
        return None, "", None
    label = _SOURCE_LABELS.get(hctx.container_type or "", "Voxel Mesh")
    return target, label, hctx.container_type


def _draw_meshing_panel_content(layout: bpy.types.UILayout, context) -> None:
    """Strictly read-only UI draw routine (never mutates ID datablocks inside `Panel.draw()`)."""
    target, source_label, container_type = _resolve_meshing_target(context)
    if target is None:
        layout.label(text=tr("No MoziToolKit voxel object selected."), icon="INFO")
        return

    props = getattr(target, "mozi_meshing", None)
    if props is None:
        layout.label(text=tr("Meshing settings unavailable for active object."), icon="ERROR")
        return

    # Never write to ID datablocks during Panel.draw() — schedule deferred timer initialization
    # if this object was loaded from an older .blend or hasn't been initialized yet.
    if not getattr(props, "is_initialized", False):
        schedule_deferred_meshing_props_init(target)

    # 1. Target container header
    box_head = layout.box()
    row_h = box_head.row(align=True)
    row_h.label(
        text=f"{tr(source_label)}: {target.name}",
        icon="EMPTY_AXIS" if target.type == "EMPTY" else "MESH_DATA",
    )
    if props.is_dirty:
        row_h.label(text=tr("Modified"), icon="COLOR")

    # 2. Vertical Meshing & Shading options (SSOT, never cramped)
    box_opts = layout.box()
    draw_meshing_options(
        box_opts,
        props,
        compact=False,
        in_box=False,
        show_force=False,
        show_origin_centered=(container_type != "SYNC"),
    )

    # 3. Rebuild action bar
    if container_type == "SAVE":
        save_props = getattr(target, "mozi_save", None)
        if save_props is not None and getattr(save_props, "is_dirty", False):
            save_notice = layout.box()
            save_notice.label(
                text=tr("Selection bounds modified: use Refresh Model in World Save to reload chunks."),
                icon="INFO",
            )

    if props.is_dirty:
        notice = layout.box()
        notice.alert = True
        notice.label(text=tr("Settings modified. Rebuild Mesh to apply changes."), icon="INFO")

    row_reb = layout.row(align=True)
    row_reb.scale_y = 1.25
    if props.is_dirty:
        row_reb.alert = True
    if hasattr(row_reb, "context_pointer_set"):
        row_reb.context_pointer_set("active_object", target)
    op_reb = row_reb.operator("mozi.rebuild_mesh", text=tr("Rebuild Voxel Mesh"), icon="MOD_REMESH")
    if target.type == "EMPTY":
        op_reb.target_container = target.name


class MOZI_PT_object_meshing_options(bpy.types.Panel):
    """Meshing & Shading Settings panel in Object Properties tab."""

    bl_label = "Meshing Settings"
    bl_idname = "MOZI_PT_object_meshing_options"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "object"
    bl_options = {"DEFAULT_CLOSED"}

    @classmethod
    def poll(cls, context):
        target, _, _ = _resolve_meshing_target(context)
        return target is not None

    def draw(self, context):
        _draw_meshing_panel_content(self.layout, context)


class MOZI_PT_container_meshing_options_data(bpy.types.Panel):
    """Meshing & Shading Settings panel in Object Data Properties tab (for Empty Root Containers)."""

    bl_label = "Meshing Settings"
    bl_idname = "MOZI_PT_container_meshing_options_data"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "data"
    bl_options = {"DEFAULT_CLOSED"}

    @classmethod
    def poll(cls, context):
        obj = getattr(context, "object", None) or getattr(context, "active_object", None)
        if getattr(obj, "type", "") != "EMPTY":
            return False
        target, _, _ = _resolve_meshing_target(context)
        return target is not None

    def draw(self, context):
        _draw_meshing_panel_content(self.layout, context)


class MOZI_PT_view3d_meshing_options(bpy.types.Panel):
    """Standalone Meshing & Shading Settings Panel in 3D Viewport Sidebar (Mozi tab)."""

    bl_label = "Meshing Settings"
    bl_idname = "MOZI_PT_view3d_meshing_options"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Mozi"
    bl_options = {"DEFAULT_CLOSED"}

    @classmethod
    def poll(cls, context):
        target, _, _ = _resolve_meshing_target(context)
        return target is not None

    def draw(self, context):
        _draw_meshing_panel_content(self.layout, context)


PANEL_CLASSES = (
    MOZI_PT_object_meshing_options,
    MOZI_PT_container_meshing_options_data,
    MOZI_PT_view3d_meshing_options,
)


def register():
    register_meshing_props()
    for cls in PANEL_CLASSES:
        try:
            bpy.utils.register_class(cls)
        except ValueError:
            pass


def unregister():
    for cls in reversed(PANEL_CLASSES):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
    unregister_meshing_props()
