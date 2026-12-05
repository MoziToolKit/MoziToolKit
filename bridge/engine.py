"""
MoziToolKit Native Rust Engine Bridge & Dependency Loader.

Single authoritative access point for the underlying libmtk Rust core (libmtk_py).
Unifies dynamic loading across both Development Mode (dev/loader.py direct .so)
and Release Mode (Blender 4.2+ native extension wheels).
"""

from __future__ import annotations

import logging
import sys
from typing import Any, Dict, Optional

logger = logging.getLogger("MoziToolKit.Bridge.Engine")

_libmtk: Optional[Any] = None
_libmtk_dna: Optional[Any] = None
_api_error: Optional[str] = None
_dna_api_error: Optional[str] = None

# Integer ABI/API contract expected from libmtk_py. Bump together with
# `bindings/mtk-py/src/lib.rs::API_VERSION` whenever the Python surface changes
# incompatibly.
#
# v2: removed the dead `cached_*` kwargs from `LiveSyncSession.start()` and the
#     singular `dynamic_entity_atlas` accessors in favour of `dynamic_entity_atlases`.
# v3: dropped the continuous visual entity surface, tightened attribute buffer format
#     validation, and standardized on `set_thread_count` / `threading_info` /
#     `newest_cache_package` / `MeshData.materials_are_slots`.
# v4: added `MesherConfig.allow_network` to gate outbound HTTP skin requests.
# v5: replaced `MesherConfig.weld_vertices` with `weld_mode` ("manifold" | "per_vertex" | "none").
# v9: replaced multi-call `evaluate_cache_status` with canonical `evaluate_stack_readiness`.
# v10: added `CacheLockGuard`, `acquire_cache_lock`, and `cache_lock_status`; `clear_cache_dir`
#      and `precompile_all_assets` enforce active cache locks.
REQUIRED_API_VERSION = 10
# v2: added direct read functions and zero-copy memoryviews (read_f32, as_memoryview_f32, etc.)
REQUIRED_DNA_API_VERSION = 2


def _validate_native_api(module: Any) -> bool:
    """Checks the integer native API contract and records an actionable error."""
    global _api_error
    version = getattr(module, "api_version", None)
    if version is None:
        _api_error = (
            "libmtk_py is missing api_version(); this is a pre-2.0 native build. "
            "Rebuild with 'cargo build --release -p mtk-py --features extension-module' "
            "or reinstall the matching libmtk_py wheel."
        )
        return False
    try:
        actual = int(version())
    except Exception as exc:
        _api_error = f"libmtk_py api_version() failed: {exc}"
        return False
    if actual != REQUIRED_API_VERSION:
        _api_error = (
            f"libmtk_py API version {actual} is incompatible with this addon "
            f"(required {REQUIRED_API_VERSION}). Reinstall the matching libmtk_py wheel "
            "or rebuild the native extension."
        )
        return False
    _api_error = None
    return True


def get_api_error() -> Optional[str]:
    """Returns the last native API validation error, if any."""
    return _api_error


def _accept_native(module: Any) -> Optional[Any]:
    """Caches a native module only when its integer API contract matches."""
    global _libmtk
    if _validate_native_api(module):
        _libmtk = module
        return module
    _libmtk = None
    return None


def _resolve_libmtk() -> Optional[Any]:
    """
    Dynamically resolves libmtk_py module with fallback to development bootstrap.
    Safe across development mode, release extension wheels, and headless unit tests.
    """
    global _libmtk

    # 0. Return cached reference if already resolved
    if _libmtk is not None:
        return _libmtk

    # 1. Check if already present in sys.modules
    if "libmtk_py" in sys.modules and sys.modules["libmtk_py"] is not None:
        return _accept_native(sys.modules["libmtk_py"])

    # 2. Try standard import (works in release wheel, or if dev/lib already in sys.path)
    try:
        import libmtk_py
        accepted = _accept_native(libmtk_py)
        if accepted is not None:
            return accepted
    except ImportError:
        pass

    # 3. Try development environment bootstrap (dev/loader.py) if in dev mode
    try:
        from ..dev import loader
        if loader.setup_dev_environment():
            import libmtk_py
            accepted = _accept_native(libmtk_py)
            if accepted is not None:
                return accepted
    except (ImportError, ValueError, AttributeError):
        pass

    return None


def get_libmtk() -> Optional[Any]:
    """
    Returns the loaded libmtk_py native module, or None if unavailable.
    Attempts lazy resolution and dev environment mounting on demand.
    """
    return _resolve_libmtk()


def has_libmtk() -> bool:
    """Returns True if the native libmtk_py engine is loaded and accessible."""
    return get_libmtk() is not None


def _validate_dna_api(module: Any) -> bool:
    """Checks the standalone host-memory adapter API version."""
    global _dna_api_error
    version = getattr(module, "api_version", None)
    if version is None:
        _dna_api_error = (
            "libmtk_blender_dna is missing api_version(); reinstall the matching "
            "host adapter wheel."
        )
        return False
    try:
        actual = int(version())
    except Exception as exc:
        _dna_api_error = f"libmtk_blender_dna api_version() failed: {exc}"
        return False
    if actual != REQUIRED_DNA_API_VERSION:
        _dna_api_error = (
            f"libmtk_blender_dna API version {actual} is incompatible with this addon "
            f"(required {REQUIRED_DNA_API_VERSION}). Reinstall the matching adapter wheel."
        )
        return False
    _dna_api_error = None
    return True


def get_libmtk_dna() -> Optional[Any]:
    """
    Returns the standalone Blender raw-memory adapter, or None if unavailable.

    The adapter is deliberately independent from ``libmtk_py``. The addon mounts
    it from the extension ``wheels/`` directory or from the development
    ``dev/lib`` directory; it never needs the core wheel to know about it.
    """
    global _libmtk_dna
    if _libmtk_dna is not None:
        return _libmtk_dna

    try:
        import libmtk_blender_dna
    except ImportError:
        try:
            from ..dev import loader
            loader.setup_dev_environment()
            import libmtk_blender_dna
        except (ImportError, ValueError, AttributeError):
            return None

    if not _validate_dna_api(libmtk_blender_dna):
        logger.warning("Standalone Blender DNA adapter disabled: %s", _dna_api_error)
        return None
    _libmtk_dna = libmtk_blender_dna
    return _libmtk_dna


def get_dna_api_error() -> Optional[str]:
    """Returns the last adapter API validation error, if any."""
    return _dna_api_error


def has_libmtk_dna() -> bool:
    """Returns True if the standalone Blender raw-memory adapter is loaded."""
    return get_libmtk_dna() is not None


def require_libmtk(feature: str = "") -> Any:
    """
    Returns the native libmtk_py module, or raises a descriptive RuntimeError.
    Provides actionable guidance depending on dev vs release mode.
    """
    mtk = get_libmtk()
    if mtk is None:
        feat_msg = f" for '{feature}'" if feature else ""
        is_dev = False
        try:
            from ..dev import loader  # noqa: F401
            is_dev = True
        except (ImportError, ValueError):
            pass

        if is_dev:
            hint = (
                "Development Mode: Rust core binary (.so / .pyd) is missing or uncompiled.\n"
                "Run 'cargo build --release -p mtk-py --features extension-module' in libmozitoolkit,\n"
                "or check MoziToolKit/dev/lib/libmtk_py.so."
            )
        else:
            hint = (
                "Release Mode: The libmtk_py native extension wheel is missing or incompatible.\n"
                "Please verify platform compatibility or reinstall the release extension package."
            )
        if _api_error:
            hint = f"{_api_error}\n{hint}"

        raise RuntimeError(
            f"Native libmtk_py engine is not available{feat_msg}.\n{hint}"
        )
    return mtk


def get_engine_info() -> Dict[str, Any]:
    """
    Inspects runtime status, build origin, and capabilities of the native engine.
    Compatible with both development mode and release mode.
    """
    mtk = get_libmtk()
    dna = get_libmtk_dna()
    info = {
        "available": mtk is not None,
        "mode": "Not Found",
        "path": "None",
        "version": "Unknown",
        "api_version": None,
        "dna_available": dna is not None,
        "dna_version": "Unknown",
        "dna_api_version": (
            getattr(dna, "api_version", lambda: None)()
            if dna is not None
            else None
        ),
        "is_dev": False,
    }

    if mtk is not None:
        ver_fn = getattr(mtk, "version", None)
        if callable(ver_fn):
            info["version"] = str(ver_fn())
        elif hasattr(mtk, "__version__"):
            info["version"] = str(getattr(mtk, "__version__"))

        api_fn = getattr(mtk, "api_version", None)
        info["api_version"] = api_fn() if callable(api_fn) else None
        mod_file = getattr(mtk, "__file__", "") or ""
        info["path"] = mod_file

        if "dev/lib" in mod_file or "target/release" in mod_file:
            info["mode"] = "Dev Direct Shared Library (.so)"
            info["is_dev"] = True
        else:
            info["mode"] = "Release Extension Wheel"
            info["is_dev"] = False

    if dna is not None:
        dna_ver_fn = getattr(dna, "version", None)
        if callable(dna_ver_fn):
            info["dna_version"] = str(dna_ver_fn())
        elif hasattr(dna, "__version__"):
            info["dna_version"] = str(getattr(dna, "__version__"))

    return info


def apply_thread_count(prefs=None) -> int:
    """Pushes the add-on thread budget into the native process-wide policy.

    Returns the worker count the native side will actually use. The policy lives in
    `mtk_core::threading`, so one call covers every parallel entry (meshing, save decoding,
    atlas baking, material remapping, prebake) instead of threading `num_threads` through each
    of them.

    `prefs.thread_count == 0` means "policy default", which keeps two cores free for the host
    (`max(1, cores - 2)`).
    """
    mtk = get_libmtk()
    if mtk is None:
        return 0

    raw = getattr(prefs, "thread_count", 0) if prefs is not None else 0
    threads = raw if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0 else 0
    try:
        mtk.set_thread_count(threads)
        info = mtk.threading_info()
        workers = int(info.get("workers", 0))
        logger.debug(
            "Native thread policy: workers=%s override=%s available=%s",
            workers,
            info.get("override"),
            info.get("available"),
        )
        return workers
    except Exception as exc:
        logger.warning("Failed applying native thread budget: %s", exc)
        return 0
