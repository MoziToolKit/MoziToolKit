"""
MoziToolKit Minecraft Save Container Properties.
Defines object-level RNA properties for save selection bounds, dimension,
meshing algorithm options, and dirty-state tracking for in-place re-meshing.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

import bpy
from bpy.props import (
    BoolProperty,
    EnumProperty,
    IntVectorProperty,
    PointerProperty,
)

from ...bridge.config_validation import (
    sanitize_dimension,
    sanitize_int_vec3_property,
)
from .utils import resolve_save_container

logger = logging.getLogger("MoziToolKit.Save.Properties")

_PENDING_SAVE_INIT_NAMES: set[str] = set()
_DEFERRED_SAVE_INIT_SCHEDULED = False


def _flush_deferred_save_props_init() -> Optional[float]:
    """Timer callback that initializes `mozi_save` outside Blender's read-only `Panel.draw()` lock."""
    global _DEFERRED_SAVE_INIT_SCHEDULED
    _DEFERRED_SAVE_INIT_SCHEDULED = False
    names = list(_PENDING_SAVE_INIT_NAMES)
    _PENDING_SAVE_INIT_NAMES.clear()
    if not names or not hasattr(bpy, "data") or not hasattr(bpy.data, "objects"):
        return None

    initialized_any = False
    for name in names:
        obj = bpy.data.objects.get(name)
        if obj is not None:
            try:
                props = get_save_properties(obj, ensure_synced=True)
                if props is not None:
                    initialized_any = True
            except Exception as exc:
                logger.debug("Deferred mozi_save init failed for %s: %s", name, exc)

    ctx = getattr(bpy, "context", None)
    if initialized_any and ctx is not None and getattr(ctx, "window_manager", None) is not None:
        for win in ctx.window_manager.windows:
            screen = getattr(win, "screen", None)
            if screen is None:
                continue
            for area in screen.areas:
                if area.type in ("VIEW_3D", "PROPERTIES"):
                    area.tag_redraw()
    return None


def schedule_deferred_save_props_init(obj: Optional[Any]) -> None:
    """Safe to call from `Panel.draw()`: schedules ID-writable `mozi_save` sync on next timer tick."""
    global _DEFERRED_SAVE_INIT_SCHEDULED
    if obj is None:
        return
    name = getattr(obj, "name", None)
    if not isinstance(name, str) or not name:
        return
    _PENDING_SAVE_INIT_NAMES.add(name)
    if not _DEFERRED_SAVE_INIT_SCHEDULED and hasattr(bpy, "app") and hasattr(bpy.app, "timers"):
        _DEFERRED_SAVE_INIT_SCHEDULED = True
        try:
            bpy.app.timers.register(_flush_deferred_save_props_init, first_interval=0.0)
        except Exception:
            _DEFERRED_SAVE_INIT_SCHEDULED = False


@bpy.app.handlers.persistent
def _on_blend_file_post_load_save(_dummy=None) -> None:
    """Eagerly initializes `mozi_save` for all Save root containers when a `.blend` file loads."""
    if not hasattr(bpy, "data") or not hasattr(bpy.data, "objects"):
        return
    for obj in bpy.data.objects:
        if hasattr(obj, "get") and obj.get("mtk:is_container") and obj.get("mtk:container_type") == "SAVE":
            try:
                get_save_properties(obj, ensure_synced=True)
            except Exception as exc:
                logger.debug("load_post mozi_save init skipped for %s: %s", getattr(obj, "name", ""), exc)


def _on_save_property_changed(self, context):
    """Marks save properties as dirty when user edits bounds, dimension, or meshing flags."""
    if getattr(self, "suppress_dirty", False):
        return
    try:
        self.is_dirty = True
    except Exception:
        pass
    from ...bridge.selector import notify_selector_host_state_changed

    notify_selector_host_state_changed(immediate=True)


class MoziSaveProperties(bpy.types.PropertyGroup):
    """Object-level properties for Minecraft World Save configuration and re-meshing."""
    __slots__ = ()

    suppress_dirty: BoolProperty(
        default=False,
        options={"HIDDEN", "SKIP_SAVE"},
    )  # type: ignore

    is_initialized: BoolProperty(
        default=False,
        options={"HIDDEN", "SKIP_SAVE"},
    )  # type: ignore

    use_selector_ui: BoolProperty(
        name="Use 3D Selector UI",
        description="Launch the native 3D Save Selector window to pick bounds visually. Uncheck to enter coordinates manually",
        default=True,
    )  # type: ignore

    is_dirty: BoolProperty(
        name="Is Modified",
        description="Whether settings have changed since the last model generation",
        default=False,
    )  # type: ignore

    dimension: EnumProperty(
        name="World Dimension",
        description="World dimension to mesh from",
        items=[
            ("overworld", "Overworld", "Overworld dimension (region/ or dimensions/minecraft/overworld)"),
            ("the_nether", "The Nether", "Nether dimension (dimensions/minecraft/the_nether)"),
            ("the_end", "The End", "The End dimension (dimensions/minecraft/the_end)"),
        ],
        default="overworld",
        update=_on_save_property_changed,
    )  # type: ignore

    min_coord: IntVectorProperty(
        name="Min Coordinate",
        description="Minimum block coordinate [X, Y, Z] of the volume",
        size=3,
        default=(-64, -64, -64),
        update=_on_save_property_changed,
    )  # type: ignore

    max_coord: IntVectorProperty(
        name="Max Coordinate",
        description="Maximum block coordinate [X, Y, Z] of the volume",
        size=3,
        default=(64, 320, 64),
        update=_on_save_property_changed,
    )  # type: ignore


def sync_save_properties_from_object(props: Any, obj: Any) -> None:
    """Populates MoziSaveProperties from an object's underlying mtk_* custom properties without marking dirty."""
    if not props or not obj or not hasattr(obj, "get"):
        return

    props.suppress_dirty = True
    try:
        dim = obj.get("mtk_dimension")
        if dim is not None:
            props.dimension = sanitize_dimension(dim, name="mtk_dimension", log=logger)

        min_c = obj.get("mtk_min_coord")
        if min_c is not None:
            props.min_coord = sanitize_int_vec3_property(
                "mtk_min_coord", min_c, (-64, -64, -64), log=logger
            )

        max_c = obj.get("mtk_max_coord")
        if max_c is not None:
            props.max_coord = sanitize_int_vec3_property(
                "mtk_max_coord", max_c, (64, 320, 64), log=logger
            )
    except Exception as exc:
        logger.debug("Failed syncing save properties from object custom properties: %s", exc)
    finally:
        props.suppress_dirty = False
        props.is_dirty = False
        props.is_initialized = True


def sync_save_properties_to_custom_props(props: Any, root_obj: Any, mesh_obj: Optional[Any] = None) -> None:
    """Updates underlying mtk_* custom properties on container root and mesh objects from MoziSaveProperties."""
    if not props:
        return

    targets = [t for t in (root_obj, mesh_obj) if t is not None and hasattr(t, "__setitem__")]
    min_list = list(props.min_coord)
    max_list = list(props.max_coord)
    dim_str = str(props.dimension)

    for target in targets:
        try:
            target["mtk_dimension"] = dim_str
            target["mtk_min_coord"] = min_list
            target["mtk_max_coord"] = max_list
        except Exception as exc:
            logger.debug("Failed saving property to object %s: %s", getattr(target, "name", ""), exc)


def get_save_properties(obj: Optional[Any], ensure_synced: bool = True) -> Optional[Any]:
    """
    Resolves the canonical MoziSaveProperties instance for a Minecraft Save container object.
    Prefers the root Empty container, seamlessly syncing initial values from mtk_* custom properties.
    """
    if not obj:
        return None

    root_obj, mesh_obj, _ = resolve_save_container(obj)
    target = root_obj or mesh_obj or obj
    if not target:
        return None

    props = getattr(target, "mozi_save", None)
    if props is None and root_obj and hasattr(root_obj, "mozi_save"):
        props = root_obj.mozi_save

    if props is None or not hasattr(props, "dimension"):
        return None

    if ensure_synced and hasattr(props, "is_initialized") and not props.is_initialized:
        sync_save_properties_from_object(props, target)

    return props


CLASSES = (
    MoziSaveProperties,
)


def register():
    if not bpy:
        return
    for cls in CLASSES:
        try:
            bpy.utils.register_class(cls)
        except (ValueError, Exception):
            pass

    if hasattr(bpy.types, "Object"):
        try:
            bpy.types.Object.mozi_save = PointerProperty(type=MoziSaveProperties)
        except (ValueError, Exception):
            pass

    try:
        if _on_blend_file_post_load_save not in bpy.app.handlers.load_post:
            bpy.app.handlers.load_post.append(_on_blend_file_post_load_save)
    except Exception:
        pass


def unregister():
    if not bpy:
        return
    try:
        if _on_blend_file_post_load_save in bpy.app.handlers.load_post:
            bpy.app.handlers.load_post.remove(_on_blend_file_post_load_save)
    except Exception:
        pass
    try:
        if bpy.app.timers.is_registered(_flush_deferred_save_props_init):
            bpy.app.timers.unregister(_flush_deferred_save_props_init)
    except Exception:
        pass
    _PENDING_SAVE_INIT_NAMES.clear()
    global _DEFERRED_SAVE_INIT_SCHEDULED
    _DEFERRED_SAVE_INIT_SCHEDULED = False
    if hasattr(bpy.types, "Object") and hasattr(bpy.types.Object, "mozi_save"):
        try:
            del bpy.types.Object.mozi_save
        except Exception:
            pass

    for cls in reversed(CLASSES):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
