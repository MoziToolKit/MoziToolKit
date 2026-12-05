"""
Unified per-container Meshing Options PropertyGroup (SSOT).

Attached to `bpy.types.Object.mozi_meshing` so Save, .mtkscene, Live Sync,
and standalone Voxel Point Cloud objects all share ONE canonical meshing
configuration UI & state, eliminating per-source duplication.
"""

from __future__ import annotations

import logging
from typing import Any, Mapping, Optional

import bpy
from bpy.props import BoolProperty, EnumProperty

from ...bridge.meshing_options import (
    MESHING_OPTION_DEFAULTS,
    REGION_CHUNKS_ITEMS,
    WELD_MODE_ITEMS,
    read_meshing_options_from_props,
    resolve_meshing_options,
    sync_meshing_options_to_target,
    write_meshing_options_to_object,
)

logger = logging.getLogger("MoziToolKit.Operators.Mesh.MeshingProps")

_SUPPRESS_UPDATE_CALLBACK = False


def _on_meshing_option_updated(self, _context):
    if _SUPPRESS_UPDATE_CALLBACK:
        return
    if not getattr(self, "is_initialized", False):
        return
    self.is_dirty = True

    owner = getattr(self, "id_data", None)
    if owner is None:
        return

    opts = read_meshing_options_from_props(self, log=logger)
    write_meshing_options_to_object(owner, opts, log=logger)

    # Keep legacy per-source PropertyGroups mirrored when present so existing
    # operators/tests reading mozi_save or mozi_sync observe the exact same values.
    for attr_name, dirty_attr in (("mozi_save", "is_dirty"), ("mozi_sync", "meshing_dirty")):
        sub = getattr(owner, attr_name, None)
        if sub is None:
            continue
        try:
            sync_meshing_options_to_target(sub, opts, log=logger)
            if hasattr(sub, dirty_attr):
                setattr(sub, dirty_attr, True)
        except Exception as exc:
            logger.debug("Failed mirroring meshing option to %s.%s: %s", getattr(owner, "name", ""), attr_name, exc)


class MOZI_PG_meshing_options(bpy.types.PropertyGroup):
    """Canonical per-object meshing & shading options (SSOT across Save, .mtkscene, Live Sync, Cloud)."""

    enable_ao: BoolProperty(  # type: ignore
        name="Ambient Occlusion",
        description="Calculate smooth 4-corner ambient occlusion lighting",
        default=MESHING_OPTION_DEFAULTS["enable_ao"],
        update=_on_meshing_option_updated,
    )

    mesh_fluids: BoolProperty(  # type: ignore
        name="Mesh Fluids",
        description="Mesh physically accurate fluid surfaces",
        default=MESHING_OPTION_DEFAULTS["mesh_fluids"],
        update=_on_meshing_option_updated,
    )

    weld_mode: EnumProperty(  # type: ignore
        name="Weld Mode",
        description="Vertex welding strategy for DCC manifold topology or Web/glTF per-face normals",
        items=list(WELD_MODE_ITEMS),
        default=MESHING_OPTION_DEFAULTS["weld_mode"],
        update=_on_meshing_option_updated,
    )

    region_chunks: EnumProperty(  # type: ignore
        name="Mesh Partitioning",
        description="Partition world geometry into macro-chunk region objects or a single unified mesh",
        items=list(REGION_CHUNKS_ITEMS),
        default=MESHING_OPTION_DEFAULTS["region_chunks"],
        update=_on_meshing_option_updated,
    )

    origin_centered: BoolProperty(  # type: ignore
        name="Origin Centered",
        description="Center world geometry at the scene origin [0, 0, 0]",
        default=MESHING_OPTION_DEFAULTS["origin_centered"],
        update=_on_meshing_option_updated,
    )

    enable_ctm: BoolProperty(  # type: ignore
        name="Connected Textures (CTM)",
        description="Enable OptiFine / Continuity connected textures during world meshing",
        default=MESHING_OPTION_DEFAULTS["enable_ctm"],
        update=_on_meshing_option_updated,
    )

    enable_animated_textures: BoolProperty(  # type: ignore
        name="Animated Textures",
        description="Enable animated texture frame playback for water, lava, fire, and animated blocks",
        default=MESHING_OPTION_DEFAULTS["enable_animated_textures"],
        update=_on_meshing_option_updated,
    )

    smooth_biome_blend: BoolProperty(  # type: ignore
        name="Smooth Biome Transition",
        description="Enable bilinear interpolation of biome tints across face corners for continuous gradients",
        default=MESHING_OPTION_DEFAULTS["smooth_biome_blend"],
        update=_on_meshing_option_updated,
    )

    enable_greedy_meshing: BoolProperty(  # type: ignore
        name="Greedy Meshing",
        description="Merge adjacent coplanar cubic faces with identical texture, biome tint, and AO attributes",
        default=MESHING_OPTION_DEFAULTS["enable_greedy_meshing"],
        update=_on_meshing_option_updated,
    )

    is_dirty: BoolProperty(  # type: ignore
        name="Modified",
        description="Meshing settings differ from the currently built mesh; rebuild to apply",
        default=False,
    )

    is_initialized: BoolProperty(  # type: ignore
        name="Initialized",
        default=False,
        options={"HIDDEN"},
    )


def ensure_object_meshing_props_initialized(
    obj: Optional[Any],
    prefs: Optional[Any] = None,
) -> Optional[MOZI_PG_meshing_options]:
    """Lazily initializes `obj.mozi_meshing` from existing object metadata / source props / prefs."""
    if obj is None or not hasattr(obj, "mozi_meshing"):
        return None
    props = obj.mozi_meshing
    if getattr(props, "is_initialized", False):
        return props

    source_props = None
    sync_p = getattr(obj, "mozi_sync", None)
    save_p = getattr(obj, "mozi_save", None)
    if sync_p is not None and getattr(sync_p, "meshing_initialized", False):
        source_props = sync_p
    elif save_p is not None and getattr(save_p, "is_initialized", False):
        source_props = save_p

    opts = resolve_meshing_options(props=source_props, obj=obj, prefs=prefs, log=logger)
    sync_object_meshing_props(obj, opts, clear_dirty=True)
    return props


def sync_object_meshing_props(
    obj: Optional[Any],
    options: Mapping[str, Any],
    *,
    clear_dirty: bool = True,
) -> None:
    """Writes canonical meshing options into `obj.mozi_meshing` without triggering dirty callbacks."""
    global _SUPPRESS_UPDATE_CALLBACK
    if obj is None or not hasattr(obj, "mozi_meshing"):
        return
    props = obj.mozi_meshing
    prev = _SUPPRESS_UPDATE_CALLBACK
    _SUPPRESS_UPDATE_CALLBACK = True
    try:
        sync_meshing_options_to_target(props, options, log=logger)
        props.is_initialized = True
        if clear_dirty:
            props.is_dirty = False
    finally:
        _SUPPRESS_UPDATE_CALLBACK = prev


def register():
    try:
        bpy.utils.register_class(MOZI_PG_meshing_options)
    except ValueError:
        pass
    if not hasattr(bpy.types.Object, "mozi_meshing"):
        bpy.types.Object.mozi_meshing = bpy.props.PointerProperty(type=MOZI_PG_meshing_options)


def unregister():
    if hasattr(bpy.types.Object, "mozi_meshing"):
        try:
            del bpy.types.Object.mozi_meshing
        except Exception:
            pass
    try:
        bpy.utils.unregister_class(MOZI_PG_meshing_options)
    except Exception:
        pass
