"""
MoziToolKit Minecraft Save Loader Bridge Module.

Encapsulates mtk-save and simdnbt calls for high-performance, on-demand
spatial ingestion of Minecraft Java Edition worlds.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from .assets import get_configured_ctm_solver
from .engine import get_libmtk, has_libmtk, require_libmtk
from .world import (
    build_mesher_config,
    get_world_pipeline_assets,
    get_world_pipeline_colormaps,
)

logger = logging.getLogger("MoziToolKit.Bridge.Save")



def inspect_minecraft_save(path: str | Path) -> Dict[str, Any]:
    """
    Inspects a Minecraft save folder or level.dat path, returning world metadata
    and discovered dimensions without loading chunk geometry.
    """
    mtk = require_libmtk("inspect_minecraft_save")
    target_path = str(Path(path).resolve())

    meta = mtk.inspect_minecraft_save(target_path)
    return {
        "level_name": meta.level_name,
        "version_name": meta.version_name,
        "data_version": meta.data_version,
        "spawn": meta.spawn,
        "time": meta.time,
        "day_time": meta.day_time,
        "hardcore": meta.hardcore,
        "game_type": meta.game_type,
        "dimensions": meta.dimensions,
        "is_pre_flattening": meta.is_pre_flattening,
    }


def _level_meta_to_dict(level_meta: Any) -> Dict[str, Any]:
    return {
        "level_name": level_meta.level_name,
        "version_name": level_meta.version_name,
        "data_version": level_meta.data_version,
        "spawn": level_meta.spawn,
        "time": level_meta.time,
        "day_time": level_meta.day_time,
        "hardcore": level_meta.hardcore,
        "game_type": level_meta.game_type,
        "dimensions": level_meta.dimensions,
        "is_pre_flattening": level_meta.is_pre_flattening,
        "content_hash": getattr(level_meta, "content_hash", None),
        "skipped": bool(getattr(level_meta, "skipped", False)),
    }


def _resolve_save_call_kwargs(
    mtk: Any,
    *,
    world_dir: str | Path,
    dimension: str,
    min_block: Tuple[int, int, int],
    max_block: Tuple[int, int, int],
    prefs=None,
    model_db: Optional[Any] = None,
    atlas: Optional[Any] = None,
    biome_resolver: Optional[Any] = None,
    enable_ao: bool = True,
    mesh_fluids: bool = True,
    weld_mode: str = "manifold",
    origin_anchor: Optional[Tuple[float, float, float]] = None,
    num_threads: Optional[int] = None,
    enable_ctm: bool = True,
    enable_animated_textures: Optional[bool] = None,
    ctm_solver: Optional[Any] = None,
    skin_cache_dir: Optional[str] = None,
    cache_package_path: Optional[str] = None,
    resolve_prefs: bool = True,
    resolve_ctm: bool = True,
    colormaps: Optional[Any] = None,
    force: bool = False,
    unknown_block_strategy: Optional[str] = None,
    smooth_biome_blend: Optional[bool] = None,
    enable_greedy_meshing: Optional[bool] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    target_path = str(Path(world_dir).resolve())

    # Auto-resolve pipeline assets if not supplied. AsyncTask callers pass all
    # three explicitly and set resolve_prefs=False so this worker never touches bpy.
    if resolve_prefs and (model_db is None or atlas is None or biome_resolver is None):
        cached_mdb, cached_atlas, cached_resolver = get_world_pipeline_assets(prefs)
        model_db = model_db or cached_mdb
        atlas = atlas or cached_atlas
        biome_resolver = biome_resolver or cached_resolver

    if resolve_prefs and colormaps is None:
        colormaps = get_world_pipeline_colormaps(prefs)

    if resolve_prefs and cache_package_path is None:
        from .assets import get_active_cache_package_path
        pkg = get_active_cache_package_path(prefs)
        if pkg is not None:
            cache_package_path = str(pkg.resolve())

    # Thread count resolution
    if resolve_prefs and num_threads is None and prefs is not None:
        raw_threads = getattr(prefs, "thread_count", 0)
        num_threads = raw_threads if isinstance(raw_threads, int) and not isinstance(raw_threads, bool) and raw_threads > 0 else None

    if resolve_ctm and ctm_solver is None and enable_ctm:
        ctm_solver = get_configured_ctm_solver(prefs)

    anim_tex_enabled = enable_animated_textures
    if anim_tex_enabled is None:
        raw_val = getattr(prefs, "enable_animated_textures", True) if (resolve_prefs and prefs) else True
        anim_tex_enabled = raw_val if isinstance(raw_val, bool) else True
    else:
        anim_tex_enabled = bool(anim_tex_enabled)

    smooth_blend = smooth_biome_blend
    if smooth_blend is None:
        raw_val = getattr(prefs, "smooth_biome_blend", True) if (resolve_prefs and prefs) else True
        smooth_blend = raw_val if isinstance(raw_val, bool) else True
    else:
        smooth_blend = bool(smooth_blend)

    greedy_mesh = enable_greedy_meshing
    if greedy_mesh is None:
        raw_greedy = getattr(prefs, "enable_greedy_meshing", True) if (resolve_prefs and prefs) else True
        greedy_mesh = raw_greedy if isinstance(raw_greedy, bool) else True
    else:
        greedy_mesh = bool(greedy_mesh)

    if unknown_block_strategy is None and resolve_prefs and prefs is not None:
        unknown_block_strategy = getattr(prefs, "unknown_block_strategy", "FALLBACK_CUBE")

    config = build_mesher_config(
        mtk,
        enable_ao=enable_ao,
        mesh_fluids=mesh_fluids,
        z_up=True,
        origin_anchor=origin_anchor,
        weld_mode=weld_mode,
        num_threads=num_threads,
        atlas=atlas,
        biome_resolver=biome_resolver,
        ctm_solver=ctm_solver,
        colormaps=colormaps,
        enable_animated_textures=anim_tex_enabled,
        smooth_biome_blend=smooth_blend,
        enable_greedy_meshing=greedy_mesh,
        unknown_block_strategy=unknown_block_strategy,
    )

    if skin_cache_dir is None:
        try:
            from .assets import get_cache_dir
            sc = get_cache_dir(prefs if resolve_prefs else None) / "skins"
            sc.mkdir(parents=True, exist_ok=True)
            skin_cache_dir = str(sc)
        except Exception as e:
            logger.debug("Failed configuring skin cache dir in save bridge: %s", e)

    call_kwargs: Dict[str, Any] = {
        "world_dir": target_path,
        "dimension": dimension,
        "min_block": min_block,
        "max_block": max_block,
        "config": config,
        "model_db": model_db,
        "num_threads": num_threads,
        "force": force,
    }
    if skin_cache_dir is not None:
        call_kwargs["skin_cache_dir"] = skin_cache_dir
    if cache_package_path is not None:
        call_kwargs["cache_package_path"] = cache_package_path

    resolved_assets = {
        "model_db": model_db,
        "atlas": atlas,
        "biome_resolver": biome_resolver,
        "colormaps": colormaps,
    }
    return call_kwargs, resolved_assets


def load_and_mesh_minecraft_save(
    world_dir: str | Path,
    dimension: str = "overworld",
    min_block: Tuple[int, int, int] = (-64, -64, -64),
    max_block: Tuple[int, int, int] = (64, 320, 64),
    prefs=None,
    model_db: Optional[Any] = None,
    atlas: Optional[Any] = None,
    biome_resolver: Optional[Any] = None,
    enable_ao: bool = True,
    mesh_fluids: bool = True,
    weld_mode: str = "manifold",
    origin_anchor: Optional[Tuple[float, float, float]] = None,
    num_threads: Optional[int] = None,
    progress_callback: Optional[Any] = None,
    enable_ctm: bool = True,
    enable_animated_textures: Optional[bool] = None,
    ctm_solver: Optional[Any] = None,
    skin_cache_dir: Optional[str] = None,
    cache_package_path: Optional[str] = None,
    resolve_prefs: bool = True,
    resolve_ctm: bool = True,
    colormaps: Optional[Any] = None,
    force: bool = False,
    unknown_block_strategy: Optional[str] = None,
    smooth_biome_blend: Optional[bool] = None,
    enable_greedy_meshing: Optional[bool] = None,
    expected_content_hash: Optional[str] = None,
) -> Tuple[Any, Dict[str, Any], Any, float]:
    """
    Directly streams and meshes a bounded 3D selection from an Anvil save.
    Returns (mesh_data, level_meta_dict, storage, elapsed_ms).
    When `expected_content_hash` matches the zero-decompression selection fingerprint,
    `mesh_data` and `storage` are `None` and `level_meta_dict["skipped"]` is `True`.
    """
    mtk = require_libmtk("load_and_mesh_minecraft_save")
    call_kwargs, _ = _resolve_save_call_kwargs(
        mtk,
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
        num_threads=num_threads,
        enable_ctm=enable_ctm,
        enable_animated_textures=enable_animated_textures,
        ctm_solver=ctm_solver,
        skin_cache_dir=skin_cache_dir,
        cache_package_path=cache_package_path,
        resolve_prefs=resolve_prefs,
        resolve_ctm=resolve_ctm,
        colormaps=colormaps,
        force=force,
        unknown_block_strategy=unknown_block_strategy,
        smooth_biome_blend=smooth_biome_blend,
        enable_greedy_meshing=enable_greedy_meshing,
    )

    wrapped_cb = None
    if progress_callback is not None:
        from .progress import wrap_progress_callback
        wrapped_cb = wrap_progress_callback(progress_callback)
    call_kwargs["callback"] = wrapped_cb
    if expected_content_hash:
        call_kwargs["expected_content_hash"] = str(expected_content_hash)

    t0 = time.perf_counter()
    mesh_data, level_meta, storage = mtk.load_and_mesh_minecraft_save(**call_kwargs)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    if mesh_data is not None and getattr(mesh_data, "profile", None) is not None:
        from .diagnostics import record_operation_profile

        record_operation_profile(f"Import Save ({dimension})", mesh_data.profile)

    return mesh_data, _level_meta_to_dict(level_meta), storage, elapsed_ms


def start_save_region_stream(
    world_dir: str | Path,
    dimension: str = "overworld",
    min_block: Tuple[int, int, int] = (-64, -64, -64),
    max_block: Tuple[int, int, int] = (64, 320, 64),
    region_chunks: int = 4,
    center_chunk: Optional[Tuple[int, int]] = None,
    include_point_cloud: bool = True,
    buffer_capacity: int = 4,
    prefs=None,
    model_db: Optional[Any] = None,
    atlas: Optional[Any] = None,
    biome_resolver: Optional[Any] = None,
    enable_ao: bool = True,
    mesh_fluids: bool = True,
    weld_mode: str = "manifold",
    origin_anchor: Optional[Tuple[float, float, float]] = None,
    num_threads: Optional[int] = None,
    progress_callback: Optional[Any] = None,
    enable_ctm: bool = True,
    enable_animated_textures: Optional[bool] = None,
    ctm_solver: Optional[Any] = None,
    skin_cache_dir: Optional[str] = None,
    cache_package_path: Optional[str] = None,
    resolve_prefs: bool = True,
    resolve_ctm: bool = True,
    colormaps: Optional[Any] = None,
    force: bool = False,
    unknown_block_strategy: Optional[str] = None,
    smooth_biome_blend: Optional[bool] = None,
    enable_greedy_meshing: Optional[bool] = None,
    existing_region_hashes: Optional[Dict[Tuple[int, int], str]] = None,
) -> Tuple[Any, Dict[str, Any], float]:
    """
    Starts a bounded rolling-context save region stream directly from Anvil `.mca` files
    without loading or caching the full selection upfront.
    Returns `(stream_task, level_meta_dict, setup_ms)`.
    """
    mtk = require_libmtk("start_save_region_stream")
    call_kwargs, _ = _resolve_save_call_kwargs(
        mtk,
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
        num_threads=num_threads,
        enable_ctm=enable_ctm,
        enable_animated_textures=enable_animated_textures,
        ctm_solver=ctm_solver,
        skin_cache_dir=skin_cache_dir,
        cache_package_path=cache_package_path,
        resolve_prefs=resolve_prefs,
        resolve_ctm=resolve_ctm,
        colormaps=colormaps,
        force=force,
        unknown_block_strategy=unknown_block_strategy,
        smooth_biome_blend=smooth_biome_blend,
        enable_greedy_meshing=enable_greedy_meshing,
    )
    call_kwargs["region_chunks"] = int(region_chunks)
    call_kwargs["center_chunk"] = center_chunk
    call_kwargs["include_point_cloud"] = bool(include_point_cloud)
    call_kwargs["buffer_capacity"] = int(buffer_capacity)
    if existing_region_hashes:
        call_kwargs["existing_region_hashes"] = {
            (int(k[0]), int(k[1])): str(v)
            for k, v in existing_region_hashes.items()
            if v
        }

    t0 = time.perf_counter()
    stream_task, level_meta = mtk.start_save_region_stream(**call_kwargs)
    setup_ms = (time.perf_counter() - t0) * 1000.0
    if progress_callback is not None:
        try:
            from .progress import ProgressReport

            total_regions = max(1, int(getattr(stream_task, "total_regions", 1)))
            progress_callback(
                ProgressReport(
                    stage="stream_regions",
                    current=0,
                    total=total_regions,
                    message=f"Streaming {total_regions} regions ({dimension})",
                    percent=100.0,
                )
            )
        except Exception:
            pass
    return stream_task, _level_meta_to_dict(level_meta), setup_ms


def normalize_dimension(raw_dim: Optional[str]) -> str:
    """Normalizes a Minecraft dimension identifier via Rust `mtk-save`."""
    mtk = require_libmtk("normalize_dimension")
    if raw_dim is not None and not isinstance(raw_dim, str):
        raw_dim = None
    return mtk.normalize_dimension(raw_dim)


def resolve_world_directory(path: str | Path | None) -> Optional[Path]:
    """Resolves the root directory of a Minecraft save via Rust `mtk-save`."""
    if not path:
        return None
    mtk = require_libmtk("resolve_world_directory")
    resolved = mtk.resolve_world_directory(str(path))
    return Path(resolved) if resolved else None


def load_yefira_selection_raw(path: str | Path | None) -> Optional[Dict[str, Any]]:
    """Loads raw Yefira selection dict via Rust `mtk-save`."""
    if not path:
        return None
    mtk = require_libmtk("load_yefira_selection")
    raw = mtk.load_yefira_selection(str(path))
    return dict(raw) if raw else None


__all__ = [
    "inspect_minecraft_save",
    "load_and_mesh_minecraft_save",
    "load_yefira_selection_raw",
    "normalize_dimension",
    "resolve_world_directory",
    "start_save_region_stream",
]
