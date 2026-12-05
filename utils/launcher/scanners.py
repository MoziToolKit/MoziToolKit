"""
Launchers and installation directory scanners (Prism, Official, Modrinth, CurseForge).

Thin Data-In / Data-Out wrappers over Rust `mtk-resource::launcher` (`libmtk_py`).
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from ...bridge.engine import require_libmtk
from .models import (
    LAUNCHER_CURSEFORGE,
    LAUNCHER_MODRINTH,
    LAUNCHER_OFFICIAL,
    LAUNCHER_PRISM,
    DiscoveredInstance,
    instance_from_native_dict,
)


def _scan_single_prism_instance(
    inst_dir: Path,
    launcher_kind: str = LAUNCHER_PRISM,
    client_cache=None,
    library_search_root: Optional[Path] = None,
) -> Optional[DiscoveredInstance]:
    _ = (client_cache, library_search_root)
    mtk = require_libmtk("scan_custom_instance_dir")
    raw_list = mtk.scan_custom_instance_dir(str(inst_dir))
    if not raw_list:
        return None
    inst = instance_from_native_dict(raw_list[0])
    inst.launcher_kind = launcher_kind
    inst.custom_source_dir = None
    return inst


def scan_prism_instances(root: Path, launcher_kind: str = LAUNCHER_PRISM) -> List[DiscoveredInstance]:
    mtk = require_libmtk("scan_minecraft_instances")
    raw_list = mtk.scan_minecraft_instances(search_roots={launcher_kind: [str(root)]})
    return [instance_from_native_dict(item) for item in raw_list]


def scan_official_instances(root: Path) -> List[DiscoveredInstance]:
    mtk = require_libmtk("scan_minecraft_instances")
    raw_list = mtk.scan_minecraft_instances(search_roots={LAUNCHER_OFFICIAL: [str(root)]})
    return [instance_from_native_dict(item) for item in raw_list]


def scan_modrinth_instances(root: Path) -> List[DiscoveredInstance]:
    mtk = require_libmtk("scan_minecraft_instances")
    raw_list = mtk.scan_minecraft_instances(search_roots={LAUNCHER_MODRINTH: [str(root)]})
    return [instance_from_native_dict(item) for item in raw_list]


def scan_curseforge_instances(instances_dir: Path) -> List[DiscoveredInstance]:
    mtk = require_libmtk("scan_minecraft_instances")
    raw_list = mtk.scan_minecraft_instances(search_roots={LAUNCHER_CURSEFORGE: [str(instances_dir)]})
    return [instance_from_native_dict(item) for item in raw_list]
