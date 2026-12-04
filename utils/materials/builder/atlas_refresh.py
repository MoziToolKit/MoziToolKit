"""
MoziToolKit Atlas Image Refresh (Blender host side).

Keeps already-loaded `bpy.data.images` datablocks in sync with the on-disk /
packaged atlas cache. This is pure DCC host business: it must not live in
`MoziToolKit.bridge`, which only marshals data between Blender and libmtk.
"""

from __future__ import annotations

import logging
from pathlib import Path

import bpy

from ....bridge.assets.cache import get_cache_dir

logger = logging.getLogger("MoziToolKit.Utils.Materials.Builder.AtlasRefresh")


def reload_atlas_images(prefs=None) -> int:
    """
    Finds loaded Blender image datablocks originating from the atlas cache directory
    or compiled .mtkcache container, refreshing image pixels and mipmaps so changes immediately
    reflect on screen.
    Returns the count of successfully reloaded images.
    """

    if not hasattr(bpy, "data") or not hasattr(bpy.data, "images"):
        return 0

    cache_dir = get_cache_dir(prefs)
    atlas_dir = cache_dir / "atlas"
    atlas_dir_str = str(atlas_dir.resolve()).lower()

    reloaded_count = 0

    # 1. Reload file-backed images
    for img in bpy.data.images:
        fp = getattr(img, "filepath", "")
        if not fp:
            continue
        try:
            resolved_fp = str(Path(bpy.path.abspath(fp)).resolve()).lower()
            if atlas_dir_str in resolved_fp or "atlas" in resolved_fp:
                if hasattr(img, "reload"):
                    img.reload()
                    reloaded_count += 1
        except Exception:
            continue

    # 2. Reload in-memory packed atlas images from active cache package (all PBR channels)
    try:
        from ....bridge.assets.cache import (
            get_cached_texture_f32,
            get_cached_texture_rgba,
            load_baked_atlas_from_cache,
        )
        from .image_utils import get_or_create_image_from_f32, get_or_create_image_from_rgba

        active_atlas = load_baked_atlas_from_cache(prefs)
        if active_atlas is not None and hasattr(active_atlas, "get_all_chunks_info"):
            chunks_info = active_atlas.get_all_chunks_info()
            for cm in chunks_info:
                cid = cm.get("chunk_id", 0)
                cat = cm.get("category", "blocks")
                c_idx = cm.get("category_chunk_index", cid + 1)
                is_anim = cm.get("is_animated", False)
                stem = cm.get("file_stem") or (f"{cat}_anim_chunk_{c_idx:03}" if is_anim else f"{cat}_chunk_{c_idx:03}")
                w = int(cm.get("width", 4096))
                h = int(cm.get("height", 4096))

                # Albedo channel (prefer BakedAtlas direct f32, fallback to cache package chunk)
                albedo_names = [f"{stem}.png", stem, f"{cat}_chunk_{c_idx:03}.png"]
                albedo_img = next((bpy.data.images.get(nm) for nm in albedo_names if bpy.data.images.get(nm) is not None), None)
                if albedo_img is not None:
                    f32_tuple = None
                    if hasattr(active_atlas, "get_chunk_albedo_f32"):
                        try:
                            albedo_f32 = active_atlas.get_chunk_albedo_f32(cid, flip_v=True)
                            if albedo_f32 is not None:
                                f32_tuple = (w, h, albedo_f32)
                        except Exception:
                            pass
                    if f32_tuple is None:
                        f32_tuple = get_cached_texture_f32(f"atlas/textures/{stem}.png", prefs=prefs, flip_y=True)

                    if f32_tuple is not None:
                        _, _, albedo_f32 = f32_tuple
                        try:
                            if albedo_img.size[0] != w or albedo_img.size[1] != h:
                                albedo_img.scale(w, h)
                            albedo_img.pixels.foreach_set(albedo_f32)
                            albedo_img.update()
                            reloaded_count += 1
                        except Exception:
                            pass

                # Auxiliary PBR channels (_overlay, _n, _orm, _aux)
                channel_specs = (
                    (f"{stem}_overlay.png", "sRGB"),
                    (f"{stem}_n.png", "Non-Color"),
                    (f"{stem}_orm.png", "Non-Color"),
                    (f"{stem}_aux.png", "Non-Color"),
                )
                for file_name, colorspace in channel_specs:
                    ch_img = bpy.data.images.get(file_name)
                    if ch_img is None:
                        continue
                    chunk_key = f"atlas/textures/{file_name}"
                    f32_ch = get_cached_texture_f32(chunk_key, prefs=prefs, flip_y=True)
                    if f32_ch is not None:
                        cw, ch, buf = f32_ch
                        if get_or_create_image_from_f32(
                            file_name, cw, ch, buf, colorspace=colorspace, force_reload=True
                        ) is not None:
                            reloaded_count += 1
                        continue
                    rgba_ch = get_cached_texture_rgba(chunk_key, prefs=prefs, flip_y=True)
                    if rgba_ch is not None:
                        cw, ch, buf = rgba_ch
                        if get_or_create_image_from_rgba(
                            file_name, cw, ch, buf, colorspace=colorspace, force_reload=True, flip_y=False
                        ) is not None:
                            reloaded_count += 1
    except Exception as e:
        logger.debug("Failed refreshing in-memory atlas images: %s", e)

    return reloaded_count


def restore_unpacked_atlas_images_after_undo(prefs=None) -> int:
    """
    Re-populates any unpacked in-memory MoziToolKit atlas Image datablocks whose
    ImBuf pixel buffers were discarded by Blender's MemFile Undo/Redo step.
    Zero overhead when images are packed or still hold valid pixel data.
    """
    if not hasattr(bpy, "data") or not hasattr(bpy.data, "images"):
        return 0

    stale_entries: list[tuple[str, str]] = []
    for img in bpy.data.images:
        chunk_id = img.get("mtk_atlas_chunk_id") if hasattr(img, "get") else None
        if not isinstance(chunk_id, str) or not chunk_id:
            continue
        if getattr(img, "packed_file", None) is not None or bool(getattr(img, "filepath", "")):
            continue
        try:
            w, h = img.size[0], img.size[1]
            has_data = bool(getattr(img, "has_data", w > 0 and h > 0))
        except Exception:
            w, h, has_data = 0, 0, False
        if w <= 0 or h <= 0 or not has_data:
            cs = img.get("mtk_atlas_colorspace") if hasattr(img, "get") else "sRGB"
            stale_entries.append((chunk_id, str(cs or "sRGB")))

    if not stale_entries:
        return 0

    if prefs is None:
        try:
            from ...system.dependencies import get_prefs
            prefs = get_prefs()
        except Exception:
            prefs = None

    from .image_utils import get_or_create_image

    restored = 0
    for chunk_id, colorspace in stale_entries:
        try:
            img = get_or_create_image(
                chunk_id,
                colorspace=colorspace,
                force_reload=True,
                chunk_id=chunk_id,
                prefs=prefs,
                pack=False,
            )
            if img is not None:
                restored += 1
        except Exception as exc:
            logger.debug("Failed restoring unpacked atlas image %s after undo: %s", chunk_id, exc)
    return restored


@bpy.app.handlers.persistent
def on_atlas_undo_redo_post(*_args) -> None:
    """Restores unpacked in-memory atlas images if MemFile Undo/Redo cleared their ImBuf."""
    try:
        restore_unpacked_atlas_images_after_undo()
    except Exception as exc:
        logger.debug("Atlas undo_post restore failed: %s", exc)


def register_undo_handlers() -> None:
    if hasattr(bpy.app, "handlers"):
        if hasattr(bpy.app.handlers, "undo_post"):
            if on_atlas_undo_redo_post not in bpy.app.handlers.undo_post:
                bpy.app.handlers.undo_post.append(on_atlas_undo_redo_post)
        if hasattr(bpy.app.handlers, "redo_post"):
            if on_atlas_undo_redo_post not in bpy.app.handlers.redo_post:
                bpy.app.handlers.redo_post.append(on_atlas_undo_redo_post)


def unregister_undo_handlers() -> None:
    if hasattr(bpy.app, "handlers"):
        if hasattr(bpy.app.handlers, "undo_post"):
            if on_atlas_undo_redo_post in bpy.app.handlers.undo_post:
                bpy.app.handlers.undo_post.remove(on_atlas_undo_redo_post)
        if hasattr(bpy.app.handlers, "redo_post"):
            if on_atlas_undo_redo_post in bpy.app.handlers.redo_post:
                bpy.app.handlers.redo_post.remove(on_atlas_undo_redo_post)

