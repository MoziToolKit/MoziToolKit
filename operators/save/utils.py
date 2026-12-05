"""
Hierarchy and container helper utilities for Minecraft Save containers.

Delegates all upward/downward hierarchy resolution to the canonical SSOT in
`utils.world.hierarchy` so both Unified and Region-chunked multi-layer containers
(`Root -> Meshes/VoxelClouds -> Mesh_R_x_z / Cloud_R_x_z`) resolve identically.
"""

from __future__ import annotations

from typing import Any, Optional, Tuple

from ...utils.world.hierarchy import (
    get_container_type,
    is_mtk_container,
    resolve_hierarchy,
)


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
