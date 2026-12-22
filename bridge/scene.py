"""
MoziToolKit Scene Interchange Bridge Module.

Encapsulates .mtkscene package reading, sparse voxel ingestion, tree-shaken
mini-atlas extraction, and end-to-end scene interchange export.
Completely host-agnostic and decoupled from Blender UI/host objects.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .assets.cache import open_active_asset_cache
from .engine import get_libmtk, require_libmtk
from .world import mesh_voxel_storage

logger = logging.getLogger("MoziToolKit.Bridge.Scene")


def inspect_scene_package(path: str | Path) -> Dict[str, Any]:
    """
    Inspects an .mtkscene package header and metadata manifest without
    decoding large voxel grids or texture payloads.
    """
    mtk = require_libmtk("inspect_scene_package")
    target_path = str(Path(path).resolve())

    reader = mtk.ScenePackageReader.open(target_path)
    meta = reader.metadata
    return meta.to_dict()


def read_scene_package(
    path: str | Path,
    origin_anchor: Optional[Tuple[float, float, float]] = None,
    z_up: bool = True,
) -> Dict[str, Any]:
    """
    Reads an .mtkscene package into memory using unified reader.unpack():
    - metadata (dict)
    - point_cloud (VoxelPointCloud)
    - models (BakedModelDatabase or None)
    - atlas (BakedAtlas or None)
    - atlas_mapping_json (str or None)
    - texture_names (list[str])
    - biome_resolver (BiomeResolver or None)
    - colormaps (VanillaColormaps or None)
    - dynamic_entity_slots (dict or None)
    - ctm_solver (CtmSolver or None)
    - reader (ScenePackageReader)
    """
    mtk = require_libmtk("read_scene_package")
    target_path = str(Path(path).resolve())

    reader = mtk.ScenePackageReader.open(target_path)
    bundle = reader.unpack(origin_anchor=origin_anchor, z_up=z_up)
    bundle["reader"] = reader
    return bundle


def load_and_mesh_scene_package(
    path: str | Path,
    prefs=None,
    enable_ao: bool = True,
    mesh_fluids: bool = True,
    weld_mode: str = "manifold",
    origin_anchor: Optional[Tuple[float, float, float]] = None,
    enable_animated_textures: bool = True,
    smooth_biome_blend: Optional[bool] = None,
    enable_greedy_meshing: Optional[bool] = None,
    num_threads: Optional[int] = None,
    z_up: bool = True,
    allow_host_fallback: bool = False,
    enable_ctm: bool = True,
    force: bool = False,
    unknown_block_strategy: Optional[str] = None,
    region_chunks: Any = "0",
) -> Dict[str, Any]:
    """
    High-level headless scene loader: reads .mtkscene, reconstructs VoxelStorage,
    and meshes the geometry with the self-contained mini-atlas and tree-shaken models.
    Supports animated texture toggle via dual-volume mini-atlas.
    Returns dictionary with mesh_data, point_cloud, storage, metadata, atlas, and reader.
    """
    t0 = time.perf_counter()
    mtk = require_libmtk("load_and_mesh_scene_package")
    from .meshing_options import parse_region_chunks, resolve_meshing_options
    from .world import build_mesher_config, get_world_pipeline_assets, get_world_pipeline_colormaps
    from .assets import get_configured_ctm_solver

    rc = parse_region_chunks(region_chunks, default=0)
    resolved_opts = resolve_meshing_options(
        explicit={
            "enable_ao": enable_ao,
            "mesh_fluids": mesh_fluids,
            "weld_mode": weld_mode,
            "enable_animated_textures": enable_animated_textures,
            "smooth_biome_blend": smooth_biome_blend,
            "enable_greedy_meshing": enable_greedy_meshing,
            "enable_ctm": enable_ctm,
        },
        prefs=prefs,
        log=logger,
    )

    fb_models = fb_atlas = fb_biome = fb_colormaps = fb_ctm = None
    if allow_host_fallback:
        fb_models, fb_atlas, fb_biome = get_world_pipeline_assets(prefs)
        fb_colormaps = get_world_pipeline_colormaps(prefs)
        if enable_ctm:
            fb_ctm = get_configured_ctm_solver(prefs)

    config = build_mesher_config(
        mtk,
        enable_ao=resolved_opts["enable_ao"],
        mesh_fluids=resolved_opts["mesh_fluids"],
        z_up=z_up,
        origin_anchor=origin_anchor,
        weld_mode=resolved_opts["weld_mode"],
        num_threads=num_threads,
        enable_animated_textures=resolved_opts["enable_animated_textures"],
        smooth_biome_blend=resolved_opts["smooth_biome_blend"],
        enable_greedy_meshing=resolved_opts["enable_greedy_meshing"],
        unknown_block_strategy=unknown_block_strategy,
    )

    resolved_path = str(Path(path).resolve())
    res = mtk.load_and_mesh_scene_package(
        resolved_path,
        config=config,
        fallback_model_db=fb_models,
        fallback_atlas=fb_atlas,
        fallback_biome_resolver=fb_biome,
        fallback_colormaps=fb_colormaps,
        fallback_ctm_solver=fb_ctm,
        allow_host_fallback=allow_host_fallback,
        enable_ctm=enable_ctm,
        force=force,
        sections_only=(rc >= 1),
        num_threads=num_threads,
        origin_anchor=origin_anchor,
        z_up=z_up,
    )
    total_ms = (time.perf_counter() - t0) * 1000.0
    res["region_chunks"] = rc
    res["scene_path"] = resolved_path
    res["total_ms"] = total_ms
    return res


def export_scene_package(
    output_path: str | Path,
    point_cloud: Any,
    prefs=None,
    options: Optional[Dict[str, Any]] = None,
    max_atlas_size: int = 2048,
    mip_level: int = 0,
    dynamic_entity_atlases: Optional[Dict[int, bytes]] = None,
    ctm_solver: Optional[Any] = None,
    enable_ctm: Optional[bool] = None,
    dynamic_entity_slots: Optional[Dict[str, Tuple[int, int]]] = None,
    origin_anchor: Optional[Tuple[float, float, float]] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """
    Exports a live VoxelPointCloud into a self-contained .mtkscene interchange package.
    Automatically tree-shakes block models, crops referenced textures from the active
    asset cache and dynamic entity buffers into a compact Scene Mini-Atlas, remaps model UVs,
    and compresses into .mtkscene.
    """
    mtk = require_libmtk("export_scene_package")
    cache = open_active_asset_cache(prefs)
    if cache is None:
        raise RuntimeError(
            "Active asset cache (.mtkcache) is required to build scene mini-atlas and export .mtkscene. "
            "Please precompile or ensure an active resource pack cache exists in preferences."
        )

    out_p = Path(output_path).resolve()
    if out_p.parent:
        out_p.parent.mkdir(parents=True, exist_ok=True)

    # Merge explicitly passed options dict with keyword args
    opts = dict(options) if options else {}
    for k, v in kwargs.items():
        opts.setdefault(k, v)

    resolved_enable_ctm = opts.get("enable_ctm", enable_ctm)
    resolved_ctm_solver = opts.get("ctm_solver", ctm_solver)

    if resolved_enable_ctm is None and prefs is not None:
        raw = getattr(prefs, "enable_ctm", True)
        resolved_enable_ctm = bool(raw) if isinstance(raw, bool) else True
    elif resolved_enable_ctm is not None:
        resolved_enable_ctm = bool(resolved_enable_ctm)

    resolved_anchor = opts.get("origin_anchor", origin_anchor)
    if resolved_anchor is not None:
        from .meshing_options import sanitize_origin_anchor

        resolved_anchor = sanitize_origin_anchor(resolved_anchor, log=logger)

    meta = mtk.export_scene_package(
        output_path=str(out_p),
        point_cloud=point_cloud,
        asset_cache=cache,
        max_atlas_size=int(opts.get("max_atlas_size", max_atlas_size)),
        mip_level=int(opts.get("mip_level", mip_level)),
        dynamic_entity_atlases=opts.get("dynamic_entity_atlases", dynamic_entity_atlases),
        dynamic_entity_slots=opts.get("dynamic_entity_slots", dynamic_entity_slots),
        ctm_solver=resolved_ctm_solver,
        enable_ctm=resolved_enable_ctm,
        origin_anchor=resolved_anchor,
    )

    return meta.to_dict()


__all__ = [
    "inspect_scene_package",
    "read_scene_package",
    "load_and_mesh_scene_package",
    "export_scene_package",
]

