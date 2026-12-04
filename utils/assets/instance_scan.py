"""
Background discovery state and scheduling for local Minecraft launcher instances.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Callable, List, Optional

import bpy

from .pack_probe import _timers_available
from ...ui.preferences_utils import _safe_get_prefs, refresh_ui_and_menus

logger = logging.getLogger("MoziToolKit.Utils.InstanceScan")

# Discovered Minecraft instances cache and user-supplied directories
_CACHED_DISCOVERED_INSTANCES: List[Any] = []
_CUSTOM_DIRECTORIES: List[Path] = []
_LAST_APPLIED_INSTANCE_ID: str = ""


def _normalize_dir_path(path: Path | str) -> Path:
    p = Path(path).expanduser()
    try:
        return p.resolve()
    except OSError:
        return p


def load_persisted_custom_directories() -> List[Path]:
    """Loads persisted custom directories from ConfigManager and merges into _CUSTOM_DIRECTORIES."""
    try:
        from ..config import get_config_manager
        persisted = get_config_manager().get_custom_instance_dirs()
    except Exception:
        persisted = []

    merged: List[Path] = []
    seen: set[str] = set()
    for raw in list(persisted) + list(_CUSTOM_DIRECTORIES):
        if not raw:
            continue
        norm = _normalize_dir_path(raw)
        key = str(norm)
        if key not in seen:
            seen.add(key)
            merged.append(norm)

    _CUSTOM_DIRECTORIES.clear()
    _CUSTOM_DIRECTORIES.extend(merged)
    return list(_CUSTOM_DIRECTORIES)


def add_custom_directory(path: Path | str) -> Path:
    """Registers a custom directory in memory and persists it to ConfigManager."""
    norm = _normalize_dir_path(path)
    if norm not in _CUSTOM_DIRECTORIES:
        _CUSTOM_DIRECTORIES.append(norm)
    try:
        from ..config import get_config_manager
        get_config_manager().add_custom_instance_dir(norm)
    except Exception as exc:
        logger.debug("Failed persisting custom instance directory %s: %s", norm, exc)
    return norm


def remove_custom_directory(path: Path | str) -> bool:
    """Removes a custom directory from memory and ConfigManager."""
    norm = _normalize_dir_path(path)
    norm_str = str(norm)
    before = len(_CUSTOM_DIRECTORIES)
    kept = [d for d in _CUSTOM_DIRECTORIES if str(_normalize_dir_path(d)) != norm_str]
    _CUSTOM_DIRECTORIES.clear()
    _CUSTOM_DIRECTORIES.extend(kept)
    removed_mem = len(kept) != before
    removed_cfg = False
    try:
        from ..config import get_config_manager
        mgr = get_config_manager()
        before_cfg = mgr.get_custom_instance_dirs()
        after_cfg = mgr.remove_custom_instance_dir(norm)
        removed_cfg = len(after_cfg) != len(before_cfg)
    except Exception as exc:
        logger.debug("Failed removing persisted custom instance directory %s: %s", norm, exc)
    return removed_mem or removed_cfg


def get_last_applied_instance_id() -> str:
    return _LAST_APPLIED_INSTANCE_ID


def set_last_applied_instance_id(instance_id: str) -> None:
    global _LAST_APPLIED_INSTANCE_ID
    _LAST_APPLIED_INSTANCE_ID = str(instance_id or "")
_INSTANCE_SCAN_STATE: str = "IDLE"  # "IDLE", "SCANNING", "DONE", "ERROR"
_INSTANCE_SCAN_LOCK = threading.Lock()
_ACTIVE_SCAN_THREAD: Optional[threading.Thread] = None

# Flag to guard against feedback loops when updating instance from preferences
_IS_UPDATING_INSTANCE: bool = False


def is_updating_instance() -> bool:
    return _IS_UPDATING_INSTANCE


def set_is_updating_instance(val: bool) -> None:
    global _IS_UPDATING_INSTANCE
    _IS_UPDATING_INSTANCE = bool(val)


def wait_for_background_scan(timeout: float = 5.0) -> None:
    """Wait for any in-flight background instance scanning thread to finish."""
    global _ACTIVE_SCAN_THREAD
    thread = _ACTIVE_SCAN_THREAD
    if thread is not None and thread.is_alive():
        thread.join(timeout=timeout)


def schedule_background_instance_scan(
    force: bool = False,
    custom_dirs: Optional[List[Path]] = None,
    on_complete: Optional[Callable[[List[Any]], None]] = None,
) -> bool:
    """
    Asynchronously scans system directories for Minecraft instances on a daemon background thread.
    Zero main thread blocking. Automatically selects the latest vanilla instance if none is selected,
    and requests an asynchronous UI redraw upon completion.
    """
    global _INSTANCE_SCAN_STATE, _CACHED_DISCOVERED_INSTANCES
    with _INSTANCE_SCAN_LOCK:
        if _INSTANCE_SCAN_STATE == "SCANNING" and not force:
            return False
        if _INSTANCE_SCAN_STATE == "DONE" and _CACHED_DISCOVERED_INSTANCES and not force:
            return False
        _INSTANCE_SCAN_STATE = "SCANNING"

    dirs_to_scan = list(custom_dirs if custom_dirs is not None else load_persisted_custom_directories())

    if not _timers_available():
        # Headless testing mode / synchronous fallback
        try:
            from ..launcher_scan import scan_all_instances
            instances = scan_all_instances(dirs_to_scan)
            with _INSTANCE_SCAN_LOCK:
                _CACHED_DISCOVERED_INSTANCES.clear()
                _CACHED_DISCOVERED_INSTANCES.extend(instances)
                _INSTANCE_SCAN_STATE = "DONE"
            if on_complete:
                on_complete(instances)
            return True
        except Exception as exc:
            logger.warning("Synchronous instance scan failed: %s", exc)
            with _INSTANCE_SCAN_LOCK:
                _INSTANCE_SCAN_STATE = "ERROR"
            return False

    def _worker():
        global _CACHED_DISCOVERED_INSTANCES, _INSTANCE_SCAN_STATE
        try:
            from ..launcher_scan import scan_all_instances
            instances = scan_all_instances(dirs_to_scan)
            with _INSTANCE_SCAN_LOCK:
                _CACHED_DISCOVERED_INSTANCES.clear()
                _CACHED_DISCOVERED_INSTANCES.extend(instances)
                _INSTANCE_SCAN_STATE = "DONE"
        except Exception as exc:
            logger.warning("Background instance scan failed: %s", exc)
            with _INSTANCE_SCAN_LOCK:
                _INSTANCE_SCAN_STATE = "ERROR"
            return

        def _on_main_thread():
            try:
                context = getattr(bpy, "context", None)
                prefs = _safe_get_prefs(context)
                if prefs is not None and _CACHED_DISCOVERED_INSTANCES:
                    from ..launcher_scan import find_latest_vanilla_instance, matches_launcher_filter
                    launcher_filter = getattr(prefs, "detected_instances_launcher_filter", "ALL")
                    matching_instances = [
                        i for i in _CACHED_DISCOVERED_INSTANCES
                        if matches_launcher_filter(
                            i.launcher_kind,
                            launcher_filter,
                            is_custom=getattr(i, "is_custom_added", False),
                        )
                    ]
                    best = find_latest_vanilla_instance(matching_instances)
                    if best is None and matching_instances:
                        best = matching_instances[0]
                    elif best is None and _CACHED_DISCOVERED_INSTANCES and launcher_filter == "ALL":
                        best = _CACHED_DISCOVERED_INSTANCES[0]

                    # Auto-populate resource_packs only if in zero-configuration state
                    existing_packs = getattr(prefs, "resource_packs", None) or []
                    has_any_valid = any(
                        bool(getattr(p, "path", "")) and Path(getattr(p, "path", "")).exists()
                        for p in existing_packs
                    )
                    if not has_any_valid and best is not None:
                        from ..launcher_scan import apply_instance_to_preferences
                        apply_instance_to_preferences(best, prefs)
                        set_last_applied_instance_id(best.instance_id)
                        try:
                            from .guard import invalidate_guard_cache
                            invalidate_guard_cache()
                        except Exception:
                            pass
                    else:
                        target_id = getattr(prefs, "detected_instance_id", "NONE")
                        candidate_pool = matching_instances if matching_instances else _CACHED_DISCOVERED_INSTANCES
                        if (target_id in ("NONE", "SCANNING") or not any(i.instance_id == target_id for i in candidate_pool)) and best is not None:
                            set_is_updating_instance(True)
                            try:
                                prefs.detected_instance_id = best.instance_id
                                set_last_applied_instance_id(best.instance_id)
                            except Exception:
                                pass
                            finally:
                                set_is_updating_instance(False)
                        elif target_id not in ("NONE", "SCANNING"):
                            set_last_applied_instance_id(target_id)
                refresh_ui_and_menus(context)
                if on_complete:
                    on_complete(_CACHED_DISCOVERED_INSTANCES)
            except Exception as e:
                logger.debug("Failed updating preferences after instance scan: %s", e)
            return None

        try:
            bpy.app.timers.register(_on_main_thread, first_interval=0.0)
        except Exception:
            pass

    global _ACTIVE_SCAN_THREAD
    t = threading.Thread(target=_worker, name="MTK-InstanceScan", daemon=True)
    _ACTIVE_SCAN_THREAD = t
    t.start()
    return True
