"""
Minecraft Biome & Tinting Bridge (Thin Glue Layer to Rust libmtk Core).
All mathematical calculations, colormap sampling coordinates, model JSON tint parsing,
and multi-threaded mesh attribute generation are executed inside libmtk_py.
"""

from __future__ import annotations

import array
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import numpy as np

from ....bridge.material import (
    get_biome_meta,
    get_all_biomes,
    compute_biome_tint_attributes_paletted as bridge_compute_biome_tint_attributes_paletted,
)
from ....bridge.engine import has_libmtk



from ..cleaner import clean_obsolete_mesh_attributes
from ....bridge.mesh.attribute_schema import (
    ATTR_BIOME_TINT_DATA,
    ATTR_BIOME_TINT_COLOR,
)

# Canonical Tint Type Identifiers imported from Rust SSOT via bridge.material
from ....bridge.material import (
    TINT_TYPE_DRY_FOLIAGE,
    TINT_TYPE_FOLIAGE,
    TINT_TYPE_GRASS,
    TINT_TYPE_HARDCODED,
    TINT_TYPE_NONE,
    TINT_TYPE_WATER,
)


def get_or_load_biome_resolver(
    cache_dir: Optional[Union[str, Path]] = None,
    prefs: Optional[Any] = None,
    pack_stack: Optional[Any] = None,
) -> Any:
    """
    Get a prebaked BiomeResolver instance.
    Prioritizes instant in-memory loading from the compiled `.mtkcache` package.
    """
    from ....bridge.material import BiomeResolver

    # 1. Prioritize instant in-memory loading from .mtkcache package
    from ....bridge.assets import load_biome_resolver_from_cache

    cached_resolver = load_biome_resolver_from_cache(prefs)
    if cached_resolver is not None:
        return cached_resolver

    # 2. Return default BiomeResolver if cache mapping is missing
    return BiomeResolver()


def get_biome_colors(
    biome_name: str,
    pack_stack: Any = None,
    custom_temp: Optional[float] = None,
    custom_humidity: Optional[float] = None,
    custom_grass: Optional[List[float]] = None,
    custom_foliage: Optional[List[float]] = None,
    custom_dry_foliage: Optional[List[float]] = None,
    custom_water: Optional[List[float]] = None,
    has_custom_grass: bool = False,
    has_custom_foliage: bool = False,
    has_custom_dry_foliage: bool = False,
    colormaps: Optional[Any] = None,
) -> Dict[str, Any]:
    """Retrieve canonical metadata, temperature, humidity, and Linear RGBA colors from Rust core."""
    if not has_libmtk():
        raise RuntimeError("libmtk is required for biome calculations")

    meta = get_biome_meta(biome_name)
    if biome_name.upper() == "CUSTOM":
        temp = custom_temp if custom_temp is not None else meta["temperature"]
        hum = custom_humidity if custom_humidity is not None else meta["humidity"]
        meta["temperature"] = temp
        meta["humidity"] = hum

        # Sample resident colormaps in Rust for base colors
        from ....bridge.material import sample_colormap_colors

        if sample_colormap_colors is not None:
            try:
                if colormaps is None:
                    try:
                        from ....bridge.assets import load_colormaps_from_cache
                        colormaps = load_colormaps_from_cache()
                    except Exception:
                        pass
                sampled = sample_colormap_colors(temp, hum, colormaps=colormaps)
                if "grass_linear" in sampled:
                    meta["grass_linear"] = sampled["grass_linear"]
                if "foliage_linear" in sampled:
                    meta["foliage_linear"] = sampled["foliage_linear"]
                if "dry_foliage_linear" in sampled:
                    meta["dry_foliage_linear"] = sampled["dry_foliage_linear"]
                if "grass_hex" in sampled:
                    meta["grass_hex"] = sampled["grass_hex"]
                if "foliage_hex" in sampled:
                    meta["foliage_hex"] = sampled["foliage_hex"]
                if "dry_foliage_hex" in sampled:
                    meta["dry_foliage_hex"] = sampled["dry_foliage_hex"]
            except Exception:
                pass

        if has_custom_grass and custom_grass is not None:
            meta["grass_linear"] = list(custom_grass)
        if has_custom_foliage and custom_foliage is not None:
            meta["foliage_linear"] = list(custom_foliage)
        if has_custom_dry_foliage and custom_dry_foliage is not None:
            meta["dry_foliage_linear"] = list(custom_dry_foliage)
        if custom_water is not None:
            meta["water_linear"] = list(custom_water)

        meta["has_custom_grass"] = has_custom_grass
        meta["has_custom_foliage"] = has_custom_foliage
        meta["has_custom_dry_foliage"] = has_custom_dry_foliage

    return meta


def compute_biome_tint_attributes_paletted(
    palette: List[str],
    face_indices: Any,
    biome_preset: Union[str, List[Tuple[str, float]]] = "PLAINS",
    resolver: Optional[Any] = None,
    custom_temp: Optional[float] = None,
    custom_humidity: Optional[float] = None,
    custom_grass: Optional[List[float]] = None,
    custom_foliage: Optional[List[float]] = None,
    custom_dry_foliage: Optional[List[float]] = None,
    custom_water: Optional[List[float]] = None,
    has_custom_grass: bool = False,
    has_custom_foliage: bool = False,
    has_custom_dry_foliage: bool = False,
    face_biomes: Optional[List[str]] = None,
) -> Tuple[Any, Any]:
    """Palette-native biome tint computation; never expands per-face strings."""
    return bridge_compute_biome_tint_attributes_paletted(
        palette,
        face_indices,
        biome_preset=biome_preset,
        resolver=resolver,
        custom_temp=custom_temp,
        custom_humidity=custom_humidity,
        custom_grass=custom_grass,
        custom_foliage=custom_foliage,
        custom_dry_foliage=custom_dry_foliage,
        custom_water=custom_water,
        has_custom_grass=has_custom_grass,
        has_custom_foliage=has_custom_foliage,
        has_custom_dry_foliage=has_custom_dry_foliage,
        face_biomes=face_biomes,
    )


def apply_biome_tint_attributes(
    mesh: Any,
    packed_tint_data: List[List[float]],
    tint_colors: List[List[float]],
) -> None:
    """Write Rust-computed biome tint data and color vectors directly to Blender mesh face attributes."""
    if not hasattr(mesh, "attributes") or not hasattr(mesh, "polygons"):
        return

    num_polys = len(mesh.polygons)
    target_len = len(packed_tint_data)
    if target_len == 0 or num_polys != target_len:
        return

    # 1. ATTR_BIOME_TINT_DATA (FLOAT_COLOR, domain=FACE)
    attr_data = mesh.attributes.get(ATTR_BIOME_TINT_DATA)
    if attr_data is not None and (getattr(attr_data, "domain", None) != "FACE" or len(attr_data.data) != target_len):
        try:
            mesh.attributes.remove(attr_data)
        except Exception:
            pass
        attr_data = None
    if attr_data is None:
        try:
            attr_data = mesh.attributes.new(name=ATTR_BIOME_TINT_DATA, type="FLOAT_COLOR", domain="FACE")
        except Exception:
            attr_data = None
    if attr_data and len(attr_data.data) == target_len:
        if isinstance(packed_tint_data, np.ndarray):
            flat_data = np.ascontiguousarray(packed_tint_data, dtype=np.float32).ravel()
        else:
            flat_data = array.array("f", [c for val in packed_tint_data for c in val])
        attr_data.data.foreach_set("color", flat_data)

    # 2. ATTR_BIOME_TINT_COLOR (FLOAT_COLOR, domain=CORNER)
    attr_col = mesh.attributes.get(ATTR_BIOME_TINT_COLOR)
    num_loops = len(mesh.loops) if hasattr(mesh, "loops") else (num_polys * 4)
    if attr_col is not None and getattr(attr_col, "domain", None) not in ("CORNER", "FACE"):
        try:
            mesh.attributes.remove(attr_col)
        except Exception:
            pass
        attr_col = None
    if attr_col is None:
        try:
            attr_col = mesh.attributes.new(name=ATTR_BIOME_TINT_COLOR, type="FLOAT_COLOR", domain="CORNER")
        except Exception:
            attr_col = None
    if attr_col:
        is_corner = getattr(attr_col, "domain", None) == "CORNER"
        if isinstance(tint_colors, np.ndarray):
            raw_arr = np.ascontiguousarray(tint_colors, dtype=np.float32)
        else:
            raw_arr = np.array(tint_colors, dtype=np.float32)
        if is_corner:
            if raw_arr.size == num_loops * 4:
                flat_col = raw_arr.ravel()
            else:
                flat_col = np.repeat(raw_arr.reshape(num_polys, 4), 4, axis=0).ravel()
        else:
            flat_col = raw_arr.ravel()
        attr_col.data.foreach_set("color", flat_col)

    # 3. Purge retired legacy attributes (e.g. mtk_colormap_uv).
    clean_obsolete_mesh_attributes(mesh)


# Canonical list of UI dropdown enum items generated lazily from libmtk.
# Index 2 is pinned to "PLAINS" so Blender EnumProperty(items=get_biome_enum_items, default=2)
# always resolves to "PLAINS" without eagerly loading libmtk_py at import time.
_BIOME_ENUM_CACHE: Optional[List[Tuple[str, str, str]]] = None
_BIOME_ENUM_HAS_NATIVE: bool = False
DEFAULT_BIOME_ENUM_INDEX: int = 2


def _get_biome_enum_items() -> List[Tuple[str, str, str]]:
    items: List[Tuple[str, str, str]] = [
        ("WORLD", "World Biome (3D)", "Use true 3D Minecraft world biomes with 5x5 smooth blending"),
        ("CUSTOM", "Custom", "Custom Biome (Temperature / Humidity & Color Overrides)"),
    ]
    if not has_libmtk():
        items.append(("PLAINS", "Plains", "Plains Biome (requires native engine)"))
        return items
    biomes = get_all_biomes()
    plains_item: Optional[Tuple[str, str, str]] = None
    rest: List[Tuple[str, str, str]] = []
    for b in biomes:
        entry = (b["id"].upper(), b["name"], f"{b['name']} Biome ({b['temperature']} / {b['humidity']})")
        if entry[0] == "PLAINS" and plains_item is None:
            plains_item = entry
        else:
            rest.append(entry)
    items.append(plains_item or ("PLAINS", "Plains", "Plains Biome"))
    items.extend(rest)
    return items


def get_biome_enum_items(_self: Any = None, _context: Any = None) -> List[Tuple[str, str, str]]:
    """Lazy, strongly-cached EnumProperty items callback for Minecraft biomes."""
    global _BIOME_ENUM_CACHE, _BIOME_ENUM_HAS_NATIVE
    native_ready = bool(has_libmtk())
    if _BIOME_ENUM_CACHE is None or (native_ready and not _BIOME_ENUM_HAS_NATIVE):
        _BIOME_ENUM_CACHE = _get_biome_enum_items()
        _BIOME_ENUM_HAS_NATIVE = native_ready
    return _BIOME_ENUM_CACHE


def __getattr__(name: str) -> Any:
    if name == "BIOME_ENUM_ITEMS":
        return get_biome_enum_items()
    if name == "BiomeResolver":
        from ....bridge.material import BiomeResolver

        return BiomeResolver
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")
