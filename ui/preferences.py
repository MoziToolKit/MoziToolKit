"""
MoziToolKit Add-on Preferences interface and tab views.
Orchestrates Resource Packs & Base JARs stack, Context Menu presets, and Environment/Storage tabs.
"""

from __future__ import annotations

import bpy
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    FloatVectorProperty,
    IntProperty,
    StringProperty,
)

from ..bridge.meshing_options import (
    MESHING_OPTION_DEFAULTS,
    ORIGIN_MODE_ITEMS,
    REGION_CHUNKS_ITEMS,
    WELD_MODE_ITEMS,
)
from ..utils.config import get_config_manager
from ..utils.materials.biome import DEFAULT_BIOME_ENUM_INDEX, get_biome_enum_items

from .preferences_utils import _safe_get_prefs, refresh_ui_and_menus
from .preferences_packs import (
    MOZI_PG_resource_pack_entry,
    MOZI_UL_resource_packs_list,
    MOZI_OT_pack_add,
    MOZI_OT_pack_remove,
    MOZI_OT_pack_move,
    MOZI_OT_pack_detect,
    MOZI_OT_scan_instances,
    MOZI_OT_pick_custom_instance_dir,
    MOZI_OT_remove_custom_instance_dir,
    on_detected_instance_changed,
    on_detected_instances_launcher_filter_changed,
    get_detected_instances_enum_items,
    _CACHED_DISCOVERED_INSTANCES,
    schedule_pending_pack_detection,
    reorder_resource_packs_by_tier,
    populate_resource_packs,
    PACKS_CLASSES,
)
from .preferences_menus import (
    MOZI_PG_context_menu_item,
    MOZI_PG_available_menu_item,
    MOZI_UL_added_items_list,
    MOZI_UL_unadded_items_list,
    MOZI_OT_menu_add_item,
    MOZI_OT_menu_remove_item,
    MOZI_OT_menu_move_item,
    MOZI_OT_menu_reset_config,
    MOZI_OT_menu_export_config,
    MOZI_OT_menu_import_config,
    on_item_label_changed,
    MENUS_CLASSES,
)
from .preferences_draw_packs import draw_resource_packs_tab
from .preferences_draw_views import (
    draw_material_tab,
    draw_context_menus_tab,
    draw_misc_tab,
)

__all__ = [
    "refresh_ui_and_menus",
    "_safe_get_prefs",
    "on_material_setting_changed",
    "on_item_label_changed",
    "reorder_resource_packs_by_tier",
    "populate_resource_packs",
    "MOZI_PG_resource_pack_entry",
    "MOZI_UL_resource_packs_list",
    "MOZI_PG_context_menu_item",
    "MOZI_PG_available_menu_item",
    "MOZI_UL_added_items_list",
    "MOZI_UL_unadded_items_list",
    "MOZI_OT_pack_add",
    "MOZI_OT_pack_remove",
    "MOZI_OT_pack_move",
    "MOZI_OT_pack_detect",
    "MOZI_OT_scan_instances",
    "MOZI_OT_pick_custom_instance_dir",
    "MOZI_OT_remove_custom_instance_dir",
    "schedule_pending_pack_detection",
    "MOZI_OT_menu_add_item",
    "MOZI_OT_menu_remove_item",
    "MOZI_OT_menu_move_item",
    "MOZI_OT_menu_reset_config",
    "MOZI_OT_menu_export_config",
    "MOZI_OT_menu_import_config",
    "MOZI_AddonPreferences",
]


_is_updating_material_settings = False


def on_thread_count_changed(self, context):
    """Pushes the thread budget into the native policy as soon as the user edits it."""
    from ..bridge.engine import apply_thread_count

    prefs = _safe_get_prefs(self)
    if prefs is not None:
        apply_thread_count(prefs)


def on_material_setting_changed(self, context):
    """Callback when global material replacement preferences are edited."""
    global _is_updating_material_settings
    if _is_updating_material_settings or get_config_manager().is_syncing():
        return
    _is_updating_material_settings = True
    try:
        prefs = _safe_get_prefs(self)
        if prefs:
            get_config_manager().sync_from_preferences(prefs)
            refresh_ui_and_menus(context)
    finally:
        _is_updating_material_settings = False


def on_dna_setting_changed(self, context):
    """Callback when DNA acceleration toggle is changed."""
    try:
        from ..bridge.dna import set_dna_enabled
        set_dna_enabled(self.enable_dna_acceleration)
    except Exception:
        pass
    refresh_ui_and_menus(context)


from ..bridge.prefs import get_root_package


class MOZI_AddonPreferences(bpy.types.AddonPreferences):
    bl_idname = get_root_package()

    category_tab: EnumProperty(
        name="Category",
        description="Select preferences category",
        items=[
            ("RESOURCE_PACKS", "Resource Packs & Base JARs", "Manage prioritized resource packs, Minecraft vanilla JARs, and mod JARs for fallback and texture/model baking"),
            ("MATERIAL", "Meshing & Shading", "Configure default world meshing options, PBR shading, and subsurface settings"),
            ("CONTEXT_MENU", "Context Menu Presets", "Configure right-click context menu options"),
            ("MISC", "Performance & Storage", "Worker thread concurrency, direct memory acceleration, and cache settings"),
        ],
        default="RESOURCE_PACKS",
    )

    resource_packs: CollectionProperty(type=MOZI_PG_resource_pack_entry)
    resource_packs_index: IntProperty(default=0)

    show_advanced_packs: BoolProperty(
        name="Advanced Resource Pack & Stack Settings",
        description="Expand or collapse the manual resource pack list, prioritization, and detailed controls",
        default=False,
    )

    detected_instances_launcher_filter: EnumProperty(
        name="Launcher Filter",
        description="Filter detected instances by launcher type",
        items=[
            ("ALL", "All Launchers", "Show instances from all detected launchers"),
            ("PRISM", "Prism Launcher", "Show Prism Launcher instances"),
            ("OFFICIAL", "Official Launcher", "Show official Minecraft / HMCL instances"),
            ("MODRINTH", "Modrinth App", "Show Modrinth App profiles"),
            ("CURSEFORGE", "CurseForge", "Show CurseForge instances"),
            ("CUSTOM", "Custom / External", "Show instances imported from custom directories"),
        ],
        default="ALL",
        update=on_detected_instances_launcher_filter_changed,
    )

    detected_instance_id: EnumProperty(
        name="Game Instance",
        description="Select a locally discovered Minecraft instance",
        items=get_detected_instances_enum_items,
        update=on_detected_instance_changed,
    )

    initial_auto_setup_done: BoolProperty(
        name="Initial Auto Setup Done",
        description="Tracks whether zero-configuration initial discovery has executed",
        default=False,
        options={'HIDDEN'},
    )

    biome_preset: EnumProperty(
        name="Biome Palette",
        description="Choose the Minecraft Biome color palette preset for grass, foliage, and water tinting",
        items=get_biome_enum_items,
        default=DEFAULT_BIOME_ENUM_INDEX,
        update=on_material_setting_changed,
    )

    pack_textures: BoolProperty(
        name="Pack Textures into Blend File",
        description="Embed imported textures directly into the Blender file. When unchecked and the .blend file is saved, textures will be saved externally to '//textures/block/' in your project directory",
        default=True,
        update=on_material_setting_changed,
    )

    enable_ao: BoolProperty(
        name="Ambient Occlusion",
        description="Calculate smooth 4-corner ambient occlusion lighting during world meshing",
        default=MESHING_OPTION_DEFAULTS["enable_ao"],
        update=on_material_setting_changed,
    )

    mesh_fluids: BoolProperty(
        name="Mesh Fluids",
        description="Mesh physically accurate fluid surfaces during world meshing",
        default=MESHING_OPTION_DEFAULTS["mesh_fluids"],
        update=on_material_setting_changed,
    )

    weld_mode: EnumProperty(
        name="Weld Mode",
        description="Vertex welding strategy for DCC manifold topology or Web/glTF per-face normals",
        items=list(WELD_MODE_ITEMS),
        default=MESHING_OPTION_DEFAULTS["weld_mode"],
        update=on_material_setting_changed,
    )

    region_chunks: EnumProperty(
        name="Mesh Partitioning",
        description="Default macro-chunk region granularity (or Unified Single Mesh for final rendering)",
        items=list(REGION_CHUNKS_ITEMS),
        default=MESHING_OPTION_DEFAULTS["region_chunks"],
        update=on_material_setting_changed,
    )

    origin_mode: EnumProperty(
        name="Origin Mode",
        description="Default creation-time origin anchor strategy for imported worlds, scenes, and Live Sync",
        items=list(ORIGIN_MODE_ITEMS),
        default=MESHING_OPTION_DEFAULTS["origin_mode"],
        update=on_material_setting_changed,
    )

    origin_anchor: FloatVectorProperty(
        name="Default Manual World Anchor",
        description="Default Minecraft world coordinate [X, Y, Z] when Origin Mode is Manual",
        size=3,
        subtype="XYZ",
        default=MESHING_OPTION_DEFAULTS["origin_anchor"],
        update=on_material_setting_changed,
    )

    enable_ctm: BoolProperty(
        name="Connected Textures (CTM)",
        description="Enable OptiFine and Continuity connected textures resolution",
        default=MESHING_OPTION_DEFAULTS["enable_ctm"],
        update=on_material_setting_changed,
    )

    enable_animated_textures: BoolProperty(
        name="Animated Textures",
        description="Enable animated texture frame playback for water, lava, fire, portals, and animated blocks",
        default=MESHING_OPTION_DEFAULTS["enable_animated_textures"],
        update=on_material_setting_changed,
    )

    smooth_biome_blend: BoolProperty(
        name="Smooth Biome Transition",
        description="Enable bilinear interpolation of biome tints across quad corners for film-grade continuous gradients",
        default=MESHING_OPTION_DEFAULTS["smooth_biome_blend"],
        update=on_material_setting_changed,
    )

    enable_greedy_meshing: BoolProperty(
        name="Greedy Meshing",
        description="Merge adjacent coplanar cubic faces with identical texture, biome tint, and AO attributes to reduce polygon count",
        default=MESHING_OPTION_DEFAULTS["enable_greedy_meshing"],
        update=on_material_setting_changed,
    )

    unknown_block_strategy: EnumProperty(
        name="Unknown Blocks",
        description="Choose how missing or unrecognized blocks are handled during import and meshing",
        items=[
            ('FALLBACK_CUBE', "Magenta/Black Cube", "Construct unit cubes with canonical mozi:fallback checkerboard material for unknown blocks (Default)"),
            ('IGNORE_AS_AIR', "Ignore (Air)", "Skip unknown blocks completely without emitting geometry"),
        ],
        default='FALLBACK_CUBE',
        update=on_material_setting_changed,
    )

    material_render_engine: EnumProperty(
        name="Render Engine Adaptation",
        description="Choose how standard PBR shading adapts to the active render engine",
        items=[
            ('AUTO', "Auto (Follow Active Scene)", "Automatically optimize alpha and subsurface settings for the active engine"),
            ('CYCLES', "Cycles (Full Physical)", "Use full physical subsurface scattering where the material provides it"),
            ('EEVEE', "EEVEE (Realtime Optimized)", "Use realtime-friendly alpha blending; subsurface can be disabled below"),
        ],
        default='AUTO',
        update=on_material_setting_changed,
    )

    material_disable_subsurface: BoolProperty(
        name="Disable Subsurface Scattering (SSS)",
        description="Disable SSS on materials (Recommended in EEVEE to eliminate screen-space whiteout noise on leaves)",
        default=False,
        update=on_material_setting_changed,
    )

    material_subsurface_method: EnumProperty(
        name="Subsurface Method",
        description="Subsurface scattering calculation model in Principled BSDF",
        items=[
            ('BURLEY', "Christensen-Burley", "Fast, high-fidelity subsurface scattering with excellent performance and visual stability in both Cycles and EEVEE"),
            ('RANDOM_WALK', "Random Walk", "Volumetric path-traced random walk scattering (Cycles only, high noise in EEVEE)"),
        ],
        default='BURLEY',
        update=on_material_setting_changed,
    )

    material_enable_vertex_ao: BoolProperty(
        name="Vertex Ambient Occlusion (AO)",
        description="Multiply Base Color by corner vertex ambient occlusion (smooth lighting) baked into mesh colors",
        default=True,
        update=on_material_setting_changed,
    )

    cache_dir: StringProperty(
        name="Cache Directory",
        description="Directory used to store precompiled texture atlases and model caches. Leave empty to use Blender's default user cache folder",
        subtype='DIR_PATH',
        default="",
        update=on_material_setting_changed,
    )

    max_cache_size_mb: IntProperty(
        name="Max Cache Size (MB)",
        description="Maximum disk space in MB for precompiled asset caches (0 = unlimited). Oldest caches are automatically removed when exceeded",
        default=1024,
        min=0,
        max=1048576,
        step=128,
        update=on_material_setting_changed,
    )

    thread_count: IntProperty(
        name="Worker Threads",
        description="Worker threads for every parallel native operation (precompile, atlas baking, save import, meshing). 0 = automatic: all cores minus two, keeping the UI and background apps responsive",
        default=0,
        min=0,
        max=128,
        update=on_thread_count_changed,
    )

    enable_dna_acceleration: BoolProperty(
        name="DNA Direct Memory Acceleration",
        description="Enable hardware-speed zero-copy DNA direct memory injection into Blender mesh buffers. "
                    "Disable to enforce 100% stable standard BPy batch writing API (recommended for strict production stability)",
        default=True,
        update=on_dna_setting_changed,
    )

    use_3d_selector_ui: BoolProperty(
        name="Use 3D Selector UI for Save Import",
        description="Open the native 3D Save Selector window by default when importing Minecraft worlds. "
                    "Uncheck to enter selection coordinates manually in the file dialog",
        default=True,
        update=on_material_setting_changed,
    )

    context_menu_tab: EnumProperty(
        name="Context Menu View",
        description="Select view context to configure right-click menu",
        items=[
            ("mesh", "Mesh Edit Mode", "Mesh Edit Mode Context Menu"),
            ("object", "Object Mode", "Object Mode Context Menu"),
            ("uv", "UV Editor", "UV Editor Context Menu"),
        ],
        default="mesh",
    )

    added_mesh: CollectionProperty(type=MOZI_PG_context_menu_item)
    added_mesh_index: IntProperty(default=0)
    unadded_mesh: CollectionProperty(type=MOZI_PG_available_menu_item)
    unadded_mesh_index: IntProperty(default=0)

    added_object: CollectionProperty(type=MOZI_PG_context_menu_item)
    added_object_index: IntProperty(default=0)
    unadded_object: CollectionProperty(type=MOZI_PG_available_menu_item)
    unadded_object_index: IntProperty(default=0)

    added_uv: CollectionProperty(type=MOZI_PG_context_menu_item)
    added_uv_index: IntProperty(default=0)
    unadded_uv: CollectionProperty(type=MOZI_PG_available_menu_item)
    unadded_uv_index: IntProperty(default=0)

    is_initialized: BoolProperty(
        name="Session Initialized",
        description="Tracks whether preferences were synced from ConfigManager in this Blender session",
        default=False,
        options={'HIDDEN', 'SKIP_SAVE'},
    )

    def draw(self, context):
        from ..utils.assets.instance_scan import ensure_preferences_initialized
        from .common import draw_native_engine_warning

        ensure_preferences_initialized(self, schedule_probes=True)

        layout = self.layout
        draw_native_engine_warning(layout, show_diagnostics=True, separator=True)

        cat_row = layout.row(align=True)
        cat_row.prop(self, "category_tab", expand=True)

        layout.separator()

        if self.category_tab == "RESOURCE_PACKS":
            self.draw_resource_packs(layout, context)
        elif self.category_tab == "MATERIAL":
            self.draw_material(layout, context)
        elif self.category_tab == "CONTEXT_MENU":
            self.draw_context_menus(layout, context)
        elif self.category_tab == "MISC":
            self.draw_misc(layout, context)

    def draw_resource_packs(self, layout, context):
        draw_resource_packs_tab(self, layout, context)

    def draw_material(self, layout, context):
        draw_material_tab(self, layout, context)

    def draw_context_menus(self, layout, context):
        draw_context_menus_tab(self, layout, context)

    def draw_misc(self, layout, context):
        draw_misc_tab(self, layout, context)
