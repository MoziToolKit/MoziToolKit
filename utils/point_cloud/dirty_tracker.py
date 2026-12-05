"""
Zero-Compute Dirty Tracking for Region Voxel Point Clouds.

Listens to Blender's native C++ `depsgraph_update_post` handler (`is_updated_geometry`)
so Edit Mode edits, Sculpting, Modifier Apply, Python edits, and Ctrl+Z undo on any
region VoxelPointCloud automatically stamp `mtk:cloud_dirty = True` in < 0.05ms with
zero Python vertex math.
"""

from __future__ import annotations

from contextlib import contextmanager
import logging
from typing import Any, Iterator, List, Optional, Tuple

import bpy

logger = logging.getLogger("MoziToolKit.PointCloud.DirtyTracker")

PROP_CLOUD_DIRTY = "mtk:cloud_dirty"

_SUPPRESS_DEPTH = 0


@contextmanager
def suppress_cloud_dirty_tracking() -> Iterator[None]:
    """Re-entrant guard preventing internal plugin cloud injections from marking clouds dirty."""
    global _SUPPRESS_DEPTH
    _SUPPRESS_DEPTH += 1
    try:
        yield
    finally:
        _SUPPRESS_DEPTH = max(0, _SUPPRESS_DEPTH - 1)


def _is_cloud_mesh_datablock(id_data: Any) -> bool:
    if id_data is None or not isinstance(id_data, bpy.types.Mesh):
        return False
    try:
        return bool(id_data.get("mtk_is_voxel_cloud") or id_data.get("mtk:is_voxel_cloud"))
    except Exception:
        return False


def mark_cloud_dirty(cloud_obj: Any) -> None:
    """Marks a VoxelPointCloud object (and its Mesh datablock) as dirty."""
    if cloud_obj is None:
        return
    data = getattr(cloud_obj, "data", None)
    if data is not None and hasattr(data, "__setitem__"):
        try:
            data[PROP_CLOUD_DIRTY] = True
        except Exception:
            pass


def mark_cloud_clean(cloud_obj: Any) -> None:
    """Clears the dirty flag on a VoxelPointCloud object (and its Mesh datablock)."""
    if cloud_obj is None:
        return
    data = getattr(cloud_obj, "data", None)
    if data is not None and hasattr(data, "__setitem__"):
        try:
            data[PROP_CLOUD_DIRTY] = False
        except Exception:
            pass


def is_cloud_dirty(cloud_obj: Any) -> bool:
    """Returns True if the VoxelPointCloud has been modified since the last rebuild."""
    if cloud_obj is None:
        return False
    data = getattr(cloud_obj, "data", None)
    if data is not None and hasattr(data, "get"):
        try:
            if data.get(PROP_CLOUD_DIRTY):
                return True
        except Exception:
            pass
    return False


def collect_dirty_region_clouds(
    root: Any,
    context: Optional[Any] = None,
) -> List[Tuple[Tuple[int, int], Any]]:
    """
    Returns `((rx, rz), cloud_obj)` for every region VoxelPointCloud under `root` whose
    geometry was edited since the last rebuild.

    If the user is currently in Edit Mode on a cloud object, flushes `update_from_editmode()`
    first and includes it as dirty.
    """
    from ..world.regions import get_region_coord, iter_world_cloud_children

    edit_obj = getattr(context, "edit_object", None) if context is not None else None
    if edit_obj is not None and hasattr(edit_obj, "update_from_editmode"):
        try:
            edit_obj.update_from_editmode()
            mark_cloud_dirty(edit_obj)
        except Exception:
            pass

    dirty: List[Tuple[Tuple[int, int], Any]] = []
    for c_obj in iter_world_cloud_children(root):
        coord = get_region_coord(c_obj)
        if coord is None:
            continue
        if c_obj == edit_obj or is_cloud_dirty(c_obj):
            dirty.append((coord, c_obj))
    return dirty


@bpy.app.handlers.persistent
def _on_depsgraph_update(scene: Any, depsgraph: Any = None) -> None:
    if _SUPPRESS_DEPTH > 0 or depsgraph is None:
        return
    updates = getattr(depsgraph, "updates", None)
    if not updates:
        return
    for update in updates:
        if not getattr(update, "is_updated_geometry", False):
            continue
        id_data = getattr(update, "id", None)
        if _is_cloud_mesh_datablock(id_data):
            try:
                id_data[PROP_CLOUD_DIRTY] = True
            except Exception:
                pass


def register_dirty_tracker() -> None:
    """Registers the persistent `depsgraph_update_post` handler (idempotent)."""
    try:
        handlers = bpy.app.handlers.depsgraph_update_post
        if _on_depsgraph_update not in handlers:
            handlers.append(_on_depsgraph_update)
    except Exception as exc:
        logger.debug("Failed registering cloud dirty tracker: %s", exc)


def unregister_dirty_tracker() -> None:
    """Unregisters the `depsgraph_update_post` handler."""
    try:
        handlers = bpy.app.handlers.depsgraph_update_post
        if _on_depsgraph_update in handlers:
            handlers.remove(_on_depsgraph_update)
    except Exception as exc:
        logger.debug("Failed unregistering cloud dirty tracker: %s", exc)


__all__ = [
    "PROP_CLOUD_DIRTY",
    "suppress_cloud_dirty_tracking",
    "mark_cloud_dirty",
    "mark_cloud_clean",
    "is_cloud_dirty",
    "collect_dirty_region_clouds",
    "register_dirty_tracker",
    "unregister_dirty_tracker",
]
