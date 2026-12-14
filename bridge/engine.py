"""
MoziToolKit Native Rust Engine Bridge & Dependency Loader.

Single authoritative access point for the underlying libmtk Rust core (libmtk_py).
Unifies dynamic loading across both Development Mode (dev/loader.py direct .so)
and Release Mode (Blender 4.2+ native extension wheels).
"""

from __future__ import annotations

import importlib.metadata
import json
import logging
from pathlib import Path
import re
import sys
from typing import Any, Dict, Optional

try:
    import tomllib
except ImportError:  # pragma: no cover - Blender 4.2+ bundles Python 3.11+
    tomllib = None  # type: ignore[assignment]

logger = logging.getLogger("MoziToolKit.Bridge.Engine")

_libmtk: Optional[Any] = None
_libmtk_dna: Optional[Any] = None
_libmtk_selector: Optional[Any] = None
_api_error: Optional[str] = None
_dna_api_error: Optional[str] = None
_selector_api_error: Optional[str] = None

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
# v11: added `prune_cache_dir` and `max_cache_size_mb` LRU cache capacity enforcement on
#      `precompile_all_assets`.
# v12: added `get_dynamic_entity_slots()` on `VoxelWorld` and `LiveSyncSession`.
# v13: added `MesherConfig.deduplicate_coplanar_faces` (default True for DCC hosts) after
#      moving coplanar/zero-thickness face deduplication from prebake to meshing time.
REQUIRED_API_VERSION = 13
# v2: added direct read functions and zero-copy memoryviews (read_f32, as_memoryview_f32, etc.)
REQUIRED_DNA_API_VERSION = 2
# v1: initial wheel-packaged 3D selector launcher & loopback JSONL IPC contract
# v2: added `skin_cache_dir` (local-only cache hit) and optional `enable_animated_textures`
REQUIRED_SELECTOR_API_VERSION = 2

BUILD_INFO_FILENAME = "build_info.json"
_ADDON_ROOT = Path(__file__).resolve().parent.parent


def _read_manifest_version(addon_root: Path) -> Optional[str]:
    manifest_path = addon_root / "blender_manifest.toml"
    if not manifest_path.is_file():
        return None
    try:
        if tomllib is not None:
            data = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
            ver = data.get("version")
            return str(ver).strip() if ver else None
        match = re.search(r'^\s*version\s*=\s*"([^"]+)"', manifest_path.read_text(encoding="utf-8"), flags=re.MULTILINE)
        return match.group(1).strip() if match else None
    except Exception:
        return None


def _read_build_info(addon_root: Path | None = None) -> tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Load build_info.json if present.

    Returns (data, error). Both are None when running directly from a source
    checkout with dev/ present and no packaged build_info.json.
    """
    root = addon_root or _ADDON_ROOT
    info_path = root / BUILD_INFO_FILENAME
    if not info_path.is_file():
        if (root / "dev").is_dir():
            return None, None
        return None, (
            "Packaged MoziToolKit installation is missing build_info.json. "
            "Reinstall the extension package."
        )
    try:
        data = json.loads(info_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return None, f"Invalid {BUILD_INFO_FILENAME}: {exc}"
    if not isinstance(data, dict):
        return None, f"Invalid {BUILD_INFO_FILENAME}: expected JSON object."
    return data, None


def _read_module_version(module: Any) -> Optional[str]:
    ver_fn = getattr(module, "version", None)
    if callable(ver_fn):
        try:
            val = str(ver_fn()).strip()
            if val:
                return val
        except Exception:
            pass
    attr = getattr(module, "__version__", None)
    if attr is not None:
        val = str(attr).strip()
        if val:
            return val
    return None


def _read_installed_wheel_version(dist_name: str) -> Optional[str]:
    try:
        return importlib.metadata.version(dist_name)
    except Exception:
        return None


def _validate_package_version(
    module: Any,
    *,
    dist_name: str,
    expected_key: str,
    addon_root: Path | None = None,
) -> Optional[str]:
    """Enforce dev/release package version policy when build_info.json is present."""
    root = addon_root or _ADDON_ROOT
    build_info, info_err = _read_build_info(root)
    if info_err is not None:
        return info_err
    if build_info is None:
        return None

    channel = str(build_info.get("channel") or "").strip()
    addon_version = str(build_info.get("addon_version") or "").strip()
    if channel not in ("dev", "beta", "release"):
        return f"Invalid build channel {channel!r} in {BUILD_INFO_FILENAME}."
    if not addon_version:
        return f"Missing addon_version in {BUILD_INFO_FILENAME}."

    manifest_version = _read_manifest_version(root)
    if manifest_version is not None and manifest_version != addon_version:
        return (
            f"blender_manifest.toml version ({manifest_version}) does not match "
            f"{BUILD_INFO_FILENAME} ({addon_version}). Reinstall MoziToolKit."
        )

    actual_ver = _read_module_version(module)
    if not actual_ver:
        return (
            f"{dist_name} did not report a package version; "
            f"expected {build_info.get(expected_key) or addon_version}."
        )

    expected_ver = str(build_info.get(expected_key) or "").strip()
    if channel == "dev":
        if not re.fullmatch(r"\d+\.\d+\.\d+-dev\.\d+", addon_version):
            return (
                f"Dev build addon version {addon_version!r} must match '<base>-dev.<unix_ts>'."
            )
        if not expected_ver:
            return f"Missing {expected_key} in {BUILD_INFO_FILENAME}."
    elif channel == "beta":
        m_beta = re.fullmatch(r"(\d+\.\d+\.\d+)-beta\.([1-9]\d*)", addon_version)
        if not m_beta:
            return (
                f"Beta build addon version {addon_version!r} must match '<base>-beta.<n>'."
            )
        if "dev" in actual_ver.lower():
            return (
                f"Beta build {addon_version} cannot load dev {dist_name} ({actual_ver}). "
                "Reinstall the matching beta extension package."
            )
        canonical_beta_ver = f"{m_beta.group(1)}b{m_beta.group(2)}"
        if expected_ver and expected_ver != canonical_beta_ver:
            return (
                f"Beta build {BUILD_INFO_FILENAME} has mismatched {expected_key} "
                f"({expected_ver}) vs addon ({addon_version} -> {canonical_beta_ver})."
            )
        expected_ver = canonical_beta_ver
    else:
        if "dev" in addon_version.lower() or not re.fullmatch(r"\d+\.\d+\.\d+", addon_version):
            return (
                f"Release build addon version {addon_version!r} cannot contain a dev suffix."
            )
        if "dev" in actual_ver.lower():
            return (
                f"Release build {addon_version} cannot load dev {dist_name} ({actual_ver}). "
                f"Reinstall the matching release extension package."
            )
        if expected_ver and expected_ver != addon_version:
            return (
                f"Release build {BUILD_INFO_FILENAME} has mismatched {expected_key} "
                f"({expected_ver}) vs addon ({addon_version})."
            )
        expected_ver = addon_version

    if actual_ver != expected_ver:
        disk_ver = _read_installed_wheel_version(dist_name)
        if disk_ver == expected_ver:
            return (
                f"{dist_name} in memory is v{actual_ver}, but this MoziToolKit build "
                f"requires v{expected_ver} (already extracted on disk). "
                "Please restart Blender to load the updated native library."
            )
        return (
            f"{dist_name} version {actual_ver} is incompatible with this MoziToolKit "
            f"{channel} build (expected {expected_ver} for addon {addon_version}). "
            "Reinstall the matching MoziToolKit package and restart Blender."
        )

    return None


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
    pkg_error = _validate_package_version(
        module,
        dist_name="libmtk_py",
        expected_key="libmtk_py_version",
    )
    if pkg_error is not None:
        _api_error = pkg_error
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
    pkg_error = _validate_package_version(
        module,
        dist_name="libmtk_blender_dna",
        expected_key="libmtk_blender_dna_version",
    )
    if pkg_error is not None:
        _dna_api_error = pkg_error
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


def _validate_selector_api(module: Any) -> bool:
    """Checks the standalone 3D selector wheel API contract and package version."""
    global _selector_api_error
    version = getattr(module, "api_version", None)
    if version is None:
        _selector_api_error = (
            "libmtk_selector is missing api_version(); reinstall the matching "
            "libmtk_selector wheel."
        )
        return False
    try:
        actual = int(version())
    except Exception as exc:
        _selector_api_error = f"libmtk_selector api_version() failed: {exc}"
        return False
    if actual != REQUIRED_SELECTOR_API_VERSION:
        _selector_api_error = (
            f"libmtk_selector API version {actual} is incompatible with this addon "
            f"(required {REQUIRED_SELECTOR_API_VERSION}). Reinstall the matching selector wheel."
        )
        return False
    pkg_error = _validate_package_version(
        module,
        dist_name="libmtk_selector",
        expected_key="libmtk_selector_version",
    )
    if pkg_error is not None:
        _selector_api_error = pkg_error
        return False
    _selector_api_error = None
    return True


def get_libmtk_selector() -> Optional[Any]:
    """Returns the standalone `libmtk_selector` wheel module, or None if unavailable."""
    global _libmtk_selector
    if _libmtk_selector is not None:
        return _libmtk_selector

    try:
        import libmtk_selector
    except ImportError:
        try:
            from ..dev import loader
            loader.setup_dev_environment()
            import libmtk_selector
        except (ImportError, ValueError, AttributeError):
            return None

    if not _validate_selector_api(libmtk_selector):
        logger.warning("Standalone 3D selector wheel disabled: %s", _selector_api_error)
        return None
    _libmtk_selector = libmtk_selector
    return _libmtk_selector


def get_selector_api_error() -> Optional[str]:
    """Returns the last selector wheel API validation error, if any."""
    return _selector_api_error


def has_libmtk_selector() -> bool:
    """Returns True if `libmtk_selector` is loaded and its native binary is present."""
    sel = get_libmtk_selector()
    return sel is not None and bool(sel.is_available())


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
    sel = get_libmtk_selector()
    build_info, build_info_err = _read_build_info()
    sel_bin = sel.binary_path() if sel is not None else None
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
        "selector_available": sel is not None and bool(sel.is_available()),
        "selector_version": "Unknown",
        "selector_api_version": (
            getattr(sel, "api_version", lambda: None)()
            if sel is not None
            else None
        ),
        "selector_binary_path": str(sel_bin) if sel_bin is not None else "None",
        "is_dev": False,
        "channel": build_info.get("channel") if build_info else "source-dev",
        "addon_version": (
            build_info.get("addon_version")
            if build_info
            else _read_manifest_version(_ADDON_ROOT)
        ),
        "api_error": _api_error or build_info_err,
        "dna_api_error": _dna_api_error,
        "selector_api_error": _selector_api_error,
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

    if sel is not None:
        sel_ver_fn = getattr(sel, "version", None)
        if callable(sel_ver_fn):
            info["selector_version"] = str(sel_ver_fn())
        elif hasattr(sel, "__version__"):
            info["selector_version"] = str(getattr(sel, "__version__"))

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
