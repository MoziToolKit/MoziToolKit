"""
Single Source of Truth (SSOT) for MoziToolKit world meshing & texture options.

Defines canonical option names, defaults, enum choices, sanitization, and
priority-ordered resolution across:
  Explicit Operator Args > Container PropertyGroup > Object Custom Props > Global Prefs > Defaults.

Pure data helpers only — zero Blender scene/object creation or UI logic.
"""

from __future__ import annotations

import logging
import math
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

from .config_validation import sanitize_bool_property, sanitize_weld_mode

logger = logging.getLogger("MoziToolKit.Bridge.MeshingOptions")

WELD_MODE_ITEMS: Tuple[Tuple[str, str, str], ...] = (
    (
        "manifold",
        "Manifold (Blender)",
        "Weld co-located corners into watertight manifold topology for Blender SSS and modifiers",
    ),
    (
        "per_vertex",
        "Per-Vertex (Web / glTF)",
        "Preserve per-face normals while welding shared coplanar corners for WebGPU, Three.js, and glTF export",
    ),
    (
        "none",
        "None",
        "Keep every polygon corner unshared without vertex welding",
    ),
)

REGION_CHUNKS_ITEMS: Tuple[Tuple[str, str, str], ...] = (
    (
        "0",
        "Unified (Single Mesh)",
        "Single unified mesh object — best for final Cycles/SSS rendering without region seams",
    ),
    (
        "1",
        "1x1 Chunks (16x16 Blocks)",
        "One mesh object per Minecraft chunk column",
    ),
    (
        "2",
        "2x2 Chunks (32x32 Blocks)",
        "Group 2x2 Minecraft chunks per region object",
    ),
    (
        "4",
        "4x4 Chunks (64x64 Blocks)",
        "Default balanced macro-chunk region size for interactive animation and Live Sync",
    ),
    (
        "8",
        "8x8 Chunks (128x128 Blocks)",
        "Coarser region grouping for large worlds",
    ),
    (
        "16",
        "16x16 Chunks (256x256 Blocks)",
        "Very large macro-regions for distant terrain",
    ),
)

_VALID_REGION_CHUNKS = frozenset(item[0] for item in REGION_CHUNKS_ITEMS)

ORIGIN_MODE_ITEMS: Tuple[Tuple[str, str, str], ...] = (
    (
        "bottom_center",
        "Bottom Center (Default)",
        "Compute bottom-center Minecraft world coordinate from initial selection and lock it as container anchor",
    ),
    (
        "manual",
        "Manual World Coords",
        "Lock container origin to an explicit Minecraft world coordinate [X, Y, Z]",
    ),
    (
        "world_origin",
        "Minecraft World Origin",
        "Lock container origin to Minecraft world origin [0, 0, 0]",
    ),
)

_VALID_ORIGIN_MODES = frozenset(item[0] for item in ORIGIN_MODE_ITEMS)
CONTAINER_ANCHOR_PROP = "mtk:anchor_world"


def sanitize_origin_mode(
    value: Any,
    *,
    name: str = "origin_mode",
    default: str = "bottom_center",
    log: Optional[logging.Logger] = None,
) -> str:
    """Normalizes origin_mode to a canonical EnumProperty identifier."""
    if value is None:
        return default
    raw = str(value).strip().lower()
    if raw in _VALID_ORIGIN_MODES:
        return raw
    (log or logger).warning("Invalid %s=%r; falling back to %r", name, value, default)
    return default


def sanitize_origin_anchor(
    value: Any,
    *,
    name: str = "origin_anchor",
    default: Tuple[float, float, float] = (0.0, 0.0, 0.0),
    log: Optional[logging.Logger] = None,
) -> Tuple[float, float, float]:
    """Normalizes an explicit Minecraft world anchor `[X, Y, Z]` to 3 finite floats."""
    if value is None:
        return default
    try:
        seq = list(value)
        if len(seq) == 3:
            vals = (float(seq[0]), float(seq[1]), float(seq[2]))
            if all(math.isfinite(v) for v in vals):
                return vals
    except (TypeError, ValueError):
        pass
    (log or logger).warning("Invalid %s=%r; falling back to %r", name, value, default)
    return default


def read_container_anchor(obj: Optional[Any]) -> Optional[Tuple[float, float, float]]:
    """Reads the locked Minecraft world anchor (`mtk:anchor_world`) from an object, or `None` if unset."""
    if obj is None or not hasattr(obj, "get"):
        return None
    raw = obj.get(CONTAINER_ANCHOR_PROP)
    if raw is None:
        return None
    try:
        seq = list(raw)
        if len(seq) == 3:
            vals = (float(seq[0]), float(seq[1]), float(seq[2]))
            if all(math.isfinite(v) for v in vals):
                return vals
    except (TypeError, ValueError):
        pass
    return None


def write_container_anchor(targets: Iterable[Any], anchor: Tuple[float, float, float]) -> None:
    """Stamps `mtk:anchor_world` across a container root, child meshes, and companion point clouds."""
    safe = sanitize_origin_anchor(anchor)
    payload = [float(safe[0]), float(safe[1]), float(safe[2])]
    for obj in targets:
        if obj is None or not hasattr(obj, "__setitem__"):
            continue
        try:
            obj[CONTAINER_ANCHOR_PROP] = payload
        except Exception as exc:
            logger.debug("Failed writing %s on %s: %s", CONTAINER_ANCHOR_PROP, getattr(obj, "name", ""), exc)


def normalize_bounds_6(bounds: Any) -> Optional[Tuple[int, int, int, int, int, int]]:
    """Normalizes `[min_x, min_y, min_z, size_x, size_y, size_z]` or `(min_block, max_block)` to 6-tuple."""
    if bounds is None:
        return None
    try:
        seq = list(bounds)
        if len(seq) == 6:
            mnx, mny, mnz, sx, sy, sz = (int(v) for v in seq)
            if sx > 0 and sy > 0 and sz > 0:
                return (mnx, mny, mnz, sx, sy, sz)
            return None
        if len(seq) == 2:
            a, b = list(seq[0]), list(seq[1])
            if len(a) == 3 and len(b) == 3:
                mnx, mny, mnz = min(int(a[0]), int(b[0])), min(int(a[1]), int(b[1])), min(int(a[2]), int(b[2]))
                mxx, mxy, mxz = max(int(a[0]), int(b[0])), max(int(a[1]), int(b[1])), max(int(a[2]), int(b[2]))
                return (mnx, mny, mnz, mxx - mnx + 1, mxy - mny + 1, mxz - mnz + 1)
    except (TypeError, ValueError):
        pass
    return None


def resolve_bounds_bottom_center(bounds: Any) -> Optional[Tuple[float, float, float]]:
    """Computes the authoritative bottom-center Minecraft coordinate for `bounds` via Rust SSOT."""
    b6 = normalize_bounds_6(bounds)
    if b6 is None:
        return None
    from .engine import get_libmtk

    mtk = get_libmtk()
    if mtk is not None:
        cfg = mtk.MesherConfig(origin_anchor=None)
        res = cfg.resolved_origin_anchor(b6)
        return (float(res[0]), float(res[1]), float(res[2]))
    return (b6[0] + b6[3] / 2.0, float(b6[1]), b6[2] + b6[5] / 2.0)


def resolve_origin_anchor_for_bounds(
    origin_mode: str = "bottom_center",
    manual_anchor: Any = (0.0, 0.0, 0.0),
    *,
    bounds: Any = None,
    existing_anchor: Optional[Tuple[float, float, float]] = None,
) -> Optional[Tuple[float, float, float]]:
    """
    Resolves the concrete Minecraft world anchor `[X, Y, Z]` (or `None` when bounds are not yet
    known for `bottom_center`, e.g. Live Sync before its first baseline):
      1. Locked `existing_anchor` wins (prevents drift on refresh / Live Sync selection resize).
      2. `"world_origin"` -> `(0.0, 0.0, 0.0)`.
      3. `"manual"` -> `sanitize_origin_anchor(manual_anchor)`.
      4. `"bottom_center"` -> `resolve_bounds_bottom_center(bounds)` (or `None` if bounds unknown).
    """
    if existing_anchor is not None:
        return sanitize_origin_anchor(existing_anchor)
    mode = sanitize_origin_mode(origin_mode)
    if mode == "world_origin":
        return (0.0, 0.0, 0.0)
    if mode == "manual":
        return sanitize_origin_anchor(manual_anchor)
    return resolve_bounds_bottom_center(bounds)


def mc_to_blender_local(
    mc_pos: Tuple[float, float, float],
    anchor: Tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> Tuple[float, float, float]:
    """Converts a Minecraft world position into Blender local Z-up coordinates relative to `anchor` via Rust SSOT."""
    from .engine import get_libmtk

    safe_anchor = sanitize_origin_anchor(anchor)
    mtk = get_libmtk()
    if mtk is not None:
        cfg = mtk.MesherConfig(origin_anchor=safe_anchor, z_up_coordinates=True)
        res = cfg.transform_position(float(mc_pos[0]), float(mc_pos[1]), float(mc_pos[2]))
        return (float(res[0]), float(res[1]), float(res[2]))
    dx = float(mc_pos[0]) - safe_anchor[0]
    dy = float(mc_pos[1]) - safe_anchor[1]
    dz = float(mc_pos[2]) - safe_anchor[2]
    return (dx, -dz, dy)


def blender_local_to_mc(
    local_pos: Tuple[float, float, float],
    anchor: Tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> Tuple[float, float, float]:
    """Converts a Blender local Z-up position relative to `anchor` back into Minecraft world coordinates via Rust SSOT."""
    from .engine import get_libmtk

    safe_anchor = sanitize_origin_anchor(anchor)
    mtk = get_libmtk()
    if mtk is not None:
        cfg = mtk.MesherConfig(origin_anchor=safe_anchor, z_up_coordinates=True)
        res = cfg.inverse_transform_position(float(local_pos[0]), float(local_pos[1]), float(local_pos[2]))
        return (float(res[0]), float(res[1]), float(res[2]))
    return (
        float(local_pos[0]) + safe_anchor[0],
        float(local_pos[2]) + safe_anchor[1],
        -float(local_pos[1]) + safe_anchor[2],
    )


def sanitize_region_chunks(
    value: Any,
    *,
    name: str = "region_chunks",
    default: str = "4",
    log: Optional[logging.Logger] = None,
) -> str:
    """Normalizes region_chunks (int or str) to a canonical EnumProperty identifier."""
    if value is None:
        return default
    raw = str(int(value)) if isinstance(value, (int, float)) and not isinstance(value, bool) else str(value).strip()
    if raw in _VALID_REGION_CHUNKS:
        return raw
    (log or logger).warning("Invalid %s=%r; falling back to %r", name, value, default)
    return default


def parse_region_chunks(value: Any, default: int = 0) -> int:
    """Parses a region_chunks option into an integer (0 = Unified, >=1 = Region chunks)."""
    if value is None:
        return default
    try:
        parsed = int(str(value).strip())
        return parsed if parsed >= 0 else default
    except (ValueError, TypeError):
        return default


MESHING_OPTION_DEFAULTS: Dict[str, Any] = {
    "enable_ao": True,
    "mesh_fluids": True,
    "weld_mode": "manifold",
    "region_chunks": "4",
    "origin_mode": "bottom_center",
    "origin_anchor": (0.0, 0.0, 0.0),
    "enable_ctm": True,
    "enable_animated_textures": True,
    "smooth_biome_blend": True,
    "enable_greedy_meshing": True,
}

MESHING_OPTION_KEYS: Tuple[str, ...] = tuple(MESHING_OPTION_DEFAULTS.keys())

# Secondary custom property keys used on Scene / Live Sync containers
_ALT_CUSTOM_PROP_KEYS: Dict[str, Tuple[str, ...]] = {
    "origin_anchor": (CONTAINER_ANCHOR_PROP,),
    "enable_animated_textures": ("mtk:enable_animated_textures",),
}


def custom_prop_key(option_name: str) -> str:
    """Returns the canonical Blender object custom property key for a meshing option."""
    return f"mtk_{option_name}"


def sanitize_meshing_option(
    name: str,
    value: Any,
    *,
    log_name: Optional[str] = None,
    log: Optional[logging.Logger] = None,
) -> Any:
    """Sanitizes a single meshing option value against its canonical type and default."""
    if name not in MESHING_OPTION_DEFAULTS:
        raise KeyError(f"Unknown meshing option: {name!r}")
    default = MESHING_OPTION_DEFAULTS[name]
    display_name = log_name or name
    if name == "weld_mode":
        return sanitize_weld_mode(value, name=display_name, default=default, log=log or logger)
    if name == "region_chunks":
        return sanitize_region_chunks(value, name=display_name, default=str(default), log=log or logger)
    if name == "origin_mode":
        return sanitize_origin_mode(value, name=display_name, default=str(default), log=log or logger)
    if name == "origin_anchor":
        return sanitize_origin_anchor(value, name=display_name, default=tuple(default), log=log or logger)
    return sanitize_bool_property(display_name, value, bool(default), log=log or logger)


def read_meshing_options_from_prefs(
    prefs: Optional[Any],
    *,
    log: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Reads all canonical meshing defaults from AddonPreferences, falling back cleanly."""
    result: Dict[str, Any] = {}
    for key, default in MESHING_OPTION_DEFAULTS.items():
        if prefs is not None and hasattr(prefs, key):
            raw = getattr(prefs, key)
            result[key] = sanitize_meshing_option(key, raw, log=log)
        else:
            result[key] = default
    return result


def read_meshing_options_from_object(
    obj: Optional[Any],
    *,
    fallback: Optional[Mapping[str, Any]] = None,
    log: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Reads canonical meshing options from an object's `mtk_*` custom properties."""
    base = dict(MESHING_OPTION_DEFAULTS)
    if fallback:
        for key in MESHING_OPTION_KEYS:
            if key in fallback and fallback[key] is not None:
                base[key] = sanitize_meshing_option(key, fallback[key], log=log)

    if obj is None or not hasattr(obj, "get"):
        return base

    for key in MESHING_OPTION_KEYS:
        primary = custom_prop_key(key)
        prop_name = primary
        raw = obj.get(primary)
        if raw is None:
            for alt_key in _ALT_CUSTOM_PROP_KEYS.get(key, ()):
                raw = obj.get(alt_key)
                if raw is not None:
                    prop_name = alt_key
                    break
        if raw is not None:
            base[key] = sanitize_meshing_option(key, raw, log_name=prop_name, log=log)
    return base


def write_meshing_options_to_object(
    obj: Optional[Any],
    options: Mapping[str, Any],
    *,
    log: Optional[logging.Logger] = None,
) -> None:
    """Persists canonical meshing options onto a Blender object as `mtk_*` custom properties."""
    if obj is None or not hasattr(obj, "__setitem__"):
        return
    for key in MESHING_OPTION_KEYS:
        if key not in options or options[key] is None:
            continue
        val = sanitize_meshing_option(key, options[key], log=log)
        try:
            if key in ("weld_mode", "region_chunks", "origin_mode"):
                obj[custom_prop_key(key)] = str(val)
            elif key == "origin_anchor":
                obj[custom_prop_key(key)] = [float(val[0]), float(val[1]), float(val[2])]
            else:
                obj[custom_prop_key(key)] = bool(val)
        except Exception as exc:
            (log or logger).debug("Failed writing %s to object %s: %s", key, getattr(obj, "name", ""), exc)


def read_meshing_options_from_props(
    props: Optional[Any],
    *,
    fallback: Optional[Mapping[str, Any]] = None,
    log: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Reads canonical meshing options from a Blender PropertyGroup or Operator instance."""
    base = dict(MESHING_OPTION_DEFAULTS)
    if fallback:
        for key in MESHING_OPTION_KEYS:
            if key in fallback and fallback[key] is not None:
                base[key] = sanitize_meshing_option(key, fallback[key], log=log)

    if props is None:
        return base

    for key in MESHING_OPTION_KEYS:
        if hasattr(props, key):
            raw = getattr(props, key)
            if raw is not None:
                base[key] = sanitize_meshing_option(key, raw, log=log)
    return base


def resolve_meshing_options(
    *,
    explicit: Optional[Mapping[str, Any]] = None,
    props: Optional[Any] = None,
    obj: Optional[Any] = None,
    secondary_obj: Optional[Any] = None,
    prefs: Optional[Any] = None,
    log: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """
    Resolves all canonical meshing options with strict priority:
      explicit > props > obj > secondary_obj > prefs > MESHING_OPTION_DEFAULTS.
    """
    resolved = read_meshing_options_from_prefs(prefs, log=log)

    if secondary_obj is not None and hasattr(secondary_obj, "get"):
        resolved = read_meshing_options_from_object(secondary_obj, fallback=resolved, log=log)

    if obj is not None and hasattr(obj, "get"):
        resolved = read_meshing_options_from_object(obj, fallback=resolved, log=log)

    if props is not None:
        resolved = read_meshing_options_from_props(props, fallback=resolved, log=log)

    if explicit:
        for key in MESHING_OPTION_KEYS:
            if key in explicit and explicit[key] is not None:
                resolved[key] = sanitize_meshing_option(key, explicit[key], log=log)

    return resolved


def sync_meshing_options_to_target(
    target: Any,
    options: Mapping[str, Any],
    *,
    log: Optional[logging.Logger] = None,
) -> None:
    """Assigns canonical meshing option values onto an Operator or PropertyGroup instance."""
    if target is None:
        return
    for key in MESHING_OPTION_KEYS:
        if key not in options or options[key] is None or not hasattr(target, key):
            continue
        val = sanitize_meshing_option(key, options[key], log=log)
        try:
            setattr(target, key, val)
        except Exception as exc:
            (log or logger).debug("Failed assigning %s=%r on %r: %s", key, val, target, exc)


__all__ = [
    "WELD_MODE_ITEMS",
    "REGION_CHUNKS_ITEMS",
    "ORIGIN_MODE_ITEMS",
    "CONTAINER_ANCHOR_PROP",
    "MESHING_OPTION_DEFAULTS",
    "MESHING_OPTION_KEYS",
    "custom_prop_key",
    "sanitize_region_chunks",
    "parse_region_chunks",
    "sanitize_origin_mode",
    "sanitize_origin_anchor",
    "read_container_anchor",
    "write_container_anchor",
    "normalize_bounds_6",
    "resolve_bounds_bottom_center",
    "resolve_origin_anchor_for_bounds",
    "mc_to_blender_local",
    "blender_local_to_mc",
    "sanitize_meshing_option",
    "read_meshing_options_from_prefs",
    "read_meshing_options_from_object",
    "write_meshing_options_to_object",
    "read_meshing_options_from_props",
    "resolve_meshing_options",
    "sync_meshing_options_to_target",
]
