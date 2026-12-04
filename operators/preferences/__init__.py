"""
Preference operators subpackage.
"""

from .op_packs import (
    MOZI_OT_pack_add,
    MOZI_OT_pack_remove,
    MOZI_OT_pack_move,
    MOZI_OT_pack_detect,
    MOZI_OT_scan_instances,
    MOZI_OT_pick_custom_instance_dir,
    MOZI_OT_remove_custom_instance_dir,
    OPERATORS_PREFERENCES_PACKS,
)

__all__ = [
    "MOZI_OT_pack_add",
    "MOZI_OT_pack_remove",
    "MOZI_OT_pack_move",
    "MOZI_OT_pack_detect",
    "MOZI_OT_scan_instances",
    "MOZI_OT_pick_custom_instance_dir",
    "MOZI_OT_remove_custom_instance_dir",
    "OPERATORS_PREFERENCES_PACKS",
]
