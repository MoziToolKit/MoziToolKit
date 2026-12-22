"""Save-imported Blender scene hierarchy, UUID, and privacy handling."""

from __future__ import annotations

import logging
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import bpy

from ...bridge.mesh import inject_mesh_data
from ...bridge.world import resolve_dynamic_entity_atlases
from ...utils.point_cloud import ensure_voxel_child_cloud
from ...bridge.diagnostics import append_stage_to_last_profile
from ..materials.builder.world_binding import ensure_world_materials
from ..mesh.ownership import ORIGIN_SAVE, stamp_geometry_origin
from ..system.save_registry import get_save_registry
from ..world.assembler import (
    VoxelWorldAssemblyRequest,
    assemble_voxel_world,
    safe_set_custom_prop,
    safe_get_custom_prop,
    persist_dynamic_entity_slots,
)

logger = logging.getLogger("MoziToolKit.Save.Hierarchy")


def _stamp_save_mesh_origin(obj: Any) -> None:
    """Stamp a save-imported mesh with the explicit MTK save origin."""
    stamp_geometry_origin(obj, ORIGIN_SAVE, overwrite=True)


def sanitize_save_privacy(obj: Any) -> Optional[str]:
    """
    Checks if the object contains a legacy 'mtk_source_path' property.
    If present, migrates the local path to SaveRegistryManager and scrubs
    the sensitive absolute path to avoid leaking username/paths when sharing .blend files.
    """
    if obj is None:
        return None
    source_path = None
    if hasattr(obj, "get"):
        source_path = obj.get("mtk_source_path")
    elif hasattr(obj, "mtk_source_path"):
        source_path = getattr(obj, "mtk_source_path")

    save_uuid = None
    if hasattr(obj, "get"):
        save_uuid = obj.get("mozi_save_uuid") or obj.get("mtk:container_id")

    if source_path and get_save_registry is not None:
        try:
            reg = get_save_registry()
            dim = obj.get("mtk_dimension", "overworld") if hasattr(obj, "get") else "overworld"
            world_name = obj.get("mtk_world_name", "") if hasattr(obj, "get") else ""
            save_uuid = reg.register_save(
                world_dir=source_path,
                dimension=dim,
                level_name=world_name,
                save_uuid=save_uuid,
            )
        except Exception as e:
            logger.warning(f"Failed migrating legacy mtk_source_path to registry: {e}")

    # Remove the sensitive property completely from blender custom props
    if hasattr(obj, "__delitem__") and hasattr(obj, "__contains__") and "mtk_source_path" in obj:
        try:
            del obj["mtk_source_path"]
        except Exception:
            pass

    return save_uuid


def _resolve_unique_save_container_name(base_name: str, bpy_module: Any) -> str:
    """Finds the next non-colliding container name (e.g. Save_World_overworld, Save_World_overworld_01)."""
    if not hasattr(bpy_module, "data") or not hasattr(bpy_module.data, "objects"):
        return base_name
    objects = bpy_module.data.objects
    if base_name not in objects:
        return base_name
    idx = 1
    while f"{base_name}_{idx:02d}" in objects:
        idx += 1
    return f"{base_name}_{idx:02d}"


def _apply_save_assembly(
    *,
    mesh_data: Any,
    meta: Dict[str, Any],
    storage: Any,
    elapsed_ms: float,
    world_dir: str | Path,
    dimension: str = "overworld",
    min_block: Tuple[int, int, int] = (-64, -64, -64),
    max_block: Tuple[int, int, int] = (64, 320, 64),
    context: Optional[Any] = None,
    prefs=None,
    atlas: Optional[Any] = None,
    origin_anchor: Optional[Tuple[float, float, float]] = None,
    reuse_existing: bool = False,
    enable_ao: bool = True,
    mesh_fluids: bool = True,
    weld_mode: str = "manifold",
    target_root: Optional[Any] = None,
    enable_ctm: bool = True,
    enable_animated_textures: bool = True,
    smooth_biome_blend: bool = True,
    enable_greedy_meshing: bool = True,
    dynamic_entity_atlases: Optional[Any] = None,
    colormaps: Optional[Any] = None,
    models: Optional[Any] = None,
    region_chunks: Any = "0",
    stream_regions: bool = True,
    stream_task: Optional[Any] = None,
    on_stream_complete: Optional[Any] = None,
) -> Tuple[Any, Dict[str, Any]]:
    if context is None:
        context = bpy.context

    clean_name = meta["level_name"].replace(" ", "_")
    base_container_name = f"Save_{clean_name}_{dimension}"

    if atlas is None or models is None:
        try:
            from ...bridge.world import get_world_pipeline_assets
            cached_mdb, cached_atlas, _ = get_world_pipeline_assets(prefs)
            if atlas is None:
                atlas = cached_atlas
            if models is None:
                models = cached_mdb
        except Exception:
            pass

    root_obj = target_root
    if root_obj is None and reuse_existing and hasattr(bpy, "data") and hasattr(bpy.data, "objects") and base_container_name in bpy.data.objects:
        cand = bpy.data.objects[base_container_name]
        if getattr(cand, "type", "") == 'EMPTY':
            root_obj = cand

    save_uuid = None
    if root_obj is not None and hasattr(root_obj, "get"):
        save_uuid = root_obj.get("mozi_save_uuid") or root_obj.get("mtk:container_id")
    elif not reuse_existing:
        # Each newly created Save container gets its own unique UUID so multiple imports from
        # the same world & dimension stay independently addressable in 3D Selector and Blender.
        save_uuid = uuid.uuid4().hex

    if get_save_registry is not None and world_dir:
        try:
            reg = get_save_registry()
            save_uuid = reg.register_save(
                world_dir=world_dir,
                dimension=dimension,
                level_name=meta.get("level_name", ""),
                save_uuid=save_uuid,
            )
        except Exception as e:
            logger.warning(f"Could not register save to local registry: {e}")

    if not save_uuid:
        save_uuid = uuid.uuid4().hex

    container_name = _resolve_unique_save_container_name(base_container_name, bpy) if (root_obj is None and not reuse_existing) else (getattr(root_obj, "name", base_container_name) if root_obj else base_container_name)

    from ...bridge.meshing_options import parse_region_chunks

    rc = parse_region_chunks(region_chunks, default=0)
    now_ts = time.time()
    metadata_props = {
        "mozi_save_uuid": str(save_uuid),
        "mtk_world_name": str(meta["level_name"]),
        "mtk_mc_version": str(meta["version_name"]),
        "mtk_data_version": int(meta["data_version"]),
        "mtk_dimension": str(dimension),
        "mtk_spawn_point": list(meta["spawn"]),
        "mtk_min_coord": list(min_block),
        "mtk_max_coord": list(max_block),
        "mtk_enable_ao": bool(enable_ao),
        "mtk_mesh_fluids": bool(mesh_fluids),
        "mtk_weld_mode": str(weld_mode),
        "mtk_region_chunks": str(rc),
        "mtk_enable_ctm": bool(enable_ctm),
        "mtk_enable_animated_textures": bool(enable_animated_textures),
        "mtk_smooth_biome_blend": bool(smooth_biome_blend),
        "mtk_enable_greedy_meshing": bool(enable_greedy_meshing),
        "mtk_last_refreshed": float(now_ts),
    }
    if rc == 0 and meta.get("content_hash"):
        metadata_props["mtk:region_hash"] = str(meta["content_hash"])

    if dynamic_entity_atlases is None and mesh_data is not None:
        dynamic_entity_atlases = resolve_dynamic_entity_atlases(mesh_data)

    def mat_binder(m_obj: Any) -> Any:
        used_chunk_ids = mesh_data.used_materials() if (mesh_data is not None and hasattr(mesh_data, "used_materials")) else None
        ensure_world_materials(
            m_obj,
            prefs=prefs,
            atlas=atlas,
            used_chunk_ids=used_chunk_ids,
            dynamic_entity_atlases=dynamic_entity_atlases,
            clean_unused_slots=True,
            material_indices_are_slots=getattr(mesh_data, "materials_are_slots", False) if mesh_data is not None else False,
        )

    norm_min = (
        min(int(min_block[0]), int(max_block[0])),
        min(int(min_block[1]), int(max_block[1])),
        min(int(min_block[2]), int(max_block[2])),
    )
    norm_max = (
        max(int(min_block[0]), int(max_block[0])),
        max(int(min_block[1]), int(max_block[1])),
        max(int(min_block[2]), int(max_block[2])),
    )
    save_bounds = (
        norm_min[0],
        norm_min[1],
        norm_min[2],
        norm_max[0] - norm_min[0] + 1,
        norm_max[1] - norm_min[1] + 1,
        norm_max[2] - norm_min[2] + 1,
    )

    def _sync_save_props_on_targets(targets: List[Any]) -> None:
        for target in targets:
            sanitize_save_privacy(target)
        try:
            from ...operators.save.properties import sync_save_properties_from_object
            for target in targets:
                if target and hasattr(target, "mozi_save"):
                    sync_save_properties_from_object(target.mozi_save, target)
        except Exception:
            pass

    def _handle_stream_done(stream_stats: Dict[str, Any]) -> None:
        resolved_root = stream_stats.get("root") or root_obj
        targets = [resolved_root] + list(stream_stats.get("mesh_objects") or ())
        _sync_save_props_on_targets(targets)
        if on_stream_complete is not None:
            on_stream_complete(stream_stats)

    req = VoxelWorldAssemblyRequest(
        container_type="SAVE",
        root_name=container_name,
        mesh_data=mesh_data,
        storage=storage,
        container_id=save_uuid,
        atlas=atlas,
        colormaps=colormaps,
        dynamic_entity_atlases=dynamic_entity_atlases,
        dynamic_entity_slots=getattr(mesh_data, "dynamic_entity_slots", None) if mesh_data is not None else None,
        origin_anchor=origin_anchor,
        bounds=save_bounds,
        reuse_existing=reuse_existing,
        target_root=root_obj,
        context=context,
        prefs=prefs,
        geometry_origin=ORIGIN_SAVE,
        custom_injector=inject_mesh_data,
        custom_material_binder=mat_binder,
        custom_cloud_ensurer=ensure_voxel_child_cloud,
        models=models,
        metadata_props=metadata_props,
        region_chunks=rc,
        stream_regions=bool(stream_regions and rc >= 1),
        stream_task=stream_task,
        on_stream_complete=_handle_stream_done if (rc >= 1) else on_stream_complete,
    )

    res = assemble_voxel_world(req)
    root_obj = res["root_obj"]
    mesh_obj = res["mesh_obj"]
    mesh_objects = list(res.get("mesh_objects") or ([mesh_obj] if mesh_obj else []))
    cloud_obj = res["cloud_obj"]
    cloud_objects = list(res.get("cloud_objects") or ([cloud_obj] if cloud_obj else []))
    inject_ms = res["inject_ms"]
    materials_ms = res["materials_ms"]
    cloud_ms = res["cloud_ms"]
    host_ms = res["host_ms"]

    b_mesh = getattr(mesh_obj, "data", None)
    cloud_count = sum(
        len(c.data.vertices)
        for c in cloud_objects
        if c is not None and getattr(c, "data", None) is not None and hasattr(c.data, "vertices")
    )
    used_chunk_ids = mesh_data.used_materials() if (mesh_data is not None and hasattr(mesh_data, "used_materials")) else None

    # Profiling & Diagnostics
    append_stage_to_last_profile(
        "blender_mesh_injection",
        inject_ms,
        getattr(mesh_data, "vertex_count", None) if mesh_data is not None else res.get("vertex_count"),
    )
    append_stage_to_last_profile(
        "blender_material_binding",
        materials_ms,
        len(used_chunk_ids) if used_chunk_ids else None,
    )
    if cloud_obj is not None:
        append_stage_to_last_profile("blender_voxel_cloud_sync", cloud_ms, cloud_count)

    _sync_save_props_on_targets([root_obj] + mesh_objects)

    vert_count = int(res.get("vertex_count") or (len(b_mesh.vertices) if b_mesh and hasattr(b_mesh, "vertices") else 0))
    face_count = int(res.get("face_count") or (len(b_mesh.polygons) if b_mesh and hasattr(b_mesh, "polygons") else 0))
    mesh_child_name = getattr(mesh_obj, "name", f"{container_name}_Mesh")
    stats = {
        "object_name": getattr(root_obj, "name", base_container_name),
        "container_name": getattr(root_obj, "name", base_container_name),
        "mesh_name": mesh_child_name,
        "cloud_name": getattr(cloud_obj, "name", None) if cloud_obj else None,
        "level_name": meta["level_name"],
        "version_name": meta["version_name"],
        "data_version": meta["data_version"],
        "is_pre_flattening": bool(meta.get("is_pre_flattening", int(meta.get("data_version", 0)) < 1451)),
        "vertex_count": vert_count,
        "polygon_count": face_count,
        "voxel_count": cloud_count,
        "region_count": int(res.get("region_count", len(mesh_objects))),
        "skipped_region_count": int(res.get("skipped_region_count", 0)),
        "updated_region_count": int(res.get("updated_region_count", len(mesh_objects))),
        "elapsed_ms": round(elapsed_ms, 2),
        "host_ms": round(host_ms, 2),
        "total_ms": round(elapsed_ms + host_ms, 2),
        "save_uuid": save_uuid,
        "streaming": bool(res.get("streaming", False)),
        "stream_session": res.get("stream_session"),
    }

    return root_obj, stats


def apply_imported_save_to_blender(
    mesh_data: Any,
    meta: Dict[str, Any],
    storage: Any,
    elapsed_ms: float,
    world_dir: str | Path,
    dimension: str = "overworld",
    min_block: Tuple[int, int, int] = (-64, -64, -64),
    max_block: Tuple[int, int, int] = (64, 320, 64),
    context: Optional[Any] = None,
    prefs=None,
    atlas: Optional[Any] = None,
    origin_anchor: Optional[Tuple[float, float, float]] = None,
    reuse_existing: bool = False,
    enable_ao: bool = True,
    mesh_fluids: bool = True,
    weld_mode: str = "manifold",
    target_root: Optional[Any] = None,
    enable_ctm: bool = True,
    enable_animated_textures: bool = True,
    smooth_biome_blend: bool = True,
    enable_greedy_meshing: bool = True,
    dynamic_entity_atlases: Optional[Any] = None,
    colormaps: Optional[Any] = None,
    models: Optional[Any] = None,
    region_chunks: Any = "0",
    stream_regions: bool = True,
) -> Tuple[Any, Dict[str, Any]]:
    """
    Main-thread Blender scene injector for pre-meshed Minecraft save geometry.
    Adheres to the Unified World Empty Container architecture:
      Container Root (Empty, mtk:is_container=True, mtk:container_type="SAVE")
      ├── World Mesh (Mesh, <Container>_Mesh)
      └── Point Cloud (Mesh, <Container>_VoxelCloud, hidden by default)
    """
    return _apply_save_assembly(
        mesh_data=mesh_data,
        meta=meta,
        storage=storage,
        elapsed_ms=elapsed_ms,
        world_dir=world_dir,
        dimension=dimension,
        min_block=min_block,
        max_block=max_block,
        context=context,
        prefs=prefs,
        atlas=atlas,
        origin_anchor=origin_anchor,
        reuse_existing=reuse_existing,
        enable_ao=enable_ao,
        mesh_fluids=mesh_fluids,
        weld_mode=weld_mode,
        target_root=target_root,
        enable_ctm=enable_ctm,
        enable_animated_textures=enable_animated_textures,
        smooth_biome_blend=smooth_biome_blend,
        enable_greedy_meshing=enable_greedy_meshing,
        dynamic_entity_atlases=dynamic_entity_atlases,
        colormaps=colormaps,
        models=models,
        region_chunks=region_chunks,
        stream_regions=stream_regions,
    )


def apply_streamed_save_to_blender(
    stream_task: Any,
    meta: Dict[str, Any],
    elapsed_ms: float,
    world_dir: str | Path,
    dimension: str = "overworld",
    min_block: Tuple[int, int, int] = (-64, -64, -64),
    max_block: Tuple[int, int, int] = (64, 320, 64),
    context: Optional[Any] = None,
    prefs=None,
    atlas: Optional[Any] = None,
    origin_anchor: Optional[Tuple[float, float, float]] = None,
    reuse_existing: bool = False,
    enable_ao: bool = True,
    mesh_fluids: bool = True,
    weld_mode: str = "manifold",
    target_root: Optional[Any] = None,
    enable_ctm: bool = True,
    enable_animated_textures: bool = True,
    smooth_biome_blend: bool = True,
    enable_greedy_meshing: bool = True,
    colormaps: Optional[Any] = None,
    models: Optional[Any] = None,
    region_chunks: Any = "4",
    stream_regions: bool = True,
    on_complete: Optional[Any] = None,
) -> Tuple[Any, Dict[str, Any]]:
    """Main-thread Blender injector consuming a rolling-context `RegionStreamTask`."""
    return _apply_save_assembly(
        mesh_data=None,
        meta=meta,
        storage=None,
        elapsed_ms=elapsed_ms,
        world_dir=world_dir,
        dimension=dimension,
        min_block=min_block,
        max_block=max_block,
        context=context,
        prefs=prefs,
        atlas=atlas,
        origin_anchor=origin_anchor,
        reuse_existing=reuse_existing,
        enable_ao=enable_ao,
        mesh_fluids=mesh_fluids,
        weld_mode=weld_mode,
        target_root=target_root,
        enable_ctm=enable_ctm,
        enable_animated_textures=enable_animated_textures,
        smooth_biome_blend=smooth_biome_blend,
        enable_greedy_meshing=enable_greedy_meshing,
        colormaps=colormaps,
        models=models,
        region_chunks=region_chunks,
        stream_regions=stream_regions,
        stream_task=stream_task,
        on_stream_complete=on_complete,
    )


def import_save_to_blender(
    world_dir: str | Path,
    dimension: str = "overworld",
    min_block: Tuple[int, int, int] = (-64, -64, -64),
    max_block: Tuple[int, int, int] = (64, 320, 64),
    context: Optional[Any] = None,
    prefs=None,
    model_db: Optional[Any] = None,
    atlas: Optional[Any] = None,
    biome_resolver: Optional[Any] = None,
    enable_ao: bool = True,
    mesh_fluids: bool = True,
    weld_mode: str = "manifold",
    origin_anchor: Optional[Tuple[float, float, float]] = None,
    reuse_existing: bool = False,
    progress_callback: Optional[Any] = None,
    enable_ctm: bool = True,
    enable_animated_textures: Optional[bool] = None,
    smooth_biome_blend: Optional[bool] = None,
    enable_greedy_meshing: Optional[bool] = None,
    force: bool = False,
    unknown_block_strategy: Optional[str] = None,
    region_chunks: Any = "0",
    stream_regions: bool = True,
) -> Tuple[Any, Dict[str, Any]]:
    """
    Full end-to-end Minecraft save importer pipeline for Blender:
    - When `region_chunks >= 1`: uses rolling-context `.mca` streaming via
      `bridge.save.start_save_region_stream` + `apply_streamed_save_to_blender`.
    - When `region_chunks == 0`: uses monolithic `load_and_mesh_minecraft_save`
      + `apply_imported_save_to_blender`.
    """
    from ...bridge.meshing_options import parse_region_chunks
    from ...bridge.save import load_and_mesh_minecraft_save, start_save_region_stream

    anim_tex_enabled = enable_animated_textures
    if anim_tex_enabled is None:
        raw_val = getattr(prefs, "enable_animated_textures", True) if prefs else True
        anim_tex_enabled = raw_val if isinstance(raw_val, bool) else True
    else:
        anim_tex_enabled = bool(anim_tex_enabled)

    smooth_blend_enabled = smooth_biome_blend
    if smooth_blend_enabled is None:
        raw_smooth = getattr(prefs, "smooth_biome_blend", True) if prefs else True
        smooth_blend_enabled = raw_smooth if isinstance(raw_smooth, bool) else True
    else:
        smooth_blend_enabled = bool(smooth_blend_enabled)

    greedy_enabled = enable_greedy_meshing
    if greedy_enabled is None:
        raw_greedy = getattr(prefs, "enable_greedy_meshing", True) if prefs else True
        greedy_enabled = raw_greedy if isinstance(raw_greedy, bool) else True
    else:
        greedy_enabled = bool(greedy_enabled)

    skin_cache_dir = None
    try:
        from ..assets import get_cache_dir
        sc = get_cache_dir() / "skins"
        sc.mkdir(parents=True, exist_ok=True)
        skin_cache_dir = str(sc)
    except Exception as e:
        logger.debug("Failed configuring skin cache dir for save import: %s", e)

    try:
        from ..system.network import sync_system_proxies
        sync_system_proxies()
    except Exception:
        pass

    rc = parse_region_chunks(region_chunks, default=0)
    if rc >= 1:
        stream_task, meta, elapsed_ms = start_save_region_stream(
            world_dir=world_dir,
            dimension=dimension,
            min_block=min_block,
            max_block=max_block,
            region_chunks=rc,
            include_point_cloud=True,
            prefs=prefs,
            model_db=model_db,
            atlas=atlas,
            biome_resolver=biome_resolver,
            enable_ao=enable_ao,
            mesh_fluids=mesh_fluids,
            weld_mode=weld_mode,
            origin_anchor=origin_anchor,
            enable_ctm=enable_ctm,
            enable_animated_textures=anim_tex_enabled,
            smooth_biome_blend=smooth_blend_enabled,
            enable_greedy_meshing=greedy_enabled,
            skin_cache_dir=skin_cache_dir,
            force=force,
            unknown_block_strategy=unknown_block_strategy,
        )
        return apply_streamed_save_to_blender(
            stream_task=stream_task,
            meta=meta,
            elapsed_ms=elapsed_ms,
            world_dir=world_dir,
            dimension=dimension,
            min_block=min_block,
            max_block=max_block,
            context=context,
            prefs=prefs,
            atlas=atlas,
            origin_anchor=origin_anchor,
            reuse_existing=reuse_existing,
            enable_ao=enable_ao,
            mesh_fluids=mesh_fluids,
            weld_mode=weld_mode,
            enable_ctm=enable_ctm,
            enable_animated_textures=anim_tex_enabled,
            smooth_biome_blend=smooth_blend_enabled,
            enable_greedy_meshing=greedy_enabled,
            models=model_db,
            region_chunks=rc,
            stream_regions=stream_regions,
        )

    mesh_data, meta, storage, elapsed_ms = load_and_mesh_minecraft_save(
        world_dir=world_dir,
        dimension=dimension,
        min_block=min_block,
        max_block=max_block,
        prefs=prefs,
        model_db=model_db,
        atlas=atlas,
        biome_resolver=biome_resolver,
        enable_ao=enable_ao,
        mesh_fluids=mesh_fluids,
        weld_mode=weld_mode,
        origin_anchor=origin_anchor,
        progress_callback=progress_callback,
        enable_ctm=enable_ctm,
        enable_animated_textures=anim_tex_enabled,
        smooth_biome_blend=smooth_blend_enabled,
        enable_greedy_meshing=greedy_enabled,
        skin_cache_dir=skin_cache_dir,
        force=force,
        unknown_block_strategy=unknown_block_strategy,
    )

    return apply_imported_save_to_blender(
        mesh_data=mesh_data,
        meta=meta,
        storage=storage,
        elapsed_ms=elapsed_ms,
        world_dir=world_dir,
        dimension=dimension,
        min_block=min_block,
        max_block=max_block,
        context=context,
        prefs=prefs,
        atlas=atlas,
        origin_anchor=origin_anchor,
        reuse_existing=reuse_existing,
        enable_ao=enable_ao,
        mesh_fluids=mesh_fluids,
        weld_mode=weld_mode,
        enable_ctm=enable_ctm,
        enable_animated_textures=anim_tex_enabled,
        smooth_biome_blend=smooth_blend_enabled,
        enable_greedy_meshing=greedy_enabled,
        region_chunks=rc,
        stream_regions=stream_regions,
    )


__all__ = [
    "apply_imported_save_to_blender",
    "apply_streamed_save_to_blender",
    "import_save_to_blender",
    "sanitize_save_privacy",
    "_stamp_save_mesh_origin",
    "inject_mesh_data",
    "ensure_world_materials",
    "ensure_voxel_child_cloud",
]
