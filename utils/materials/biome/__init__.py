"""
Biome palette lookup, hardcoded tint resolution, and color-space conversion.
"""

from .biome import (
    TINT_TYPE_NONE,
    TINT_TYPE_GRASS,
    TINT_TYPE_FOLIAGE,
    TINT_TYPE_WATER,
    TINT_TYPE_HARDCODED,
    TINT_TYPE_DRY_FOLIAGE,
    get_or_load_biome_resolver,
    get_biome_colors,
    compute_biome_tint_attributes_paletted,
    apply_biome_tint_attributes,
    get_biome_enum_items,
    DEFAULT_BIOME_ENUM_INDEX,
)
import bpy
from .updater import (
    is_mtk_object,
    resolve_biome_targets,
    detect_object_material_mode,
    update_object_biome,
    resolve_and_apply_world_biome_tint,
    mark_world_biome,
    invalidate_mesh_biome_cache,
    clear_biome_updater_cache,
)

def __getattr__(name: str):
    if name == "BIOME_ENUM_ITEMS":
        return get_biome_enum_items()
    if name == "BiomeResolver":
        from ....bridge.material import BiomeResolver

        return BiomeResolver
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


__all__ = [
    "TINT_TYPE_NONE",
    "TINT_TYPE_GRASS",
    "TINT_TYPE_FOLIAGE",
    "TINT_TYPE_WATER",
    "TINT_TYPE_HARDCODED",
    "TINT_TYPE_DRY_FOLIAGE",
    "BiomeResolver",
    "get_biome_colors",
    "compute_biome_tint_attributes_paletted",
    "apply_biome_tint_attributes",
    "get_biome_enum_items",
    "DEFAULT_BIOME_ENUM_INDEX",
    "BIOME_ENUM_ITEMS",
    "is_mtk_object",
    "resolve_biome_targets",
    "detect_object_material_mode",
    "update_object_biome",
    "resolve_and_apply_world_biome_tint",
    "mark_world_biome",
    "invalidate_mesh_biome_cache",
    "clear_biome_updater_cache",
]
