"""Composable shader-node group templates used by the material builder."""

from .animated import (
    ensure_animated_frame_blend,
    ensure_animated_normal_blend,
    ensure_animated_specular_blend,
    ensure_animated_uv_mapping,
    ensure_animation_scheduler,
)
from .atlas_uv_tiling import ensure_atlas_uv_bounds_tiling
from .biome import ensure_biome_tint

__all__ = (
    "ensure_animated_frame_blend",
    "ensure_animated_normal_blend",
    "ensure_animated_specular_blend",
    "ensure_animated_uv_mapping",
    "ensure_animation_scheduler",
    "ensure_atlas_uv_bounds_tiling",
    "ensure_biome_tint",
)
