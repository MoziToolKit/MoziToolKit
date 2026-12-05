"""
Custom game directory inspection and multi-launcher aggregated discovery.

Delegates filesystem scanning, cross-instance JAR matching, and deduplication
to Rust `mtk-resource::launcher` via `libmtk_py`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from ...bridge.engine import require_libmtk
from .detector import get_default_search_roots
from .models import DiscoveredInstance, instance_from_native_dict


def _get_launcher_delegate(name: str, default: Any) -> Any:
    from ...bridge.prefs import resolve_extension_module

    mod = resolve_extension_module("utils.launcher_scan")
    if mod is not None:
        val = getattr(mod, name, None)
        if val is not None:
            return val
    return default


def scan_custom_directory(target_path: Path) -> List[DiscoveredInstance]:
    """Inspects a user-supplied directory via Rust `mtk-resource::launcher`."""
    mtk = require_libmtk("scan_custom_instance_dir")
    path = Path(target_path).expanduser()
    raw_list = mtk.scan_custom_instance_dir(str(path))
    return [instance_from_native_dict(item) for item in raw_list]


def scan_all_instances(custom_directories: Optional[Sequence[Path]] = None) -> List[DiscoveredInstance]:
    """
    Scans all standard system launcher directories plus optional custom paths
    via Rust `mtk-resource::launcher`.
    """
    mtk = require_libmtk("scan_minecraft_instances")
    get_roots_fn = _get_launcher_delegate("get_default_search_roots", get_default_search_roots)
    roots = get_roots_fn()
    roots_str: Dict[str, List[str]] = {
        k: [str(p) for p in v] for k, v in (roots or {}).items()
    }
    custom_str: Optional[List[str]] = (
        [str(Path(p).expanduser()) for p in custom_directories if p]
        if custom_directories
        else None
    )
    raw_list = mtk.scan_minecraft_instances(
        custom_dirs=custom_str,
        search_roots=roots_str,
    )
    return [instance_from_native_dict(item) for item in raw_list]
