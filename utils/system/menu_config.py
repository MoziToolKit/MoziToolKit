"""
MoziToolKit Context Menu Configuration & Registry Manager (Facade).
Delegates configuration persistence to utils.config and menu registration to utils.system.menu_registry.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Union

logger = logging.getLogger("MoziToolKit.System.MenuConfig")


from ..config import (
    ConfigManager,
    get_config_manager,
    get_config_path,
    load_config,
    load_full_config,
    save_config,
    save_full_config,
    load_pack_stack_config,
    save_pack_stack_config,
    get_enabled_pack_entries,
    load_material_settings_config,
    save_material_settings_config,
    reset_config,
    reset_views_config,
    export_config,
    import_config,
    normalize_operator_id,
    is_valid_operator_id,
)
from .menu_registry import (
    register_operator_menu_item,
    register_menu_item,
    get_all_operators,
    get_default_presets,
    ALL_OPERATORS,
    DEFAULT_PRESETS,
    draw_dynamic_menu,
    sort_unadded_items,
)


def _normalize_views_data(views_data: dict) -> dict:
    """Helper to convert legacy operator IDs in views data to canonical IDs and filter invalid ones."""
    if not isinstance(views_data, dict):
        return views_data
    normalized = {}
    for view, items in views_data.items():
        if isinstance(items, list):
            norm_items = []
            for item in items:
                if isinstance(item, dict):
                    norm_item = dict(item)
                    if "operator" in norm_item:
                        canonical_op = normalize_operator_id(norm_item["operator"])
                        if is_valid_operator_id(canonical_op):
                            norm_item["operator"] = canonical_op
                            norm_items.append(norm_item)
                        else:
                            logger.warning(f"Ignoring untrusted/unregistered menu operator: {norm_item.get('operator')}")
                    else:
                        norm_items.append(norm_item)
            normalized[view] = norm_items

        else:
            normalized[view] = items
    return normalized


__all__ = [
    "normalize_operator_id",
    "is_valid_operator_id",
    "_normalize_views_data",
    "register_operator_menu_item",
    "register_menu_item",
    "get_all_operators",
    "get_default_presets",
    "ALL_OPERATORS",
    "DEFAULT_PRESETS",
    "draw_dynamic_menu",
    "sort_unadded_items",
    "get_config_path",
    "load_config",
    "load_full_config",
    "save_config",
    "save_full_config",
    "load_pack_stack_config",
    "save_pack_stack_config",
    "get_enabled_pack_entries",
    "load_material_settings_config",
    "save_material_settings_config",
    "reset_config",
    "reset_views_config",
    "export_config",
    "import_config",
    "get_config_manager",
]
