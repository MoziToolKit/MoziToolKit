"""
Unified Dynamic Atlas Material & Image Builder (SSOT).

Handles both dedicated runtime dynamic atlas families:
- Filled Maps (`0xFFE0..=0xFFEF`): 1024x1024 RGBA (64 128x128 maps per chunk)
- Dynamic Entities (`0xFFF0..=0xFFFF`): 1024x1024 RGBA (256 64x64 player skulls/banners per chunk)
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from typing import Any, Optional

import bpy

from ...compat import ensure_material_node_tree, set_material_alpha_mode
from .image_utils import _is_valid_image, get_or_create_image_from_rgba

logger = logging.getLogger("MoziToolKit.Materials.DynamicAtlas")

DEFAULT_DYNAMIC_MAPS_CHUNK_ID = 0xFFE0  # 65504
DYNAMIC_MAPS_CHUNK_START = 0xFFE0
DYNAMIC_MAPS_CHUNK_END = 0xFFEF
DYNAMIC_MAPS_IMAGE_NAME = "MTK_Dynamic_Maps_Atlas"
DYNAMIC_MAPS_MATERIAL_NAME = "MTK:Atlas:maps:dynamic"

DEFAULT_DYNAMIC_ENTITIES_CHUNK_ID = 0xFFF0  # 65520
DYNAMIC_ENTITIES_CHUNK_START = 0xFFF0
DYNAMIC_ENTITIES_CHUNK_END = 0xFFFF
DYNAMIC_ENTITIES_IMAGE_NAME = "MTK_Dynamic_Entities_Atlas"
DYNAMIC_ENTITIES_MATERIAL_NAME = "MTK:Atlas:entities:dynamic"


@dataclass(frozen=True)
class DynamicAtlasSpec:
    """Declarative specification for a dynamic runtime atlas chunk range."""

    category: str
    chunk_start: int
    chunk_end: int
    default_chunk_id: int
    default_image_name: str
    image_prefix: str
    default_material_name: str
    material_prefix: str
    pbr_layout: str
    tex_node_name: str
    roughness: float
    specular_ior_level: Optional[float]
    metallic: Optional[float]
    extension: Optional[str]
    connect_uv_map: bool
    min_resident_size: int

    def image_name(self, chunk_id: int) -> str:
        if chunk_id == self.default_chunk_id:
            return self.default_image_name
        return f"{self.image_prefix}_{chunk_id:04X}"

    def material_name(self, chunk_id: int) -> str:
        if chunk_id == self.default_chunk_id:
            return self.default_material_name
        return f"{self.material_prefix}_{chunk_id:04X}"


MAPS_ATLAS_SPEC = DynamicAtlasSpec(
    category="maps",
    chunk_start=DYNAMIC_MAPS_CHUNK_START,
    chunk_end=DYNAMIC_MAPS_CHUNK_END,
    default_chunk_id=DEFAULT_DYNAMIC_MAPS_CHUNK_ID,
    default_image_name=DYNAMIC_MAPS_IMAGE_NAME,
    image_prefix=DYNAMIC_MAPS_IMAGE_NAME,
    default_material_name=DYNAMIC_MAPS_MATERIAL_NAME,
    material_prefix=DYNAMIC_MAPS_MATERIAL_NAME,
    pbr_layout="mtk_dynamic_maps_v1",
    tex_node_name="DynamicMapAtlasTex",
    roughness=1.0,
    specular_ior_level=0.0,
    metallic=None,
    extension="CLIP",
    connect_uv_map=True,
    min_resident_size=128,
)

ENTITIES_ATLAS_SPEC = DynamicAtlasSpec(
    category="entities",
    chunk_start=DYNAMIC_ENTITIES_CHUNK_START,
    chunk_end=DYNAMIC_ENTITIES_CHUNK_END,
    default_chunk_id=DEFAULT_DYNAMIC_ENTITIES_CHUNK_ID,
    default_image_name=DYNAMIC_ENTITIES_IMAGE_NAME,
    image_prefix=DYNAMIC_ENTITIES_IMAGE_NAME,
    default_material_name=DYNAMIC_ENTITIES_MATERIAL_NAME,
    material_prefix=DYNAMIC_ENTITIES_MATERIAL_NAME,
    pbr_layout="mtk_dynamic_entities_v1",
    tex_node_name="DynamicAtlasTex",
    roughness=0.5,
    specular_ior_level=None,
    metallic=0.0,
    extension=None,
    connect_uv_map=False,
    min_resident_size=64,
)

DYNAMIC_ATLAS_SPECS: tuple[DynamicAtlasSpec, ...] = (
    MAPS_ATLAS_SPEC,
    ENTITIES_ATLAS_SPEC,
)


def get_dynamic_atlas_spec(chunk_id: int) -> Optional[DynamicAtlasSpec]:
    """Returns the dynamic atlas spec owning `chunk_id`, or `None` for static chunks."""
    cid = int(chunk_id)
    for spec in DYNAMIC_ATLAS_SPECS:
        if spec.chunk_start <= cid <= spec.chunk_end:
            return spec
    return None


def is_dynamic_chunk_id(chunk_id: int) -> bool:
    """Returns True if `chunk_id` belongs to any runtime dynamic atlas range."""
    return get_dynamic_atlas_spec(chunk_id) is not None


def _require_spec(chunk_id: int) -> DynamicAtlasSpec:
    spec = get_dynamic_atlas_spec(chunk_id)
    if spec is None:
        raise ValueError(f"Chunk ID 0x{int(chunk_id):04X} is not a dynamic atlas chunk")
    return spec


def dynamic_atlas_image_name(chunk_id: int = DEFAULT_DYNAMIC_ENTITIES_CHUNK_ID) -> str:
    """Returns canonical Blender image name for a dynamic atlas chunk."""
    return _require_spec(chunk_id).image_name(int(chunk_id))


def dynamic_atlas_material_name(chunk_id: int = DEFAULT_DYNAMIC_ENTITIES_CHUNK_ID) -> str:
    """Returns canonical Blender material name for a dynamic atlas chunk."""
    return _require_spec(chunk_id).material_name(int(chunk_id))


def update_dynamic_atlas_image(
    rgba_bytes_or_memview: Any,
    chunk_id: int = DEFAULT_DYNAMIC_ENTITIES_CHUNK_ID,
    image_name: Optional[str] = None,
    width: int = 1024,
    height: int = 1024,
) -> Optional[Any]:
    """Creates or updates the Blender Image datablock with latest dynamic atlas RGBA8 bytes."""
    if rgba_bytes_or_memview is None:
        return None

    spec = _require_spec(chunk_id)
    if image_name is None:
        image_name = spec.image_name(int(chunk_id))

    if len(rgba_bytes_or_memview) < width * height * 4:
        logger.warning(
            "Dynamic %s atlas buffer length (%d) is smaller than expected (%d) for chunk 0x%04X",
            spec.category,
            len(rgba_bytes_or_memview),
            width * height * 4,
            int(chunk_id),
        )
        return None

    digest = hashlib.blake2b(rgba_bytes_or_memview, digest_size=16).hexdigest()
    existing = bpy.data.images.get(image_name)
    if (
        _is_valid_image(existing, width, height)
        and existing.get("mtk_rgba_digest") == digest
    ):
        return existing

    img = get_or_create_image_from_rgba(
        image_name=image_name,
        width=width,
        height=height,
        rgba_bytes_or_memview=rgba_bytes_or_memview,
        colorspace="sRGB",
        force_reload=True,
        flip_y=True,
        pack=True,
    )
    if img is not None:
        try:
            img["mtk_rgba_digest"] = digest
        except Exception:
            pass
    return img


def build_dynamic_atlas_material(
    chunk_id: int = DEFAULT_DYNAMIC_ENTITIES_CHUNK_ID,
    atlas_bytes: Optional[Any] = None,
    image_name: Optional[str] = None,
    mat_name: Optional[str] = None,
) -> Optional[Any]:
    """Builds or retrieves the Principled BSDF material for any dynamic atlas chunk."""
    cid = int(chunk_id)
    spec = _require_spec(cid)
    if mat_name is None:
        mat_name = spec.material_name(cid)
    if image_name is None:
        image_name = spec.image_name(cid)

    if atlas_bytes is not None:
        img = update_dynamic_atlas_image(
            atlas_bytes,
            chunk_id=cid,
            image_name=image_name,
        )
    else:
        img = bpy.data.images.get(image_name)

    mat = bpy.data.materials.get(mat_name)
    if mat is None:
        mat = bpy.data.materials.new(name=mat_name)

    mat["mtk_atlas_chunk_id"] = cid
    mat["mtk_atlas_category"] = spec.category
    mat["mtk_pbr_layout"] = spec.pbr_layout

    set_material_alpha_mode(mat, dithered=True)

    tree = ensure_material_node_tree(mat)
    if tree is None:
        return mat

    nodes = tree.nodes
    tex_node = nodes.get(spec.tex_node_name)
    if tex_node is None or len(nodes) < 3:
        nodes.clear()
        output = nodes.new("ShaderNodeOutputMaterial")
        output.name = "Material Output"
        output.location = (350, 0)

        bsdf = nodes.new("ShaderNodeBsdfPrincipled")
        bsdf.name = "Principled BSDF"
        bsdf.location = (50, 0)
        if "Roughness" in bsdf.inputs:
            bsdf.inputs["Roughness"].default_value = spec.roughness
        if spec.specular_ior_level is not None and "Specular IOR Level" in bsdf.inputs:
            bsdf.inputs["Specular IOR Level"].default_value = spec.specular_ior_level
        if spec.metallic is not None and "Metallic" in bsdf.inputs:
            bsdf.inputs["Metallic"].default_value = spec.metallic

        tex_node = nodes.new("ShaderNodeTexImage")
        tex_node.name = spec.tex_node_name
        tex_node.location = (-280, 0)
        tex_node.interpolation = "Closest"
        if spec.extension is not None:
            tex_node.extension = spec.extension

        links = tree.links
        if spec.connect_uv_map:
            uv_node = nodes.new("ShaderNodeUVMap")
            uv_node.location = (-540, 0)
            uv_node.uv_map = "UVMap"
            links.new(uv_node.outputs["UV"], tex_node.inputs["Vector"])

        links.new(tex_node.outputs["Color"], bsdf.inputs["Base Color"])
        if "Alpha" in bsdf.inputs and "Alpha" in tex_node.outputs:
            links.new(tex_node.outputs["Alpha"], bsdf.inputs["Alpha"])
        links.new(bsdf.outputs["BSDF"], output.inputs["Surface"])

    if img is not None:
        tex_node.image = img

    return mat


def refresh_dynamic_material_image(
    mat: Any,
    chunk_id: int,
    force_rebind: bool = False,
) -> None:
    """Rebinds the dynamic atlas image on an existing material's texture node if needed."""
    spec = get_dynamic_atlas_spec(chunk_id)
    if spec is None or mat is None or getattr(mat, "node_tree", None) is None:
        return
    tex_node = mat.node_tree.nodes.get(spec.tex_node_name)
    if tex_node is None:
        return
    img = bpy.data.images.get(spec.image_name(int(chunk_id)))
    if img is not None and (tex_node.image is None or force_rebind):
        tex_node.image = img


def extract_resident_dynamic_atlases() -> Optional[dict[int, bytes]]:
    """
    Extracts raw top-down RGBA8 bytes for all resident dynamic atlas images in Blender
    (both filled maps `0xFFE0..=0xFFEF` and dynamic entities `0xFFF0..=0xFFFF`).
    """
    import numpy as np

    try:
        extracted: dict[int, bytes] = {}
        for spec in DYNAMIC_ATLAS_SPECS:
            for cid in range(spec.chunk_start, spec.chunk_end + 1):
                img = bpy.data.images.get(spec.image_name(cid))
                if (
                    img is not None
                    and img.size[0] >= spec.min_resident_size
                    and img.size[1] >= spec.min_resident_size
                ):
                    w, h = img.size[0], img.size[1]
                    pixels = np.empty(w * h * 4, dtype=np.float32)
                    img.pixels.foreach_get(pixels)
                    u8 = np.clip(pixels * 255.0 + 0.5, 0, 255).astype(np.uint8).reshape((h, w, 4))
                    extracted[cid] = np.ascontiguousarray(np.flipud(u8)).tobytes()

        if extracted:
            return extracted
    except Exception as e:
        logger.debug("Failed extracting dynamic atlases from Blender images: %s", e)

    return None
