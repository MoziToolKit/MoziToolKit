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
from bpy.props import BoolProperty, EnumProperty, FloatVectorProperty

from ...bridge.meshing_options import (
    MESHING_OPTION_DEFAULTS,
    ORIGIN_MODE_ITEMS,
    REGION_CHUNKS_ITEMS,
    WELD_MODE_ITEMS,
    read_meshing_options_from_props,
    resolve_meshing_options,
    sync_meshing_options_to_target,
    write_meshing_options_to_object,
)

logger = logging.getLogger("MoziToolKit.Operators.Mesh.MeshingProps")

_SUPPRESS_UPDATE_CALLBACK = False
_PENDING_INIT_OBJECT_NAMES: set[str] = set()
_DEFERRED_INIT_SCHEDULED = False


def _flush_deferred_meshing_props_init() -> Optional[float]:
    """Timer callback that initializes `mozi_meshing` outside Blender's read-only `Panel.draw()` lock."""
    global _DEFERRED_INIT_SCHEDULED
    _DEFERRED_INIT_SCHEDULED = False
    names = list(_PENDING_INIT_OBJECT_NAMES)
    _PENDING_INIT_OBJECT_NAMES.clear()
    if not names or not hasattr(bpy, "data") or not hasattr(bpy.data, "objects"):
        return None

    from ...utils.system import get_prefs

    ctx = getattr(bpy, "context", None)
    prefs = get_prefs(ctx) if ctx is not None else None
    initialized_any = False
    for name in names:
        obj = bpy.data.objects.get(name)
        if obj is not None:
            try:
                ensure_object_meshing_props_initialized(obj, prefs=prefs)
                initialized_any = True
            except Exception as exc:
                logger.debug("Deferred mozi_meshing init failed for %s: %s", name, exc)

    if initialized_any and ctx is not None and getattr(ctx, "window_manager", None) is not None:
        for win in ctx.window_manager.windows:
            screen = getattr(win, "screen", None)
            if screen is None:
                continue
            for area in screen.areas:
                if area.type in ("VIEW_3D", "PROPERTIES"):
                    area.tag_redraw()
    return None


def schedule_deferred_meshing_props_init(obj: Optional[Any]) -> None:
    """Safe to call from `Panel.draw()`: schedules ID-writable initialization on the next timer tick."""
    global _DEFERRED_INIT_SCHEDULED
    if obj is None:
        return
    name = getattr(obj, "name", None)
    if not isinstance(name, str) or not name:
        return
    _PENDING_INIT_OBJECT_NAMES.add(name)
    if not _DEFERRED_INIT_SCHEDULED and hasattr(bpy, "app") and hasattr(bpy.app, "timers"):
        _DEFERRED_INIT_SCHEDULED = True
        try:
            bpy.app.timers.register(_flush_deferred_meshing_props_init, first_interval=0.0)
        except Exception:
            _DEFERRED_INIT_SCHEDULED = False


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

    from ...bridge.selector import notify_selector_host_state_changed

    notify_selector_host_state_changed(immediate=True)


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

    origin_mode: EnumProperty(  # type: ignore
        name="Origin Mode",
        description="Creation-time origin mode for determining the container's world anchor",
        items=list(ORIGIN_MODE_ITEMS),
        default=MESHING_OPTION_DEFAULTS["origin_mode"],
        update=_on_meshing_option_updated,
    )

    origin_anchor: FloatVectorProperty(  # type: ignore
        name="World Anchor",
        description="Locked Minecraft world coordinate [X, Y, Z] mapped to local origin (0, 0, 0)",
        size=3,
        subtype="XYZ",
        default=MESHING_OPTION_DEFAULTS["origin_anchor"],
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
    """Lazily initializes `obj.mozi_meshing` from existing object `mtk_*` metadata or global prefs."""
    if obj is None or not hasattr(obj, "mozi_meshing"):
        return None
    props = obj.mozi_meshing
    if getattr(props, "is_initialized", False):
        return props

    opts = resolve_meshing_options(obj=obj, prefs=prefs, log=logger)
    sync_object_meshing_props(obj, opts, clear_dirty=True)
    return props


@bpy.app.handlers.persistent
def _on_blend_file_post_load(_dummy=None) -> None:
    """Eagerly initializes `mozi_meshing` for all MTK containers when a `.blend` file loads."""
    if not hasattr(bpy, "data") or not hasattr(bpy.data, "objects"):
        return
    from ...utils.system import get_prefs

    ctx = getattr(bpy, "context", None)
    prefs = get_prefs(ctx) if ctx is not None else None
    for obj in bpy.data.objects:
        if hasattr(obj, "get") and (
            obj.get("mtk:is_container")
            or obj.get("mtk_is_voxel_cloud")
            or obj.get("mtk:is_voxel_cloud")
            or obj.get("mtk:is_yefira_world")
        ):
            try:
                ensure_object_meshing_props_initialized(obj, prefs=prefs)
            except Exception as exc:
                logger.debug("load_post mozi_meshing init skipped for %s: %s", getattr(obj, "name", ""), exc)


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
    try:
        if _on_blend_file_post_load not in bpy.app.handlers.load_post:
            bpy.app.handlers.load_post.append(_on_blend_file_post_load)
    except Exception:
        pass


def unregister():
    try:
        if _on_blend_file_post_load in bpy.app.handlers.load_post:
            bpy.app.handlers.load_post.remove(_on_blend_file_post_load)
    except Exception:
        pass
    if hasattr(bpy.types.Object, "mozi_meshing"):
        try:
            del bpy.types.Object.mozi_meshing
        except Exception:
            pass
    try:
        bpy.utils.unregister_class(MOZI_PG_meshing_options)
    except Exception:
        pass
