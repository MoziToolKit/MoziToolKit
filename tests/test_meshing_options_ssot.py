"""
End-to-end Blender tests for the unified Meshing Options Single Source of Truth (SSOT)
across AddonPreferences, ConfigManager, Save/Scene import operators, Save/Sync container
PropertyGroups, Rebuild operator, and Live Sync session config.
"""

from __future__ import annotations

import types
import unittest

import bpy

from MoziToolKit.bridge.meshing_options import (
    MESHING_OPTION_DEFAULTS,
    MESHING_OPTION_KEYS,
    WELD_MODE_ITEMS,
    read_meshing_options_from_object,
    resolve_meshing_options,
    write_meshing_options_to_object,
)
from MoziToolKit.bridge.sync.session import SyncBridgeSession
from MoziToolKit.operators.mesh.meshing_props import (
    MOZI_PG_meshing_options,
    ensure_object_meshing_props_initialized,
    sync_object_meshing_props,
)
from MoziToolKit.operators.mesh.op_rebuild_mesh import MOZI_OT_rebuild_mesh
from MoziToolKit.operators.mesh.rebuild_context import resolve_rebuild_flags
from MoziToolKit.operators.save.op_import_save import MOZI_OT_import_minecraft_save
from MoziToolKit.operators.save.properties import MoziSaveProperties
from MoziToolKit.operators.scene.op_import_scene import MOZI_OT_import_scene
from MoziToolKit.operators.sync.properties import MoziSyncProperties
from MoziToolKit.ui.preferences import MOZI_AddonPreferences
from MoziToolKit.utils.config.models import MaterialSettings


class TestMeshingOptionsSSOT(unittest.TestCase):
    def setUp(self):
        self._created_objects = []

    def tearDown(self):
        for obj in self._created_objects:
            if obj.name in bpy.data.objects:
                bpy.data.objects.remove(obj, do_unlink=True)

    def _new_empty(self, name: str) -> bpy.types.Object:
        obj = bpy.data.objects.new(name, None)
        bpy.context.scene.collection.objects.link(obj)
        self._created_objects.append(obj)
        return obj

    def test_all_surfaces_expose_canonical_keys(self):
        surfaces = (
            MOZI_AddonPreferences,
            MOZI_OT_import_minecraft_save,
            MOZI_OT_import_scene,
            MOZI_OT_rebuild_mesh,
            MOZI_PG_meshing_options,
        )
        for cls in surfaces:
            for key in MESHING_OPTION_KEYS:
                self.assertTrue(
                    key in getattr(cls, "__annotations__", {}) or hasattr(cls, key),
                    f"{cls.__name__} is missing canonical meshing option '{key}'",
                )

        # Save & Sync PropertyGroups must NOT duplicate meshing options (Object.mozi_meshing is SSOT)
        for legacy_cls in (MoziSaveProperties, MoziSyncProperties):
            for key in MESHING_OPTION_KEYS:
                self.assertNotIn(
                    key,
                    getattr(legacy_cls, "__annotations__", {}),
                    f"{legacy_cls.__name__} should not duplicate meshing option '{key}'",
                )

        # MaterialSettings dataclass also persists every canonical key
        ms = MaterialSettings()
        ms_dict = ms.to_dict()
        for key, default in MESHING_OPTION_DEFAULTS.items():
            self.assertIn(key, ms_dict)
            if isinstance(default, tuple):
                self.assertEqual(tuple(ms_dict[key]), default)
            else:
                self.assertEqual(ms_dict[key], default)

    def test_material_settings_roundtrip_all_meshing_defaults(self):
        custom = MaterialSettings.from_dict(
            {
                "enable_ao": False,
                "mesh_fluids": False,
                "weld_mode": "per_vertex",
                "origin_mode": "manual",
                "origin_anchor": [12.5, 64.0, -8.0],
                "enable_ctm": False,
                "enable_animated_textures": False,
                "smooth_biome_blend": False,
                "enable_greedy_meshing": True,
                "unknown_block_strategy": "IGNORE_AS_AIR",
            }
        )
        dumped = custom.to_dict()
        self.assertFalse(dumped["enable_ao"])
        self.assertFalse(dumped["mesh_fluids"])
        self.assertEqual(dumped["weld_mode"], "per_vertex")
        self.assertEqual(dumped["origin_mode"], "manual")
        self.assertEqual(dumped["origin_anchor"], [12.5, 64.0, -8.0])
        self.assertFalse(dumped["enable_ctm"])
        self.assertFalse(dumped["enable_animated_textures"])
        self.assertFalse(dumped["smooth_biome_blend"])
        self.assertTrue(dumped["enable_greedy_meshing"])
        self.assertEqual(dumped["unknown_block_strategy"], "IGNORE_AS_AIR")

    def test_resolution_priority_order(self):
        prefs = types.SimpleNamespace(
            enable_ao=False,
            mesh_fluids=False,
            weld_mode="none",
            origin_mode="world_origin",
            origin_anchor=(0.0, 0.0, 0.0),
            enable_ctm=False,
            enable_animated_textures=False,
            smooth_biome_blend=False,
            enable_greedy_meshing=True,
        )
        obj = self._new_empty("SSOT_Priority_Obj")
        write_meshing_options_to_object(
            obj,
            {"weld_mode": "per_vertex", "enable_greedy_meshing": False},
        )
        resolved = resolve_meshing_options(
            explicit={"enable_ao": True},
            obj=obj,
            prefs=prefs,
        )
        self.assertTrue(resolved["enable_ao"])  # explicit wins
        self.assertEqual(resolved["weld_mode"], "per_vertex")  # obj beats prefs
        self.assertFalse(resolved["enable_greedy_meshing"])  # obj beats prefs
        self.assertFalse(resolved["mesh_fluids"])  # inherited from prefs
        self.assertFalse(resolved["smooth_biome_blend"])  # inherited from prefs

    def test_meshing_props_sync_roundtrip_on_blender_object(self):
        root = self._new_empty("SSOT_Save_Root")
        props = ensure_object_meshing_props_initialized(root)
        self.assertIsNotNone(props)
        props.enable_ao = False
        props.mesh_fluids = False
        props.weld_mode = "per_vertex"
        props.origin_mode = "world_origin"
        props.enable_ctm = False
        props.enable_animated_textures = False
        props.smooth_biome_blend = False
        props.enable_greedy_meshing = True

        self.assertEqual(root["mtk_weld_mode"], "per_vertex")
        self.assertEqual(root["mtk_smooth_biome_blend"], False)
        self.assertEqual(root["mtk_enable_greedy_meshing"], True)

        # Reset props and sync back from object custom properties
        sync_object_meshing_props(root, read_meshing_options_from_object(root), clear_dirty=True)
        self.assertEqual(props.weld_mode, "per_vertex")
        self.assertFalse(props.smooth_biome_blend)
        self.assertTrue(props.enable_greedy_meshing)
        self.assertFalse(props.is_dirty)

    def test_sync_container_inherits_prefs_and_rebuild_flags(self):
        root = self._new_empty("SSOT_Sync_Root")
        root["mtk:is_yefira_world"] = True
        root["mtk:container_type"] = "SYNC"

        prefs = types.SimpleNamespace(
            enable_ao=True,
            mesh_fluids=True,
            weld_mode="per_vertex",
            origin_mode="bottom_center",
            origin_anchor=(0.0, 0.0, 0.0),
            enable_ctm=True,
            enable_animated_textures=True,
            smooth_biome_blend=False,
            enable_greedy_meshing=True,
        )
        props = ensure_object_meshing_props_initialized(root, prefs=prefs)
        self.assertIsNotNone(props)
        self.assertEqual(props.weld_mode, "per_vertex")
        self.assertFalse(props.smooth_biome_blend)
        self.assertTrue(props.enable_greedy_meshing)
        self.assertFalse(props.is_dirty)

        # User edits container setting -> marks dirty and rebuild resolves it
        props.weld_mode = "none"
        self.assertTrue(props.is_dirty)

        fake_op = types.SimpleNamespace(
            properties=types.SimpleNamespace(is_property_set=lambda _k: False)
        )
        flags = resolve_rebuild_flags(fake_op, root, None, prefs)
        self.assertEqual(flags["weld_mode"], "none")
        self.assertTrue(flags["enable_greedy_meshing"])
        self.assertFalse(flags["smooth_biome_blend"])

    def test_live_sync_session_respects_weld_mode_and_greedy(self):
        session = SyncBridgeSession()
        config, _token, mtk = session._prepare_config(
            url="ipc://test-ssot",
            model_db=None,
            atlas=None,
            enable_ao=True,
            mesh_fluids=False,
            biome_resolver=None,
            custom_aliases=None,
            num_threads=None,
            auth_token=None,
            enable_animated_textures=False,
            colormaps=None,
            smooth_biome_blend=False,
            prefs=None,
            weld_mode="per_vertex",
            origin_anchor=(0.0, 0.0, 0.0),
            enable_ctm=False,
            enable_greedy_meshing=True,
        )
        if mtk is None:
            self.skipTest("Native libmtk_py unavailable")
        self.assertIsNotNone(config)
        self.assertEqual(config.weld_mode, "per_vertex")
        self.assertTrue(config.enable_greedy_meshing)
        self.assertFalse(config.smooth_biome_blend)
        self.assertFalse(config.mesh_fluids)
        self.assertEqual(session._config_params["weld_mode"], "per_vertex")
        self.assertTrue(session._config_params["enable_greedy_meshing"])
