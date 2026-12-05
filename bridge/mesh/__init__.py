"""
MoziToolKit Mesh Bridge Module.

High-throughput geometry and attribute marshalling between Blender Mesh (bpy.types.Mesh)
and libmtk (Rust PyMeshData), featuring strict separation between standard Python APIs
and hardware-accelerated direct DNA raw memory writes.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..dna import is_dna_enabled
from ..engine import get_libmtk
from .attributes import (
    inject_custom_attributes,
    inject_face_attribute_float,
    inject_face_attribute_float4,
    inject_face_attribute_int,
    inject_face_attribute_vector,
    inject_face_source_texture_palette,
    resolve_source_texture_keys,
    resolve_source_texture_keys_paletted,
)
from .constants import (
    BLENDER_TO_MTK_DOMAIN,
    BLENDER_TO_MTK_TYPE,
    MTK_TO_BLENDER_DOMAIN,
    MTK_TO_BLENDER_TYPE,
    _get_mesh,
    get_mesh,
)
from .dna import (
    inject_color_attributes_dna,
    inject_face_materials_dna,
    inject_topology_dna,
    inject_uvs_dna,
    inject_vertex_normals_dna,
    inject_vertex_positions_dna,
)
from .extract import extract_mesh_data, extract_mesh_data_dna
from .topology import analyze_mesh_hard_edges
from .standard import (
    inject_color_attributes_standard,
    inject_face_materials_standard,
    inject_topology_standard,
    inject_uvs_standard,
    inject_vertex_normals_standard,
    inject_vertex_positions_standard,
)

logger = logging.getLogger("MoziToolKit.Bridge.Mesh")

_LAST_INJECTION_SUB_STAGES: List[Tuple[str, float, Optional[int]]] = []


def get_last_injection_sub_stages() -> List[Tuple[str, float, Optional[int]]]:
    """Returns the sub-stage timing breakdown of the most recent inject_mesh_data call."""
    return list(_LAST_INJECTION_SUB_STAGES)


def __getattr__(name: str) -> Any:
    mtk = get_libmtk()
    if name == "MeshData":
        return getattr(mtk, "MeshData", Any) if mtk else Any
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


def inject_mesh_data(
    mesh_data: Any,
    mesh_or_obj: Any,
    uv_layer_name: Optional[str] = None,
    update_topology: bool = False,
    update_normals: bool = False,
    inject_attributes: bool = True,
    shade_smooth: bool = False,
    skip_string_attributes: bool = False,
    use_dna: bool = True,
) -> bool:
    """
    Injects processed geometry and custom attributes from PyMeshData into a Blender Mesh.

    Automatically dispatches between the high-throughput DNA raw memory channel
    and the 100% stable standard BPy channel with graceful fallback.

    Topology Note: Topology injection directly supports pure quad meshes (is_quad=True)
    and pure triangle meshes (is_quad=False). Meshes containing mixed polygon counts
    are injected via their triangulated representation.

    Returns:
        bool: True if mesh data was successfully injected; False if validation failed
              or geometry/normal injection failed.
    """
    mesh = get_mesh(mesh_or_obj)
    if mesh is None:
        logger.warning("inject_mesh_data: resolved mesh is None")
        return False

    v_count = mesh_data.vertex_count
    if v_count == 0:
        logger.debug("inject_mesh_data: mesh_data has 0 vertices; skipping injection")
        return False

    sub_stages: List[Tuple[str, float, Optional[int]]] = []
    topology_updated = False
    needs_topology = update_topology or len(getattr(mesh, "vertices", [])) != v_count
    # Blender 4.2+/5.x shares mesh attribute buffers via implicit sharing (CoW). Raw DNA
    # pointer writes are only safe immediately after `clear_geometry()` + `add()` creates a
    # fresh unshared buffer; in-place updates without topology reallocation must go through
    # RNA `foreach_set` so Blender unshares CoW buffers first.
    allow_dna = use_dna and is_dna_enabled() and needs_topology

    t_stage = time.perf_counter()
    if needs_topology:
        face_count = mesh_data.face_count
        tri_count = mesh_data.triangle_count
        total_indices = tri_count * 3
        is_quad = (
            total_indices > 0
            and total_indices % 6 == 0
            and face_count == total_indices // 6
        )

        # 1. Try DNA fast path if enabled
        if allow_dna:
            try:
                topology_updated = inject_topology_dna(
                    mesh,
                    mesh_data,
                    v_count,
                    is_quad,
                    total_indices,
                    shade_smooth=shade_smooth,
                )
            except Exception as e:
                logger.debug("DNA direct topology injection fallback: %s", e)
                topology_updated = False

        # 2. Fallback to standard Python API
        if not topology_updated:
            topology_updated = inject_topology_standard(
                mesh, mesh_data, v_count, is_quad, total_indices, shade_smooth=shade_smooth
            )
            if not topology_updated:
                logger.error("Failed to inject mesh topology into mesh %s", getattr(mesh, "name", "<unnamed>"))
                return False
        sub_stages.append(("inject_topology", (time.perf_counter() - t_stage) * 1000.0, v_count))

    # Vertex positions injection if topology was not recreated
    if not topology_updated:
        t_stage = time.perf_counter()
        pos_injected = False
        if allow_dna:
            try:
                pos_injected = inject_vertex_positions_dna(mesh, mesh_data)
            except Exception as e:
                logger.debug("DNA direct positions injection fallback: %s", e)
        if not pos_injected:
            if not inject_vertex_positions_standard(mesh, mesh_data):
                logger.error("Failed to inject vertex positions into mesh %s", getattr(mesh, "name", "<unnamed>"))
                return False
        sub_stages.append(("inject_positions", (time.perf_counter() - t_stage) * 1000.0, v_count))

    # Normals injection
    if update_normals:
        t_stage = time.perf_counter()
        norm_injected = False
        if allow_dna:
            try:
                norm_injected = inject_vertex_normals_dna(mesh, mesh_data)
            except Exception as e:
                logger.debug("DNA direct normals injection fallback: %s", e)
        if not norm_injected:
            if not inject_vertex_normals_standard(mesh, mesh_data):
                logger.error("Failed to inject vertex normals into mesh %s", getattr(mesh, "name", "<unnamed>"))
                return False
        sub_stages.append(("inject_normals", (time.perf_counter() - t_stage) * 1000.0, v_count))

    # UVs injection
    t_stage = time.perf_counter()
    uv_injected = False
    if allow_dna:
        try:
            uv_injected = inject_uvs_dna(mesh, mesh_data, uv_layer_name=uv_layer_name)
        except Exception as e:
            logger.debug("DNA direct UV injection fallback: %s", e)
    if not uv_injected:
        inject_uvs_standard(mesh, mesh_data, uv_layer_name=uv_layer_name)
    sub_stages.append(("inject_uvs", (time.perf_counter() - t_stage) * 1000.0, len(getattr(mesh, "loops", []))))

    # Color attributes injection
    t_stage = time.perf_counter()
    col_injected = False
    if allow_dna:
        try:
            col_injected = inject_color_attributes_dna(mesh, mesh_data)
        except Exception as e:
            logger.debug("DNA direct color injection fallback: %s", e)
    if not col_injected:
        inject_color_attributes_standard(mesh, mesh_data)
    sub_stages.append(("inject_colors", (time.perf_counter() - t_stage) * 1000.0, len(getattr(mesh, "loops", []))))

    # Face materials injection (Fast-Path DNA direct write, Safe-Path fallback)
    t_stage = time.perf_counter()
    mat_injected = False
    if allow_dna:
        try:
            mat_injected = inject_face_materials_dna(mesh, mesh_data)
        except Exception as e:
            logger.debug("DNA direct material injection fallback: %s", e)
    if not mat_injected:
        inject_face_materials_standard(mesh, mesh_data)
    sub_stages.append(("inject_materials", (time.perf_counter() - t_stage) * 1000.0, len(getattr(mesh, "polygons", []))))

    # Extra custom attributes
    if inject_attributes:
        t_stage = time.perf_counter()
        inject_custom_attributes(
            mesh,
            mesh_data,
            skip_string_attributes=skip_string_attributes,
            use_dna=allow_dna,
        )
        sub_stages.append(("inject_custom_attrs", (time.perf_counter() - t_stage) * 1000.0, len(mesh_data.attribute_names())))

    t_stage = time.perf_counter()
    mesh.update(calc_edges=topology_updated)
    sub_stages.append(("mesh_update_edges", (time.perf_counter() - t_stage) * 1000.0, len(getattr(mesh, "edges", []))))

    global _LAST_INJECTION_SUB_STAGES
    _LAST_INJECTION_SUB_STAGES = sub_stages
    return True


__all__ = [
    "BLENDER_TO_MTK_DOMAIN",
    "BLENDER_TO_MTK_TYPE",
    "MTK_TO_BLENDER_DOMAIN",
    "MTK_TO_BLENDER_TYPE",
    "_get_mesh",
    "analyze_mesh_hard_edges",
    "extract_mesh_data",
    "extract_mesh_data_dna",
    "get_last_injection_sub_stages",
    "inject_custom_attributes",
    "inject_face_attribute_float",
    "inject_face_attribute_float4",
    "inject_face_attribute_int",
    "inject_face_attribute_vector",
    "inject_face_materials_dna",
    "inject_face_source_texture_palette",
    "inject_mesh_data",
    "resolve_source_texture_keys",
    "resolve_source_texture_keys_paletted",
]
