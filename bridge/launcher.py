"""
MoziToolKit Launcher & Pack Probing Bridge.
Thin Data-In / Data-Out wrappers over Rust `mtk-resource::launcher` (`libmtk_py`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .engine import get_libmtk, require_libmtk


def scan_minecraft_instances(
    *,
    custom_dirs: Optional[Sequence[str]] = None,
    search_roots: Optional[Dict[str, List[str]]] = None,
) -> List[Dict[str, Any]]:
    """Scans local Minecraft launcher directories via Rust `mtk-resource::launcher`."""
    mtk = require_libmtk("scan_minecraft_instances")
    kwargs: Dict[str, Any] = {}
    if custom_dirs is not None:
        kwargs["custom_dirs"] = list(custom_dirs)
    if search_roots is not None:
        kwargs["search_roots"] = search_roots
    return list(mtk.scan_minecraft_instances(**kwargs))


def scan_custom_instance_dir(path: str | Path) -> List[Dict[str, Any]]:
    """Inspects a user-supplied game or launcher directory via Rust `mtk-resource::launcher`."""
    mtk = require_libmtk("scan_custom_instance_dir")
    return list(mtk.scan_custom_instance_dir(str(path)))


def probe_packs_batch(paths: Sequence[str | Path]) -> Optional[List[Dict[str, Any]]]:
    """Batch-probes pack/mod paths in parallel via Rust Rayon (`probe_packs_batch`)."""
    mtk = get_libmtk()
    if mtk is None:
        return None
    return list(mtk.probe_packs_batch([str(p) for p in paths]))


__all__ = [
    "scan_minecraft_instances",
    "scan_custom_instance_dir",
    "probe_packs_batch",
]
