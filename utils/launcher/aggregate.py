"""
Custom game directory inspection and multi-launcher aggregated discovery.

Delegates filesystem scanning, cross-instance JAR matching, and deduplication
to `bridge.launcher` (Rust `mtk-resource::launcher`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional, Sequence

from ...bridge.launcher import (
    scan_custom_instance_dir,
    scan_minecraft_instances,
)
from .detector import get_default_search_roots
from .models import DiscoveredInstance, instance_from_native_dict


def scan_custom_directory(target_path: Path) -> List[DiscoveredInstance]:
    """Inspects a user-supplied directory via Rust `mtk-resource::launcher`."""
    path = Path(target_path).expanduser()
    raw_list = scan_custom_instance_dir(path)
    return [instance_from_native_dict(item) for item in raw_list]


def scan_all_instances(custom_directories: Optional[Sequence[Path]] = None) -> List[DiscoveredInstance]:
    """
    Scans all standard system launcher directories plus optional custom paths
    via Rust `mtk-resource::launcher`.
    """
    roots = get_default_search_roots()
    roots_str: Dict[str, List[str]] = {
        k: [str(p) for p in v] for k, v in (roots or {}).items()
    }
    custom_str: Optional[List[str]] = (
        [str(Path(p).expanduser()) for p in custom_directories if p]
        if custom_directories
        else None
    )
    raw_list = scan_minecraft_instances(
        custom_dirs=custom_str,
        search_roots=roots_str,
    )
    return [instance_from_native_dict(item) for item in raw_list]
