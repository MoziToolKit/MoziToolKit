"""
MoziToolKit Unified Hierarchy and Context Resolution Subsystem (SSOT).

Authoritative single source of truth for identifying and resolving MTK object hierarchies:
  Root Container (Empty: SYNC | SAVE | SCENE)
  ├── Primary / Child Meshes (Surface Mesh)
  └── Companion Point Cloud (Voxel Storage Mesh)

Provides unified resolution regardless of whether the user selects:
- The Empty Root Container
- A Child Surface Mesh
- The Companion Voxel Point Cloud
- A Standalone MTK Mesh
"""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
from typing import Any, Iterable, List, Optional, Tuple

import bpy

from ..mesh.ownership import (
    ORIGIN_EXTERNAL,
    ORIGIN_POINT_CLOUD,
    ORIGIN_SAVE,
    ORIGIN_SCENE,
    ORIGIN_SYNC_SECTION,
    ORIGIN_SYNC_WORLD,
    ORIGIN_VOXEL,
    classify_origin,
    find_voxel_cloud,
    is_point_cloud,
)

from .regions import (
    PROP_ANCHOR_TARGET,
    is_anchor_helper,
    is_sub_container,
    iter_world_cloud_children,
    iter_world_mesh_children,
    resolve_root_from_object,
)

logger = logging.getLogger("MoziToolKit.World.Hierarchy")

KNOWN_CONTAINER_TYPES = frozenset({"SYNC", "SAVE", "SCENE"})


def _safe_get(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    try:
        getter = getattr(obj, "get", None)
        if callable(getter):
            return getter(key, default)
    except Exception:
        pass
    try:
        return getattr(obj, key, default)
    except Exception:
        return default


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return False


def is_mtk_container(obj: Optional[Any]) -> bool:
    """Return True if the object is an MTK root container (Empty)."""
    if obj is None:
        return False
    if getattr(obj, "type", "") != "EMPTY":
        return False
    if is_sub_container(obj) or is_anchor_helper(obj):
        return False

    name = getattr(obj, "name", "")
    if name.endswith(("_VoxelCloud", "_Mesh")):
        return False

    if _as_bool(_safe_get(obj, "mtk:is_container")):
        return True

    c_type = _safe_get(obj, "mtk:container_type")
    if isinstance(c_type, str) and c_type.strip().upper() in KNOWN_CONTAINER_TYPES:
        return True

    if _as_bool(_safe_get(obj, "mtk:is_yefira_world")):
        return True
    if _as_bool(_safe_get(obj, "mtk:is_scene_container")):
        return True
    if _as_bool(_safe_get(obj, "mtk:is_save_world")):
        return True
    if _safe_get(obj, "mozi_save_uuid") or _safe_get(obj, "mozi_scene_uuid"):
        return True

    if name.startswith(("Yefira_World", "Save_", "[Scene]")):
        return True

    # Check if any child is an MTK mesh
    for child in getattr(obj, "children", []):
        if is_point_cloud(child) or classify_origin(child) != ORIGIN_EXTERNAL:
            return True

    return False


def get_container_type(obj: Optional[Any]) -> Optional[str]:
    """Return the container type ('SYNC', 'SAVE', 'SCENE') or None."""
    if obj is None:
        return None
    name = getattr(obj, "name", "")
    if name.endswith(("_VoxelCloud", "_Mesh")):
        return None
    raw_type = _safe_get(obj, "mtk:container_type")
    if isinstance(raw_type, str):
        c_type = raw_type.strip().upper()
        if c_type in KNOWN_CONTAINER_TYPES:
            return c_type

    if _as_bool(_safe_get(obj, "mtk:is_yefira_world")):
        return "SYNC"
    if _as_bool(_safe_get(obj, "mtk:is_scene_container")):
        return "SCENE"
    if _as_bool(_safe_get(obj, "mtk:is_save_world")) or _safe_get(obj, "mozi_save_uuid"):
        return "SAVE"

    if name.startswith("Yefira_World"):
        return "SYNC"
    if name.startswith("Save_"):
        return "SAVE"
    if name.startswith("[Scene]"):
        return "SCENE"

    return None


def resolve_root_container(obj: Optional[Any]) -> Optional[bpy.types.Object]:
    """
    Canonical SSOT upward resolver: climbs from any MTK object (Root Container,
    MESH_GROUP / CLOUD_GROUP sub-container, unified/region surface mesh, or
    unified/region voxel point cloud) to its owning MTK Root Container Empty.

    Returns `None` if `obj` does not belong to an MTK container hierarchy.
    """
    if obj is None:
        return None
    cur = obj
    seen: set[int] = set()
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if getattr(cur, "type", "") == "EMPTY":
            if is_sub_container(cur) or is_anchor_helper(cur):
                parent = getattr(cur, "parent", None)
                if parent is None and is_anchor_helper(cur):
                    target_name = _safe_get(cur, PROP_ANCHOR_TARGET)
                    if isinstance(target_name, str) and target_name and hasattr(bpy, "data"):
                        parent = bpy.data.objects.get(target_name)
                cur = parent
                continue
            if is_mtk_container(cur):
                return cur
        cur = getattr(cur, "parent", None)
    return None


@dataclass
class HierarchyContext:
    """Canonical representation of an active MoziToolKit hierarchy."""

    root: Optional[bpy.types.Object] = None
    primary_mesh: Optional[bpy.types.Object] = None
    child_meshes: List[bpy.types.Object] = field(default_factory=list)
    point_cloud: Optional[bpy.types.Object] = None
    point_clouds: List[bpy.types.Object] = field(default_factory=list)
    container_type: Optional[str] = None
    origin: str = ORIGIN_EXTERNAL
    is_container: bool = False
    is_sub_container: bool = False
    is_anchor_helper: bool = False
    is_mtk: bool = False

    @property
    def has_voxel_data(self) -> bool:
        """True if either a point cloud or in-memory session is active."""
        return bool(self.point_cloud is not None or self.point_clouds or self.container_type == "SYNC")


def resolve_hierarchy(target: Optional[Any]) -> HierarchyContext:
    """
    Resolve the unified HierarchyContext for a given Context, Object, or selection.

    This is the Single Source of Truth across all MoziToolKit UI panels,
    context menus, and operators.
    """
    if target is None:
        return HierarchyContext()

    # 1. Context extraction
    if hasattr(target, "active_object") or hasattr(target, "selected_objects"):
        obj = getattr(target, "active_object", None)
        if obj is None:
            obj = getattr(target, "object", None)
        if obj is None:
            sel = getattr(target, "selected_objects", [])
            obj = sel[0] if sel else None
    else:
        obj = target

    if obj is None:
        return HierarchyContext()

    obj_type = getattr(obj, "type", "")
    was_sub_container = obj_type == "EMPTY" and is_sub_container(obj)
    was_anchor_helper = obj_type == "EMPTY" and is_anchor_helper(obj)

    # 2. Case A: Active object is an Empty Root Container, sub-container, or Anchor Helper Empty
    if was_sub_container or was_anchor_helper:
        resolved_root = resolve_root_container(obj)
        if resolved_root is not None and resolved_root is not obj:
            obj = resolved_root
            obj_type = getattr(obj, "type", "")

    if obj_type == "EMPTY" and is_mtk_container(obj):
        c_type = get_container_type(obj)
        root = obj
        child_meshes: List[bpy.types.Object] = iter_world_mesh_children(root)
        clouds = iter_world_cloud_children(root)
        point_cloud: Optional[bpy.types.Object] = clouds[0] if clouds else None

        # Fallback sibling lookups if children are temporarily unparented
        if not child_meshes and hasattr(bpy, "data") and hasattr(bpy.data, "objects"):
            for cand_name in (f"{root.name}_Mesh", f"{root.name} Mesh", root.name):
                cand = bpy.data.objects.get(cand_name)
                if cand and getattr(cand, "type", "") == "MESH" and not is_point_cloud(cand):
                    child_meshes.append(cand)
                    break

        if point_cloud is None:
            point_cloud = find_voxel_cloud(root)
            if point_cloud is not None:
                clouds = [point_cloud]

        primary_mesh = child_meshes[0] if child_meshes else None
        origin = classify_origin(root)
        if origin == ORIGIN_EXTERNAL and primary_mesh is not None:
            origin = classify_origin(primary_mesh)
        if origin == ORIGIN_EXTERNAL and c_type:
            origin = (
                ORIGIN_SYNC_WORLD if c_type == "SYNC"
                else (ORIGIN_SAVE if c_type == "SAVE" else ORIGIN_SCENE)
            )

        return HierarchyContext(
            root=root,
            primary_mesh=primary_mesh,
            child_meshes=child_meshes,
            point_cloud=point_cloud,
            point_clouds=clouds,
            container_type=c_type,
            origin=origin,
            is_container=not was_sub_container and not was_anchor_helper,
            is_sub_container=was_sub_container,
            is_anchor_helper=was_anchor_helper,
            is_mtk=True,
        )

    # 3. Case B: Active object is a Companion Voxel Point Cloud
    if is_point_cloud(obj):
        point_cloud = obj
        root = resolve_root_container(obj)

        primary_mesh = None
        child_meshes: List[bpy.types.Object] = []
        clouds: List[bpy.types.Object] = []

        if root is not None:
            child_meshes = iter_world_mesh_children(root)
            clouds = iter_world_cloud_children(root)
            if point_cloud not in clouds:
                clouds.append(point_cloud)
            if child_meshes:
                primary_mesh = child_meshes[0]
        else:
            clouds = [point_cloud]
            w_name = _safe_get(obj, "mtk_world_mesh")
            if w_name and hasattr(bpy, "data") and hasattr(bpy.data, "objects"):
                primary_mesh = bpy.data.objects.get(w_name)
            if primary_mesh is None and obj.name.endswith("_VoxelCloud"):
                base = obj.name[:-11]
                for cand_name in (f"{base}_Mesh", base):
                    cand = bpy.data.objects.get(cand_name)
                    if cand and getattr(cand, "type", "") == "MESH":
                        primary_mesh = cand
                        break
            if primary_mesh:
                child_meshes = [primary_mesh]

        c_type = get_container_type(root) if root else None
        origin = ORIGIN_POINT_CLOUD

        return HierarchyContext(
            root=root,
            primary_mesh=primary_mesh,
            child_meshes=child_meshes,
            point_cloud=point_cloud,
            point_clouds=clouds,
            container_type=c_type,
            origin=origin,
            is_container=False,
            is_sub_container=False,
            is_mtk=True,
        )

    # 4. Case C: Active object is a Surface Mesh
    if obj_type == "MESH":
        root = resolve_root_container(obj)

        child_meshes: List[bpy.types.Object] = []
        clouds: List[bpy.types.Object] = []
        point_cloud = None

        if root is not None:
            child_meshes = iter_world_mesh_children(root)
            clouds = iter_world_cloud_children(root)
            if clouds:
                point_cloud = clouds[0]
            else:
                point_cloud = find_voxel_cloud(obj) or find_voxel_cloud(root)
                if point_cloud is not None:
                    clouds = [point_cloud]
        else:
            child_meshes = [obj]
            point_cloud = find_voxel_cloud(obj)
            if point_cloud is not None:
                clouds = [point_cloud]

        primary_mesh = obj
        c_type = get_container_type(root) if root else None
        origin = classify_origin(obj)
        if origin == ORIGIN_EXTERNAL and c_type:
            origin = (
                ORIGIN_SYNC_WORLD if c_type == "SYNC"
                else (ORIGIN_SAVE if c_type == "SAVE" else ORIGIN_SCENE)
            )

        is_mtk = (
            origin != ORIGIN_EXTERNAL
            or root is not None
            or point_cloud is not None
            or _safe_get(obj, "mtk:biome_preset") is not None
            or _safe_get(obj, "mtk:provenance_schema_version") is not None
        )

        return HierarchyContext(
            root=root,
            primary_mesh=primary_mesh,
            child_meshes=child_meshes,
            point_cloud=point_cloud,
            point_clouds=clouds,
            container_type=c_type,
            origin=origin,
            is_container=False,
            is_sub_container=False,
            is_mtk=is_mtk,
        )

    # 5. Fallback for other objects (Curves, Cameras, unassociated Empties)
    return HierarchyContext(
        root=None,
        primary_mesh=None,
        child_meshes=[],
        point_cloud=None,
        container_type=None,
        origin=ORIGIN_EXTERNAL,
        is_container=False,
        is_mtk=False,
    )


def resolve_target_meshes(targets: Iterable[Any]) -> List[bpy.types.Object]:
    """
    Given a list or collection of selected objects, resolves and expands any MTK
    containers to their underlying surface meshes, deduplicating the result.
    """
    seen = set()
    result: List[bpy.types.Object] = []

    for obj in targets:
        if obj is None:
            continue
        ctx = resolve_hierarchy(obj)
        if ctx.child_meshes:
            for m in ctx.child_meshes:
                if m and m.name not in seen:
                    seen.add(m.name)
                    result.append(m)
        elif getattr(obj, "type", "") == "MESH" and not is_point_cloud(obj):
            if obj.name not in seen:
                seen.add(obj.name)
                result.append(obj)

    return result
