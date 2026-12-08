"""
Bridge: Asset Precompilation & Resource Stack Management Subsystem.
Transfers resource pack configuration from Blender to libmtk (Rust) for
headless Atlas stitching, canonical PBR decoding, and Model baking.
Zero-computation on the Python side: all parsing, packing, image decoding,
and geometric meshing are handled entirely within libmtk.
"""

from __future__ import annotations

from .cache import (
    DEFAULT_MAX_CACHE_SIZE_MB,
    acquire_cache_lock,
    check_cache_dirty,
    ensure_atlas_textures_extracted,
    evaluate_stack_readiness,
    get_active_cache_package_path,
    get_cache_dir,
    get_cache_fingerprint,
    get_cache_lock_status,
    get_cache_manifest,
    get_cache_timestamp,
    get_cached_texture_f32,
    get_cached_texture_rgba,
    get_max_cache_size_mb,
    invalidate_asset_cache_memory,
    load_atlas_mapping_from_cache,
    load_baked_atlas_from_cache,
    load_baked_model_database,
    load_biome_resolver_from_cache,
    load_colormaps_from_cache,
    load_ctm_solver_from_cache,
    open_active_asset_cache,
    prune_cache_dir,
)
from .pack import (
    get_configured_ctm_solver,
    get_configured_pack_paths,
    get_configured_pack_stack,
    get_configured_stack_fingerprint,
    probe_pack_native,
)
from .precompile import precompile_stack, precompile_stack_async


__all__ = [
    "get_configured_pack_paths",
    "get_configured_stack_fingerprint",
    "get_configured_pack_stack",
    "get_configured_ctm_solver",
    "probe_pack_native",
    "evaluate_stack_readiness",
    "precompile_stack",
    "precompile_stack_async",
    "invalidate_asset_cache_memory",
    "get_active_cache_package_path",
    "open_active_asset_cache",
    "load_atlas_mapping_from_cache",
    "get_cached_texture_rgba",
    "get_cached_texture_f32",
    "ensure_atlas_textures_extracted",
    "load_baked_model_database",
    "load_baked_atlas_from_cache",
    "load_biome_resolver_from_cache",
    "load_colormaps_from_cache",
    "load_ctm_solver_from_cache",
    "get_cache_manifest",
    "get_cache_fingerprint",
    "get_cache_timestamp",
    "check_cache_dirty",
    "get_cache_dir",
    "DEFAULT_MAX_CACHE_SIZE_MB",
    "get_max_cache_size_mb",
    "prune_cache_dir",
    "acquire_cache_lock",
    "get_cache_lock_status",
]
