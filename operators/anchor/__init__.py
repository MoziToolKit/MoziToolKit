"""
Interactive World Anchor Editing (Temporary Helper Empty + Cross-Backend GPU Overlay)
and "Apply as Center" Operator Subpackage.
"""

from __future__ import annotations

import bpy

from . import properties as _anchor_props
from .helper import (
    apply_anchor_snap_override,
    cleanup_anchor_edit,
    get_anchor_helper,
    register_handlers,
    remove_all_anchor_helpers,
    restore_user_snap,
    snapshot_user_snap,
    spawn_anchor_helper,
    sync_helper_from_preview,
    sync_preview_from_helper,
    unregister_handlers,
)
from .operators import (
    MOZI_OT_anchor_apply,
    MOZI_OT_anchor_begin_edit,
    MOZI_OT_anchor_cancel_edit,
    MOZI_OT_anchor_snap_preset,
    OPERATOR_CLASSES,
)
from .overlay import is_overlay_registered, register_overlay, unregister_overlay
from .properties import (
    MOZI_PG_anchor_edit_state,
    get_anchor_edit_state,
    resolve_effective_container_anchor,
    resolve_editing_container,
    snap_mc_anchor,
)
from .recenter import apply_anchor_as_center, collect_mtk_and_external_children


def register() -> None:
    _anchor_props.register()
    for cls in OPERATOR_CLASSES:
        try:
            bpy.utils.register_class(cls)
        except ValueError:
            pass
    register_handlers()
    register_overlay()


def unregister() -> None:
    unregister_overlay()
    unregister_handlers()
    for cls in reversed(OPERATOR_CLASSES):
        try:
            bpy.utils.unregister_class(cls)
        except (RuntimeError, ValueError):
            pass
    _anchor_props.unregister()


__all__ = [
    "OPERATOR_CLASSES",
    "MOZI_PG_anchor_edit_state",
    "MOZI_OT_anchor_begin_edit",
    "MOZI_OT_anchor_cancel_edit",
    "MOZI_OT_anchor_snap_preset",
    "MOZI_OT_anchor_apply",
    "apply_anchor_as_center",
    "apply_anchor_snap_override",
    "cleanup_anchor_edit",
    "collect_mtk_and_external_children",
    "get_anchor_edit_state",
    "get_anchor_helper",
    "is_overlay_registered",
    "remove_all_anchor_helpers",
    "resolve_effective_container_anchor",
    "resolve_editing_container",
    "restore_user_snap",
    "snap_mc_anchor",
    "snapshot_user_snap",
    "spawn_anchor_helper",
    "sync_helper_from_preview",
    "sync_preview_from_helper",
    "register",
    "unregister",
]
