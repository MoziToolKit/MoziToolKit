"""
Minecraft launcher and game instance discovery package.
"""

from .models import (
    ISOLATION_ISOLATED,
    ISOLATION_SHARED,
    LAUNCHER_CURSEFORGE,
    LAUNCHER_CUSTOM,
    LAUNCHER_HMCL,
    LAUNCHER_MODRINTH,
    LAUNCHER_MULTIMC,
    LAUNCHER_OFFICIAL,
    LAUNCHER_PCL,
    LAUNCHER_PRISM,
    LOADER_FABRIC,
    LOADER_FORGE,
    LOADER_NEOFORGE,
    LOADER_QUILT,
    LOADER_UNKNOWN,
    LOADER_VANILLA,
    RESOURCE_PACK_DIR_NAMES,
    DiscoveredInstance,
    DiscoveredMod,
    DiscoveredResourcePack,
    matches_launcher_filter,
)
from .detector import (
    filter_functional_mods,
    get_default_search_roots,
)
from .scanners import (
    _scan_single_prism_instance,
    scan_curseforge_instances,
    scan_modrinth_instances,
    scan_official_instances,
    scan_prism_instances,
)
from .aggregate import (
    scan_all_instances,
    scan_custom_directory,
)
from .applier import (
    apply_instance_to_preferences,
    auto_configure_initial_asset_stack,
    find_latest_vanilla_instance,
    parse_minecraft_version,
)

__all__ = [
    "ISOLATION_ISOLATED",
    "ISOLATION_SHARED",
    "LAUNCHER_CURSEFORGE",
    "LAUNCHER_CUSTOM",
    "LAUNCHER_HMCL",
    "LAUNCHER_MODRINTH",
    "LAUNCHER_MULTIMC",
    "LAUNCHER_OFFICIAL",
    "LAUNCHER_PCL",
    "LAUNCHER_PRISM",
    "LOADER_FABRIC",
    "LOADER_FORGE",
    "LOADER_NEOFORGE",
    "LOADER_QUILT",
    "LOADER_UNKNOWN",
    "LOADER_VANILLA",
    "RESOURCE_PACK_DIR_NAMES",
    "DiscoveredInstance",
    "DiscoveredMod",
    "DiscoveredResourcePack",
    "matches_launcher_filter",
    "filter_functional_mods",
    "get_default_search_roots",
    "_scan_single_prism_instance",
    "scan_all_instances",
    "scan_curseforge_instances",
    "scan_custom_directory",
    "scan_modrinth_instances",
    "scan_official_instances",
    "scan_prism_instances",
    "apply_instance_to_preferences",
    "auto_configure_initial_asset_stack",
    "find_latest_vanilla_instance",
    "parse_minecraft_version",
]
