"""Atlas chunk material binding for unified world meshes.

This is the orchestration layer; `bridge.world` only exposes the bridge-facing
entry point and metadata helpers.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

import bpy

from ....bridge.assets import (
    ensure_atlas_textures_extracted,
    get_cache_fingerprint,
    load_atlas_mapping_from_cache,
    load_baked_atlas_from_cache,
)
from ....bridge.material import resolve_chunk_texture_sources
from ..constants import chunk_supports_tint

logger = logging.getLogger("MoziToolKit.Materials.WorldBinding")


def _mesh_has_uv_bounds_tiling(mesh: Any) -> bool:
    """Return True if any face is a greedy-merged tiled quad carrying sprite UV bounds.

    Greedy-merged quads (`W x H` with `W >= 2` or `H >= 2`) emit local tiled coordinates
    extending to `>= 2.0` in `UVMap` alongside a normalized `(u_min, v_min, u_size, v_size)`
    rect in `mtk_uv_transform`. Unmerged world faces and baked item models (`BakedModel::to_mesh`)
    keep all `UVMap` coordinates within `[0, 1]`, so checking both avoids any false positive.
    """
    uv_layers = getattr(mesh, "uv_layers", None)
    if not uv_layers or len(uv_layers) == 0:
        return False
    uv_layer = uv_layers.active or uv_layers[0]
    uv_data = getattr(uv_layer, "data", None)
    if uv_data is None or len(uv_data) == 0:
        return False
    attrs = getattr(mesh, "attributes", None)
    if attrs is None:
        return False
    attr = attrs.get("mtk_uv_transform")
    if attr is None:
        return False
    data = getattr(attr, "data", None)
    if data is None or len(data) == 0:
        return False
    try:
        import numpy as np

        uv_buf = np.empty(len(uv_data) * 2, dtype=np.float32)
        uv_data.foreach_get("uv", uv_buf)
        if not bool(np.any(uv_buf > 1.5)):
            return False

        buf = np.empty(len(data) * 4, dtype=np.float32)
        data.foreach_get("color", buf)
        u_min = buf[0::4]
        v_min = buf[1::4]
        u_size = buf[2::4]
        v_size = buf[3::4]
        valid = (
            (u_min >= -1e-4)
            & (v_min >= -1e-4)
            & (u_size > 1e-6)
            & (u_size < 1.0 - 1e-4)
            & (v_size > 1e-6)
            & (v_size < 1.0 - 1e-4)
            & ((u_min + u_size) <= 1.0 + 1e-4)
            & ((v_min + v_size) <= 1.0 + 1e-4)
        )
        return bool(np.any(valid))
    except Exception:
        return False


def _material_slot_chunk_ids(mesh: Any) -> list[int]:
    """Chunk id stored on each material slot, or -1 when unavailable."""
    result = []
    for mat in getattr(mesh, "materials", []):
        cid = mat.get("mtk_atlas_chunk_id") if (mat is not None and hasattr(mat, "get")) else None
        if cid is not None and isinstance(cid, (int, str, float)):
            try:
                result.append(int(cid))
            except (ValueError, TypeError):
                result.append(-1)
        else:
            result.append(-1)
    return result


def face_chunk_ids(mesh: Any) -> Any:
    """Return per-face chunk ids, falling back to material-slot provenance.

    The face-level `mtk_atlas_chunk_id` attribute is kept stable for both
    internal and external meshes; material slots act as a fallback when it is
    absent.
    """
    import numpy as np

    num_polys = len(getattr(mesh, "polygons", []))
    attr = mesh.attributes.get("mtk_atlas_chunk_id") if hasattr(mesh, "attributes") else None
    if attr is not None and len(attr.data) == num_polys:
        raw = np.empty(num_polys, dtype=np.int32)
        attr.data.foreach_get("value", raw)
        return raw

    slot_chunks = _material_slot_chunk_ids(mesh)
    if not slot_chunks:
        raw = np.empty(num_polys, dtype=np.int32)
        if hasattr(mesh.polygons, "foreach_get"):
            mesh.polygons.foreach_get("material_index", raw)
        else:
            raw = np.array([getattr(p, "material_index", 0) for p in mesh.polygons], dtype=np.int32)
        return raw

    slot_lut = np.asarray(slot_chunks, dtype=np.int32)
    if (slot_lut < 0).any():
        raw = np.empty(num_polys, dtype=np.int32)
        if hasattr(mesh.polygons, "foreach_get"):
            mesh.polygons.foreach_get("material_index", raw)
        else:
            raw = np.array([getattr(p, "material_index", 0) for p in mesh.polygons], dtype=np.int32)
        return raw

    slot_indices = np.empty(num_polys, dtype=np.int32)
    if hasattr(mesh.polygons, "foreach_get"):
        mesh.polygons.foreach_get("material_index", slot_indices)
    else:
        slot_indices = np.array([getattr(p, "material_index", 0) for p in mesh.polygons], dtype=np.int32)
    np.clip(slot_indices, 0, len(slot_chunks) - 1, out=slot_indices)
    return slot_lut[slot_indices]


def ensure_world_materials(
    world_obj: Any,
    prefs=None,
    atlas: Optional[Any] = None,
    used_chunk_ids: Optional[Any] = None,
    dynamic_entity_atlases: Optional[Any] = None,
    clean_unused_slots: bool = False,
    package_reader: Optional[Any] = None,
    material_indices_are_slots: bool = False,
    expected_fingerprint: Optional[str] = None,
) -> None:
    """
    Ensures that the unified world mesh object has corresponding Atlas Chunk materials
    and shaders assigned for chunks actually present in the world geometry, hooking up
    albedo, normals, specular, emission, animated sprites, and biome tinting.
    Avoids loading textures or instantiating materials for unused atlas chunks.
    """

    if not world_obj or world_obj.type != "MESH":
        return

    from .atlas_builder import PBR_LAYOUT_VERSION, build_atlas_chunk_material
    from .dynamic_entities import (
        DYNAMIC_CHUNK_END,
        DYNAMIC_CHUNK_START,
        DYNAMIC_ENTITIES_IMAGE_NAME,
        build_dynamic_entities_material,
        dynamic_entities_image_name,
        dynamic_entities_material_name,
        update_dynamic_entities_image,
    )
    from .dynamic_maps import (
        DYNAMIC_MAP_CHUNK_END,
        DYNAMIC_MAP_CHUNK_START,
        build_dynamic_maps_material,
        dynamic_maps_image_name,
        update_dynamic_maps_image,
    )
    from ..cleaner import remap_indices_lut

    mesh = world_obj.data

    # 1. Resolve which Chunk IDs are actually present in the mesh geometry
    target_chunk_ids: Optional[set[int]] = None
    if used_chunk_ids is not None:
        target_chunk_ids = {int(c) for c in used_chunk_ids}
    elif len(getattr(mesh, "polygons", [])) > 0:
        import numpy as np

        target_chunk_ids = {int(x) for x in np.unique(face_chunk_ids(mesh)).tolist()}

    atlas_dict: dict[int, Any] = {
        int(chunk_id): data for chunk_id, data in (dynamic_entity_atlases or {}).items()
    }
    if target_chunk_ids is not None:
        atlas_dict = {
            cid: buf for cid, buf in atlas_dict.items() if cid in target_chunk_ids
        }

    for cid, buf in atlas_dict.items():
        if DYNAMIC_MAP_CHUNK_START <= cid <= DYNAMIC_MAP_CHUNK_END:
            update_dynamic_maps_image(buf, chunk_id=cid)
        else:
            update_dynamic_entities_image(buf, chunk_id=cid)

    # 0. Zero-cost Fast Path:
    # If the mesh has no polygons, or if target_chunk_ids is empty, nothing to bind
    if target_chunk_ids is not None and len(target_chunk_ids) == 0:
        return

    # If world_obj already has valid Atlas chunk materials assigned, check if we can fast-path:
    expected_mat_fp = expected_fingerprint
    if expected_mat_fp is None and package_reader is None and prefs is not None:
        expected_mat_fp = get_cache_fingerprint(prefs)

    if target_chunk_ids is not None and len(mesh.materials) > 0:
        existing_chunk_to_slot: dict[int, int] = {}
        all_valid = True
        for s_idx, mat in enumerate(mesh.materials):
            if mat is None:
                all_valid = False
                break
            cid = mat.get("mtk_atlas_chunk_id")
            if cid is None:
                all_valid = False
                break
            is_dyn = (
                DYNAMIC_MAP_CHUNK_START <= int(cid) <= DYNAMIC_MAP_CHUNK_END
                or DYNAMIC_CHUNK_START <= int(cid) <= DYNAMIC_CHUNK_END
            )
            if not is_dyn:
                if mat.get("mtk_pbr_layout") != PBR_LAYOUT_VERSION:
                    all_valid = False
                    break
                if expected_mat_fp and mat.get("mtk_stack_fingerprint") != expected_mat_fp:
                    all_valid = False
                    break
            if (
                getattr(mat, "node_tree", None) is None
                or len(mat.node_tree.nodes) == 0
                or mat.node_tree.nodes.get("Atlas UV Tiling") is not None
            ):
                all_valid = False
                break
            existing_chunk_to_slot[int(cid)] = s_idx

        can_fast_path = all_valid and (
            (not clean_unused_slots and target_chunk_ids.issubset(existing_chunk_to_slot.keys()))
            or (clean_unused_slots and target_chunk_ids == set(existing_chunk_to_slot.keys()))
        )
        if can_fast_path:
            for cid in target_chunk_ids:
                if DYNAMIC_MAP_CHUNK_START <= cid <= DYNAMIC_MAP_CHUNK_END:
                    map_slot = existing_chunk_to_slot.get(cid)
                    if map_slot is not None and map_slot < len(mesh.materials):
                        map_mat = mesh.materials[map_slot]
                        if map_mat and getattr(map_mat, "node_tree", None):
                            tex_node = map_mat.node_tree.nodes.get("DynamicMapAtlasTex")
                            if tex_node is not None:
                                img = bpy.data.images.get(dynamic_maps_image_name(cid))
                                if img is not None and (tex_node.image is None or cid in atlas_dict):
                                    tex_node.image = img
                elif DYNAMIC_CHUNK_START <= cid <= DYNAMIC_CHUNK_END:
                    skin_slot = existing_chunk_to_slot.get(cid)
                    if skin_slot is not None and skin_slot < len(mesh.materials):
                        skin_mat = mesh.materials[skin_slot]
                        if skin_mat and getattr(skin_mat, "node_tree", None):
                            tex_node = skin_mat.node_tree.nodes.get("DynamicAtlasTex")
                            if tex_node is not None:
                                img = bpy.data.images.get(dynamic_entities_image_name(cid))
                                if img is not None and (tex_node.image is None or cid in atlas_dict):
                                    tex_node.image = img
            has_chunk_attr = hasattr(mesh, "attributes") and "mtk_atlas_chunk_id" in mesh.attributes
            is_identity_mapping = all(existing_chunk_to_slot[cid] == cid for cid in target_chunk_ids)

            # Fast Path 0: strictly opt-in for callers whose `face_materials` buffer was actually
            # pre-compacted to `0..n-1` slot indices in sorted chunk-id order (`materials_are_slots=True`).
            # Assembled `VoxelWorld` meshes keep raw atlas chunk IDs (`materials_are_slots=False`) and
            # must flow through the LUT remapping below whenever `chunk_id != slot_index` (e.g. chest,
            # pot, banner, shulker, or dynamic entity chunks).
            if (
                material_indices_are_slots
                and used_chunk_ids is not None
                and len(mesh.materials) == len(target_chunk_ids)
            ):
                ordered_ids = sorted(target_chunk_ids)
                if all(
                    mat is not None
                    and int(mat.get("mtk_atlas_chunk_id", -1)) == int(ordered_ids[idx])
                    for idx, mat in enumerate(mesh.materials)
                ):
                    return

            # Fast Path A: Single used chunk (common case for incremental/localized sync)
            if len(target_chunk_ids) == 1:
                only_cid = next(iter(target_chunk_ids))
                target_slot = existing_chunk_to_slot[only_cid]
                num_polys = len(getattr(mesh, "polygons", []))
                if num_polys == 0:
                    return
                try:
                    # Single-chunk mesh faces all map to target_slot; direct fill without reading back mesh
                    import numpy as np
                    mesh.polygons.foreach_set("material_index", np.full(num_polys, target_slot, dtype=np.int32))
                except Exception as e:
                    logger.debug("Failed setting single chunk material index: %s", e)
                return

            # Multi-chunk remapping: Fast identity copy or dictionary/LUT remapping
            if hasattr(mesh, "polygons") and len(mesh.polygons) > 0:
                try:
                    import numpy as np
                    raw_cids = face_chunk_ids(mesh)
                    if is_identity_mapping:
                        # Direct assignment when slot indices match chunk IDs identically
                        mesh.polygons.foreach_set("material_index", raw_cids.astype(np.int32, copy=False))
                    elif remap_indices_lut is not None:
                        remapped = remap_indices_lut(raw_cids, existing_chunk_to_slot, default_value=0)
                        mesh.polygons.foreach_set("material_index", remapped)
                    else:
                        remapped = np.array([existing_chunk_to_slot.get(int(cid), 0) for cid in raw_cids], dtype=np.int32)
                        mesh.polygons.foreach_set("material_index", remapped)
                except Exception as e:
                    logger.debug("Failed remapping polygon material indices in fast path: %s", e)
            return

    atlas_dir = ensure_atlas_textures_extracted(prefs) if package_reader is None else None
    atlas_mapping_path = (atlas_dir / "atlas_mapping.json") if atlas_dir is not None else None

    # 2. Bind Precompiled Atlas Chunk Materials for used chunks only
    active_atlas = atlas or load_baked_atlas_from_cache(prefs)
    atlas_data = None
    if active_atlas is None:
        atlas_data = load_atlas_mapping_from_cache(prefs)

    has_dynamic_only = (
        target_chunk_ids is not None
        and len(target_chunk_ids) > 0
        and all(
            (DYNAMIC_MAP_CHUNK_START <= cid <= DYNAMIC_MAP_CHUNK_END)
            or (DYNAMIC_CHUNK_START <= cid <= DYNAMIC_CHUNK_END)
            for cid in target_chunk_ids
        )
    )

    if (
        has_dynamic_only
        or active_atlas is not None
        or atlas_data is not None
        or (atlas_mapping_path is not None and atlas_mapping_path.exists())
    ) and build_atlas_chunk_material is not None:
        try:
            # Query chunk metadata from BakedAtlas (Rust SSOT) or fallback to mapping JSON
            chunk_meta_map: dict[int, dict[str, Any]] = {}
            if active_atlas is not None and hasattr(active_atlas, "get_chunk_info"):
                if target_chunk_ids is not None:
                    for cid in sorted(target_chunk_ids):
                        cm = active_atlas.get_chunk_info(cid)
                        if cm is not None:
                            chunk_meta_map[cid] = cm
                else:
                    all_chunks = active_atlas.get_all_chunks_info() if hasattr(active_atlas, "get_all_chunks_info") else []
                    for cm in all_chunks:
                        chunk_meta_map[cm["chunk_id"]] = cm
            else:
                if atlas_data is None and atlas_mapping_path.exists():
                    atlas_data = json.loads(atlas_mapping_path.read_text(encoding="utf-8"))
                if atlas_data is not None:
                    for idx, cm in enumerate(atlas_data.get("chunks", [])):
                        cid = cm.get("chunk_id", idx)
                        if target_chunk_ids is None or cid in target_chunk_ids:
                            chunk_meta_map[cid] = cm

            if target_chunk_ids is not None:
                for cid in target_chunk_ids:
                    if DYNAMIC_MAP_CHUNK_START <= cid <= DYNAMIC_MAP_CHUNK_END:
                        chunk_meta_map[cid] = {
                            "chunk_id": cid,
                            "is_dynamic_maps": True,
                        }
                    elif DYNAMIC_CHUNK_START <= cid <= DYNAMIC_CHUNK_END:
                        chunk_meta_map[cid] = {
                            "chunk_id": cid,
                            "is_dynamic_entities": True,
                        }

            if chunk_meta_map:
                manifest_fp = expected_mat_fp if expected_mat_fp is not None else get_cache_fingerprint(prefs)

                sorted_chunks = sorted(chunk_meta_map.keys())
                chunk_to_compact_slot: dict[int, int] = {}
                compact_materials: list[Any] = []

                mesh_needs_uv_bounds = _mesh_has_uv_bounds_tiling(mesh)

                for slot_idx, chunk_id in enumerate(sorted_chunks):
                    cm = chunk_meta_map[chunk_id]
                    if cm.get("is_dynamic_maps") or DYNAMIC_MAP_CHUNK_START <= chunk_id <= DYNAMIC_MAP_CHUNK_END:
                        buf = atlas_dict.get(chunk_id)
                        mat = build_dynamic_maps_material(chunk_id=chunk_id, dynamic_map_atlas_bytes=buf)
                        compact_materials.append(mat)
                        chunk_to_compact_slot[chunk_id] = slot_idx
                        continue
                    if cm.get("is_dynamic_entities") or DYNAMIC_CHUNK_START <= chunk_id <= DYNAMIC_CHUNK_END:
                        buf = atlas_dict.get(chunk_id)
                        mat = build_dynamic_entities_material(chunk_id=chunk_id, dynamic_entity_atlas_bytes=buf)
                        compact_materials.append(mat)
                        chunk_to_compact_slot[chunk_id] = slot_idx
                        continue

                    cat = cm.get("category", "blocks")
                    c_idx = cm.get("category_chunk_index", chunk_id + 1)
                    is_anim = cm.get("is_animated", False)
                    stem = cm.get("file_stem") or (f"{cat}_anim_chunk_{c_idx:03}" if is_anim else f"{cat}_chunk_{c_idx:03}")

                    chunk_width = float(cm.get("width", 4096))
                    chunk_height = float(cm.get("height", 4096))

                    # Fast path: if material already exists in Blender and fingerprint matches, reuse directly
                    mat_name = f"MTK:Atlas:{cat}:anim:{c_idx:03}" if is_anim else f"MTK:Atlas:{cat}:{c_idx:03}"
                    existing_mat = bpy.data.materials.get(mat_name)
                    is_stale_fp = bool(
                        existing_mat is not None
                        and manifest_fp
                        and existing_mat.get("mtk_stack_fingerprint") != manifest_fp
                    )
                    is_stale_layout = bool(
                        existing_mat is not None
                        and existing_mat.get("mtk_pbr_layout") != PBR_LAYOUT_VERSION
                    )
                    existing_has_uv_bounds = bool(
                        existing_mat is not None
                        and getattr(existing_mat, "node_tree", None)
                        and existing_mat.node_tree.nodes.get("Atlas UV Bounds Tiling") is not None
                    )
                    want_uv_bounds = mesh_needs_uv_bounds or existing_has_uv_bounds
                    if (
                        existing_mat is not None
                        and not is_stale_fp
                        and not is_stale_layout
                        and getattr(existing_mat, "node_tree", None)
                        and len(existing_mat.node_tree.nodes) > 0
                        and existing_mat.node_tree.nodes.get("Atlas UV Tiling") is None
                        and existing_has_uv_bounds == want_uv_bounds
                        and existing_mat.get("mtk_atlas_chunk_id") == chunk_id
                    ):
                        compact_materials.append(existing_mat)
                        chunk_to_compact_slot[chunk_id] = slot_idx
                        continue

                    # World meshes normally map 1:1 to their atlas sprite (UVMap directly).
                    # When greedy meshing is enabled, merged quads write `(u_min, v_min, u_size, v_size)`
                    # into `mtk_uv_transform` and activate the lightweight `Atlas UV Bounds Tiling`
                    # shader node (which bypasses unmerged faces where `u_size == 0`).
                    enable_biome_tint = chunk_supports_tint(cm, cat)
                    texture_sources = resolve_chunk_texture_sources(
                        cm,
                        atlas_dir=atlas_dir,
                        active_atlas=active_atlas,
                        package_reader=package_reader,
                    )
                    mat = build_atlas_chunk_material(
                        chunk_id=chunk_id,
                        category=cat,
                        category_chunk_index=c_idx,
                        is_animated=is_anim,
                        stack_fingerprint=manifest_fp,
                        enable_biome_tint=enable_biome_tint,
                        use_attribute_node=False,
                        use_uv_bounds_tiling=want_uv_bounds,
                        atlas_width=chunk_width,
                        atlas_height=chunk_height,
                        tile_width=16.0,
                        tile_height=16.0,
                        chunk_stem=stem,
                        texture_sources=texture_sources,
                        prefs=prefs,
                    )
                    compact_materials.append(mat)
                    chunk_to_compact_slot[chunk_id] = slot_idx

                # 1. Authoritatively resolve face chunk IDs BEFORE modifying material slots
                num_polys = len(mesh.polygons) if hasattr(mesh, "polygons") else 0
                raw_cids = None
                if num_polys > 0:
                    raw_cids = face_chunk_ids(mesh)

                # 2. Reconstruct mesh.materials only if slots actually changed
                curr_mats = list(mesh.materials)
                if curr_mats != compact_materials:
                    mesh.materials.clear()
                    for mat in compact_materials:
                        mesh.materials.append(mat)

                # 3. Remap polygon material_index AFTER materials are populated
                if num_polys > 0 and raw_cids is not None:
                    if len(sorted_chunks) == 1:
                        if hasattr(mesh.polygons, "foreach_set"):
                            import numpy as np
                            mesh.polygons.foreach_set("material_index", np.zeros(num_polys, dtype=np.int32))
                        else:
                            for p in mesh.polygons:
                                p.material_index = 0
                    else:
                        import numpy as np
                        if remap_indices_lut is not None:
                            remapped = remap_indices_lut(raw_cids, chunk_to_compact_slot, default_value=0)
                        else:
                            remapped = np.array([chunk_to_compact_slot.get(int(cid), 0) for cid in raw_cids], dtype=np.int32)

                        if hasattr(mesh.polygons, "foreach_set"):
                            mesh.polygons.foreach_set("material_index", remapped)
                        else:
                            for idx, val in enumerate(remapped):
                                mesh.polygons[idx].material_index = int(val)

                    # Persist authoritative mtk_atlas_chunk_id attribute on mesh to survive future edits
                    if hasattr(mesh, "attributes") and "mtk_atlas_chunk_id" not in mesh.attributes:
                        try:
                            import numpy as np
                            attr = mesh.attributes.new(name="mtk_atlas_chunk_id", type="INT", domain="FACE")
                            attr.data.foreach_set("value", np.asarray(raw_cids, dtype=np.int32))
                        except Exception as e:
                            logger.debug("Failed saving mtk_atlas_chunk_id attribute: %s", e)

                if len(mesh.materials) > 0:
                    return
        except Exception as e:
            logger.error("Failed binding Atlas chunk materials: %s", e)
            raise

    raise RuntimeError(
        "Failed to bind world materials: Atlas cache, mapping, or materials are unavailable. "
        "Strict Golden Rules forbid falling back to untextured grey models."
    )


