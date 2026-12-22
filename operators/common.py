"""
Common operator mixins and UI helpers for mesh reconstruction and import/export.
"""

from typing import Any

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatVectorProperty

from ..bridge.meshing_options import (
    MESHING_OPTION_DEFAULTS,
    ORIGIN_MODE_ITEMS,
    REGION_CHUNKS_ITEMS,
    WELD_MODE_ITEMS,
    read_meshing_options_from_prefs,
    sync_meshing_options_to_target,
)


class CommonMeshingOptionsMixin:
    """
    Shared RNA meshing and shader options for world save, scene import, and rebuild operators.
    Provides Single Source of Truth (SSOT) for geometry reconstruction and shading flags.
    """

    enable_ao: BoolProperty(  # type: ignore
        name="Ambient Occlusion",
        description="Calculate smooth 4-corner ambient occlusion lighting",
        default=MESHING_OPTION_DEFAULTS["enable_ao"],
    )

    mesh_fluids: BoolProperty(  # type: ignore
        name="Mesh Fluids",
        description="Mesh physically accurate fluid surfaces",
        default=MESHING_OPTION_DEFAULTS["mesh_fluids"],
    )

    weld_mode: EnumProperty(  # type: ignore
        name="Weld Mode",
        description="Vertex welding strategy for DCC manifold topology or Web/glTF per-face normals",
        items=list(WELD_MODE_ITEMS),
        default=MESHING_OPTION_DEFAULTS["weld_mode"],
    )

    region_chunks: EnumProperty(  # type: ignore
        name="Mesh Partitioning",
        description="Partition world geometry into macro-chunk region objects or a single unified mesh",
        items=list(REGION_CHUNKS_ITEMS),
        default=MESHING_OPTION_DEFAULTS["region_chunks"],
    )

    origin_mode: EnumProperty(  # type: ignore
        name="Origin Mode",
        description="How the container's Minecraft world origin anchor (mtk:anchor_world) is determined at creation time",
        items=list(ORIGIN_MODE_ITEMS),
        default=MESHING_OPTION_DEFAULTS["origin_mode"],
    )

    origin_anchor: FloatVectorProperty(  # type: ignore
        name="Manual World Anchor",
        description="Explicit Minecraft world coordinate [X, Y, Z] used as local origin when Origin Mode is Manual",
        size=3,
        subtype="XYZ",
        default=MESHING_OPTION_DEFAULTS["origin_anchor"],
    )

    enable_ctm: BoolProperty(  # type: ignore
        name="Connected Textures (CTM)",
        description="Enable OptiFine / Continuity connected textures during world meshing",
        default=MESHING_OPTION_DEFAULTS["enable_ctm"],
    )

    enable_animated_textures: BoolProperty(  # type: ignore
        name="Animated Textures",
        description="Enable animated texture frame playback for water, lava, fire, and animated blocks",
        default=MESHING_OPTION_DEFAULTS["enable_animated_textures"],
    )

    smooth_biome_blend: BoolProperty(  # type: ignore
        name="Smooth Biome Transition",
        description="Enable bilinear interpolation of biome tints across face corners for film-grade continuous gradients",
        default=MESHING_OPTION_DEFAULTS["smooth_biome_blend"],
    )

    enable_greedy_meshing: BoolProperty(  # type: ignore
        name="Greedy Meshing",
        description="Merge adjacent coplanar cubic faces with identical texture, biome tint, and AO attributes to reduce polygon count",
        default=MESHING_OPTION_DEFAULTS["enable_greedy_meshing"],
    )

    force: BoolProperty(  # type: ignore
        name="Force Unknown Blocks",
        description="Proceed with meshing even if unknown blocks without models/textures are detected",
        default=False,
    )

    def init_meshing_options_from_prefs(self, prefs: Any) -> None:
        """Populate operator meshing options from global AddonPreferences defaults."""
        if prefs is None:
            return
        sync_meshing_options_to_target(self, read_meshing_options_from_prefs(prefs))

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        # Ensure subclass inherits annotations and class attributes for inspection and Blender RNA registration
        if not hasattr(cls, "__annotations__") or cls.__annotations__ is None:
            cls.__annotations__ = {}
        for key, val in CommonMeshingOptionsMixin.__annotations__.items():
            if key not in cls.__annotations__:
                cls.__annotations__[key] = val
            if not hasattr(cls, key):
                setattr(cls, key, val)

    def draw_meshing_options(
        self,
        layout: bpy.types.UILayout,
        *,
        show_host_fallback: bool = False,
        show_ctm: bool = True,
    ) -> None:
        """Draws the shared Meshing & Shaders options box in operator file dialog sidebar."""
        draw_meshing_options(
            layout,
            self,
            show_host_fallback=show_host_fallback,
            show_ctm=show_ctm,
        )


def draw_meshing_options(
    layout: bpy.types.UILayout,
    target: Any,
    *,
    show_host_fallback: bool = False,
    show_ctm: bool = True,
    show_origin_mode: bool = True,
    show_force: bool = True,
    compact: bool = False,
    in_box: bool = True,
) -> None:
    """
    Draws the canonical Meshing & Shaders options block vertically for operators,
    standalone Meshing Settings panel, or Preferences — never cramped horizontally.
    """
    from ..i18n import tr

    container = layout.box() if in_box else layout.column(align=True)
    container.label(text=tr("Meshing & Shaders"), icon="MATERIAL")

    # Enum selectors get full-width vertical split rows so labels & values never truncate
    col_enums = container.column(align=True)
    col_enums.use_property_split = True
    col_enums.use_property_decorate = False
    if hasattr(target, "weld_mode"):
        col_enums.prop(target, "weld_mode", text=tr("Weld Mode"))
    if hasattr(target, "region_chunks"):
        col_enums.prop(target, "region_chunks", text=tr("Mesh Partitioning"))
    if show_origin_mode and hasattr(target, "origin_mode"):
        col_enums.prop(target, "origin_mode", text=tr("Origin Mode"))
        if getattr(target, "origin_mode", "bottom_center") == "manual" and hasattr(target, "origin_anchor"):
            col_enums.prop(target, "origin_anchor", text=tr("World Anchor"))

    # Boolean toggles stacked cleanly one per row
    col_flags = container.column(align=True)
    if hasattr(target, "enable_ao"):
        col_flags.prop(target, "enable_ao", text=tr("Ambient Occlusion"))
    if hasattr(target, "mesh_fluids"):
        col_flags.prop(target, "mesh_fluids", text=tr("Mesh Fluids"))
    if show_ctm and hasattr(target, "enable_ctm"):
        col_flags.prop(target, "enable_ctm", text=tr("Connected Textures (CTM)"))
    if hasattr(target, "enable_animated_textures"):
        col_flags.prop(target, "enable_animated_textures", text=tr("Animated Textures"))
    if hasattr(target, "smooth_biome_blend"):
        col_flags.prop(target, "smooth_biome_blend", text=tr("Smooth Biome Transition"))
    if hasattr(target, "enable_greedy_meshing"):
        col_flags.prop(target, "enable_greedy_meshing", text=tr("Greedy Meshing"))

    if show_force and hasattr(target, "force"):
        col_flags.prop(target, "force", text=tr("Force Unknown Blocks"))
    if show_host_fallback and hasattr(target, "allow_host_fallback"):
        col_flags.prop(target, "allow_host_fallback", text=tr("Allow Host Fallback"))
