"""
Hierarchy, masking, and object relationship management for Voxel Point Clouds.
"""

from __future__ import annotations

import logging
from typing import Any, Iterable, List, Optional, Tuple

import bpy

from ...bridge.point_cloud import inject_voxel_point_cloud, storage_to_point_cloud
from ...bridge.point_cloud.constants import MASK_MODIFIER_NAME, VOXEL_VERTEX_GROUP

logger = logging.getLogger("MoziToolKit.Utils.PointCloud.Hierarchy")


def is_voxel_cloud_object(obj: Optional[Any]) -> bool:
    """Canonical SSOT predicate identifying a Voxel Point Cloud Mesh (Unified or Region)."""
    if obj is None or getattr(obj, "type", "") != "MESH":
        return False
    getter = getattr(obj, "get", None)
    if callable(getter):
        try:
            if getter("mtk_is_voxel_cloud") or getter("mtk:is_voxel_cloud"):
                return True
        except Exception:
            pass
    name = getattr(obj, "name", "")
    return name.endswith("_VoxelCloud") or "_Cloud_R_" in name


def setup_voxel_mask_modifier(
    obj: Any,
    group_name: str = VOXEL_VERTEX_GROUP,
    modifier_name: str = MASK_MODIFIER_NAME,
    initial_hidden: bool = True,
    threshold: float = 0.5,
    force_update: bool = False,
) -> Optional[Any]:
    """
    Sets up Blender's native Mask Modifier ('MASK') on a mesh object to control
    voxel point cloud visibility via vertex group weights and threshold.
    """
    if obj is None or getattr(obj, "type", "") != "MESH":
        return None

    mesh = obj.data
    v_count = len(getattr(mesh, "vertices", []))
    if v_count == 0:
        return None

    vg = obj.vertex_groups.get(group_name)
    mod = obj.modifiers.get(modifier_name)

    # Fast-path: If modifier and vertex group already exist and weights are valid,
    # avoid re-allocating weight ranges and re-evaluating the modifier stack.
    if not force_update and vg is not None and mod is not None and getattr(mod, "type", "") == "MASK":
        try:
            vg.weight(0)
            if v_count > 1:
                vg.weight(v_count - 1)
            return mod
        except Exception:
            pass

    # 1. Acquire or create dedicated vertex group
    if vg is None:
        vg = obj.vertex_groups.new(name=group_name)

    # 2. Assign weight 1.0 to all points using lightweight range (zero Python list heap allocation)
    vg.add(range(v_count), 1.0, "REPLACE")

    # 3. Acquire or create Mask Modifier
    if mod is None:
        mod = obj.modifiers.new(name=modifier_name, type="MASK")

    mod.vertex_group = group_name
    mod.invert_vertex_group = True if initial_hidden else False
    mod.threshold = threshold
    mod.show_viewport = True
    mod.show_render = False

    return mod


def set_voxel_mask_threshold(
    obj: Any,
    threshold: float,
    invert: Optional[bool] = None,
    modifier_name: str = MASK_MODIFIER_NAME,
) -> bool:
    """Sets the threshold (0.0 to 1.0) and optional invert state of the Mask modifier."""
    if obj is None:
        return False
    mod = obj.modifiers.get(modifier_name)
    if mod is None or mod.type != "MASK":
        return False
    mod.threshold = max(0.0, min(1.0, float(threshold)))
    if invert is not None:
        mod.invert_vertex_group = bool(invert)
    return True


def set_voxel_cloud_visibility(
    obj: Any,
    visible: bool,
    modifier_name: str = MASK_MODIFIER_NAME,
) -> bool:
    """
    Toggles visibility of the voxel point cloud.
    When hidden (visible=False), the Mask modifier inverts the 1.0 vertex group, hiding all points.
    When shown (visible=True), points are not masked and are fully visible for user editing.
    """
    if obj is None:
        return False
    # Ensure object itself is not hidden in viewport so the mask can be seen
    if hasattr(obj, "hide_set"):
        try:
            obj.hide_set(False)
        except Exception:
            pass
    if hasattr(obj, "hide_viewport"):
        obj.hide_viewport = False

    mod = obj.modifiers.get(modifier_name)
    if mod is None or mod.type != "MASK":
        return False
    mod.invert_vertex_group = not visible
    return True


def is_voxel_cloud_visible(
    obj: Any,
    modifier_name: str = MASK_MODIFIER_NAME,
) -> bool:
    """Checks whether the voxel cloud is currently visible in the viewport."""
    if obj is None:
        return False
    if hasattr(obj, "hide_get"):
        try:
            if obj.hide_get():
                return False
        except Exception:
            pass
    if getattr(obj, "hide_viewport", False):
        return False

    mod = obj.modifiers.get(modifier_name)
    if mod is None or mod.type != "MASK":
        return True
    return not mod.invert_vertex_group


def set_world_clouds_visibility(
    clouds: Iterable[Any],
    visible: bool,
    modifier_name: str = MASK_MODIFIER_NAME,
) -> int:
    """Batch-sets Mask modifier visibility across all clouds of a world (Unified or Region)."""
    updated = 0
    for c_obj in clouds:
        if set_voxel_cloud_visibility(c_obj, visible, modifier_name=modifier_name):
            updated += 1
    return updated


def are_world_clouds_visible(
    clouds: Iterable[Any],
    modifier_name: str = MASK_MODIFIER_NAME,
) -> bool:
    """Returns True if any cloud in `clouds` is currently visible in the viewport."""
    return any(is_voxel_cloud_visible(c, modifier_name=modifier_name) for c in clouds)


def count_world_cloud_voxels(clouds: Iterable[Any]) -> int:
    """Returns total voxel point count across all clouds of a world."""
    total = 0
    for c_obj in clouds:
        data = getattr(c_obj, "data", None)
        if data is not None and hasattr(data, "vertices"):
            total += len(data.vertices)
    return total


def resolve_world_point_clouds(
    target: Any,
) -> Tuple[Optional[Any], Optional[Any], Optional[Any], List[Any]]:
    """
    Canonical SSOT resolver for point cloud operations.
    Accepts a `bpy.types.Context` or any `bpy.types.Object` (Root Container,
    MESH_GROUP/CLOUD_GROUP sub-container, unified/region surface mesh, or
    unified/region voxel point cloud) and returns:

        `(root, primary_mesh, primary_cloud, all_clouds)`

    When `target` (or `context.active_object`) is a specific region mesh or region cloud,
    `primary_cloud` resolves to the matching `(rx, rz)` region cloud.
    """
    if target is None:
        return None, None, None, []

    from ..world.hierarchy import resolve_hierarchy
    from ..world.regions import get_region_coord

    ctx = resolve_hierarchy(target)
    all_clouds: List[Any] = list(ctx.point_clouds)
    if not all_clouds and ctx.point_cloud is not None:
        all_clouds = [ctx.point_cloud]

    active = (
        getattr(target, "active_object", None) or getattr(target, "object", None)
        if (hasattr(target, "active_object") or hasattr(target, "selected_objects"))
        else target
    )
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


def get_associated_voxel_cloud(mesh_or_obj: Any) -> Optional[Any]:
    """Resolves the associated Voxel Point Cloud object from any MTK object (Unified or Region)."""
    if mesh_or_obj is None:
        return None

    obj = mesh_or_obj if hasattr(mesh_or_obj, "type") else None
    if obj is None:
        return None

    if is_voxel_cloud_object(obj):
        return obj

    # Canonical hierarchy resolution (handles Root, sub-containers, region meshes, flat children)
    _, _, primary_cloud, _ = resolve_world_point_clouds(obj)
    if primary_cloud is not None:
        return primary_cloud

    # Standalone custom property or naming convention fallback
    cloud_name = obj.get("mtk_voxel_cloud") if hasattr(obj, "get") else None
    if cloud_name and cloud_name in bpy.data.objects:
        cand = bpy.data.objects[cloud_name]
        if cand and cand.type == "MESH":
            return cand

    conv_name = f"{obj.name}_VoxelCloud"
    if conv_name in bpy.data.objects:
        cand = bpy.data.objects[conv_name]
        if cand and cand.type == "MESH":
            return cand

    for child in getattr(obj, "children", []):
        if is_voxel_cloud_object(child):
            return child

    return None


def get_associated_parent_mesh(cloud_or_mesh: Any) -> Optional[Any]:
    """Resolves the associated surface world mesh object from a voxel point cloud (Unified or Region)."""
    if cloud_or_mesh is None:
        return None

    obj = cloud_or_mesh if hasattr(cloud_or_mesh, "type") else None
    if obj is None:
        return None

    if not is_voxel_cloud_object(obj):
        return obj

    # Canonical hierarchy resolution (handles Region mode CLOUD_GROUP -> MESH_GROUP matching by coord)
    from ..world.hierarchy import resolve_hierarchy
    from ..world.regions import get_region_coord

    ctx = resolve_hierarchy(obj)
    if ctx.child_meshes:
        cloud_coord = get_region_coord(obj)
        if cloud_coord is not None:
            for m in ctx.child_meshes:
                if get_region_coord(m) == cloud_coord:
                    return m
        return ctx.primary_mesh or ctx.child_meshes[0]

    if obj.parent and obj.parent.type == "MESH":
        return obj.parent

    world_name = obj.get("mtk_world_mesh") if hasattr(obj, "get") else None
    if world_name and world_name in bpy.data.objects:
        cand = bpy.data.objects[world_name]
        if cand and cand.type == "MESH":
            return cand

    return None


def ensure_voxel_child_cloud(
    parent_obj: Any,
    storage: Optional[Any] = None,
    cloud_data: Optional[Any] = None,
    origin_centered: bool = True,
    initial_hidden: bool = True,
    fast_mode: bool = True,
) -> Optional[Any]:
    """
    Ensures a persistent Voxel Point Cloud mesh object is built and synchronized
    directly under the given parent mesh object as a child.
    """
    if parent_obj is None or getattr(parent_obj, "type", "") not in ("MESH", "EMPTY"):
        return None

    if cloud_data is None:
        if storage is None:
            return None
        try:
            cloud_data = storage_to_point_cloud(storage, origin_centered=origin_centered)
        except Exception as e:
            logger.warning("Failed extracting voxel point cloud from storage: %s", e)
            return None

    if cloud_data is None:
        return None

    # 1. Acquire target collection from parent parent_obj
    target_coll = (
        parent_obj.users_collection[0]
        if getattr(parent_obj, "users_collection", None)
        else (bpy.context.scene.collection if hasattr(bpy.context, "scene") else None)
    )

    # 2. Acquire or create child point cloud object in parent's collection
    cloud_name = f"{parent_obj.name}_VoxelCloud"
    cloud_obj = bpy.data.objects.get(cloud_name)
    if cloud_obj is None or cloud_obj.type != "MESH":
        cloud_mesh = bpy.data.meshes.new(cloud_name)
        cloud_obj = bpy.data.objects.new(cloud_name, cloud_mesh)
        if target_coll is not None:
            target_coll.objects.link(cloud_obj)
        elif hasattr(bpy.context.scene, "collection"):
            bpy.context.scene.collection.objects.link(cloud_obj)
    else:
        # Ensure it is linked to target_coll
        if target_coll is not None and cloud_obj.name not in target_coll.objects:
            target_coll.objects.link(cloud_obj)

    # 3. Enforce strict hierarchy and 1:1 absolute local transform alignment
    if cloud_obj.parent != parent_obj:
        cloud_obj.parent = parent_obj
        if hasattr(cloud_obj, "matrix_parent_inverse"):
            cloud_obj.matrix_parent_inverse.identity()
    cloud_obj.location = (0.0, 0.0, 0.0)
    cloud_obj.rotation_euler = (0.0, 0.0, 0.0)
    cloud_obj.scale = (1.0, 1.0, 1.0)

    # 4. Bind bidirectional custom properties
    try:
        cloud_obj["mtk_is_voxel_cloud"] = True
        cloud_obj["mtk_world_mesh"] = parent_obj.name
        parent_obj["mtk_voxel_cloud"] = cloud_obj.name

        # Record bounds to lock origin alignment during future user carving & remeshing
        if hasattr(cloud_data, "bounds") and cloud_data.bounds is not None:
            cloud_obj["mtk_bounds"] = list(cloud_data.bounds)
    except (TypeError, AttributeError, KeyError):
        pass

    # 5. Inject points via bridge
    inject_voxel_point_cloud(
        cloud_obj,
        cloud_data,
        fast_mode=fast_mode,
    )

    # 6. Orchestrate Mask modifier in DCC hierarchy layer
    setup_voxel_mask_modifier(
        cloud_obj,
        initial_hidden=initial_hidden,
        force_update=True,
    )

    return cloud_obj
