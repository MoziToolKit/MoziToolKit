"""
MoziToolKit Utils: Voxel Point Cloud Scene & Hierarchy Management.

Provides Blender object hierarchy, Mask modifier gating, and selection utilities
for companion voxel point clouds.
"""

from __future__ import annotations

from .hierarchy import (
    MASK_MODIFIER_NAME,
    VOXEL_VERTEX_GROUP,
    are_world_clouds_visible,
    count_world_cloud_voxels,
    ensure_voxel_child_cloud,
    get_associated_parent_mesh,
    get_associated_voxel_cloud,
    is_voxel_cloud_object,
    is_voxel_cloud_visible,
    resolve_world_point_clouds,
    set_voxel_cloud_visibility,
    set_voxel_mask_threshold,
    set_world_clouds_visibility,
    setup_voxel_mask_modifier,
)

__all__ = [
    "MASK_MODIFIER_NAME",
    "VOXEL_VERTEX_GROUP",
    "is_voxel_cloud_object",
    "resolve_world_point_clouds",
    "setup_voxel_mask_modifier",
    "set_voxel_mask_threshold",
    "set_voxel_cloud_visibility",
    "set_world_clouds_visibility",
    "is_voxel_cloud_visible",
    "are_world_clouds_visible",
    "count_world_cloud_voxels",
    "get_associated_voxel_cloud",
    "get_associated_parent_mesh",
    "ensure_voxel_child_cloud",
]
