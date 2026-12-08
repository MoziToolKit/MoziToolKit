"""
Host-level asset cache statistics, clearing, and OS file manager openers.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from ...bridge.assets.cache import (
    get_cache_dir,
    get_max_cache_size_mb,
    invalidate_asset_cache_memory,
    prune_cache_dir,
    register_cache_invalidation_callback,
)

logger = logging.getLogger("MoziToolKit.Utils.Assets.CacheOps")

_cached_cache_stats: Optional[Dict[str, Any]] = None
_cached_cache_stats_path: Optional[str] = None


def invalidate_cache_stats_memo() -> None:
    """Invalidates the memoized cache statistics so the next read re-scans the directory."""
    global _cached_cache_stats, _cached_cache_stats_path
    _cached_cache_stats = None
    _cached_cache_stats_path = None


register_cache_invalidation_callback(invalidate_cache_stats_memo)


def format_bytes(size_bytes: int) -> str:
    """Formats a byte count into a human-readable B/KB/MB/GB string."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    if size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} MB"
    return f"{size_bytes / (1024 * 1024 * 1024):.2f} GB"


def get_cache_stats(prefs=None, force_refresh: bool = False) -> Dict[str, Any]:
    """
    Returns human-readable and byte statistics for all cached packages on disk.
    Memoized against the resolved cache path string and configured limit.
    """
    global _cached_cache_stats, _cached_cache_stats_path
    cache_path = get_cache_dir(prefs)
    path_str = str(cache_path)
    limit_mb = get_max_cache_size_mb(prefs)
    limit_bytes = limit_mb * 1024 * 1024

    if (
        not force_refresh
        and _cached_cache_stats_path is not None
        and _cached_cache_stats is not None
        and _cached_cache_stats_path == path_str
        and _cached_cache_stats.get("limit_mb") == limit_mb
    ):
        return _cached_cache_stats

    total_size = 0
    file_count = 0

    from ...bridge.engine import get_libmtk

    mtk = get_libmtk()
    if cache_path.exists():
        if mtk is not None and hasattr(mtk, "cache_dir_stats"):
            stats = mtk.cache_dir_stats(path_str)
            total_size = int(stats.get("total_bytes", 0))
            file_count = int(stats.get("file_count", 0))
        else:
            for root, _, files in os.walk(cache_path):
                for f in files:
                    fp = Path(root) / f
                    try:
                        total_size += fp.stat().st_size
                        file_count += 1
                    except Exception:
                        pass

    size_str = format_bytes(total_size)
    limit_str = format_bytes(limit_bytes) if limit_mb > 0 else "Unlimited"

    _cached_cache_stats = {
        "path": path_str,
        "size_bytes": total_size,
        "size_formatted": size_str,
        "files_count": file_count,
        "limit_mb": limit_mb,
        "limit_bytes": limit_bytes,
        "limit_formatted": limit_str,
        "over_limit": bool(limit_bytes > 0 and total_size > limit_bytes),
    }
    _cached_cache_stats_path = path_str
    return _cached_cache_stats


def clear_cache(prefs=None, on_invalidate_callback=None) -> int:
    """Empties all compiled caches in the cache directory and returns the total bytes freed."""
    global _cached_cache_stats, _cached_cache_stats_path

    from .guard import is_cache_write_blocked

    cache_path = get_cache_dir(prefs)
    blocked, lock_reason = is_cache_write_blocked(prefs, cache_dir=str(cache_path))
    if blocked:
        raise RuntimeError(lock_reason)

    invalidate_asset_cache_memory()

    if on_invalidate_callback is not None:
        try:
            on_invalidate_callback()
        except Exception:
            pass

    freed_bytes = 0

    from ...bridge.engine import get_libmtk

    mtk = get_libmtk()
    if cache_path.exists():
        if mtk is not None and hasattr(mtk, "cache_dir_stats") and hasattr(mtk, "clear_cache_dir"):
            before = int(mtk.cache_dir_stats(str(cache_path)).get("total_bytes", 0))
            mtk.clear_cache_dir(str(cache_path))
            after = int(mtk.cache_dir_stats(str(cache_path)).get("total_bytes", 0))
            freed_bytes = max(0, before - after)
        else:
            for item in list(cache_path.iterdir()):
                try:
                    if item.is_dir():
                        shutil.rmtree(item, ignore_errors=False)
                    else:
                        item.unlink()
                except Exception as exc:
                    logger.warning("Failed to remove cache entry %s: %s", item, exc)

    _cached_cache_stats = None
    _cached_cache_stats_path = None
    return freed_bytes


def prune_cache(prefs=None, max_size_mb: Optional[int] = None) -> Dict[str, Any]:
    """Prunes oldest `.mtkcache` entries in the cache directory down to `max_size_mb` (MiB)."""
    from .guard import is_cache_write_blocked

    cache_path = get_cache_dir(prefs)
    blocked, lock_reason = is_cache_write_blocked(prefs, cache_dir=str(cache_path))
    if blocked:
        raise RuntimeError(lock_reason)

    invalidate_asset_cache_memory()
    resolved_mb = get_max_cache_size_mb(prefs) if max_size_mb is None else max(0, int(max_size_mb))
    result = prune_cache_dir(cache_path, resolved_mb * 1024 * 1024)
    invalidate_cache_stats_memo()
    return result


def open_cache_folder(prefs=None) -> Path:
    """Opens the persistent cache directory in the host operating system's native file explorer."""
    cache_path = get_cache_dir(prefs)
    try:
        cache_path.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass

    if sys.platform == "win32":
        os.startfile(str(cache_path))
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(cache_path)])
    else:
        subprocess.Popen(["xdg-open", str(cache_path)])
    return cache_path


__all__ = [
    "format_bytes",
    "get_cache_stats",
    "invalidate_cache_stats_memo",
    "clear_cache",
    "prune_cache",
    "open_cache_folder",
]
