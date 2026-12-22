"""
Data Models and Normalization for MoziToolKit Configuration Management.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Union


def normalize_operator_id(op_id: str) -> str:
    """Return the trimmed canonical operator ID; no legacy alias rewriting."""
    if not op_id or not isinstance(op_id, str):
        return ""
    return op_id.strip()


def is_valid_operator_id(op_id: str) -> bool:
    """Return True only if the ID is an exact, currently registered menu operator."""
    if not op_id or not isinstance(op_id, str):
        return False
    from ..system.menu_registry import is_registered_menu_operator
    return is_registered_menu_operator(op_id.strip())


@dataclass
class PackEntry:
    """Represents a single Resource Pack, Mod JAR, or Vanilla JAR entry in the fallback stack."""

    name: str = "Resource Pack"
    path: str = ""
    enabled: bool = True
    pack_type: str = "RESOURCE_PACK"  # RESOURCE_PACK | MOD_JAR | VANILLA
    # AUTO: pack_type may be replaced by content detection. MANUAL: user override, never touched.
    pack_type_source: str = "AUTO"
    # Last content-detection verdict (utils.pack_detect.KIND_*), empty when never probed.
    detected_kind: str = ""

    @property
    def tier_priority(self) -> int:
        """Strict 3-tier hierarchy: RESOURCE_PACK (0) -> MOD_JAR (1) -> VANILLA (2)."""
        pt = self.pack_type.upper() if self.pack_type else "RESOURCE_PACK"
        if pt == "RESOURCE_PACK":
            return 0
        elif pt == "MOD_JAR":
            return 1
        elif pt == "VANILLA":
            return 2
        return 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "path": self.path,
            "enabled": self.enabled,
            "pack_type": self.pack_type,
            "pack_type_source": self.pack_type_source,
            "detected_kind": self.detected_kind,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> PackEntry:
        if not isinstance(data, dict):
            return cls()
        pt = data.get("pack_type", "RESOURCE_PACK")
        if pt not in {"RESOURCE_PACK", "MOD_JAR", "VANILLA"}:
            pt = "RESOURCE_PACK"
        source = str(data.get("pack_type_source", "AUTO")).upper()
        if source not in {"AUTO", "MANUAL"}:
            source = "AUTO"
        return cls(
            name=str(data.get("name", "Resource Pack")),
            path=str(data.get("path", "")),
            enabled=bool(data.get("enabled", True)),
            pack_type=pt,
            pack_type_source=source,
            detected_kind=str(data.get("detected_kind", "")),
        )


@dataclass
class MaterialSettings:
    """Global default world meshing and PBR shading options."""

    # World meshing defaults (SSOT)
    enable_ao: bool = True
    mesh_fluids: bool = True
    weld_mode: str = "manifold"  # manifold | per_vertex | none
    region_chunks: str = "4"  # "0" (Unified) | "1" | "2" | "4" | "8" | "16"
    origin_mode: str = "bottom_center"  # bottom_center | manual | world_origin
    origin_anchor: tuple[float, float, float] = (0.0, 0.0, 0.0)
    enable_ctm: bool = True
    enable_animated_textures: bool = True
    smooth_biome_blend: bool = True
    enable_greedy_meshing: bool = True
    unknown_block_strategy: str = "FALLBACK_CUBE"  # FALLBACK_CUBE | IGNORE_AS_AIR

    # Material & PBR shading defaults
    biome_preset: str = "PLAINS"
    pack_textures: bool = True
    render_engine: str = "AUTO"  # AUTO | CYCLES | EEVEE
    disable_subsurface: bool = False
    subsurface_method: str = "BURLEY"  # BURLEY | RANDOM_WALK
    enable_vertex_ao: bool = True
    max_cache_size_mb: int = 1024
    use_3d_selector_ui: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "enable_ao": self.enable_ao,
            "mesh_fluids": self.mesh_fluids,
            "weld_mode": self.weld_mode,
            "region_chunks": self.region_chunks,
            "origin_mode": self.origin_mode,
            "origin_anchor": [float(self.origin_anchor[0]), float(self.origin_anchor[1]), float(self.origin_anchor[2])],
            "enable_ctm": self.enable_ctm,
            "enable_animated_textures": self.enable_animated_textures,
            "smooth_biome_blend": self.smooth_biome_blend,
            "enable_greedy_meshing": self.enable_greedy_meshing,
            "unknown_block_strategy": self.unknown_block_strategy,
            "biome_preset": self.biome_preset,
            "pack_textures": self.pack_textures,
            "render_engine": self.render_engine,
            "disable_subsurface": self.disable_subsurface,
            "subsurface_method": self.subsurface_method,
            "enable_vertex_ao": self.enable_vertex_ao,
            "max_cache_size_mb": self.max_cache_size_mb,
            "use_3d_selector_ui": self.use_3d_selector_ui,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> MaterialSettings:
        if not isinstance(data, dict):
            return cls()
        from ...bridge.config_validation import (
            sanitize_unknown_block_strategy,
            sanitize_weld_mode,
        )

        r_engine = data.get("render_engine", "AUTO")
        if r_engine not in {"AUTO", "CYCLES", "EEVEE"}:
            r_engine = "AUTO"
        sss_method = data.get("subsurface_method", "BURLEY")
        if sss_method not in {"BURLEY", "RANDOM_WALK"}:
            sss_method = "BURLEY"

        from ...bridge.meshing_options import (
            sanitize_origin_anchor,
            sanitize_origin_mode,
            sanitize_region_chunks,
        )

        weld_mode = sanitize_weld_mode(data.get("weld_mode", "manifold"))
        region_chunks = sanitize_region_chunks(data.get("region_chunks", "4"))
        origin_mode = sanitize_origin_mode(data.get("origin_mode", "bottom_center"))
        origin_anchor = sanitize_origin_anchor(data.get("origin_anchor", (0.0, 0.0, 0.0)))
        unknown_strat = sanitize_unknown_block_strategy(
            data.get("unknown_block_strategy", "FALLBACK_CUBE")
        )

        raw_max_mb = data.get("max_cache_size_mb", 1024)
        try:
            max_cache_size_mb = (
                1024 if isinstance(raw_max_mb, bool) else max(0, min(1048576, int(raw_max_mb)))
            )
        except (TypeError, ValueError):
            max_cache_size_mb = 1024

        return cls(
            enable_ao=bool(data.get("enable_ao", True)),
            mesh_fluids=bool(data.get("mesh_fluids", True)),
            weld_mode=weld_mode,
            region_chunks=region_chunks,
            origin_mode=origin_mode,
            origin_anchor=origin_anchor,
            enable_ctm=bool(data.get("enable_ctm", True)),
            enable_animated_textures=bool(data.get("enable_animated_textures", True)),
            smooth_biome_blend=bool(data.get("smooth_biome_blend", True)),
            enable_greedy_meshing=bool(data.get("enable_greedy_meshing", True)),
            unknown_block_strategy=unknown_strat,
            biome_preset=str(data.get("biome_preset", "PLAINS")),
            pack_textures=bool(data.get("pack_textures", True)),
            render_engine=r_engine,
            disable_subsurface=bool(data.get("disable_subsurface", False)),
            subsurface_method=sss_method,
            enable_vertex_ao=bool(data.get("enable_vertex_ao", True)),
            max_cache_size_mb=max_cache_size_mb,
            use_3d_selector_ui=bool(data.get("use_3d_selector_ui", True)),
        )


@dataclass
class MenuItem:
    """Represents a configured context menu item entry."""

    operator: str = ""
    label: str = ""
    enabled: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "operator": self.operator,
            "label": self.label,
            "enabled": self.enabled,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> MenuItem:
        if not isinstance(data, dict):
            return cls()
        op = normalize_operator_id(str(data.get("operator", "")))
        return cls(
            operator=op,
            label=str(data.get("label", "")),
            enabled=bool(data.get("enabled", True)),
        )


CANONICAL_DEFAULT_PRESETS: Dict[str, List[Dict[str, Any]]] = {
    "mesh": [
        {"operator": "mozi.adaptive_pixel_split", "label": "Adaptive Pixel Split", "enabled": True},
        {"operator": "mozi.rebuild_mesh", "label": "Rebuild Voxel Mesh", "enabled": True},
        {"operator": "mozi.toggle_voxel_cloud", "label": "Toggle Voxel Point Cloud Visibility", "enabled": True},
        {"operator": "mozi.auto_extrude_repair", "label": "Auto Extrude Repair", "enabled": True},
        {"operator": "mozi.random_extrude", "label": "Random Extrude", "enabled": True},
        {"operator": "mozi.select_hard_edges", "label": "Select Hard & Sharp Edges", "enabled": True},
        {"operator": "mozi.select_transparent_faces", "label": "Select Transparent Faces", "enabled": True},
        {"operator": "mozi.repair_fluid_uv", "label": "Repair Fluid UV", "enabled": True},
        {"operator": "mozi.clear_custom_normals", "label": "Clear Custom Normals", "enabled": True},
        {"operator": "mozi.set_texture_interpolation_closest", "label": "Set Image Interpolation to Closest", "enabled": True},
    ],
    "object": [
        {"operator": "mozi.rebuild_mesh", "label": "Rebuild Voxel Mesh", "enabled": True},
        {"operator": "mozi.toggle_voxel_cloud", "label": "Toggle Voxel Point Cloud Visibility", "enabled": True},
        {"operator": "mozi.clear_custom_normals", "label": "Clear Custom Normals", "enabled": True},
        {"operator": "mozi.set_texture_interpolation_closest", "label": "Set Image Interpolation to Closest", "enabled": True},
    ],
    "uv": [
        {"operator": "mozi.adaptive_pixel_split", "label": "Adaptive Pixel Split", "enabled": True},
        {"operator": "mozi.scale_uv", "label": "Scale UV Faces", "enabled": True},
        {"operator": "mozi.select_transparent_faces", "label": "Select Transparent Faces", "enabled": True},
    ],
}


def get_default_menu_views() -> Dict[str, List[MenuItem]]:
    """Build default MenuItem instances from dynamically registered operator presets or static fallback."""
    presets = {}
    try:
        from ..system.menu_registry import get_default_presets
        presets = get_default_presets()
    except Exception:
        presets = {}

    views: Dict[str, List[MenuItem]] = {}
    for view_name in ["mesh", "object", "uv"]:
        items = presets.get(view_name) if presets else None
        if not items:
            items = CANONICAL_DEFAULT_PRESETS.get(view_name, [])
        views[view_name] = [
            it if isinstance(it, MenuItem) else MenuItem.from_dict(it)
            for it in items
            if isinstance(it, (dict, MenuItem))
        ]
    return views


@dataclass
class ConfigData:
    """Full MoziToolKit root configuration data model."""

    version: int = 1
    backend_type: str = "JSON"  # JSON | MEMORY
    views: Dict[str, List[MenuItem]] = field(default_factory=get_default_menu_views)
    resource_packs: List[PackEntry] = field(default_factory=list)
    material_settings: MaterialSettings = field(default_factory=MaterialSettings)
    custom_instance_dirs: List[str] = field(default_factory=list)

    def normalize(self) -> None:
        """
        Normalize views and enforce 3-tier ordering on resource_packs in place.
        Preserves relative order within each tier using stable sort.
        """
        # 1. Normalize and filter views
        norm_views = {}
        for view_name in ["mesh", "object", "uv"]:
            items = self.views.get(view_name, [])
            norm_items = []
            if isinstance(items, list):
                for item in items:
                    m_item = item if isinstance(item, MenuItem) else MenuItem.from_dict(item)
                    if m_item.operator and is_valid_operator_id(m_item.operator):
                        m_item.operator = normalize_operator_id(m_item.operator)
                        norm_items.append(m_item)
            norm_views[view_name] = norm_items

        self.views = norm_views

        # 2. Enforce 3-tier ordering on resource_packs
        norm_packs = []
        for p in self.resource_packs:
            norm_packs.append(p if isinstance(p, PackEntry) else PackEntry.from_dict(p))
        self.resource_packs = sorted(norm_packs, key=lambda x: x.tier_priority)

        # 3. Deduplicate custom instance directories while preserving order
        norm_dirs: List[str] = []
        seen_dirs: set[str] = set()
        for raw_dir in self.custom_instance_dirs:
            if not isinstance(raw_dir, str):
                continue
            cleaned = raw_dir.strip()
            if cleaned and cleaned not in seen_dirs:
                seen_dirs.add(cleaned)
                norm_dirs.append(cleaned)
        self.custom_instance_dirs = norm_dirs

    def to_dict(self) -> Dict[str, Any]:
        self.normalize()
        views_dict = {
            view: [item.to_dict() for item in items]
            for view, items in self.views.items()
        }
        packs_list = [pack.to_dict() for pack in self.resource_packs]
        return {
            "version": self.version,
            "backend_type": self.backend_type,
            "views": views_dict,
            "resource_packs": packs_list,
            "material_settings": self.material_settings.to_dict(),
            "custom_instance_dirs": list(self.custom_instance_dirs),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> ConfigData:
        if not isinstance(data, dict):
            return cls()

        version = int(data.get("version", 1))
        backend_type = str(data.get("backend_type", "JSON"))

        # Views: Extract if present, otherwise populate from default presets
        if "views" in data and isinstance(data["views"], dict):
            raw_views = data["views"]
            has_any_item = any(isinstance(raw_views.get(v), list) and len(raw_views.get(v)) > 0 for v in ["mesh", "object", "uv"])
            if has_any_item:
                views = {"mesh": [], "object": [], "uv": []}
                for v_name in ["mesh", "object", "uv"]:
                    v_list = raw_views.get(v_name, [])
                    if isinstance(v_list, list):
                        views[v_name] = [MenuItem.from_dict(it) for it in v_list if isinstance(it, dict)]
            else:
                views = get_default_menu_views()
        elif any(k in data for k in ["mesh", "object", "uv"]):
            has_any_item = any(isinstance(data.get(v), list) and len(data.get(v)) > 0 for v in ["mesh", "object", "uv"])
            if has_any_item:
                views = {"mesh": [], "object": [], "uv": []}
                for v_name in ["mesh", "object", "uv"]:
                    v_list = data.get(v_name, [])
                    if isinstance(v_list, list):
                        views[v_name] = [MenuItem.from_dict(it) for it in v_list if isinstance(it, dict)]
            else:
                views = get_default_menu_views()
        else:
            views = get_default_menu_views()

        # Resource Packs
        raw_packs = data.get("resource_packs", [])
        resource_packs = []
        if isinstance(raw_packs, list):
            resource_packs = [PackEntry.from_dict(p) for p in raw_packs if isinstance(p, dict)]

        # Material Settings
        raw_mat = data.get("material_settings", {})
        material_settings = MaterialSettings.from_dict(raw_mat) if isinstance(raw_mat, dict) else MaterialSettings()

        # Custom Instance Directories
        raw_custom_dirs = data.get("custom_instance_dirs", [])
        custom_instance_dirs = [
            str(d).strip()
            for d in raw_custom_dirs
            if isinstance(d, str) and d.strip()
        ] if isinstance(raw_custom_dirs, list) else []

        cfg = cls(
            version=version,
            backend_type=backend_type,
            views=views,
            resource_packs=resource_packs,
            material_settings=material_settings,
            custom_instance_dirs=custom_instance_dirs,
        )
        cfg.normalize()
        return cfg
