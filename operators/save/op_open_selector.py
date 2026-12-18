"""
MoziToolKit Operator: Open 3D Save Selector for an existing Minecraft Save container.

Launches `mtk-selector` pre-populated with the container's linked world folder,
dimension, and 3D bounds, syncing active Blender theme colors. When the user clicks
Apply or Apply & Close, updates the container's bounds and refreshes its mesh in-place.
"""

from __future__ import annotations

import logging

import bpy

from ...bridge.assets import get_active_cache_package_path
from ...bridge.config_validation import sanitize_dimension, sanitize_int_vec3_property
from ...bridge.selector import launch_3d_selector
from ...utils.assets import (
    can_execute_asset_pipeline,
    check_asset_cache_status,
    ensure_pipeline_assets_ready_sync,
    is_cache_read_blocked,
)
from ...utils.system.dependencies import get_prefs
from ...utils.system.save_registry import get_save_registry
from .properties import get_save_properties
from .utils import (
    build_save_selector_apply_handler,
    collect_world_save_targets,
    resolve_save_container,
)

logger = logging.getLogger("MoziToolKit.Operators.Save.Selector")


class MOZI_OT_open_save_selector(bpy.types.Operator):
    """Open the native 3D Save Selector UI to visually adjust this save container's selection bounds"""

    bl_idname = "mozi.open_save_selector"
    bl_label = "Open 3D Selector"
    bl_description = "Launch the 3D Save Selector window to visually adjust dimension and selection bounds"
    bl_options = {"REGISTER"}

    @classmethod
    def poll(cls, context):
        if not context:
            return False
        active = getattr(context, "active_object", None)
        root, mesh, _ = resolve_save_container(active)
        target = root or mesh
        if not target or not hasattr(target, "get"):
            return False
        save_uuid = str(target.get("mozi_save_uuid") or target.get("mtk:container_id") or "")
        if not save_uuid:
            return False
        if not get_save_registry().is_path_valid(save_uuid):
            if hasattr(cls, "poll_message_set"):
                cls.poll_message_set("Link the local Minecraft save folder first.")
            return False
        prefs = get_prefs(context)
        can_run, reason = can_execute_asset_pipeline(prefs)
        if not can_run:
            if hasattr(cls, "poll_message_set"):
                cls.poll_message_set(reason)
            return False
        blocked, lock_reason = is_cache_read_blocked(prefs)
        if blocked:
            if hasattr(cls, "poll_message_set"):
                cls.poll_message_set(lock_reason)
            return False
        return True

    def execute(self, context):
        active = getattr(context, "active_object", None)
        root, mesh, _ = resolve_save_container(active)
        target = root or mesh
        if not target or not hasattr(target, "get"):
            self.report({"WARNING"}, "No valid Minecraft Save container selected.")
            return {"CANCELLED"}

        save_uuid = str(target.get("mozi_save_uuid") or target.get("mtk:container_id") or "")
        world_dir = get_save_registry().get_world_dir(save_uuid)
        if not world_dir or not world_dir.exists():
            self.report({"WARNING"}, "Local save folder not found; please relink the save folder.")
            return {"CANCELLED"}

        prefs = get_prefs(context)
        status = check_asset_cache_status(prefs)
        if status in ("NO_PACKS", "NO_VANILLA"):
            self.report({"WARNING"}, "Configure a Vanilla Client JAR in Preferences first.")
            return {"CANCELLED"}
        if status in ("MISSING", "STALE"):
            ok, _ = ensure_pipeline_assets_ready_sync(prefs)
            if not ok:
                self.report({"ERROR"}, "Failed to precompile assets before launching 3D Selector.")
                return {"CANCELLED"}

        cache_path = get_active_cache_package_path(prefs)
        props = get_save_properties(target)
        if props:
            dim = sanitize_dimension(props.dimension, name="dimension")
            min_b = sanitize_int_vec3_property("min_coord", props.min_coord, (-64, -64, -64))
            max_b = sanitize_int_vec3_property("max_coord", props.max_coord, (64, 320, 64))
        else:
            dim = sanitize_dimension(target.get("mtk_dimension", "overworld"), name="mtk_dimension")
            min_b = sanitize_int_vec3_property("mtk_min_coord", target.get("mtk_min_coord", (-64, -64, -64)), (-64, -64, -64))
            max_b = sanitize_int_vec3_property("mtk_max_coord", target.get("mtk_max_coord", (64, 320, 64)), (64, 320, 64))

        world_name = str(target.get("mtk_world_name", world_dir.name))
        inherited_opts = {}
        if props is not None:
            inherited_opts = {
                "enable_ao": bool(props.enable_ao),
                "mesh_fluids": bool(props.mesh_fluids),
                "weld_mode": str(props.weld_mode),
                "origin_centered": bool(props.origin_centered),
                "enable_ctm": bool(props.enable_ctm),
                "enable_animated_textures": bool(props.enable_animated_textures),
                "smooth_biome_blend": bool(getattr(props, "smooth_biome_blend", True)),
                "enable_greedy_meshing": bool(getattr(props, "enable_greedy_meshing", True)),
                "region_chunks": str(getattr(props, "region_chunks", "4")),
            }

        on_apply = build_save_selector_apply_handler(
            world_dir=world_dir,
            import_opts=inherited_opts,
        )

        try:
            launch_3d_selector(
                world_dir=world_dir,
                cache_path=cache_path,
                dimension=dim,
                initial_selection=(min_b, max_b),
                window_title=f"MTK 3D Selector — {world_name}",
                active_target_id=save_uuid,
                on_apply=on_apply,
                targets_provider=lambda: collect_world_save_targets(world_dir),
                context=context,
            )
        except FileNotFoundError as exc:
            self.report({"WARNING"}, str(exc))
            return {"CANCELLED"}
        except Exception as exc:
            logger.exception("Failed launching 3D Selector")
            self.report({"ERROR"}, f"Failed launching 3D Selector: {exc}")
            return {"CANCELLED"}

        self.report({"INFO"}, f"Opened 3D Selector for '{world_name}'")
        return {"FINISHED"}


OPERATOR_CLASSES = (
    MOZI_OT_open_save_selector,
)
