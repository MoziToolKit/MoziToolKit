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
from ...bridge.meshing_options import (
    MESHING_OPTION_DEFAULTS,
    REGION_CHUNKS_ITEMS,
    WELD_MODE_ITEMS,
    read_meshing_options_from_object,
    read_meshing_options_from_props,
    sync_meshing_options_to_target,
    write_meshing_options_to_object,
)
from .utils import resolve_save_container

logger = logging.getLogger("MoziToolKit.Save.Properties")


def _on_save_property_changed(self, context):
    """Marks save properties as dirty when user edits bounds, dimension, or meshing flags."""
    if getattr(self, "suppress_dirty", False):
        return
    try:
        self.is_dirty = True
    except Exception:
        pass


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

    show_rebuild_settings: BoolProperty(
        name="Show Re-mesh Settings",
        description="Toggle re-mesh and selection settings collapsible section",
        default=False,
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

    enable_ao: BoolProperty(
        name="Ambient Occlusion",
        description="Calculate smooth 4-corner ambient occlusion lighting",
        default=MESHING_OPTION_DEFAULTS["enable_ao"],
        update=_on_save_property_changed,
    )  # type: ignore

    mesh_fluids: BoolProperty(
        name="Mesh Fluids",
        description="Mesh physically accurate fluid surfaces",
        default=MESHING_OPTION_DEFAULTS["mesh_fluids"],
        update=_on_save_property_changed,
    )  # type: ignore

    weld_mode: EnumProperty(
        name="Weld Mode",
        description="Vertex welding strategy for DCC manifold topology or Web/glTF per-face normals",
        items=list(WELD_MODE_ITEMS),
        default=MESHING_OPTION_DEFAULTS["weld_mode"],
        update=_on_save_property_changed,
    )  # type: ignore

    region_chunks: EnumProperty(
        name="Mesh Partitioning",
        description="Partition world geometry into macro-chunk region objects or a single unified mesh",
        items=list(REGION_CHUNKS_ITEMS),
        default=MESHING_OPTION_DEFAULTS["region_chunks"],
        update=_on_save_property_changed,
    )  # type: ignore

    origin_centered: BoolProperty(
        name="Origin Centered",
        description="Center imported world geometry at the scene origin [0, 0, 0]",
        default=MESHING_OPTION_DEFAULTS["origin_centered"],
        update=_on_save_property_changed,
    )  # type: ignore

    enable_ctm: BoolProperty(
        name="Connected Textures (CTM)",
        description="Enable OptiFine / Continuity connected textures during world meshing",
        default=MESHING_OPTION_DEFAULTS["enable_ctm"],
        update=_on_save_property_changed,
    )  # type: ignore

    enable_animated_textures: BoolProperty(
        name="Animated Textures",
        description="Enable animated texture frame playback for water, lava, and animated blocks",
        default=MESHING_OPTION_DEFAULTS["enable_animated_textures"],
        update=_on_save_property_changed,
    )  # type: ignore

    smooth_biome_blend: BoolProperty(
        name="Smooth Biome Transition",
        description="Enable bilinear interpolation of biome tints across face corners for film-grade continuous gradients",
        default=MESHING_OPTION_DEFAULTS["smooth_biome_blend"],
        update=_on_save_property_changed,
    )  # type: ignore

    enable_greedy_meshing: BoolProperty(
        name="Greedy Meshing",
        description="Merge adjacent coplanar cubic faces with identical texture, biome tint, and AO attributes to reduce polygon count",
        default=MESHING_OPTION_DEFAULTS["enable_greedy_meshing"],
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

        mesh_opts = read_meshing_options_from_object(obj, log=logger)
        sync_meshing_options_to_target(props, mesh_opts, log=logger)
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

    mesh_opts = read_meshing_options_from_props(props, log=logger)

    for target in targets:
        try:
            target["mtk_dimension"] = dim_str
            target["mtk_min_coord"] = min_list
            target["mtk_max_coord"] = max_list
            write_meshing_options_to_object(target, mesh_opts, log=logger)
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


def unregister():
    if not bpy:
        return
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
