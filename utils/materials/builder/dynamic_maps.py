"""
Dynamic Filled Maps Material and Image Builder (`0xFFE0..=0xFFEF`).
Uses a dedicated 1024x1024 RGBA dynamic atlas texture (slot capacity: 64 128x128 maps per chunk),
completely separate from the dynamic entity atlas (`0xFFF0..=0xFFFF`).
"""

from __future__ import annotations

import logging
from typing import Any, Optional

import bpy

from ...compat import ensure_material_node_tree, set_material_alpha_mode
from .image_utils import get_or_create_image_from_rgba

logger = logging.getLogger("MoziToolKit.Materials.DynamicMaps")

DEFAULT_DYNAMIC_MAPS_CHUNK_ID = 0xFFE0  # 65504
DYNAMIC_MAP_CHUNK_START = 0xFFE0
DYNAMIC_MAP_CHUNK_END = 0xFFEF
DYNAMIC_MAPS_IMAGE_NAME = "MTK_Dynamic_Maps_Atlas"
DYNAMIC_MAPS_MATERIAL_NAME = "MTK:Atlas:maps:dynamic"


def dynamic_maps_image_name(chunk_id: int = DEFAULT_DYNAMIC_MAPS_CHUNK_ID) -> str:
    """Returns canonical Blender image name for a dynamic filled-map atlas chunk."""
    if chunk_id == DEFAULT_DYNAMIC_MAPS_CHUNK_ID:
        return DYNAMIC_MAPS_IMAGE_NAME
    return f"MTK_Dynamic_Maps_Atlas_{chunk_id:04X}"


def dynamic_maps_material_name(chunk_id: int = DEFAULT_DYNAMIC_MAPS_CHUNK_ID) -> str:
    """Returns canonical Blender material name for a dynamic filled-map atlas chunk."""
    if chunk_id == DEFAULT_DYNAMIC_MAPS_CHUNK_ID:
        return DYNAMIC_MAPS_MATERIAL_NAME
    return f"MTK:Atlas:maps:dynamic_{chunk_id:04X}"


def update_dynamic_maps_image(
    rgba_bytes_or_memview: Any,
    chunk_id: int = DEFAULT_DYNAMIC_MAPS_CHUNK_ID,
    image_name: Optional[str] = None,
    width: int = 1024,
    height: int = 1024,
) -> Optional[Any]:
    """Creates or updates the Blender Image datablock with latest dynamic map atlas RGBA bytes."""
    if rgba_bytes_or_memview is None:
        return None

    if image_name is None:
        image_name = dynamic_maps_image_name(chunk_id)

    if len(rgba_bytes_or_memview) < width * height * 4:
        logger.warning(
            "Dynamic map atlas buffer length (%d) is smaller than expected (%d) for chunk 0x%04X",
            len(rgba_bytes_or_memview),
            width * height * 4,
            chunk_id,
        )
        return None

    return get_or_create_image_from_rgba(
        image_name=image_name,
        width=width,
        height=height,
        rgba_bytes_or_memview=rgba_bytes_or_memview,
        colorspace="sRGB",
        force_reload=True,
        flip_y=True,
        pack=True,
    )


def build_dynamic_maps_material(
    chunk_id: int = DEFAULT_DYNAMIC_MAPS_CHUNK_ID,
    dynamic_map_atlas_bytes: Optional[Any] = None,
    image_name: Optional[str] = None,
    mat_name: Optional[str] = None,
) -> Optional[Any]:
    """Builds or retrieves the dedicated Principled BSDF material for filled maps (`0xFFE0..=0xFFEF`)."""
    if mat_name is None:
        mat_name = dynamic_maps_material_name(chunk_id)
    if image_name is None:
        image_name = dynamic_maps_image_name(chunk_id)

    if dynamic_map_atlas_bytes is not None:
        img = update_dynamic_maps_image(
            dynamic_map_atlas_bytes,
            chunk_id=chunk_id,
            image_name=image_name,
        )
    else:
        img = bpy.data.images.get(image_name)

    mat = bpy.data.materials.get(mat_name)
    if mat is None:
        mat = bpy.data.materials.new(name=mat_name)

    mat["mtk_atlas_chunk_id"] = chunk_id
    mat["mtk_atlas_category"] = "maps"
    mat["mtk_pbr_layout"] = "mtk_dynamic_maps_v1"

    set_material_alpha_mode(mat, dithered=True)

    tree = ensure_material_node_tree(mat)
    if tree is None:
        return mat

    nodes = tree.nodes
    tex_node = nodes.get("DynamicMapAtlasTex")
    if tex_node is None or len(nodes) < 3:
        nodes.clear()
        output = nodes.new("ShaderNodeOutputMaterial")
        output.location = (300, 0)

        bsdf = nodes.new("ShaderNodeBsdfPrincipled")
        bsdf.location = (0, 0)
        if "Roughness" in bsdf.inputs:
            bsdf.inputs["Roughness"].default_value = 1.0
        if "Specular IOR Level" in bsdf.inputs:
            bsdf.inputs["Specular IOR Level"].default_value = 0.0

        tex_node = nodes.new("ShaderNodeTexImage")
        tex_node.name = "DynamicMapAtlasTex"
        tex_node.location = (-320, 0)
        tex_node.interpolation = "Closest"
        tex_node.extension = "CLIP"

        uv_node = nodes.new("ShaderNodeUVMap")
        uv_node.location = (-560, 0)
        uv_node.uv_map = "UVMap"

        links = tree.links
        links.new(uv_node.outputs["UV"], tex_node.inputs["Vector"])
        links.new(tex_node.outputs["Color"], bsdf.inputs["Base Color"])
        if "Alpha" in bsdf.inputs:
            links.new(tex_node.outputs["Alpha"], bsdf.inputs["Alpha"])
        links.new(bsdf.outputs["BSDF"], output.inputs["Surface"])

    if img is not None:
        tex_node.image = img

    return mat


def extract_resident_dynamic_map_atlases() -> Optional[dict[int, bytes]]:
    """
    Extracts raw RGBA8 bytes for resident dynamic map atlas images in Blender (0xFFE0..=0xFFEF).
    Converts Blender bottom-up float pixels into top-down RGBA8 bytes.
    """
    import numpy as np

    try:
        extracted: dict[int, bytes] = {}
        for cid in range(DYNAMIC_MAP_CHUNK_START, DYNAMIC_MAP_CHUNK_END + 1):
            img_name = dynamic_maps_image_name(cid)
            img = bpy.data.images.get(img_name)
            if img is not None and img.size[0] >= 128 and img.size[1] >= 128:
                w, h = img.size[0], img.size[1]
                pixels = np.empty(w * h * 4, dtype=np.float32)
                img.pixels.foreach_get(pixels)
                u8 = np.clip(pixels * 255.0 + 0.5, 0, 255).astype(np.uint8).reshape((h, w, 4))
                extracted[cid] = np.ascontiguousarray(np.flipud(u8)).tobytes()

        if extracted:
            return extracted
    except Exception as e:
        logger.debug("Failed extracting dynamic map atlases from Blender images: %s", e)

    return None
