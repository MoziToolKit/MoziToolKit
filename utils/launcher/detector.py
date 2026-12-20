"""
Filesystem search root detection and functional mod filtering.
"""

from __future__ import annotations

import os
import platform
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

from ...bridge.launcher import probe_packs_batch
from ..pack_detect import detect_pack_kind
from .models import (
    LAUNCHER_CURSEFORGE,
    LAUNCHER_MODRINTH,
    LAUNCHER_MULTIMC,
    LAUNCHER_OFFICIAL,
    LAUNCHER_PRISM,
)


def get_default_search_roots() -> Dict[str, List[Path]]:
    """Returns candidate root directories for supported launchers on the current OS."""
    system = platform.system()
    home = Path.home()
    roots: Dict[str, List[Path]] = {
        LAUNCHER_OFFICIAL: [],
        LAUNCHER_PRISM: [],
        LAUNCHER_MULTIMC: [],
        LAUNCHER_MODRINTH: [],
        LAUNCHER_CURSEFORGE: [],
    }

    if system == "Darwin":
        app_support = home / "Library" / "Application Support"
        roots[LAUNCHER_OFFICIAL].extend([
            app_support / "minecraft",
            home / ".minecraft",
        ])
        roots[LAUNCHER_PRISM].append(app_support / "PrismLauncher")
        roots[LAUNCHER_MULTIMC].append(app_support / "MultiMC")
        roots[LAUNCHER_MODRINTH].append(app_support / "com.modrinth.theseus")
        roots[LAUNCHER_CURSEFORGE].append(home / "Documents" / "curseforge" / "minecraft" / "Instances")
    elif system == "Windows":
        appdata = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
        userprofile = Path(os.environ.get("USERPROFILE", home))
        roots[LAUNCHER_OFFICIAL].append(appdata / ".minecraft")
        roots[LAUNCHER_PRISM].append(appdata / "PrismLauncher")
        roots[LAUNCHER_MULTIMC].append(appdata / "MultiMC")
        roots[LAUNCHER_MODRINTH].append(appdata / "com.modrinth.theseus")
        roots[LAUNCHER_CURSEFORGE].append(userprofile / "curseforge" / "minecraft" / "Instances")
    else:  # Linux / BSD
        roots[LAUNCHER_OFFICIAL].append(home / ".minecraft")
        roots[LAUNCHER_PRISM].extend([
            home / ".local" / "share" / "PrismLauncher",
            home / ".var" / "app" / "org.prismlauncher.PrismLauncher" / "data" / "PrismLauncher",
        ])
        roots[LAUNCHER_MULTIMC].append(home / ".local" / "share" / "multimc")
        roots[LAUNCHER_MODRINTH].append(home / ".local" / "share" / "com.modrinth.theseus")
        roots[LAUNCHER_CURSEFORGE].append(home / "curseforge" / "minecraft" / "Instances")

    return roots


def filter_functional_mods(
    mod_paths: Sequence[Any],
) -> Tuple[List[Any], List[Any]]:
    """
    Separates mods containing blockstates, models, or textures from purely functional mods
    (e.g. Sodium, Iris, Cloth Config) using parallel Rayon probing in Rust.
    Returns: (asset_mods, functional_mods)
    """
    if not mod_paths:
        return [], []

    asset_mods: List[Any] = []
    functional_mods: List[Any] = []

    path_strs = [str(entry.path if hasattr(entry, "path") else Path(entry)) for entry in mod_paths]
    probes = probe_packs_batch(path_strs)
    if probes is not None:
        for entry, probe in zip(mod_paths, probes):
            if probe.get("error"):
                asset_mods.append(entry)
            elif probe.get("has_block_assets") or probe.get("has_renderable_assets"):
                asset_mods.append(entry)
            else:
                functional_mods.append(entry)
        return asset_mods, functional_mods

    for entry in mod_paths:
        p = entry.path if hasattr(entry, "path") else Path(entry)
        try:
            probe = detect_pack_kind(p)
            if probe.has_block_assets or probe.has_renderable_assets:
                asset_mods.append(entry)
            else:
                functional_mods.append(entry)
        except Exception:
            asset_mods.append(entry)

    return asset_mods, functional_mods
