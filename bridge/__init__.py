"""
MoziToolKit Bridge Package.

Pure data marshalling and communication layer between Blender and native Rust engines (libmtk).
Strictly host-agnostic, zero scene-orchestration, and zero-computation.
"""

from .debug import (
    build_debug_world_data,
    generate_debug_world_mesh,
    is_debug_world_available,
    load_debug_world_storage,
)
from .engine import (
    ENGINE_STATE_ERROR,
    ENGINE_STATE_READY,
    ENGINE_STATE_RESTART_REQUIRED,
    get_engine_info,
    get_engine_status,
    get_libmtk,
    has_libmtk,
    is_restart_required,
    require_libmtk,
)
from .assets import (
    check_cache_dirty,
    ensure_atlas_textures_extracted,
    get_active_cache_package_path,
    get_cache_dir,
    get_cache_fingerprint,
    get_cache_manifest,
    get_cache_timestamp,
    get_cached_texture_f32,
    get_cached_texture_rgba,
    get_configured_ctm_solver,
    get_configured_pack_paths,
    get_configured_pack_stack,
    get_configured_stack_fingerprint,
    invalidate_asset_cache_memory,
    load_atlas_mapping_from_cache,
    load_baked_atlas_from_cache,
    load_baked_model_database,
    load_biome_resolver_from_cache,
    load_colormaps_from_cache,
    load_ctm_solver_from_cache,
    open_active_asset_cache,
    precompile_stack,
    precompile_stack_async,
)
from .extrude import (
    generate_random_extrude_heights,
    process_flat_mesh_extrude_repair,
)
from .material import (
    compute_biome_tint_attributes_paletted,
    compute_mesh_biome_attributes_from_storage,
    get_all_biomes,
    get_biome_meta,
    sample_colormap_colors,
    is_material_bridge_available,
    load_baked_atlas_from_json,
    normalize_banner_pattern,
)
from .mesh import (
    BLENDER_TO_MTK_DOMAIN,
    BLENDER_TO_MTK_TYPE,
    MTK_TO_BLENDER_DOMAIN,
    MTK_TO_BLENDER_TYPE,
    extract_mesh_data,
    inject_mesh_data,
)
from .network import (
    ONLINE_ACCESS_DENIED_MESSAGE,
    is_online_access_allowed,
    require_online_access,
)
from .point_cloud import (
    extract_voxel_point_cloud,
    inject_voxel_point_cloud,
)
from .progress import (
    ProgressCallback,
    ProgressReport,
    wrap_progress_callback,
)
from .save import (
    inspect_minecraft_save,
    load_and_mesh_minecraft_save,
)
from .scene import (
    export_scene_package,
    inspect_scene_package,
    load_and_mesh_scene_package,
    read_scene_package,
)
from .subdivide import adaptive_pixel_split_mesh
from .sync import (
    SyncBridgeSession,
    get_sync_bridge_session,
    is_sync_available,
    reset_sync_bridge_session,
)
from .texture import (
    batch_analyze_transparent_faces,
)
from .uv import (
    repair_mesh_fluid_uv_inplace,
    scale_mesh_uvs_inplace,
)
from .world import (
    clear_world_sessions,
    get_world_pipeline_assets,
    get_world_pipeline_colormaps,
    invalidate_world_pipeline_assets,
    mesh_voxel_storage,
    prepare_world_mesh_context,
)

def __getattr__(name: str):
    if name in ("BakedAtlas", "BiomeResolver"):
        from . import material

        return getattr(material, name)
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


__all__ = [
    # Engine
    "ENGINE_STATE_ERROR",
    "ENGINE_STATE_READY",
    "ENGINE_STATE_RESTART_REQUIRED",
    "get_engine_info",
    "get_engine_status",
    "get_libmtk",
    "has_libmtk",
    "is_restart_required",
    "require_libmtk",
    # Assets (Precompile & Cache Read)
    "get_configured_pack_paths",
    "get_configured_stack_fingerprint",
    "get_configured_pack_stack",
    "get_configured_ctm_solver",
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
    # Mesh
    "extract_mesh_data",
    "inject_mesh_data",
    "BLENDER_TO_MTK_DOMAIN",
    "BLENDER_TO_MTK_TYPE",
    "MTK_TO_BLENDER_DOMAIN",
    "MTK_TO_BLENDER_TYPE",
    # Network Permission Gate
    "ONLINE_ACCESS_DENIED_MESSAGE",
    "is_online_access_allowed",
    "require_online_access",
    # Point Cloud (Data streams)
    "extract_voxel_point_cloud",
    "inject_voxel_point_cloud",
    # Extrude
    "generate_random_extrude_heights",
    "process_flat_mesh_extrude_repair",
    # Subdivide
    "adaptive_pixel_split_mesh",
    # Texture
    "batch_analyze_transparent_faces",
    # UV
    "repair_mesh_fluid_uv_inplace",
    "scale_mesh_uvs_inplace",
    # Material
    "is_material_bridge_available",
    "BiomeResolver",
    "get_biome_meta",
    "sample_colormap_colors",
    "get_all_biomes",
    "compute_biome_tint_attributes_paletted",
    "compute_mesh_biome_attributes_from_storage",
    "normalize_banner_pattern",
    "BakedAtlas",
    "load_baked_atlas_from_json",
    # Debug
    "is_debug_world_available",
    "load_debug_world_storage",
    "generate_debug_world_mesh",
    "build_debug_world_data",
    # World (Mesh generation)
    "invalidate_world_pipeline_assets",
    "get_world_pipeline_assets",
    "get_world_pipeline_colormaps",
    "prepare_world_mesh_context",
    "clear_world_sessions",
    "mesh_voxel_storage",
    # Save (Anvil unpacking & meshing)
    "inspect_minecraft_save",
    "load_and_mesh_minecraft_save",
    # Scene Interchange (.mtkscene)
    "export_scene_package",
    "inspect_scene_package",
    "load_and_mesh_scene_package",
    "read_scene_package",
    # Sync (WebSocket LiveSync Client)
    "SyncBridgeSession",
    "get_sync_bridge_session",
    "is_sync_available",
    "reset_sync_bridge_session",
    # Progress
    "ProgressReport",
    "ProgressCallback",
    "wrap_progress_callback",
]
