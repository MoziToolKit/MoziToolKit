"""
Custom game directory inspection and multi-launcher aggregated discovery.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set

from .detector import (
    _scan_directory_mods,
    get_default_search_roots,
    resolve_instance_resource_packs,
)
from .models import (
    ISOLATION_ISOLATED,
    LAUNCHER_CURSEFORGE,
    LAUNCHER_CUSTOM,
    LAUNCHER_MODRINTH,
    LAUNCHER_MULTIMC,
    LAUNCHER_OFFICIAL,
    LAUNCHER_PRISM,
    LOADER_UNKNOWN,
    DiscoveredInstance,
)
from .scanners import (
    _scan_single_official_version_dir,
    _scan_single_prism_instance,
    scan_curseforge_instances,
    scan_modrinth_instances,
    scan_official_instances,
    scan_prism_instances,
)

logger = logging.getLogger("MoziToolKit.Utils.Launcher.Aggregate")


def _get_launcher_delegate(name: str, default: Any) -> Any:
    from ...bridge.prefs import resolve_extension_module

    mod = resolve_extension_module("utils.launcher_scan")
    if mod is not None:
        val = getattr(mod, name, None)
        if val is not None:
            return val
    return default


def _tag_custom_source(instances: List[DiscoveredInstance], source_dir: Path) -> List[DiscoveredInstance]:
    """Marks all instances discovered from a user-added custom directory."""
    for inst in instances:
        inst.custom_source_dir = source_dir
    return instances


def _looks_like_single_version_dir(path: Path) -> bool:
    """Checks whether `path` is a single Official / HMCL / PCL version directory."""
    if path.parent.name.lower() == "versions":
        return True
    if (path / f"{path.name}.json").is_file() or (path / f"{path.name}.jar").is_file():
        return True
    if (path / "PCL").is_dir() or (path / ".hmcl").exists() or (path / "hmclversion.cfg").is_file():
        return True
    return False


def scan_custom_directory(target_path: Path) -> List[DiscoveredInstance]:
    """
    Intelligently inspects a user-supplied directory and identifies instances.
    Handles Prism instances, Modrinth profiles, CurseForge folders, .minecraft roots,
    HMCL/PCL isolated single-version folders, `versions/` folders, and renamed `*.minecraft` folders.
    """
    path = target_path.expanduser().resolve()
    if not path.is_dir():
        return []

    # 1. Is it a Prism instance directory?
    if (path / "instance.cfg").is_file() or (path / "mmc-pack.json").is_file():
        parent_root = path.parent.parent if path.parent.name == "instances" else path.parent
        inst = _scan_single_prism_instance(path, launcher_kind=LAUNCHER_CUSTOM, library_search_root=parent_root)
        if inst is not None:
            return _tag_custom_source([inst], path)

    # 2. Is it a Modrinth profile directory?
    if (path / "profile.json").is_file():
        results = scan_modrinth_instances(path.parent.parent)
        matching = [inst for inst in results if inst.game_dir == path]
        if matching:
            return _tag_custom_source(matching, path)

    # 3. Is it a CurseForge instance directory?
    if (path / "minecraftinstance.json").is_file():
        results = scan_curseforge_instances(path.parent)
        matching = [inst for inst in results if inst.game_dir == path]
        if matching:
            return _tag_custom_source(matching, path)

    # 4. Does it contain versions/ (or .minecraft/versions/), or is it a versions/ dir itself?
    if (path / "versions").is_dir():
        found = scan_official_instances(path)
        if found:
            return _tag_custom_source(found, path)
    if (path / ".minecraft" / "versions").is_dir():
        found = scan_official_instances(path / ".minecraft")
        if found:
            return _tag_custom_source(found, path)
    if path.name.lower() == "versions":
        found = scan_official_instances(path.parent)
        if found:
            return _tag_custom_source(found, path)

    # 5. Is it a single isolated version directory (e.g. versions/1.20.1-Fabric 0.19.3)?
    if _looks_like_single_version_dir(path):
        versions_dir = path.parent if path.parent.name.lower() == "versions" else None
        mc_root = versions_dir.parent if versions_dir is not None else None
        inst = _scan_single_official_version_dir(
            path,
            root=mc_root,
            versions_dir=versions_dir,
            force_isolated=True,
        )
        if inst is not None:
            return _tag_custom_source([inst], path)

    # 6. Does it directly contain one or more renamed *.minecraft/versions directories (e.g. TYZM.minecraft)?
    nested_found: List[DiscoveredInstance] = []
    try:
        for child in sorted(path.iterdir(), key=lambda p: p.name.lower()):
            if child.is_dir() and not child.name.startswith(".") and (child / "versions").is_dir():
                if child.name.lower().endswith(".minecraft") or (child / "PCL.ini").is_file() or (child / "launcher_profiles.json").is_file():
                    nested_found.extend(scan_official_instances(child))
    except OSError:
        pass
    if nested_found:
        return _tag_custom_source(nested_found, path)

    # 7. Is it a standalone game folder with mods/ or resourcepacks/ or saves/?
    packs = resolve_instance_resource_packs(path)
    mods, skipped_mods = _scan_directory_mods(path / "mods")
    if packs or mods or (path / "saves").is_dir():
        # Generic isolated instance
        return _tag_custom_source(
            [
                DiscoveredInstance(
                    name=path.name,
                    launcher_kind=LAUNCHER_CUSTOM,
                    isolation_mode=ISOLATION_ISOLATED,
                    game_dir=path,
                    minecraft_version="custom",
                    loader=LOADER_UNKNOWN,
                    client_jar=None,
                    resource_packs=packs,
                    mods=mods,
                    skipped_functional_mods=skipped_mods,
                )
            ],
            path,
        )

    return []


def scan_all_instances(custom_directories: Optional[Sequence[Path]] = None) -> List[DiscoveredInstance]:
    """
    Scans all standard system launcher directories plus any optional custom paths.
    Deduplicates instances and returns a comprehensive sorted list.
    """
    get_roots_fn = _get_launcher_delegate("get_default_search_roots", get_default_search_roots)
    roots = get_roots_fn()
    found: List[DiscoveredInstance] = []

    # Official / .minecraft roots
    for official_root in roots.get(LAUNCHER_OFFICIAL, []):
        if official_root.is_dir():
            found.extend(scan_official_instances(official_root))

    # Prism Launcher
    for prism_root in roots.get(LAUNCHER_PRISM, []):
        if prism_root.is_dir():
            found.extend(scan_prism_instances(prism_root, launcher_kind=LAUNCHER_PRISM))

    # MultiMC
    for mmc_root in roots.get(LAUNCHER_MULTIMC, []):
        if mmc_root.is_dir():
            found.extend(scan_prism_instances(mmc_root, launcher_kind=LAUNCHER_MULTIMC))

    # Modrinth App
    for modrinth_root in roots.get(LAUNCHER_MODRINTH, []):
        if modrinth_root.is_dir():
            found.extend(scan_modrinth_instances(modrinth_root))

    # CurseForge
    for cf_root in roots.get(LAUNCHER_CURSEFORGE, []):
        if cf_root.is_dir():
            found.extend(scan_curseforge_instances(cf_root))

    # User-supplied custom paths
    if custom_directories:
        for c_path in custom_directories:
            if c_path and c_path.is_dir():
                found.extend(scan_custom_directory(c_path))

    # Cross-reference missing client JARs: if an instance lacks client_jar,
    # match against client_jars discovered in other instances with the same minecraft_version.
    version_jar_map: Dict[str, Path] = {}
    for inst in found:
        if inst.client_jar and inst.client_jar.is_file() and inst.minecraft_version:
            version_jar_map.setdefault(inst.minecraft_version, inst.client_jar)

    for inst in found:
        if inst.client_jar is None and inst.minecraft_version in version_jar_map:
            inst.client_jar = version_jar_map[inst.minecraft_version]

    # Deduplicate by (game_dir, name)
    unique: List[DiscoveredInstance] = []
    seen: Set[str] = set()
    for inst in found:
        key = f"{str(inst.game_dir.resolve())}:{inst.name}"
        if key not in seen:
            seen.add(key)
            unique.append(inst)

    return sorted(unique, key=lambda x: (x.launcher_kind, x.name.lower()))
