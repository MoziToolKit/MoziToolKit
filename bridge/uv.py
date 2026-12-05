"""
MoziToolKit UV Bridge Module.

Accelerated 2D UV geometric operations backed strictly by Rust libmtk (libmtk_py).
"""

from __future__ import annotations

from typing import List, Optional, Tuple, Any

from .engine import require_libmtk


def scale_mesh_uvs_inplace(
    uvs: Any,
    face_loop_starts: Any,
    face_loop_totals: Any,
    scale_factor: float,
) -> int:
    """Batch in-place UV scaling around each face's geometric center."""
    mtk = require_libmtk("scale_mesh_uvs_inplace")
    return mtk.scale_mesh_uvs_inplace(uvs, face_loop_starts, face_loop_totals, scale_factor)


def repair_mesh_fluid_uv_inplace(
    positions: Any,
    loop_verts: Any,
    face_loop_starts: Any,
    face_loop_totals: Any,
    uvs: Any,
    face_indices: Optional[Any] = None,
    force: bool = False,
    min_slope_threshold: float = 0.005,
) -> int:
    """
    In-place vectorized batch repair for inverted fluid UVs directly on indexed mesh geometry.
    Modifies the uvs numpy ndarray buffer directly in-place.
    Returns the number of quad faces repaired.

    Note: `positions` and `uvs` must not share or overlap underlying memory buffers.
    Source arrays must not be modified or reallocated concurrently by other threads during execution.
    """
    mtk = require_libmtk("repair_mesh_fluid_uv_inplace")
    return mtk.repair_mesh_fluid_uv_inplace(
        positions,
        loop_verts,
        face_loop_starts,
        face_loop_totals,
        uvs,
        face_indices,
        force,
        min_slope_threshold,
    )
