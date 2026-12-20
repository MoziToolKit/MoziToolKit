"""
MoziToolKit Native Engine Lifecycle State Machine.

Classifies the runtime availability of the native ``libmtk_py`` binary into three
deterministic states:

- ``READY``: Native module loaded and validated against API + build version contracts.
- ``RESTART_REQUIRED``: Packaged build has matching native artifacts on disk, but the
  current Blender process either cannot hot-load the freshly installed binary yet
  (common on Windows first install) or still holds an older binary locked in memory
  after an in-place upgrade. Registration succeeds so Blender keeps the extension
  enabled, and the UI guides the user to restart Blender.
- ``ERROR``: Hard failure that restarting Blender will not resolve (missing/corrupt
  ``build_info.json``, missing platform wheel, uncompiled dev binary, or a failure
  that persisted across a Blender restart).
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import platform
import re
import sys
from typing import Any, Dict, Optional
import uuid
import zipfile

from .prefs import get_extension_user_dir

logger = logging.getLogger("MoziToolKit.Bridge.EngineLifecycle")

ENGINE_STATE_READY = "READY"
ENGINE_STATE_RESTART_REQUIRED = "RESTART_REQUIRED"
ENGINE_STATE_ERROR = "ERROR"

LIFECYCLE_STATE_FILENAME = "engine_lifecycle.json"

# Unique token for the current Blender/Python process (immune to OS PID reuse).
PROCESS_SESSION_ID = f"{os.getpid()}-{uuid.uuid4().hex[:12]}"

# Optional test override for the persisted lifecycle state directory.
_STATE_DIR_OVERRIDE: Optional[Path] = None


def _get_lifecycle_state_path(state_dir: Optional[Path] = None) -> Path:
    base = state_dir or _STATE_DIR_OVERRIDE or get_extension_user_dir()
    return Path(base) / LIFECYCLE_STATE_FILENAME


def _read_lifecycle_record(state_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    path = _get_lifecycle_state_path(state_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _write_lifecycle_record(record: Dict[str, Any], state_dir: Optional[Path] = None) -> None:
    path = _get_lifecycle_state_path(state_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp_path.replace(path)
    except Exception as exc:
        logger.debug("Failed writing engine lifecycle state to %s: %s", path, exc)


def _clear_lifecycle_record(state_dir: Optional[Path] = None) -> None:
    path = _get_lifecycle_state_path(state_dir)
    if not path.is_file():
        return
    try:
        path.unlink()
    except Exception as exc:
        logger.debug("Failed clearing engine lifecycle state %s: %s", path, exc)


def _normalize_dist_name(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name.strip().lower())


def isolated_package_name(dist_name: str, version: str) -> str:
    """Return the version-isolated top-level Python package name for a native wheel.

    Blender's ``wheel_manager.apply_action`` extracts updated wheels before staging
    locked Windows DLLs as stale, causing ``PermissionError`` whenever an upgrade
    reuses the same top-level directory as an in-memory ``.pyd`` or ``.exe``.
    Packaging each wheel version under ``_<dist>_<sanitized_version>`` eliminates
    in-place file-lock collisions across updates and enables immediate hot-loading.
    """
    norm_dist = _normalize_dist_name(dist_name)
    ver_tag = re.sub(r"[^0-9A-Za-z]+", "_", str(version or "").strip()).strip("_")
    if not ver_tag:
        return norm_dist
    return f"_{norm_dist}_{ver_tag}"


def wheel_matches_current_platform(
    wheel_filename: str,
    *,
    sys_platform: Optional[str] = None,
    machine: Optional[str] = None,
) -> bool:
    """Return True if a wheel filename matches the active OS and CPU architecture."""
    name = wheel_filename.lower()
    if not name.endswith(".whl"):
        return False
    if "py3-none-any" in name:
        return True

    plat = (sys_platform or sys.platform).lower()
    arch = (machine or platform.machine()).lower()
    is_arm64 = arch in ("arm64", "aarch64")

    if plat.startswith("win"):
        return "win_arm64" in name if is_arm64 else "win_amd64" in name
    if plat == "darwin":
        if "macosx" not in name:
            return False
        if "universal2" in name:
            return True
        return "arm64" in name if is_arm64 else "x86_64" in name
    if plat.startswith("linux"):
        if "manylinux" not in name and "linux" not in name:
            return False
        return ("aarch64" in name or "arm64" in name) if is_arm64 else "x86_64" in name
    return False


def _read_wheel_version(wheel_path: Path) -> Optional[str]:
    parts = wheel_path.stem.split("-")
    if len(parts) >= 2 and parts[1]:
        return parts[1]
    try:
        with zipfile.ZipFile(wheel_path, "r") as zf:
            for member in zf.namelist():
                if member.endswith(".dist-info/METADATA") and member.count("/") == 1:
                    text = zf.read(member).decode("utf-8", errors="replace")
                    for line in text.splitlines():
                        if line.startswith("Version:"):
                            return line.split(":", 1)[1].strip()
    except Exception:
        pass
    return None


def resolve_expected_native_version(build_info: Dict[str, Any], expected_key: str) -> str:
    """Resolve the canonical expected wheel version from build_info.json."""
    channel = str(build_info.get("channel") or "").strip()
    addon_version = str(build_info.get("addon_version") or "").strip()
    expected_ver = str(build_info.get(expected_key) or "").strip()
    if expected_ver:
        return expected_ver
    if channel == "beta":
        m_beta = re.fullmatch(r"(\d+\.\d+\.\d+)-beta\.([1-9]\d*)", addon_version)
        if m_beta:
            return f"{m_beta.group(1)}b{m_beta.group(2)}"
    if channel == "release":
        return addon_version
    return ""


def has_installed_native_artifact(
    addon_root: Path,
    dist_name: str,
    expected_ver: str,
    *,
    installed_wheel_ver: Optional[str] = None,
    sys_platform: Optional[str] = None,
    machine: Optional[str] = None,
) -> bool:
    """Return True if a matching native wheel or extracted distribution exists on disk."""
    if expected_ver and installed_wheel_ver == expected_ver:
        return True

    wheels_dir = addon_root / "wheels"
    if not wheels_dir.is_dir():
        return False

    norm_dist = _normalize_dist_name(dist_name)
    for whl in sorted(wheels_dir.glob("*.whl")):
        stem_parts = whl.stem.split("-")
        if len(stem_parts) < 5:
            continue
        if _normalize_dist_name(stem_parts[0]) != norm_dist:
            continue
        if not wheel_matches_current_platform(
            whl.name,
            sys_platform=sys_platform,
            machine=machine,
        ):
            continue
        if not expected_ver:
            return True
        whl_ver = _read_wheel_version(whl)
        if whl_ver == expected_ver:
            return True
    return False


def has_blender_stale_pending() -> bool:
    """Return True when Blender has staged locked extension files for next-launch cleanup."""
    if "bpy" not in sys.modules:
        return False
    try:
        import bpy

        user_resource = getattr(getattr(bpy, "utils", None), "user_resource", None)
        if not callable(user_resource):
            return False
        cfg_dir = user_resource("CONFIG")
        if not cfg_dir:
            return False
        return (Path(cfg_dir) / "stale-pending").is_file()
    except Exception:
        return False


def evaluate_engine_lifecycle(
    *,
    is_loaded: bool,
    addon_root: Path,
    build_info: Optional[Dict[str, Any]],
    build_info_err: Optional[str],
    api_error: Optional[str],
    import_error: Optional[str],
    stale_in_memory: bool,
    installed_wheel_ver: Optional[str] = None,
    session_id: Optional[str] = None,
    state_dir: Optional[Path] = None,
    sys_platform: Optional[str] = None,
    machine: Optional[str] = None,
) -> Dict[str, Any]:
    """Evaluate and persist the native engine lifecycle state machine.

    Returns a dictionary:
        {
            "state": "READY" | "RESTART_REQUIRED" | "ERROR",
            "requires_restart": bool,
            "reason": str,
            "detail": str,
            "artifact_installed": bool,
        }
    """
    active_session = session_id or PROCESS_SESSION_ID

    # 1. Native library loaded & validated -> READY. Clear any prior pending marker.
    if is_loaded:
        if build_info is not None or _STATE_DIR_OVERRIDE is not None or state_dir is not None:
            _clear_lifecycle_record(state_dir)
        return {
            "state": ENGINE_STATE_READY,
            "requires_restart": False,
            "reason": "",
            "detail": "",
            "artifact_installed": True,
        }

    # 2. Missing or corrupt build_info.json, or source-dev checkout without build_info.
    if build_info is None:
        reason = (
            build_info_err
            or api_error
            or import_error
            or "Native libmtk_py engine is not available."
        )
        return {
            "state": ENGINE_STATE_ERROR,
            "requires_restart": False,
            "reason": reason,
            "detail": import_error or "",
            "artifact_installed": False,
        }

    addon_version = str(build_info.get("addon_version") or "").strip()
    expected_ver = resolve_expected_native_version(build_info, "libmtk_py_version")
    artifact_installed = has_installed_native_artifact(
        addon_root,
        "libmtk_py",
        expected_ver,
        installed_wheel_ver=installed_wheel_ver,
        sys_platform=sys_platform,
        machine=machine,
    )

    if not artifact_installed:
        reason = (
            api_error
            or import_error
            or (
                f"Matching libmtk_py wheel (v{expected_ver or addon_version}) for this platform "
                "was not found. Reinstall the matching MoziToolKit extension package."
            )
        )
        return {
            "state": ENGINE_STATE_ERROR,
            "requires_restart": False,
            "reason": reason,
            "detail": import_error or "",
            "artifact_installed": False,
        }

    # 3. Matching wheel/distribution IS installed on disk.
    #    Case 3a: Stale binary locked in memory after in-place upgrade, or Blender
    #    staged `stale-pending` for next-launch cleanup -> RESTART_REQUIRED.
    if stale_in_memory or has_blender_stale_pending():
        _write_lifecycle_record(
            {
                "addon_version": addon_version,
                "libmtk_py_version": expected_ver,
                "state": ENGINE_STATE_RESTART_REQUIRED,
                "session_id": active_session,
            },
            state_dir=state_dir,
        )
        reason = api_error or (
            "MoziToolKit native binaries were updated on disk. "
            "Please restart Blender to load the updated native engine."
        )
        return {
            "state": ENGINE_STATE_RESTART_REQUIRED,
            "requires_restart": True,
            "reason": reason,
            "detail": import_error or "",
            "artifact_installed": True,
        }

    #    Case 3b: Fresh install / hot-load failure (module could not be imported yet).
    if import_error is not None and api_error is None:
        prior = _read_lifecycle_record(state_dir)
        same_build = (
            prior is not None
            and str(prior.get("addon_version") or "") == addon_version
            and str(prior.get("libmtk_py_version") or "") == expected_ver
        )
        prior_state = str(prior.get("state") or "") if prior else ""
        prior_session = str(prior.get("session_id") or "") if prior else ""

        # If a *previous* Blender process already asked the user to restart for this
        # exact build and loading still fails after restart, escalate to ERROR to avoid
        # an infinite restart prompt loop.
        if same_build and prior_state in (ENGINE_STATE_RESTART_REQUIRED, ENGINE_STATE_ERROR) and prior_session != active_session:
            _write_lifecycle_record(
                {
                    "addon_version": addon_version,
                    "libmtk_py_version": expected_ver,
                    "state": ENGINE_STATE_ERROR,
                    "session_id": prior_session or active_session,
                },
                state_dir=state_dir,
            )
            return {
                "state": ENGINE_STATE_ERROR,
                "requires_restart": False,
                "reason": (
                    "Native engine (libmtk_py) still failed to load after restarting Blender. "
                    f"Underlying error: {import_error}"
                ),
                "detail": import_error,
                "artifact_installed": True,
            }

        _write_lifecycle_record(
            {
                "addon_version": addon_version,
                "libmtk_py_version": expected_ver,
                "state": ENGINE_STATE_RESTART_REQUIRED,
                "session_id": active_session,
            },
            state_dir=state_dir,
        )
        return {
            "state": ENGINE_STATE_RESTART_REQUIRED,
            "requires_restart": True,
            "reason": (
                "MoziToolKit native engine is installed and pending activation. "
                "Please restart Blender to complete installation."
            ),
            "detail": import_error,
            "artifact_installed": True,
        }

    #    Case 3c: Other validation errors (e.g., manifest mismatch, bad channel, etc.).
    return {
        "state": ENGINE_STATE_ERROR,
        "requires_restart": False,
        "reason": api_error or import_error or "Native libmtk_py engine validation failed.",
        "detail": import_error or "",
        "artifact_installed": True,
    }


__all__ = [
    "ENGINE_STATE_READY",
    "ENGINE_STATE_RESTART_REQUIRED",
    "ENGINE_STATE_ERROR",
    "LIFECYCLE_STATE_FILENAME",
    "PROCESS_SESSION_ID",
    "evaluate_engine_lifecycle",
    "has_blender_stale_pending",
    "has_installed_native_artifact",
    "isolated_package_name",
    "resolve_expected_native_version",
    "wheel_matches_current_platform",
]
