"""
MoziToolKit Asset Cache Readers Submodule.

Thin Data-In / Data-Out readers over Rust `AssetCache` (which memoizes decoded
models, atlas, biome resolver, colormaps, and CTM solver natively via `OnceLock`).
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, Optional, Tuple

from ..engine import get_libmtk
from .pack import get_configured_stack_fingerprint

logger = logging.getLogger("MoziToolKit.Bridge.Assets.Readers")


def load_atlas_mapping_from_cache(open_cache_fn, prefs=None) -> Optional[Dict[str, Any]]:
    cache = open_cache_fn(prefs)
    if cache is not None:
        try:
            mapping_str = cache.load_atlas_mapping()
            if mapping_str:
                return json.loads(mapping_str)
        except Exception as exc:
            logger.warning("Failed loading atlas mapping from cache container: %s", exc)
    return None


def get_cached_texture_rgba(open_cache_fn, chunk_id: str, prefs=None, flip_y: bool = True) -> Optional[Tuple[int, int, Any]]:
    cache = open_cache_fn(prefs)
    if cache is not None:
        try:
            return cache.read_texture_rgba(chunk_id, flip_v=flip_y)
        except Exception:
            return None
    return None


def get_cached_texture_f32(open_cache_fn, chunk_id: str, prefs=None, flip_y: bool = True) -> Optional[Tuple[int, int, Any]]:
    cache = open_cache_fn(prefs)
    if cache is not None:
        try:
            return cache.read_texture_f32(chunk_id, flip_v=flip_y)
        except Exception:
            pass
    return None


def load_baked_model_database_inner(
    open_cache_fn,
    prefs=None,
    verify_fingerprint: bool = False,
) -> Optional[Any]:
    if get_libmtk() is None:
        return None
    cache = open_cache_fn(prefs)
    if cache is None:
        return None
    if verify_fingerprint:
        current_fp = get_configured_stack_fingerprint(prefs)
        if current_fp and cache.fingerprint != current_fp:
            return None
    try:
        return cache.load_models()
    except Exception as exc:
        logger.warning("Failed loading baked model database: %s", exc)
        return None


def load_baked_atlas_inner(open_cache_fn, prefs=None) -> Optional[Any]:
    if get_libmtk() is None:
        return None
    cache = open_cache_fn(prefs)
    if cache is None:
        return None
    try:
        return cache.load_atlas()
    except Exception as exc:
        logger.warning("Failed loading baked atlas: %s", exc)
        return None


def load_biome_resolver_inner(open_cache_fn, prefs=None) -> Optional[Any]:
    mtk = get_libmtk()
    if mtk is None:
        return None
    cache = open_cache_fn(prefs)
    if cache is not None:
        try:
            resolver = cache.load_biome_resolver()
            if resolver is not None:
                return resolver
        except Exception as exc:
            logger.warning("Failed loading biome resolver: %s", exc)
    try:
        return mtk.BiomeResolver()
    except Exception as exc:
        logger.warning("Failed instantiating default BiomeResolver: %s", exc)
    return None


def load_colormaps_inner(open_cache_fn, prefs=None) -> Optional[Any]:
    if get_libmtk() is None:
        return None
    cache = open_cache_fn(prefs)
    if cache is None:
        return None
    try:
        return cache.load_colormaps()
    except Exception as exc:
        logger.warning("Failed loading colormaps: %s", exc)
        return None


def load_ctm_solver_inner(open_cache_fn, prefs=None) -> Optional[Any]:
    if get_libmtk() is None:
        return None
    cache = open_cache_fn(prefs)
    if cache is None:
        return None
    try:
        return cache.load_ctm_solver()
    except Exception as exc:
        logger.warning("Failed loading CTM solver: %s", exc)
        return None
