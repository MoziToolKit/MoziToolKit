"""
Operator for exporting an MTK Scene Interchange package (.mtkscene).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

import bpy
from bpy.props import BoolProperty, IntProperty, StringProperty
from bpy_extras.io_utils import ExportHelper

from ...bridge.scene import export_scene_package
from ...bridge.sync import get_sync_bridge_session
from ...bridge.world import (
    get_world_session_dynamic_entity_atlases,
    get_world_session_dynamic_entity_slots,
    resolve_dynamic_entity_atlases,
    resolve_dynamic_entity_slots,
)
from ...utils.mesh.ownership import find_voxel_cloud, is_point_cloud
from ...utils.system.dependencies import get_prefs
from ...utils.world.assembler import read_persisted_dynamic_entity_slots

logger = logging.getLogger("MoziToolKit.Operators.Scene.Export")


def _resolve_export_root(active_obj: Any, cloud_obj: Any) -> Optional[Any]:
    from ...utils.world.regions import resolve_root_from_object

    return resolve_root_from_object(active_obj) or resolve_root_from_object(cloud_obj)


def _iter_session_key_candidates(active_obj: Any, cloud_obj: Any, root_obj: Any) -> list[str]:
    keys: list[str] = []
    for candidate in (active_obj, cloud_obj, root_obj):
        if candidate is None or not hasattr(candidate, "get"):
            continue
        for prop in ("mtk:session_key", "mozi_save_uuid", "mtk:container_id"):
            val = candidate.get(prop)
            if isinstance(val, str) and val and val not in keys:
                keys.append(val)
    root_name = getattr(root_obj, "name", None)
    if isinstance(root_name, str) and root_name and root_name not in keys:
        keys.append(root_name)
    return keys


def _is_sync_container(active_obj: Any, root_obj: Any) -> bool:
    for candidate in (root_obj, active_obj):
        if candidate is None or not hasattr(candidate, "get"):
            continue
        if str(candidate.get("mtk:container_type", "")).upper() == "SYNC":
            return True
        if candidate.get("mtk:is_yefira_world"):
            return True
    return False


def _resolve_export_dynamic_entities(active_obj: Any, cloud_obj: Any) -> Optional[dict[int, bytes]]:
    """Resolves dynamic entity atlas buffers (0xFFF0) via bridge.world.resolve_dynamic_entity_atlases."""
    root_obj = _resolve_export_root(active_obj, cloud_obj)
    for session_key in _iter_session_key_candidates(active_obj, cloud_obj, root_obj):
        atlases = get_world_session_dynamic_entity_atlases(session_key)
        if atlases:
            return atlases

    if _is_sync_container(active_obj, root_obj):
        sync_session = get_sync_bridge_session()
        if sync_session is not None:
            atlases = resolve_dynamic_entity_atlases(None, sync_session)
            if atlases:
                return atlases

    # Fallback: extract from resident Blender dynamic entity & map images
    from ...utils.materials.builder.dynamic_atlas import extract_resident_dynamic_atlases

    return extract_resident_dynamic_atlases()


def _resolve_export_enable_ctm(active_obj: Any, cloud_obj: Any, prefs: Any) -> bool:
    """Resolve CTM enablement from the imported container, then preferences."""
    root_obj = _resolve_export_root(active_obj, cloud_obj)
    for obj in (active_obj, cloud_obj, root_obj):
        if obj is None or not hasattr(obj, "get"):
            continue
        raw = obj.get("mtk_enable_ctm")
        if isinstance(raw, bool):
            return raw
    raw_pref = getattr(prefs, "enable_ctm", True) if prefs is not None else True
    return bool(raw_pref) if isinstance(raw_pref, bool) else True


def _resolve_export_dynamic_entity_slots(active_obj: Any, cloud_obj: Any) -> Optional[dict[str, tuple[int, int]]]:
    """Resolves dynamic entity slot mapping via session cache, live sync, or persisted object props."""
    root_obj = _resolve_export_root(active_obj, cloud_obj)
    for session_key in _iter_session_key_candidates(active_obj, cloud_obj, root_obj):
        slots = get_world_session_dynamic_entity_slots(session_key)
        if slots:
            return slots

    if _is_sync_container(active_obj, root_obj):
        sync_session = get_sync_bridge_session()
        if sync_session is not None:
            slots = resolve_dynamic_entity_slots(None, sync_session)
            if slots:
                return slots

    # Save/scene/sync imports persist slots on the container hierarchy; use them when the
    # live VoxelWorld session has been evicted or was never registered (save imports).
    for obj in (active_obj, cloud_obj, root_obj):
        slots = read_persisted_dynamic_entity_slots(obj)
        if slots:
            return slots

    if root_obj is not None:
        from ...utils.world.regions import iter_world_cloud_children, iter_world_mesh_children

        merged: dict[str, tuple[int, int]] = {}
        for child in list(iter_world_mesh_children(root_obj)) + list(iter_world_cloud_children(root_obj)):
            slots = read_persisted_dynamic_entity_slots(child)
            if slots:
                merged.update(slots)
        if merged:
            return merged

    return None


class MOZI_OT_export_scene(bpy.types.Operator, ExportHelper):
    """Export selected world mesh or companion point cloud to an MTK Scene package (.mtkscene)"""

    bl_idname = "mozi.export_scene"
    bl_label = "Export MTK Scene (.mtkscene)"
    bl_options = {"REGISTER", "UNDO"}

    filename_ext = ".mtkscene"
    filter_glob: StringProperty(  # type: ignore
        default="*.mtkscene",
        options={"HIDDEN"},
    )

    max_atlas_size: IntProperty(  # type: ignore
        name="Max Atlas Size",
        description="Maximum dimension (width and height) for the cropped Scene Mini-Atlas",
        default=2048,
        min=256,
        max=8192,
    )

    enable_ctm: BoolProperty(  # type: ignore
        name="Connected Textures (CTM)",
        description="Include connected-texture rules and sub-tiles in the exported scene package",
        default=True,
        options={"HIDDEN"},
    )

    def draw(self, context):
        from ...i18n import tr

        layout = self.layout
        box = layout.box()
        box.label(text=tr("Scene Export Options"), icon="SCENE_DATA")
        box.prop(self, "max_atlas_size", text=tr("Max Atlas Size"))

    @classmethod
    def poll(cls, context):
        if context is None:
            return False
        active = getattr(context, "active_object", None)
        if active is None:
            if hasattr(cls, "poll_message_set"):
                cls.poll_message_set("Select an MTK world mesh, scene container, or companion point cloud")
            return False
        cloud = find_voxel_cloud(active)
        if cloud is None:
            if hasattr(cls, "poll_message_set"):
                cls.poll_message_set("Active object has no companion Voxel Point Cloud")
            return False
        return True

    def execute(self, context):

        active = context.active_object
        cloud_obj = find_voxel_cloud(active)
        if cloud_obj is None:
            self.report({"ERROR"}, "No companion Voxel Point Cloud found on active object.")
            return {"CANCELLED"}

        from ...utils.world.regions import extract_world_point_cloud

        point_cloud = extract_world_point_cloud(active)
        if point_cloud is None or point_cloud.is_empty():
            self.report({"ERROR"}, "Companion Voxel Point Cloud is empty or unavailable.")
            return {"CANCELLED"}

        prefs = get_prefs(context)
        dyn_entities = _resolve_export_dynamic_entities(active, cloud_obj)
        dyn_slots = _resolve_export_dynamic_entity_slots(active, cloud_obj)
        # Frontend UI hides CTM option; scene export canonically includes CTM rules and sub-tiles.
        enable_ctm = True

        try:
            meta = export_scene_package(
                output_path=self.filepath,
                point_cloud=point_cloud,
                prefs=prefs,
                max_atlas_size=self.max_atlas_size,
                dynamic_entity_atlases=dyn_entities,
                dynamic_entity_slots=dyn_slots,
                enable_ctm=enable_ctm,
            )
            v_count = meta.get("voxel_count", 0)
            e_count = meta.get("unique_entities_count", 0)
            res = meta.get("atlas_resolution", [0, 0])
            self.report(
                {"INFO"},
                f"Exported MTK Scene '{Path(self.filepath).name}' ({v_count} voxels, {e_count} entities, mini-atlas {res[0]}x{res[1]}).",
            )
            return {"FINISHED"}
        except Exception as e:
            logger.exception("Failed exporting scene package: %s", e)
            self.report({"ERROR"}, f"Failed exporting scene package: {e}")
            return {"CANCELLED"}
