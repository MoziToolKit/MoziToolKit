"""
Interactive 3D Viewport World Anchor Gizmo & "Apply as Center" Operator Subpackage.
"""

from __future__ import annotations

import bpy

from . import properties as _anchor_props
from .gizmo import GIZMO_CLASSES, MOZI_GGT_world_anchor, MOZI_GT_world_anchor
from .operators import (
    MOZI_OT_anchor_apply,
    MOZI_OT_anchor_begin_edit,
    MOZI_OT_anchor_cancel_edit,
    MOZI_OT_anchor_snap_preset,
    OPERATOR_CLASSES,
)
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
    for cls in GIZMO_CLASSES + OPERATOR_CLASSES:
        try:
            bpy.utils.register_class(cls)
        except ValueError:
            pass


def unregister() -> None:
    for cls in reversed(GIZMO_CLASSES + OPERATOR_CLASSES):
        try:
            bpy.utils.unregister_class(cls)
        except (RuntimeError, ValueError):
            pass
    _anchor_props.unregister()


__all__ = [
    "GIZMO_CLASSES",
    "OPERATOR_CLASSES",
    "MOZI_GT_world_anchor",
    "MOZI_GGT_world_anchor",
    "MOZI_PG_anchor_edit_state",
    "MOZI_OT_anchor_begin_edit",
    "MOZI_OT_anchor_cancel_edit",
    "MOZI_OT_anchor_snap_preset",
    "MOZI_OT_anchor_apply",
    "apply_anchor_as_center",
    "collect_mtk_and_external_children",
    "get_anchor_edit_state",
    "resolve_effective_container_anchor",
    "resolve_editing_container",
    "snap_mc_anchor",
    "register",
    "unregister",
]
