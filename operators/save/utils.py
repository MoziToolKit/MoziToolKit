"""
Hierarchy and container helper utilities for Minecraft Save containers.

Delegates all upward/downward hierarchy resolution to the canonical SSOT in
`utils.world.hierarchy` so both Unified and Region-chunked multi-layer containers
(`Root -> Meshes/VoxelClouds -> Mesh_R_x_z / Cloud_R_x_z`) resolve identically.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from ...utils.world.hierarchy import (
    get_container_type,
    is_mtk_container,
    resolve_hierarchy,
)

logger = logging.getLogger("MoziToolKit.Operators.Save.Utils")


def is_save_root_container(obj: Optional[Any]) -> bool:
    """Checks whether an object is a root Empty container for an imported Minecraft save."""
    if not obj or not is_mtk_container(obj):
        return False
    return get_container_type(obj) == "SAVE"


def is_save_child_object(obj: Optional[Any]) -> bool:
    """Checks whether an object is any descendant (sub-container, mesh, or cloud) of a Save container."""
    if not obj or is_save_root_container(obj):
        return False
    ctx = resolve_hierarchy(obj)
    if ctx.root is not None and ctx.container_type == "SAVE":
        return True
    if getattr(obj, "type", "") != "EMPTY" and hasattr(obj, "get"):
        if obj.get("mtk:is_save_mesh") or obj.get("mozi_save_uuid"):
            return True
    return False


def resolve_save_container(
    obj: Optional[Any],
) -> Tuple[Optional[Any], Optional[Any], Optional[Any]]:
    """
    Resolves `(root_container, mesh_child, cloud_child)` for any object
    belonging to a Minecraft Save container hierarchy (Unified or Region-chunked).
    """
    if not obj:
        return None, None, None

    ctx = resolve_hierarchy(obj)
    if ctx.root is not None and ctx.container_type == "SAVE":
        return ctx.root, ctx.primary_mesh, ctx.point_cloud

    # Standalone save mesh without an enclosing root container
    if getattr(obj, "type", "") == "MESH" and hasattr(obj, "get") and obj.get("mozi_save_uuid"):
        return None, obj, ctx.point_cloud

    return None, None, None


def find_save_container_by_uuid(save_uuid: Optional[str]) -> Optional[Any]:
    """Finds a Blender root Save container Empty by its immutable `save_uuid` (resilient to renames)."""
    if not save_uuid:
        return None
    try:
        import bpy

        for obj in bpy.data.objects:
            if not is_save_root_container(obj):
                continue
            uid = str(obj.get("mozi_save_uuid") or obj.get("mtk:container_id") or "")
            if uid == save_uuid:
                return obj
    except Exception as exc:
        logger.debug("Failed locating save container %s: %s", save_uuid, exc)
    return None


def collect_world_save_targets(world_dir: Path) -> list[Dict[str, Any]]:
    """Collects all Blender root Save containers linked to `world_dir` as `TargetContainer` dicts."""
    targets: list[Dict[str, Any]] = []
    try:
        import bpy

        from ...bridge.config_validation import sanitize_dimension, sanitize_int_vec3_property
        from ...bridge.meshing_options import parse_region_chunks, resolve_meshing_options
        from ...utils.system.dependencies import get_prefs
        from ...utils.system.save_registry import get_save_registry
        from .properties import get_save_properties

        resolved_world = Path(world_dir).resolve()
        registry = get_save_registry()
        prefs = get_prefs(getattr(bpy, "context", None))

        for obj in bpy.data.objects:
            if not is_save_root_container(obj):
                continue
            save_uuid = str(obj.get("mozi_save_uuid") or obj.get("mtk:container_id") or "")
            if not save_uuid:
                continue
            reg_dir = registry.get_world_dir(save_uuid)
            if reg_dir is None:
                continue
            try:
                if Path(reg_dir).resolve() != resolved_world:
                    continue
            except OSError:
                continue

            props = get_save_properties(obj)
            if props is not None:
                dim = sanitize_dimension(props.dimension, name="dimension")
                min_b = sanitize_int_vec3_property("min_coord", props.min_coord, (-64, -64, -64))
                max_b = sanitize_int_vec3_property("max_coord", props.max_coord, (64, 320, 64))
            else:
                dim = sanitize_dimension(obj.get("mtk_dimension", "overworld"), name="mtk_dimension")
                min_b = sanitize_int_vec3_property(
                    "mtk_min_coord", obj.get("mtk_min_coord", (-64, -64, -64)), (-64, -64, -64)
                )
                max_b = sanitize_int_vec3_property(
                    "mtk_max_coord", obj.get("mtk_max_coord", (64, 320, 64)), (64, 320, 64)
                )

            meshing_props = getattr(obj, "mozi_meshing", None)
            if meshing_props is not None and not getattr(meshing_props, "is_initialized", False):
                meshing_props = None
            resolved_opts = resolve_meshing_options(props=meshing_props, obj=obj, prefs=prefs)
            selector_opts = dict(resolved_opts)
            selector_opts["region_chunks"] = parse_region_chunks(
                resolved_opts.get("region_chunks", "4"), default=4
            )

            targets.append(
                {
                    "id": save_uuid,
                    "name": str(obj.name),
                    "dimension": dim,
                    "min": [int(min_b[0]), int(min_b[1]), int(min_b[2])],
                    "max": [int(max_b[0]), int(max_b[1]), int(max_b[2])],
                    "meshing_options": selector_opts,
                }
            )
    except Exception as exc:
        logger.debug("Failed collecting world save targets for %s: %s", world_dir, exc)

    targets.sort(key=lambda item: (item["name"].lower(), item["id"]))
    return targets


def build_save_selector_apply_handler(
    *,
    world_dir: Path,
    import_opts: Optional[Dict[str, Any]] = None,
) -> Callable[
    [
        Optional[str],
        str,
        Tuple[int, int, int],
        Tuple[int, int, int],
        Dict[str, Any],
        bool,
    ],
    str,
]:
    """Builds the unified `on_apply` callback shared by `import_minecraft_save` and `open_save_selector`.

    - When `target_id` is `None` ("+ New Container"): imports a new save container for `world_dir`
      using the per-selection meshing options sent by the 3D Selector.
    - When `target_id` is a `save_uuid`: updates that container's bounds, dimension, and
      per-container meshing options in-place (resilient to Blender object renames) and triggers
      `mozi.refresh_save_mesh`.
    """
    resolved_dir = Path(world_dir).resolve()
    fallback_opts = dict(import_opts or {})

    def _on_apply(
        target_id: Optional[str],
        sel_dim: str,
        sel_min: Tuple[int, int, int],
        sel_max: Tuple[int, int, int],
        meshing_opts: Dict[str, Any],
        _close_after: bool,
    ) -> str:
        import bpy

        from ...bridge.meshing_options import (
            resolve_meshing_options,
            write_meshing_options_to_object,
        )
        from ...utils.system.dependencies import get_prefs
        from ..mesh.meshing_props import sync_object_meshing_props
        from .properties import get_save_properties, sync_save_properties_to_custom_props

        prefs = get_prefs(getattr(bpy, "context", None))
        merged_explicit = dict(fallback_opts)
        if meshing_opts:
            merged_explicit.update(meshing_opts)
        resolved_opts = resolve_meshing_options(explicit=merged_explicit, prefs=prefs, log=logger)

        if target_id:
            existing_obj = find_save_container_by_uuid(target_id)
            if existing_obj is not None:
                c_props = get_save_properties(existing_obj)
                if c_props is not None:
                    c_props.dimension = sel_dim
                    c_props.min_coord = sel_min
                    c_props.max_coord = sel_max
                    c_props.is_dirty = True
                    sync_save_properties_to_custom_props(c_props, existing_obj, None)
                else:
                    existing_obj["mtk_dimension"] = sel_dim
                    existing_obj["mtk_min_coord"] = list(sel_min)
                    existing_obj["mtk_max_coord"] = list(sel_max)
                write_meshing_options_to_object(existing_obj, resolved_opts, log=logger)
                sync_object_meshing_props(existing_obj, resolved_opts, clear_dirty=True)
                if bpy.context.view_layer is not None:
                    bpy.context.view_layer.objects.active = existing_obj
                try:
                    bpy.ops.mozi.refresh_save_mesh("EXEC_DEFAULT", run_async=True)
                except Exception as exc:
                    logger.exception("Failed refreshing save mesh from 3D Selector")
                    return f"Refresh failed: {exc}"
                return f"Updating '{existing_obj.name}' ({sel_dim})"

        bpy.ops.mozi.import_minecraft_save(
            "EXEC_DEFAULT",
            directory=str(resolved_dir),
            use_selector_ui=False,
            use_yefira_selection=False,
            dimension=sel_dim,
            min_coord=sel_min,
            max_coord=sel_max,
            run_async=True,
            **resolved_opts,
        )
        return f"Importing ({sel_dim})"

    return _on_apply
