"""
MoziToolKit Material & Biome Bridge Package.
Encapsulates high-performance Rust core (libmtk_py) routines for material name resolution,
UV remapping, atlas metadata, and Biome color/tint generation.
"""

from __future__ import annotations

from typing import Any

from ..engine import get_libmtk, require_libmtk
from .biome import (
    TINT_TYPE_DRY_FOLIAGE,
    TINT_TYPE_FOLIAGE,
    TINT_TYPE_GRASS,
    TINT_TYPE_HARDCODED,
    TINT_TYPE_NONE,
    TINT_TYPE_WATER,
    compute_biome_tint_attributes_paletted,
    compute_mesh_biome_attributes_from_storage,
    get_all_biomes,
    get_biome_meta,
    reapply_uniform_biome_tint,
    sample_colormap_colors,
)
from .resolve import (
    get_chunk_texture_specs,
    load_baked_atlas_from_json,
    normalize_banner_pattern,
    resolve_chunk_texture_sources,
)


def is_material_bridge_available() -> bool:
    """Check if native libmtk_py material and biome functions are loaded."""
    return get_libmtk() is not None


def __getattr__(name: str) -> Any:
    mtk = get_libmtk()
    if name in ("BiomeResolver", "BakedAtlas"):
        if mtk is None:
            require_libmtk("material & biome bridge")
        val = getattr(mtk, name, None)
        if val is None:
            raise AttributeError(f"libmtk_py does not expose '{name}'")
        return val
    if name.startswith("TINT_TYPE_"):
        if mtk is None:
            require_libmtk("material & biome bridge")
        return getattr(mtk, name)
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


__all__ = [
    "is_material_bridge_available",
    "BiomeResolver",
    "get_biome_meta",
    "sample_colormap_colors",
    "get_all_biomes",
    "compute_biome_tint_attributes_paletted",
    "compute_mesh_biome_attributes_from_storage",
    "reapply_uniform_biome_tint",
    "normalize_banner_pattern",
    "BakedAtlas",
    "load_baked_atlas_from_json",
    "get_chunk_texture_specs",
    "resolve_chunk_texture_sources",
    "TINT_TYPE_NONE",
    "TINT_TYPE_GRASS",
    "TINT_TYPE_FOLIAGE",
    "TINT_TYPE_WATER",
    "TINT_TYPE_HARDCODED",
    "TINT_TYPE_DRY_FOLIAGE",
]
