"""
Region-Partitioned World Hierarchy & Dual Sub-Container Management (SSOT).

Supports two clean, mutually-exclusive scene layouts under a Root Container Empty:
- Unified mode (`region_chunks == 0`):
    Root Empty
    ├── {Root}_Mesh
    └── {Root}_VoxelCloud
- Region mode (`region_chunks >= 1`):
    Root Empty
    ├── {Root}_Meshes       (Empty, mtk:role="MESH_GROUP")
    │   ├── {Root}_Mesh_R_0_0   (mtk:region_coord=[0, 0])
    │   └── ...
    └── {Root}_VoxelClouds  (Empty, mtk:role="CLOUD_GROUP")
        ├── {Root}_Cloud_R_0_0  (mtk:region_coord=[0, 0], mtk_is_voxel_cloud=True)
        └── ...
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import bpy

from ...bridge.mesh import inject_mesh_data
from ...bridge.point_cloud import extract_voxel_point_cloud, inject_voxel_point_cloud
from ...bridge.world import resolve_dynamic_entity_atlases
from ..materials.builder.world_binding import ensure_world_materials
from ..mesh.ownership import stamp_geometry_origin
from ..point_cloud.dirty_tracker import (
    mark_cloud_clean,
    suppress_cloud_dirty_tracking,
)
from ..point_cloud.hierarchy import (
    is_voxel_cloud_object,
    setup_voxel_mask_modifier,
)

logger = logging.getLogger("MoziToolKit.World.Regions")

PROP_ROLE = "mtk:role"
PROP_REGION_COORD = "mtk:region_coord"
ROLE_MESH_GROUP = "MESH_GROUP"
ROLE_CLOUD_GROUP = "CLOUD_GROUP"


def _safe_get(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    try:
        getter = getattr(obj, "get", None)
        if callable(getter):
            return getter(key, default)
    except Exception:
        pass
    return default


def _safe_set(obj: Any, key: str, val: Any) -> None:
    if obj is None:
        return
    try:
        obj[key] = val
    except Exception:
        pass


def is_sub_container(obj: Optional[Any]) -> bool:
    """Returns True if `obj` is a MESH_GROUP or CLOUD_GROUP Empty sub-container."""
    if obj is None or getattr(obj, "type", "") != "EMPTY":
        return False
    return _safe_get(obj, PROP_ROLE) in (ROLE_MESH_GROUP, ROLE_CLOUD_GROUP)


def resolve_root_from_object(obj: Optional[Any]) -> Optional[Any]:
    """Walks up from any child mesh, point cloud, or MESH_GROUP/CLOUD_GROUP sub-container
    to the owning Root Container Empty.

    Returns the Root Container Empty if found, or `obj` itself when `obj` is already a
    non-sub-container Empty; returns `None` if no enclosing Empty container exists.
    """
    cur = obj
    seen: Set[int] = set()
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if getattr(cur, "type", "") == "EMPTY":
            if is_sub_container(cur):
                cur = getattr(cur, "parent", None)
                continue
            return cur
        cur = getattr(cur, "parent", None)
    return None


_is_cloud_object = is_voxel_cloud_object


def find_group_empty(root: Optional[Any], role: str) -> Optional[Any]:
    """Finds the MESH_GROUP or CLOUD_GROUP child Empty under `root`, if present."""
    if root is None:
        return None
    for child in getattr(root, "children", []):
        if getattr(child, "type", "") == "EMPTY" and _safe_get(child, PROP_ROLE) == role:
            return child
    return None


def iter_world_mesh_children(root: Optional[Any]) -> List[Any]:
    """Returns all surface Mesh objects owned by `root` (both Unified and Region modes)."""
    if root is None:
        return []
    result: List[Any] = []
    mesh_group = find_group_empty(root, ROLE_MESH_GROUP)
    if mesh_group is not None:
        for ch in getattr(mesh_group, "children", []):
            if getattr(ch, "type", "") == "MESH" and not _is_cloud_object(ch):
                result.append(ch)
    for ch in getattr(root, "children", []):
        if getattr(ch, "type", "") == "MESH" and not _is_cloud_object(ch):
            if ch not in result:
                result.append(ch)
    return result


def iter_world_cloud_children(root: Optional[Any]) -> List[Any]:
    """Returns all Voxel Point Cloud Mesh objects owned by `root` (both Unified and Region modes).

    When `CLOUD_GROUP` exists and contains region clouds, returns those authoritatively without
    mixing in any stale flat `_VoxelCloud` sibling.
    """
    if root is None:
        return []
    cloud_group = find_group_empty(root, ROLE_CLOUD_GROUP)
    if cloud_group is not None:
        region_clouds = [
            ch for ch in getattr(cloud_group, "children", [])
            if getattr(ch, "type", "") == "MESH" and _is_cloud_object(ch)
        ]
        if region_clouds:
            return region_clouds
    return [
        ch for ch in getattr(root, "children", [])
        if getattr(ch, "type", "") == "MESH" and _is_cloud_object(ch)
    ]


def get_region_coord(obj: Optional[Any]) -> Optional[Tuple[int, int]]:
    """Extracts `(rx, rz)` from an object's `mtk:region_coord` property if present."""
    raw = _safe_get(obj, PROP_REGION_COORD)
    if raw is None:
        return None
    try:
        if len(raw) == 2:
            return (int(raw[0]), int(raw[1]))
    except Exception:
        pass
    return None


def _target_collection_for_root(root: Any, fallback: Optional[Any] = None) -> Optional[Any]:
    if fallback is not None:
        return fallback
    colls = getattr(root, "users_collection", None)
    if colls:
        return colls[0]
    scene = getattr(bpy.context, "scene", None)
    return getattr(scene, "collection", None) if scene is not None else None


def _link_to_collection(obj: Any, coll: Optional[Any]) -> None:
    if coll is None or not hasattr(coll, "objects"):
        return
    try:
        if obj.name not in coll.objects:
            coll.objects.link(obj)
    except Exception:
        pass


def get_or_create_group_empty(root: Any, role: str, collection: Optional[Any] = None) -> Any:
    """Gets or creates the MESH_GROUP or CLOUD_GROUP Empty child under `root`."""
    existing = find_group_empty(root, role)
    if existing is not None:
        return existing
    suffix = "Meshes" if role == ROLE_MESH_GROUP else "VoxelClouds"
    group_name = f"{root.name}_{suffix}"
    group_obj = bpy.data.objects.new(group_name, None)
    if hasattr(group_obj, "empty_display_type"):
        group_obj.empty_display_type = "PLAIN_AXES"
    if hasattr(group_obj, "empty_display_size"):
        group_obj.empty_display_size = 0.5
    group_obj.parent = root
    group_obj.location = (0.0, 0.0, 0.0)
    _safe_set(group_obj, PROP_ROLE, role)
    _link_to_collection(group_obj, _target_collection_for_root(root, collection))
    return group_obj


def get_or_create_region_mesh(
    root: Any,
    rx: int,
    rz: int,
    *,
    collection: Optional[Any] = None,
    geometry_origin: Optional[str] = None,
    container_type: Optional[str] = None,
) -> Any:
    """Gets or creates a region surface Mesh object `{root}_Mesh_R_{rx}_{rz}` under MESH_GROUP."""
    mesh_group = get_or_create_group_empty(root, ROLE_MESH_GROUP, collection=collection)
    for ch in getattr(mesh_group, "children", []):
        if getattr(ch, "type", "") == "MESH" and get_region_coord(ch) == (rx, rz):
            return ch

    obj_name = f"{root.name}_Mesh_R_{rx}_{rz}"
    b_mesh = bpy.data.meshes.new(obj_name)
    obj = bpy.data.objects.new(obj_name, b_mesh)
    obj.parent = mesh_group
    obj.location = (0.0, 0.0, 0.0)
    _safe_set(obj, PROP_REGION_COORD, [int(rx), int(rz)])
    if container_type == "SAVE":
        _safe_set(obj, "mtk:is_save_mesh", True)
    elif container_type == "SCENE":
        _safe_set(obj, "mtk:is_scene_mesh", True)
    elif container_type == "SYNC":
        _safe_set(obj, "mtk:is_yefira_world", True)
        _safe_set(obj, "mtk:is_yefira_mesh", True)
    if geometry_origin:
        stamp_geometry_origin(obj, geometry_origin, overwrite=True)
    _link_to_collection(obj, _target_collection_for_root(root, collection))
    return obj


def get_or_create_region_cloud(
    root: Any,
    rx: int,
    rz: int,
    *,
    collection: Optional[Any] = None,
    geometry_origin: Optional[str] = None,
) -> Any:
    """Gets or creates a region VoxelPointCloud object `{root}_Cloud_R_{rx}_{rz}` under CLOUD_GROUP."""
    cloud_group = get_or_create_group_empty(root, ROLE_CLOUD_GROUP, collection=collection)
    for ch in getattr(cloud_group, "children", []):
        if getattr(ch, "type", "") == "MESH" and get_region_coord(ch) == (rx, rz):
            return ch

    obj_name = f"{root.name}_Cloud_R_{rx}_{rz}"
    b_mesh = bpy.data.meshes.new(obj_name)
    _safe_set(b_mesh, "mtk_is_voxel_cloud", True)
    _safe_set(b_mesh, "mtk:is_voxel_cloud", True)
    obj = bpy.data.objects.new(obj_name, b_mesh)
    obj.parent = cloud_group
    obj.location = (0.0, 0.0, 0.0)
    _safe_set(obj, PROP_REGION_COORD, [int(rx), int(rz)])
    _safe_set(obj, "mtk_is_voxel_cloud", True)
    _safe_set(obj, "mtk:is_voxel_cloud", True)
    if hasattr(obj, "hide_render"):
        obj.hide_render = True
    if geometry_origin:
        stamp_geometry_origin(obj, geometry_origin, overwrite=True)
    _link_to_collection(obj, _target_collection_for_root(root, collection))
    return obj


def remove_object_and_data(obj: Any) -> None:
    """Safely removes a Blender object and its Mesh datablock if unreferenced."""
    if obj is None:
        return
    data = getattr(obj, "data", None)
    is_mesh = getattr(obj, "type", "") == "MESH"
    try:
        bpy.data.objects.remove(obj, do_unlink=True)
    except Exception:
        pass
    if is_mesh and data is not None and getattr(data, "users", 1) == 0:
        try:
            bpy.data.meshes.remove(data)
        except Exception:
            pass


def prune_stale_regions(
    root: Any,
    active_coords: Iterable[Tuple[int, int]],
    *,
    prune_meshes: bool = True,
    prune_clouds: bool = False,
) -> int:
    """Removes region Mesh and/or VoxelPointCloud children not present in `active_coords`."""
    if root is None:
        return 0
    active_set = {(int(c[0]), int(c[1])) for c in active_coords}
    removed = 0
    if prune_meshes:
        mesh_group = find_group_empty(root, ROLE_MESH_GROUP)
        if mesh_group is not None:
            for ch in list(getattr(mesh_group, "children", [])):
                coord = get_region_coord(ch)
                if coord is not None and coord not in active_set:
                    remove_object_and_data(ch)
                    removed += 1
    if prune_clouds:
        cloud_group = find_group_empty(root, ROLE_CLOUD_GROUP)
        if cloud_group is not None:
            for ch in list(getattr(cloud_group, "children", [])):
                coord = get_region_coord(ch)
                if coord is not None and coord not in active_set:
                    remove_object_and_data(ch)
                    removed += 1
    return removed


def clear_region_groups(root: Any, *, clear_meshes: bool = True, clear_clouds: bool = True) -> None:
    """Removes MESH_GROUP and/or CLOUD_GROUP sub-containers and all their region children."""
    if clear_meshes:
        mg = find_group_empty(root, ROLE_MESH_GROUP)
        if mg is not None:
            for ch in list(getattr(mg, "children", [])):
                remove_object_and_data(ch)
            remove_object_and_data(mg)
    if clear_clouds:
        cg = find_group_empty(root, ROLE_CLOUD_GROUP)
        if cg is not None:
            for ch in list(getattr(cg, "children", [])):
                remove_object_and_data(ch)
            remove_object_and_data(cg)


def clear_flat_unified_children(
    root: Any, *, clear_meshes: bool = True, clear_clouds: bool = True
) -> None:
    """Removes direct flat Mesh / VoxelCloud children under `root` when switching to Region mode."""
    for ch in list(getattr(root, "children", [])):
        if getattr(ch, "type", "") != "MESH":
            continue
        is_cloud = _is_cloud_object(ch)
        if is_cloud and clear_clouds:
            remove_object_and_data(ch)
        elif not is_cloud and clear_meshes:
            remove_object_and_data(ch)


def extract_world_point_cloud(obj: Any) -> Optional[Any]:
    """
    Canonical SSOT extractor returning a single unified Rust `VoxelPointCloud` for any
    MTK container, sub-container, region mesh, region cloud, or standalone cloud.

    Merging and union-bounds computation are performed natively in Rust via
    `VoxelPointCloud.merge(...)` — zero Python spatial math.
    """
    if obj is None:
        return None
    root = resolve_root_from_object(obj)

    if root is not None and getattr(root, "type", "") == "EMPTY":
        clouds = iter_world_cloud_children(root)
        if not clouds:
            return None
        extracted = []
        for c_obj in clouds:
            c_data = extract_voxel_point_cloud(c_obj)
            if c_data is not None and len(c_data) > 0:
                extracted.append(c_data)
        if not extracted:
            return None
        if len(extracted) == 1:
            return extracted[0]
        from ...bridge.engine import get_libmtk

        mtk = get_libmtk()
        return mtk.VoxelPointCloud.merge(extracted) if mtk is not None else None

    from ..point_cloud import get_associated_voxel_cloud

    c_obj = get_associated_voxel_cloud(obj)
    if c_obj is None:
        return None
    return extract_voxel_point_cloud(c_obj)


def extract_merged_storage_from_root(root: Any) -> Optional[Any]:
    """Extracts and merges all VoxelPointCloud children under `root` into one VoxelStorage in Rust."""
    cloud = extract_world_point_cloud(root)
    return cloud.to_storage() if cloud is not None and len(cloud) > 0 else None


def ingest_single_region(
    root: Any,
    rx: int,
    rz: int,
    *,
    mesh_data: Optional[Any] = None,
    cloud_data: Optional[Any] = None,
    sync_mesh: bool = True,
    sync_point_cloud: bool = False,
    prefs: Optional[Any] = None,
    atlas: Optional[Any] = None,
    session: Optional[Any] = None,
    dynamic_entity_atlases: Optional[Any] = None,
    collection: Optional[Any] = None,
    geometry_origin: Optional[str] = None,
    container_type: str = "SAVE",
    clean_unused_slots: bool = True,
    expected_fingerprint: Optional[str] = None,
    skip_string_attributes: bool = True,
    initial_cloud_hidden: bool = True,
    custom_material_binder: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    Canonical SSOT single-region ingestion helper shared by Save import, .mtkscene import,
    progressive RegionStreamSession, incremental rebuild, and Live Sync.
    """
    rx_i, rz_i = int(rx), int(rz)
    mesh_obj = None
    cloud_obj = None
    inject_ms = 0.0
    materials_ms = 0.0
    updated_verts = 0

    if sync_mesh:
        if mesh_data is not None and getattr(mesh_data, "vertex_count", 0) > 0:
            mesh_obj = get_or_create_region_mesh(
                root,
                rx_i,
                rz_i,
                collection=collection,
                geometry_origin=geometry_origin,
                container_type=container_type,
            )
            t_in = time.perf_counter()
            inject_mesh_data(
                mesh_data,
                mesh_obj.data,
                update_topology=True,
                update_normals=False,
                skip_string_attributes=skip_string_attributes,
            )
            inject_ms = (time.perf_counter() - t_in) * 1000.0
            updated_verts = int(getattr(mesh_data, "vertex_count", 0))

            t_mat = time.perf_counter()
            if custom_material_binder is not None:
                custom_material_binder(mesh_obj, mesh_data)
            else:
                used_chunk_ids = mesh_data.used_materials()
                dyn_atlases = dynamic_entity_atlases
                if dyn_atlases is None:
                    dyn_atlases = resolve_dynamic_entity_atlases(mesh_data, session)
                materials_are_slots = getattr(mesh_data, "materials_are_slots", False)
                ensure_world_materials(
                    mesh_obj,
                    prefs=prefs,
                    atlas=atlas,
                    used_chunk_ids=used_chunk_ids,
                    dynamic_entity_atlases=dyn_atlases,
                    clean_unused_slots=clean_unused_slots,
                    material_indices_are_slots=materials_are_slots,
                    expected_fingerprint=expected_fingerprint,
                    face_materials_mv=mesh_data.face_materials_memoryview(),
                    material_indices_are_raw_chunk_ids=not materials_are_slots,
                )
            materials_ms = (time.perf_counter() - t_mat) * 1000.0
        else:
            mesh_group = find_group_empty(root, ROLE_MESH_GROUP)
            if mesh_group is not None:
                for ch in list(getattr(mesh_group, "children", [])):
                    if get_region_coord(ch) == (rx_i, rz_i):
                        remove_object_and_data(ch)

    if sync_point_cloud:
        if cloud_data is not None and len(cloud_data) > 0:
            cloud_obj = get_or_create_region_cloud(
                root,
                rx_i,
                rz_i,
                collection=collection,
                geometry_origin=geometry_origin,
            )
            with suppress_cloud_dirty_tracking():
                inject_voxel_point_cloud(cloud_obj, cloud_data)
                setup_voxel_mask_modifier(
                    cloud_obj,
                    initial_hidden=initial_cloud_hidden,
                    force_update=True,
                )
                mark_cloud_clean(cloud_obj)
        else:
            cloud_group = find_group_empty(root, ROLE_CLOUD_GROUP)
            if cloud_group is not None:
                for ch in list(getattr(cloud_group, "children", [])):
                    if get_region_coord(ch) == (rx_i, rz_i):
                        remove_object_and_data(ch)

    return {
        "mesh_obj": mesh_obj,
        "cloud_obj": cloud_obj,
        "inject_ms": inject_ms,
        "materials_ms": materials_ms,
        "updated_verts": updated_verts,
    }


def sync_region_clouds_from_session(
    root: Any,
    session_or_world: Any,
    region_chunks: int,
    *,
    geometry_origin: Optional[str] = None,
    initial_hidden: bool = True,
) -> List[Any]:
    """Syncs all active region VoxelPointCloud objects under `root`'s CLOUD_GROUP from a Rust world/session."""
    clear_flat_unified_children(root, clear_meshes=False, clear_clouds=True)
    active_coords = session_or_world.active_regions(int(region_chunks))
    active_set = {(int(rx), int(rz)) for rx, rz in active_coords}
    prune_stale_regions(root, active_set, prune_meshes=False, prune_clouds=True)

    cloud_objects: List[Any] = []
    for rx, rz in active_coords:
        c_data = session_or_world.extract_region_point_cloud(rx, rz, int(region_chunks))
        res = ingest_single_region(
            root,
            rx,
            rz,
            cloud_data=c_data,
            sync_mesh=False,
            sync_point_cloud=True,
            geometry_origin=geometry_origin,
            initial_cloud_hidden=initial_hidden,
        )
        if res["cloud_obj"] is not None:
            cloud_objects.append(res["cloud_obj"])
    return cloud_objects


def sync_regions_to_blender(
    root: Any,
    voxel_world: Any,
    region_chunks: int,
    *,
    prefs: Optional[Any] = None,
    atlas: Optional[Any] = None,
    dynamic_entity_atlases: Optional[Any] = None,
    collection: Optional[Any] = None,
    geometry_origin: Optional[str] = None,
    container_type: str = "SAVE",
    sync_point_cloud: bool = True,
    clean_unused_slots: bool = True,
    expected_fingerprint: Optional[str] = None,
    skip_string_attributes: bool = True,
    initial_cloud_hidden: bool = True,
    custom_material_binder: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    Populates or updates all `(rx, rz)` region Mesh & VoxelPointCloud objects under `root`'s
    dual sub-containers from a `VoxelWorld` whose section cache is already built.
    """
    t0_inject = time.perf_counter()
    clear_flat_unified_children(root, clear_meshes=True, clear_clouds=sync_point_cloud)

    active_coords = voxel_world.active_regions(region_chunks)
    active_set = set(active_coords)

    # Remove obsolete region objects no longer in active_coords
    prune_stale_regions(root, active_set, prune_meshes=True, prune_clouds=sync_point_cloud)
    mesh_group = find_group_empty(root, ROLE_MESH_GROUP)

    total_verts = 0
    total_faces = 0
    mesh_objects: List[Any] = []
    cloud_objects: List[Any] = []
    inject_ms = 0.0
    materials_ms = 0.0

    for rx, rz in active_coords:
        mesh_data = voxel_world.assemble_region(rx, rz, region_chunks)
        cloud_data = (
            voxel_world.extract_region_point_cloud(rx, rz, region_chunks)
            if sync_point_cloud
            else None
        )
        step = ingest_single_region(
            root,
            rx,
            rz,
            mesh_data=mesh_data,
            cloud_data=cloud_data,
            sync_mesh=True,
            sync_point_cloud=sync_point_cloud,
            prefs=prefs,
            atlas=atlas,
            dynamic_entity_atlases=dynamic_entity_atlases,
            collection=collection,
            geometry_origin=geometry_origin,
            container_type=container_type,
            clean_unused_slots=clean_unused_slots,
            expected_fingerprint=expected_fingerprint,
            skip_string_attributes=skip_string_attributes,
            initial_cloud_hidden=initial_cloud_hidden,
            custom_material_binder=custom_material_binder,
        )
        inject_ms += step["inject_ms"]
        materials_ms += step["materials_ms"]
        if step["mesh_obj"] is not None:
            total_verts += len(step["mesh_obj"].data.vertices)
            total_faces += len(step["mesh_obj"].data.polygons)
            mesh_objects.append(step["mesh_obj"])
        if step["cloud_obj"] is not None:
            cloud_objects.append(step["cloud_obj"])

    total_ms = (time.perf_counter() - t0_inject) * 1000.0
    return {
        "root": root,
        "mesh_objects": mesh_objects,
        "cloud_objects": cloud_objects,
        "region_count": len(mesh_objects),
        "vertex_count": total_verts,
        "face_count": total_faces,
        "inject_ms": inject_ms,
        "materials_ms": materials_ms,
        "total_ms": total_ms,
    }


def apply_region_meshes_delta(
    root: Any,
    regions_dict: Dict[Tuple[int, int], Optional[Any]],
    region_chunks: int,
    *,
    is_full_sync: bool = False,
    prefs: Optional[Any] = None,
    atlas: Optional[Any] = None,
    session: Optional[Any] = None,
    geometry_origin: Optional[str] = None,
    container_type: str = "SYNC",
    clean_unused_slots: bool = False,
    expected_fingerprint: Optional[str] = None,
    skip_string_attributes: bool = True,
) -> Dict[str, Any]:
    """
    Incrementally applies a `(rx, rz) -> Optional[MeshData]` delta batch to `root`'s MESH_GROUP.

    - When `is_full_sync=True`: clears any old flat unified mesh and prunes stale region objects
      not present in `regions_dict`.
    - When `is_full_sync=False` (in-game 1-block Live Sync edit): ONLY injects/updates the
      1~2 affected region objects listed in `regions_dict`, leaving all other regions untouched.
    """
    if is_full_sync:
        clear_flat_unified_children(root, clear_meshes=True, clear_clouds=False)
        active_set = {
            (int(c[0]), int(c[1]))
            for c, m in regions_dict.items()
            if m is not None and getattr(m, "vertex_count", 0) > 0
        }
        prune_stale_regions(root, active_set, prune_meshes=True, prune_clouds=False)

    inject_ms = 0.0
    materials_ms = 0.0
    updated_objects: List[Any] = []
    updated_verts = 0

    for raw_coord, mesh_data in regions_dict.items():
        rx, rz = int(raw_coord[0]), int(raw_coord[1])
        step = ingest_single_region(
            root,
            rx,
            rz,
            mesh_data=mesh_data,
            sync_mesh=True,
            sync_point_cloud=False,
            prefs=prefs,
            atlas=atlas,
            session=session,
            geometry_origin=geometry_origin,
            container_type=container_type,
            clean_unused_slots=clean_unused_slots,
            expected_fingerprint=expected_fingerprint,
            skip_string_attributes=skip_string_attributes,
        )
        inject_ms += step["inject_ms"]
        materials_ms += step["materials_ms"]
        updated_verts += step["updated_verts"]
        if step["mesh_obj"] is not None:
            updated_objects.append(step["mesh_obj"])

    all_meshes = iter_world_mesh_children(root)
    total_verts = sum(len(m.data.vertices) for m in all_meshes if getattr(m, "data", None))
    total_faces = sum(len(m.data.polygons) for m in all_meshes if getattr(m, "data", None))
    return {
        "updated_objects": updated_objects,
        "updated_count": len(updated_objects),
        "updated_verts": updated_verts,
        "region_count": len(all_meshes),
        "vertex_count": total_verts,
        "face_count": total_faces,
        "inject_ms": inject_ms,
        "materials_ms": materials_ms,
    }


def try_incremental_region_cloud_rebuild(
    root: Any,
    session_key: str,
    region_chunks: int,
    *,
    context: Optional[Any] = None,
    prefs: Optional[Any] = None,
    atlas: Optional[Any] = None,
    expected_fingerprint: Optional[str] = None,
    expected_config: Optional[Any] = None,
    geometry_origin: Optional[str] = None,
    container_type: str = "SAVE",
    custom_material_binder: Optional[Any] = None,
) -> Optional[Dict[str, Any]]:
    """
    Fast path for offline Region rebuild when a warm `VoxelWorld` already resides in
    `_WORLD_SESSIONS[session_key]`, its Rust `MesherConfig` matches `expected_config`, and only
    a subset of region point clouds were edited.

    Automatically rebalances companion region point clouds whenever edited vertices crossed a
    region boundary so Blender cloud objects stay 100% consistent with Rust `VoxelStorage`.

    Returns a stats dict when incremental rebuild succeeded, or `None` to fall back to
    full cold-start extraction (e.g. after reopening a `.blend` file or changing options).
    """
    from ...bridge.world.session import _WORLD_SESSIONS
    from ..point_cloud.dirty_tracker import collect_dirty_region_clouds

    cached_world = _WORLD_SESSIONS.get(session_key)
    if cached_world is None or not hasattr(cached_world, "replace_region_from_point_cloud"):
        return None

    # Authoritative Rust config diff: if any meshing/shading option changed, abort incremental
    # fast path and fall back to full remesh so all regions share identical shading/topology.
    if expected_config is not None and hasattr(cached_world, "matches_config"):
        if not cached_world.matches_config(expected_config):
            return None

    dirty_clouds = collect_dirty_region_clouds(root, context=context)
    if not dirty_clouds:
        return None

    t0 = time.perf_counter()
    rebalance_coords: Set[Tuple[int, int]] = set()
    for (rx, rz), c_obj in dirty_clouds:
        cloud_data = extract_voxel_point_cloud(c_obj)
        if cloud_data is None:
            return None
        report = cached_world.replace_region_from_point_cloud(rx, rz, region_chunks, cloud_data)
        if isinstance(report, dict):
            for coord in report.get("rebalance_regions") or ():
                rebalance_coords.add((int(coord[0]), int(coord[1])))

    updated_regions = cached_world.rebuild_dirty_regions(region_chunks)
    core_ms = (time.perf_counter() - t0) * 1000.0

    res = apply_region_meshes_delta(
        root,
        updated_regions,
        region_chunks,
        is_full_sync=False,
        prefs=prefs,
        atlas=atlas,
        geometry_origin=geometry_origin,
        container_type=container_type,
        clean_unused_slots=True,
        expected_fingerprint=expected_fingerprint,
    )
    if custom_material_binder is not None:
        for m_obj in res.get("updated_objects") or ():
            coord = get_region_coord(m_obj)
            if coord is not None and coord in updated_regions and updated_regions[coord] is not None:
                custom_material_binder(m_obj, updated_regions[coord])

    # Re-extract & re-inject companion point clouds for any cross-boundary affected regions
    # so out-of-bounds vertices are stripped from source clouds and added to destination clouds.
    for r_rx, r_rz in sorted(rebalance_coords):
        c_data = cached_world.extract_region_point_cloud(r_rx, r_rz, region_chunks)
        ingest_single_region(
            root,
            r_rx,
            r_rz,
            cloud_data=c_data,
            sync_mesh=False,
            sync_point_cloud=True,
            geometry_origin=geometry_origin,
            container_type=container_type,
        )

    for _, c_obj in dirty_clouds:
        mark_cloud_clean(c_obj)
    res["core_ms"] = core_ms
    res["dirty_clouds_count"] = len(dirty_clouds)
    res["rebalanced_clouds_count"] = len(rebalance_coords)
    return res


__all__ = [
    "PROP_ROLE",
    "PROP_REGION_COORD",
    "ROLE_MESH_GROUP",
    "ROLE_CLOUD_GROUP",
    "is_sub_container",
    "resolve_root_from_object",
    "find_group_empty",
    "iter_world_mesh_children",
    "iter_world_cloud_children",
    "get_region_coord",
    "get_or_create_group_empty",
    "get_or_create_region_mesh",
    "get_or_create_region_cloud",
    "remove_object_and_data",
    "prune_stale_regions",
    "clear_region_groups",
    "clear_flat_unified_children",
    "extract_merged_storage_from_root",
    "extract_world_point_cloud",
    "ingest_single_region",
    "sync_region_clouds_from_session",
    "sync_regions_to_blender",
    "apply_region_meshes_delta",
    "try_incremental_region_cloud_rebuild",
]
