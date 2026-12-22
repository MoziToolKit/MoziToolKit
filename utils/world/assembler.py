"""
Unified Voxel World Scene Assembler.

Single Source of Truth (SSOT) orchestrator for assembling Blender scene datablocks,
Empty container hierarchies, dual-channel mesh geometry injection, companion point clouds,
canonical PBR material binding, and dynamic entity slot persistence.
Unifies the assembly pipeline across Live Sync, Save Import, and .mtkscene Interchange.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

import bpy

from ...bridge.mesh import inject_mesh_data
from ...bridge.world import resolve_dynamic_entity_atlases
from ..materials.builder.world_binding import ensure_world_materials
from ..mesh.ownership import stamp_geometry_origin
from ..point_cloud.hierarchy import ensure_voxel_child_cloud
from ..materials.biome import updater as _biome_updater

logger = logging.getLogger("MoziToolKit.World.Assembler")


def safe_set_custom_prop(obj: Any, key: str, val: Any) -> None:
    """Sets a custom property or fallback attribute without raising exceptions."""
    if obj is None:
        return
    try:
        obj[key] = val
    except (TypeError, AttributeError, KeyError):
        try:
            setattr(obj, key, val)
        except Exception:
            pass


def safe_get_custom_prop(obj: Any, key: str, default: Any = None) -> Any:
    """Gets a custom property with fallback attribute check."""
    if obj is None:
        return default
    if hasattr(obj, "get"):
        val = obj.get(key)
        if val is not None:
            return val
    return getattr(obj, key, default)


def decode_dynamic_entity_slots_payload(raw: Any) -> Optional[Dict[str, Tuple[int, int]]]:
    """Decodes a JSON dynamic-entity slot payload stored on a Blender object."""
    if not isinstance(raw, str) or not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    slots: Dict[str, Tuple[int, int]] = {}
    for key, value in data.items():
        if isinstance(value, (list, tuple)) and len(value) >= 2:
            try:
                slots[str(key)] = (int(value[0]), int(value[1]))
            except (TypeError, ValueError):
                continue
    return slots or None


def read_persisted_dynamic_entity_slots(obj: Any) -> Optional[Dict[str, Tuple[int, int]]]:
    """Reads `mtk:dynamic_entity_slots` custom property from a Blender object."""
    if obj is None or not hasattr(obj, "get"):
        return None
    return decode_dynamic_entity_slots_payload(obj.get("mtk:dynamic_entity_slots"))


def persist_dynamic_entity_slots(
    targets: List[Any],
    slot_map: Optional[Dict[str, Tuple[int, int]]],
) -> Optional[str]:
    """Serializes dynamic entity slot allocation and stamps across target Blender objects."""
    if not slot_map:
        return None
    try:
        slots_json = json.dumps(
            {str(k): [int(v[0]), int(v[1])] for k, v in slot_map.items()},
            separators=(",", ":"),
        )
    except Exception:
        return None

    if slots_json:
        for t in targets:
            if t is not None:
                safe_set_custom_prop(t, "mtk:dynamic_entity_slots", slots_json)
    return slots_json


@dataclass
class VoxelWorldAssemblyRequest:
    """Request DTO specifying everything needed to assemble a voxel world in Blender."""

    container_type: str  # "SAVE" | "SCENE" | "SYNC"
    root_name: str
    mesh_data: Any
    storage: Optional[Any] = None
    point_cloud: Optional[Any] = None
    container_id: Optional[str] = None
    atlas: Optional[Any] = None
    dynamic_entity_atlases: Optional[Any] = None
    dynamic_entity_slots: Optional[Dict[str, Tuple[int, int]]] = None
    colormaps: Optional[Any] = None
    origin_anchor: Optional[Tuple[float, float, float]] = None
    reuse_existing: bool = True
    target_root: Optional[Any] = None
    target_mesh: Optional[Any] = None
    target_collection: Optional[Any] = None
    context: Optional[Any] = None
    prefs: Optional[Any] = None
    geometry_origin: Optional[str] = None
    skip_string_attributes: bool = False
    custom_injector: Optional[Callable[..., Any]] = None
    custom_material_binder: Optional[Callable[[Any], Any]] = None
    custom_cloud_ensurer: Optional[Callable[..., Any]] = None
    clean_unused_material_slots: bool = True
    sync_point_cloud: bool = True
    bounds: Optional[Any] = None
    package_reader: Optional[Any] = None
    models: Optional[Any] = None
    metadata_props: Dict[str, Any] = field(default_factory=dict)
    region_chunks: int = 0
    voxel_world: Optional[Any] = None
    stream_task: Optional[Any] = None
    stream_regions: bool = False
    region_material_binder: Optional[Callable[[Any, Any], Any]] = None
    on_stream_complete: Optional[Callable[[Dict[str, Any]], None]] = None
    center_chunk: Optional[Tuple[int, int]] = None


def _resolve_world_bounds(
    req: VoxelWorldAssemblyRequest,
    cloud_obj: Optional[Any] = None,
) -> Optional[Any]:
    if req.bounds is not None:
        return req.bounds
    if req.point_cloud is not None and hasattr(req.point_cloud, "bounds") and req.point_cloud.bounds is not None:
        return req.point_cloud.bounds
    if req.storage is not None and hasattr(req.storage, "bounds") and req.storage.bounds is not None:
        return req.storage.bounds
    if cloud_obj is not None and hasattr(cloud_obj, "get"):
        return cloud_obj.get("mtk_bounds")
    return None


def _finalize_world_assembly(
    req: VoxelWorldAssemblyRequest,
    *,
    container_id: str,
    root_obj: Optional[Any],
    mesh_objects: List[Any],
    cloud_objects: List[Any],
    context: Optional[Any],
    dynamic_entity_slots_override: Optional[Dict[str, Tuple[int, int]]] = None,
) -> None:
    """
    Canonical SSOT post-assembly finalization shared by BOTH Region-Partitioned and Unified
    assembly paths: dynamic entity slots, bounds/metadata stamping, `mozi_meshing` sync,
    biome storage/colormap cache registration, and viewport activation.
    """
    primary_mesh = mesh_objects[0] if mesh_objects else None
    primary_cloud = cloud_objects[0] if cloud_objects else None

    # 1. Dynamic Entity Slot Persistence
    slot_map = req.dynamic_entity_slots or dynamic_entity_slots_override
    if slot_map is None and req.mesh_data is not None:
        slot_map = getattr(req.mesh_data, "dynamic_entity_slots", None)
    slot_targets = [t for t in ([root_obj] + list(mesh_objects) + list(cloud_objects)) if t is not None]
    persist_dynamic_entity_slots(slot_targets, slot_map)

    bounds = _resolve_world_bounds(req, primary_cloud)

    # Resolve & lock concrete Minecraft world origin anchor (`mtk:anchor_world`)
    from ...bridge.meshing_options import (
        CONTAINER_ANCHOR_PROP,
        read_container_anchor,
        resolve_bounds_bottom_center,
        sanitize_origin_anchor,
    )

    resolved_anchor: Optional[Tuple[float, float, float]] = None
    if req.origin_anchor is not None:
        resolved_anchor = sanitize_origin_anchor(req.origin_anchor)
    elif req.voxel_world is not None and hasattr(req.voxel_world, "resolved_origin_anchor"):
        try:
            resolved_anchor = sanitize_origin_anchor(req.voxel_world.resolved_origin_anchor())
        except Exception:
            resolved_anchor = None
    if resolved_anchor is None and root_obj is not None:
        resolved_anchor = read_container_anchor(root_obj)
    if resolved_anchor is None and bounds is not None:
        resolved_anchor = resolve_bounds_bottom_center(bounds)

    # 2. Metadata Custom Properties
    now_ts = time.time()
    meta_targets = [t for t in ([root_obj] + list(mesh_objects) + list(cloud_objects)) if t is not None]
    for target in meta_targets:
        safe_set_custom_prop(target, "mtk:container_id", str(container_id))
        if req.container_type == "SCENE":
            safe_set_custom_prop(target, "mozi_scene_uuid", str(container_id))
        if resolved_anchor is not None:
            safe_set_custom_prop(
                target,
                CONTAINER_ANCHOR_PROP,
                [float(resolved_anchor[0]), float(resolved_anchor[1]), float(resolved_anchor[2])],
            )
            safe_set_custom_prop(
                target,
                "mtk_origin_anchor",
                [float(resolved_anchor[0]), float(resolved_anchor[1]), float(resolved_anchor[2])],
            )
        safe_set_custom_prop(target, "mtk:imported_at", float(now_ts))
        safe_set_custom_prop(target, "mtk:biome_preset", "WORLD")
        if bounds and len(bounds) == 6:
            safe_set_custom_prop(target, "mtk_bounds", [int(x) for x in bounds])
        for k, v in req.metadata_props.items():
            safe_set_custom_prop(target, k, v)

    # 3. Sync unified mozi_meshing SSOT PropertyGroup on root container
    if root_obj is not None:
        try:
            from ...bridge.meshing_options import read_meshing_options_from_object
            from ...operators.mesh.meshing_props import sync_object_meshing_props

            resolved_opts = read_meshing_options_from_object(root_obj)
            if resolved_anchor is not None:
                resolved_opts["origin_anchor"] = resolved_anchor
            resolved_opts["region_chunks"] = str(int(req.region_chunks))
            sync_object_meshing_props(root_obj, resolved_opts, clear_dirty=True)
        except Exception as exc:
            logger.debug("Failed syncing mozi_meshing on %s: %s", getattr(root_obj, "name", ""), exc)

    # 4. Register in-memory caches by immutable container_id and invalidate stale biome cache
    container_id_str = str(container_id)
    if req.storage is not None:
        _biome_updater.register_object_storage(container_id_str, req.storage)

    if req.colormaps is not None:
        _biome_updater.register_object_colormaps(container_id_str, req.colormaps)

    for m_obj in mesh_objects:
        b_mesh = getattr(m_obj, "data", None)
        if b_mesh is not None:
            _biome_updater.invalidate_mesh_biome_cache(b_mesh)

    # 5. Viewport activation
    active_target = root_obj or primary_mesh
    if active_target is not None and context and hasattr(context, "view_layer"):
        try:
            if root_obj is not None and active_target is root_obj:
                for child_target in list(mesh_objects) + list(cloud_objects):
                    if child_target is not None and child_target is not root_obj and hasattr(child_target, "select_set"):
                        try:
                            child_target.select_set(False)
                        except Exception:
                            pass
            if hasattr(active_target, "select_set"):
                active_target.select_set(True)
            if hasattr(context.view_layer, "objects"):
                context.view_layer.objects.active = active_target
        except (RuntimeError, Exception):
            pass


def assemble_voxel_world(req: VoxelWorldAssemblyRequest) -> Dict[str, Any]:
    """
    Core authoritative assembler for Blender voxel worlds:
    1. Resolves/creates Root Empty Container & child Mesh Object
    2. Injects geometry via Dual-Channel Safe-Path/DNA Fast-Path
    3. Binds PBR / Mini-Atlas materials
    4. Synchronizes unculled companion Voxel Point Cloud
    5. Persists dynamic entity slot JSON across objects
    6. Registers in-memory caches (storage, colormaps) and primes tint types
    7. Stamps metadata custom properties and activates in viewport
    """

    t_total = time.perf_counter()
    context = req.context or getattr(bpy, "context", None)
    target_coll = req.target_collection or (
        context.collection
        if context and getattr(context, "collection", None)
        else (getattr(getattr(context, "scene", None), "collection", None) if context else None)
    )

    container_id = req.container_id or uuid.uuid4().hex

    # 1. Acquire or create Root Empty Container
    root_obj = req.target_root
    if root_obj is None and req.reuse_existing and hasattr(bpy, "data") and hasattr(bpy.data, "objects") and req.root_name in bpy.data.objects:
        cand = bpy.data.objects[req.root_name]
        if getattr(cand, "type", "") == "EMPTY":
            root_obj = cand

    if root_obj is None and req.container_type != "SYNC":
        root_obj = bpy.data.objects.new(req.root_name, None)
        if hasattr(root_obj, "empty_display_type"):
            root_obj.empty_display_type = "PLAIN_AXES"
        if hasattr(root_obj, "empty_display_size"):
            root_obj.empty_display_size = 1.0
        if target_coll is not None and hasattr(target_coll, "objects") and hasattr(target_coll.objects, "link"):
            try:
                target_coll.objects.link(root_obj)
            except Exception:
                pass

    if root_obj is not None:
        safe_set_custom_prop(root_obj, "mtk:is_container", True)
        safe_set_custom_prop(root_obj, "mtk:container_type", req.container_type)
        safe_set_custom_prop(root_obj, "mtk:container_id", str(container_id))
        safe_set_custom_prop(root_obj, "mtk:last_name", getattr(root_obj, "name", req.root_name))

        # Backward compatibility properties
        if req.container_type == "SAVE":
            safe_set_custom_prop(root_obj, "mozi_save_uuid", str(container_id))
        elif req.container_type == "SCENE":
            safe_set_custom_prop(root_obj, "mozi_scene_uuid", str(container_id))
            safe_set_custom_prop(root_obj, "mtk:is_scene_container", True)

    actual_root_name = getattr(root_obj, "name", req.root_name) if root_obj else req.root_name

    # 1.5 Region-Partitioned SSOT Path (`region_chunks >= 1`)
    if req.region_chunks >= 1 and root_obj is not None:
        from .streamer import start_region_stream

        voxel_world = req.voxel_world
        if req.stream_task is None and voxel_world is None and req.storage is not None:
            from ...bridge.world.mesher import mesh_voxel_storage

            mp = req.metadata_props or {}
            voxel_world, _ = mesh_voxel_storage(
                storage=req.storage,
                model_db=req.models,
                atlas=req.atlas,
                colormaps=req.colormaps,
                prefs=req.prefs,
                enable_ao=bool(mp.get("mtk_enable_ao", True)),
                mesh_fluids=bool(mp.get("mtk_mesh_fluids", True)),
                weld_mode=str(mp.get("mtk_weld_mode", "manifold")),
                origin_anchor=req.origin_anchor,
                enable_animated_textures=bool(mp.get("mtk_enable_animated_textures", True)),
                smooth_biome_blend=bool(mp.get("mtk_smooth_biome_blend", True)),
                enable_greedy_meshing=bool(mp.get("mtk_enable_greedy_meshing", True)),
                sections_only=True,
                defer_meshing=True,
                resolve_prefs=(req.package_reader is None),
                resolve_ctm=(req.package_reader is None and bool(mp.get("mtk_enable_ctm", True))),
            )

        if req.stream_task is not None or (
            voxel_world is not None and hasattr(voxel_world, "start_region_stream")
        ):
            safe_set_custom_prop(root_obj, "mtk_region_chunks", str(req.region_chunks))
            for k, v in req.metadata_props.items():
                safe_set_custom_prop(root_obj, k, v)

            user_on_complete = req.on_stream_complete

            def _on_region_stream_complete(stats: Dict[str, Any]) -> None:
                _finalize_world_assembly(
                    req,
                    container_id=str(container_id),
                    root_obj=root_obj,
                    mesh_objects=list(stats.get("mesh_objects") or ()),
                    cloud_objects=list(stats.get("cloud_objects") or ()),
                    context=context,
                    dynamic_entity_slots_override=stats.get("dynamic_entity_slots"),
                )
                if user_on_complete is not None:
                    user_on_complete(stats)

            # Pre-initialize root metadata, mozi_meshing SSOT, and biome caches immediately so
            # UI panels and viewport activation work even while regions are still streaming in.
            _finalize_world_assembly(
                req,
                container_id=str(container_id),
                root_obj=root_obj,
                mesh_objects=[],
                cloud_objects=[],
                context=context,
            )

            stream_res = start_region_stream(
                root_obj,
                voxel_world,
                req.region_chunks,
                stream_task=req.stream_task,
                center_chunk=req.center_chunk,
                sync_point_cloud=req.sync_point_cloud,
                progressive=req.stream_regions,
                prefs=req.prefs,
                atlas=req.atlas,
                dynamic_entity_atlases=req.dynamic_entity_atlases,
                collection=target_coll,
                geometry_origin=req.geometry_origin,
                container_type=req.container_type,
                clean_unused_slots=req.clean_unused_material_slots,
                skip_string_attributes=req.skip_string_attributes,
                custom_material_binder=req.region_material_binder,
                on_complete=_on_region_stream_complete,
                title=f"Streaming {actual_root_name}",
            )

            mesh_objs = stream_res.get("mesh_objects") or []
            cloud_objs = stream_res.get("cloud_objects") or []
            host_ms = (time.perf_counter() - t_total) * 1000.0
            return {
                "root_obj": root_obj,
                "mesh_obj": mesh_objs[0] if mesh_objs else None,
                "mesh_objects": mesh_objs,
                "cloud_obj": cloud_objs[0] if cloud_objs else None,
                "cloud_objects": cloud_objs,
                "materials": None,
                "container_id": str(container_id),
                "inject_ms": stream_res.get("inject_ms", 0.0),
                "materials_ms": stream_res.get("materials_ms", 0.0),
                "cloud_ms": 0.0,
                "host_ms": host_ms,
                "region_count": stream_res.get("region_count", len(mesh_objs)),
                "skipped_region_count": stream_res.get("skipped_region_count", 0),
                "updated_region_count": stream_res.get("updated_region_count", len(mesh_objs)),
                "vertex_count": stream_res.get("vertex_count", 0),
                "face_count": stream_res.get("face_count", 0),
                "streaming": bool(stream_res.get("streaming", False)),
                "stream_session": stream_res.get("session"),
            }

    # 2. Acquire or create Child Mesh Object (Unified Single-Mesh Mode)
    # If switching from Region mode -> Unified mode, tear down dual sub-containers cleanly.
    if root_obj is not None and req.region_chunks == 0:
        from .regions import ROLE_CLOUD_GROUP, ROLE_MESH_GROUP, clear_region_groups, find_group_empty

        if (
            find_group_empty(root_obj, ROLE_MESH_GROUP) is not None
            or find_group_empty(root_obj, ROLE_CLOUD_GROUP) is not None
        ):
            clear_region_groups(root_obj, clear_meshes=True, clear_clouds=req.sync_point_cloud)
        safe_set_custom_prop(root_obj, "mtk_region_chunks", "0")
    mesh_obj = req.target_mesh
    mesh_child_name = f"{actual_root_name}_Mesh" if req.container_type != "SYNC" else actual_root_name

    if mesh_obj is None:
        if req.reuse_existing and hasattr(bpy, "data") and hasattr(bpy.data, "objects") and mesh_child_name in bpy.data.objects:
            cand = bpy.data.objects[mesh_child_name]
            if getattr(cand, "type", "") == "MESH":
                mesh_obj = cand

        if mesh_obj is None:
            b_mesh = bpy.data.meshes.new(mesh_child_name)
            mesh_obj = bpy.data.objects.new(mesh_child_name, b_mesh)
            if root_obj is not None and hasattr(mesh_obj, "parent"):
                mesh_obj.parent = root_obj
            if target_coll is not None and hasattr(target_coll, "objects") and hasattr(target_coll.objects, "link"):
                try:
                    target_coll.objects.link(mesh_obj)
                except Exception:
                    pass
        else:
            b_mesh = mesh_obj.data
            if root_obj is not None and hasattr(mesh_obj, "parent") and mesh_obj.parent != root_obj:
                mesh_obj.parent = root_obj
    else:
        b_mesh = mesh_obj.data
        if root_obj is not None and hasattr(mesh_obj, "parent") and mesh_obj.parent != root_obj and root_obj != mesh_obj:
            mesh_obj.parent = root_obj

    if req.geometry_origin:
        stamp_geometry_origin(mesh_obj, req.geometry_origin, overwrite=True)

    if req.container_type == "SAVE":
        safe_set_custom_prop(mesh_obj, "mtk:is_save_mesh", True)
    elif req.container_type == "SCENE":
        safe_set_custom_prop(mesh_obj, "mtk:is_scene_mesh", True)

    # 3. Inject mesh geometry (Dual-Channel Safe-Path / DNA Fast-Path)
    t_inject = time.perf_counter()
    injector_fn = req.custom_injector or inject_mesh_data
    if req.mesh_data is not None and b_mesh is not None:
        injector_fn(
            req.mesh_data,
            b_mesh,
            update_topology=True,
            update_normals=False,
            skip_string_attributes=req.skip_string_attributes,
        )
    inject_ms = (time.perf_counter() - t_inject) * 1000.0

    # 4. Material Binding
    t_mat = time.perf_counter()
    materials = None
    if req.custom_material_binder is not None:
        materials = req.custom_material_binder(mesh_obj)
    elif req.mesh_data is not None and mesh_obj is not None:
        used_chunk_ids = req.mesh_data.used_materials()
        dyn_atlases = req.dynamic_entity_atlases
        if dyn_atlases is None:
            dyn_atlases = resolve_dynamic_entity_atlases(req.mesh_data)
        materials_are_slots = getattr(req.mesh_data, "materials_are_slots", False)
        face_mats_mv = (
            req.mesh_data.face_materials_memoryview()
            if hasattr(req.mesh_data, "face_materials_memoryview")
            else None
        )
        ensure_world_materials(
            mesh_obj,
            prefs=req.prefs,
            atlas=req.atlas,
            used_chunk_ids=used_chunk_ids,
            dynamic_entity_atlases=dyn_atlases,
            clean_unused_slots=req.clean_unused_material_slots,
            material_indices_are_slots=materials_are_slots,
            face_materials_mv=face_mats_mv,
            material_indices_are_raw_chunk_ids=not materials_are_slots,
        )
    materials_ms = (time.perf_counter() - t_mat) * 1000.0

    # 5. Extract and link Companion Voxel Point Cloud
    t_cloud = time.perf_counter()
    cloud_obj = None
    cloud_ensurer = req.custom_cloud_ensurer or ensure_voxel_child_cloud
    if req.sync_point_cloud and (req.storage is not None or req.point_cloud is not None):
        parent_target = root_obj if (root_obj and getattr(root_obj, "type", "") == "EMPTY") else mesh_obj
        if parent_target is not None:
            try:
                cloud_obj = cloud_ensurer(
                    parent_obj=parent_target,
                    storage=req.storage,
                    cloud_data=req.point_cloud,
                    origin_anchor=req.origin_anchor,
                    initial_hidden=True,
                )
            except Exception as e:
                logger.warning("Failed ensuring companion voxel child cloud: %s", e)

    if cloud_obj is not None:
        cloud_name = getattr(cloud_obj, "name", "")
        mesh_name = getattr(mesh_obj, "name", "")
        if root_obj is not None:
            safe_set_custom_prop(root_obj, "mtk_voxel_cloud", cloud_name)
        if mesh_obj is not None:
            safe_set_custom_prop(mesh_obj, "mtk_voxel_cloud", cloud_name)
            safe_set_custom_prop(cloud_obj, "mtk_world_mesh", mesh_name)
        if req.geometry_origin:
            stamp_geometry_origin(cloud_obj, req.geometry_origin, overwrite=True)

    cloud_ms = (time.perf_counter() - t_cloud) * 1000.0

    # 6-10. Unified SSOT Post-Assembly Finalization
    _finalize_world_assembly(
        req,
        container_id=str(container_id),
        root_obj=root_obj,
        mesh_objects=[mesh_obj] if mesh_obj is not None else [],
        cloud_objects=[cloud_obj] if cloud_obj is not None else [],
        context=context,
    )

    host_ms = inject_ms + materials_ms + cloud_ms

    return {
        "root_obj": root_obj,
        "mesh_obj": mesh_obj,
        "cloud_obj": cloud_obj,
        "container_id": container_id,
        "materials": materials,
        "inject_ms": inject_ms,
        "materials_ms": materials_ms,
        "cloud_ms": cloud_ms,
        "host_ms": host_ms,
    }
