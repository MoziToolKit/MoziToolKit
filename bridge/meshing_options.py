"""
Single Source of Truth (SSOT) for MoziToolKit world meshing & texture options.

Defines canonical option names, defaults, enum choices, sanitization, and
priority-ordered resolution across:
  Explicit Operator Args > Container PropertyGroup > Object Custom Props > Global Prefs > Defaults.

Pure data helpers only — zero Blender scene/object creation or UI logic.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Mapping, Optional, Tuple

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

MESHING_OPTION_DEFAULTS: Dict[str, Any] = {
    "enable_ao": True,
    "mesh_fluids": True,
    "weld_mode": "manifold",
    "origin_centered": True,
    "enable_ctm": True,
    "enable_animated_textures": True,
    "smooth_biome_blend": True,
    "enable_greedy_meshing": False,
}

MESHING_OPTION_KEYS: Tuple[str, ...] = tuple(MESHING_OPTION_DEFAULTS.keys())

# Secondary custom property keys used on Scene / Live Sync containers
_ALT_CUSTOM_PROP_KEYS: Dict[str, Tuple[str, ...]] = {
    "origin_centered": ("mtk:origin_centered",),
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
            obj[custom_prop_key(key)] = str(val) if key == "weld_mode" else bool(val)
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
    "MESHING_OPTION_DEFAULTS",
    "MESHING_OPTION_KEYS",
    "custom_prop_key",
    "sanitize_meshing_option",
    "read_meshing_options_from_prefs",
    "read_meshing_options_from_object",
    "write_meshing_options_to_object",
    "read_meshing_options_from_props",
    "resolve_meshing_options",
    "sync_meshing_options_to_target",
]
