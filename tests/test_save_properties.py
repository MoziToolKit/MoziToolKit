"""
Unit tests for Minecraft Save Container Properties (MoziSaveProperties),
Collapsible Re-mesh Settings, Yefira Selection Reload, and Refresh Synchronization.
Runs 100% inside real Blender host environment with native bpy data structures.
"""

from __future__ import annotations

import json
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import bpy

from MoziToolKit.operators.save import (
    MOZI_OT_refresh_save_mesh,
    MOZI_OT_save_load_yefira_selection,
    MOZI_OT_save_reset_settings,
    resolve_save_container,
)
from MoziToolKit.operators.save.properties import (
    MoziSaveProperties,
    get_save_properties,
    sync_save_properties_from_object,
    sync_save_properties_to_custom_props,
)
from MoziToolKit.ui.panel_save import _draw_save_container_ui
from MoziToolKit.utils.system.save_registry import get_save_registry


class _DummyLayout:
    """Minimal Blender UI layout collector for panel draw assertions."""
    def __init__(self):
        self.labels = []
        self.props = []
        self.operators = []
        self.boxes = []
        self.alert = False

    def row(self, align=False):
        return self

    def column(self, align=False):
        return self

    def box(self):
        b = _DummyLayout()
        self.boxes.append(b)
        return b

    def separator(self):
        pass

    def label(self, text="", icon="NONE"):
        self.labels.append((text, icon))

    def prop(self, data, prop_name, text="", icon="NONE", emboss=True, toggle=False):
        self.props.append((data, prop_name, text, icon))

    def operator(self, op_id, text="", icon="NONE"):
        op = types.SimpleNamespace(bl_idname=op_id)
        self.operators.append((op_id, text, icon))
        return op

    def all_props(self):
        res = list(self.props)
        for b in self.boxes:
            res.extend(b.all_props())
        return res

    def all_operators(self):
        res = list(self.operators)
        for b in self.boxes:
            res.extend(b.all_operators())
        return res


class TestSaveProperties(unittest.TestCase):
    def setUp(self):
        from MoziToolKit.operators.save.properties import register as register_save_props
        try:
            register_save_props()
        except Exception:
            pass

        self.tmp_reg_dir = tempfile.TemporaryDirectory()
        self.reg_file = Path(self.tmp_reg_dir.name) / "save_registry.json"
        reg = get_save_registry()
        reg.registry_file = self.reg_file
        reg._cache = {}

        self.root = bpy.data.objects.new("Save_TestWorld_overworld", None)
        bpy.context.collection.objects.link(self.root)
        self.root["mtk:is_container"] = True
        self.root["mtk:container_type"] = "SAVE"
        self.root["mozi_save_uuid"] = "uuid-save-101"
        self.root["mtk_world_name"] = "TestWorld"
        self.root["mtk_mc_version"] = "1.21.4"
        self.root["mtk_dimension"] = "overworld"
        self.root["mtk_min_coord"] = [-32, -64, -32]
        self.root["mtk_max_coord"] = [32, 128, 32]
        self.root["mtk_enable_ao"] = True
        self.root["mtk_mesh_fluids"] = True
        self.root["mtk_weld_mode"] = "manifold"
        self.root["mtk:anchor_world"] = [0.5, -64.0, 0.5]
        self.root["mtk_enable_ctm"] = True
        self.root["mtk_enable_animated_textures"] = True

        self.mesh_data = bpy.data.meshes.new("Save_TestWorld_overworld_MeshData")
        self.mesh = bpy.data.objects.new("Save_TestWorld_overworld_Mesh", self.mesh_data)
        bpy.context.collection.objects.link(self.mesh)
        self.mesh.parent = self.root
        self.mesh["mtk:is_save_mesh"] = True
        self.mesh["mozi_save_uuid"] = "uuid-save-101"

    def tearDown(self):
        for obj in (self.mesh, self.root):
            if obj.name in bpy.data.objects:
                bpy.data.objects.remove(obj, do_unlink=True)
        if self.mesh_data.name in bpy.data.meshes:
            bpy.data.meshes.remove(self.mesh_data)
        if hasattr(self, "tmp_reg_dir"):
            try:
                self.tmp_reg_dir.cleanup()
            except Exception:
                pass

    def test_get_save_properties_initial_sync(self):
        """Verifies get_save_properties initializes bounds/dimension and mozi_meshing handles meshing SSOT."""
        from MoziToolKit.operators.mesh.meshing_props import ensure_object_meshing_props_initialized

        props = get_save_properties(self.root)
        self.assertIsNotNone(props)
        self.assertEqual(props.dimension, "overworld")
        self.assertEqual(tuple(props.min_coord), (-32, -64, -32))
        self.assertEqual(tuple(props.max_coord), (32, 128, 32))
        self.assertFalse(props.is_dirty)

        m_props = ensure_object_meshing_props_initialized(self.root)
        self.assertTrue(m_props.enable_ao)
        self.assertTrue(m_props.mesh_fluids)
        self.assertEqual(m_props.weld_mode, "manifold")
        self.assertEqual(m_props.origin_mode, "bottom_center")
        self.assertTrue(m_props.enable_ctm)
        self.assertTrue(m_props.enable_animated_textures)
        self.assertFalse(m_props.is_dirty)

        # Child mesh also resolves root properties
        props_child = get_save_properties(self.mesh)
        self.assertEqual(props_child, props)

    def test_invalid_custom_properties_warn_and_fallback_to_defaults(self):
        """Malformed or legacy custom properties must log warnings (before -> default) and never crash."""
        from MoziToolKit.bridge.engine import require_libmtk
        from MoziToolKit.bridge.world import build_mesher_config
        from MoziToolKit.operators.mesh.meshing_props import ensure_object_meshing_props_initialized
        from MoziToolKit.operators.save.properties import sync_save_properties_from_object

        self.root["mtk_dimension"] = "nether_typo"
        self.root["mtk_weld_mode"] = True  # legacy/wrong type boolean
        self.root["mtk_enable_ao"] = "not_a_bool"
        self.root["mtk_min_coord"] = [1, 2]  # wrong length

        props = get_save_properties(self.root, ensure_synced=False)
        with self.assertLogs("MoziToolKit.Save.Properties", level="WARNING") as cm:
            sync_save_properties_from_object(props, self.root)

        log_blob = "\n".join(cm.output)
        self.assertIn("mtk_dimension", log_blob)
        self.assertIn("'nether_typo'", log_blob)
        self.assertIn("'overworld'", log_blob)
        self.assertIn("mtk_min_coord", log_blob)
        self.assertEqual(props.dimension, "overworld")
        self.assertEqual(tuple(props.min_coord), (-64, -64, -64))

        with self.assertLogs("MoziToolKit.Operators.Mesh.MeshingProps", level="WARNING") as cm_mesh:
            m_props = ensure_object_meshing_props_initialized(self.root)
        mesh_log = "\n".join(cm_mesh.output)
        self.assertIn("mtk_weld_mode", mesh_log)
        self.assertIn("True", mesh_log)
        self.assertIn("'manifold'", mesh_log)
        self.assertIn("mtk_enable_ao", mesh_log)
        self.assertIn("'not_a_bool'", mesh_log)
        self.assertEqual(m_props.weld_mode, "manifold")
        self.assertTrue(m_props.enable_ao)

        mtk = require_libmtk("test_invalid_mesher_config")
        with self.assertLogs("MoziToolKit.Bridge.World.Mesher", level="WARNING") as cm2:
            cfg = build_mesher_config(
                mtk,
                weld_mode="bad_mode",
                unknown_block_strategy="bad_strategy",
                enable_ao="bad_bool",
            )
        log_blob2 = "\n".join(cm2.output)
        self.assertIn("'bad_mode'", log_blob2)
        self.assertIn("'manifold'", log_blob2)
        self.assertIn("'bad_strategy'", log_blob2)
        self.assertIn("'FALLBACK_CUBE'", log_blob2)
        self.assertIn("'bad_bool'", log_blob2)
        self.assertEqual(cfg.weld_mode, "manifold")
        self.assertEqual(cfg.unknown_block_strategy, "FALLBACK_CUBE")
        self.assertTrue(cfg.enable_ao)

    def test_sync_save_properties_to_custom_props(self):
        """Verifies syncing MoziSaveProperties back into container custom properties."""
        props = get_save_properties(self.root)
        props.min_coord = (-16, 0, -16)
        props.max_coord = (16, 64, 16)
        props.dimension = "the_nether"

        sync_save_properties_to_custom_props(props, self.root, self.mesh)
        self.assertEqual(list(self.root["mtk_min_coord"]), [-16, 0, -16])
        self.assertEqual(list(self.root["mtk_max_coord"]), [16, 64, 16])
        self.assertEqual(self.root["mtk_dimension"], "the_nether")

        self.assertEqual(list(self.mesh["mtk_min_coord"]), [-16, 0, -16])
        self.assertEqual(self.mesh["mtk_dimension"], "the_nether")

    def test_reset_settings_operator(self):
        """Verifies MOZI_OT_save_reset_settings reverts unapplied edits."""
        props = get_save_properties(self.root)
        props.min_coord = (-100, 0, -100)
        props.is_dirty = True

        ctx = types.SimpleNamespace(active_object=self.root)
        self.assertTrue(MOZI_OT_save_reset_settings.poll(ctx))

        op = types.SimpleNamespace(report=lambda *a: None)
        res = MOZI_OT_save_reset_settings.execute(op, ctx)
        self.assertEqual(res, {"FINISHED"})
        self.assertEqual(tuple(props.min_coord), (-32, -64, -32))
        self.assertFalse(props.is_dirty)

    def test_yefira_selection_reload_operator(self):
        """Verifies MOZI_OT_save_load_yefira_selection reads yefira_selection.json into save properties."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir) / "World"
            tmp_path.mkdir()
            (tmp_path / "level.dat").write_text("dummy")

            sel_data = {
                "version": 1,
                "dimension": "minecraft:the_nether",
                "pos1": {"x": -50, "y": 10, "z": -50},
                "pos2": {"x": 50, "y": 100, "z": 50},
            }
            (tmp_path / "yefira_selection.json").write_text(json.dumps(sel_data))

            reg = get_save_registry()
            reg.relink_save("uuid-save-101", tmp_path)

            ctx = types.SimpleNamespace(active_object=self.mesh)
            self.assertTrue(MOZI_OT_save_load_yefira_selection.poll(ctx))

            op = types.SimpleNamespace(report=lambda *a: None)
            res = MOZI_OT_save_load_yefira_selection.execute(op, ctx)
            self.assertEqual(res, {"FINISHED"})

            props = get_save_properties(self.mesh)
            self.assertEqual(tuple(props.min_coord), (-50, 10, -50))
            self.assertEqual(tuple(props.max_coord), (50, 100, 50))
            self.assertEqual(props.dimension, "the_nether")
            self.assertTrue(props.is_dirty)

    def test_refresh_save_mesh_with_modified_properties(self):
        """Verifies that MOZI_OT_refresh_save_mesh honors modified MoziSaveProperties and updates custom properties."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir) / "World"
            tmp_path.mkdir()
            (tmp_path / "level.dat").write_text("dummy")

            reg = get_save_registry()
            reg.relink_save("uuid-save-101", tmp_path)

            from MoziToolKit.operators.mesh.meshing_props import ensure_object_meshing_props_initialized

            props = get_save_properties(self.root)
            props.min_coord = (-10, 0, -10)
            props.max_coord = (10, 50, 10)
            props.dimension = "the_end"
            props.is_dirty = True

            m_props = ensure_object_meshing_props_initialized(self.root)
            m_props.enable_ao = False
            m_props.region_chunks = "0"

            class DummyRefreshOp:
                def __init__(self):
                    self.reported = []
                    self.run_async = False
                    self._runner = None

                def report(self, type_set, msg):
                    self.reported.append((type_set, msg))

                def execute(self, ctx):
                    return MOZI_OT_refresh_save_mesh.execute(self, ctx)

            op = DummyRefreshOp()
            ctx = types.SimpleNamespace(
                active_object=self.mesh,
                selected_objects=[self.mesh],
                collection=bpy.context.collection,
                view_layer=bpy.context.view_layer,
                mode="OBJECT",
            )

            mock_mesh = types.SimpleNamespace(
                used_materials=lambda: [],
                dynamic_entity_atlases={},
                dynamic_entity_slots={},
            )
            mock_meta = {
                "level_name": "TestWorld",
                "version_name": "1.21.4",
                "data_version": 4189,
                "spawn": (0, 64, 0),
            }

            captured_args = {}

            def fake_load_and_mesh(**kwargs):
                captured_args.update(kwargs)
                return mock_mesh, mock_meta, None, 10.0

            with patch("MoziToolKit.operators.save.op_refresh_save.can_execute_asset_pipeline", return_value=(True, "")), \
                 patch("MoziToolKit.operators.save.op_refresh_save.check_asset_cache_status", return_value="READY"), \
                 patch("MoziToolKit.operators.save.op_refresh_save.load_and_mesh_minecraft_save", side_effect=fake_load_and_mesh), \
                 patch("MoziToolKit.utils.save.hierarchy.inject_mesh_data"), \
                 patch("MoziToolKit.utils.save.hierarchy.ensure_world_materials"):
                res = op.execute(ctx)
                self.assertEqual(res, {"FINISHED"})

            # Verify that load_and_mesh_minecraft_save received the updated parameters
            self.assertEqual(captured_args["dimension"], "the_end")
            self.assertEqual(captured_args["min_block"], (-10, 0, -10))
            self.assertEqual(captured_args["max_block"], (10, 50, 10))
            self.assertFalse(captured_args["enable_ao"])

            # Verify that custom properties were updated and dirty flag cleared
            self.assertEqual(list(self.root["mtk_min_coord"]), [-10, 0, -10])
            self.assertEqual(list(self.root["mtk_max_coord"]), [10, 50, 10])
            self.assertEqual(self.root["mtk_dimension"], "the_end")
            self.assertFalse(props.is_dirty)

    def test_ui_panel_rendering_selector_and_manual_modes(self):
        """Verifies _draw_save_container_ui toggles between 3D Selector mode and manual bounds + meshing options."""
        from MoziToolKit.ui.panel_save import (
            MOZI_PT_save_container_data,
            MOZI_PT_save_container_object,
        )

        tmp_path = Path(self.tmp_reg_dir.name) / "World"
        tmp_path.mkdir(exist_ok=True)
        (tmp_path / "level.dat").write_text("dummy")
        reg = get_save_registry()
        reg.relink_save("uuid-save-101", tmp_path)

        ctx = types.SimpleNamespace(object=self.root, active_object=self.root)
        # Properties Editor: both Object tab and Object Data tab must show for Save root container
        self.assertTrue(MOZI_PT_save_container_object.poll(ctx))
        self.assertTrue(MOZI_PT_save_container_data.poll(ctx))
        ctx_child = types.SimpleNamespace(object=self.mesh, active_object=self.mesh)
        self.assertTrue(MOZI_PT_save_container_object.poll(ctx_child))

        # 1. Default 3D Selector mode (use_selector_ui=True)
        layout = _DummyLayout()
        props = get_save_properties(self.root)
        self.assertTrue(props.use_selector_ui)
        props.is_dirty = False
        _draw_save_container_ui(layout, ctx)

        prop_names = [p[1] for p in layout.all_props()]
        op_ids = [op[0] for op in layout.all_operators()]
        self.assertIn("use_selector_ui", prop_names)
        self.assertNotIn("dimension", prop_names)
        self.assertNotIn("min_coord", prop_names)
        self.assertEqual(op_ids.count("mozi.open_save_selector"), 1)
        self.assertIn("mozi.refresh_save_mesh", op_ids)

        # 2. Manual mode (use_selector_ui=False) shows dimension, bounds, and meshing options inline
        layout2 = _DummyLayout()
        props.use_selector_ui = False
        props.is_dirty = True
        _draw_save_container_ui(layout2, ctx)

        prop_names2 = [p[1] for p in layout2.all_props()]
        self.assertIn("use_selector_ui", prop_names2)
        self.assertIn("dimension", prop_names2)
        self.assertIn("min_coord", prop_names2)
        self.assertIn("max_coord", prop_names2)
        self.assertIn("enable_ao", prop_names2)
        self.assertIn("mesh_fluids", prop_names2)
        self.assertIn("weld_mode", prop_names2)
        self.assertIn("region_chunks", prop_names2)
        self.assertIn("enable_ctm", prop_names2)
        self.assertIn("enable_animated_textures", prop_names2)

        op_ids2 = [op[0] for op in layout2.all_operators()]
        self.assertNotIn("mozi.open_save_selector", op_ids2)
        self.assertIn("mozi.save_reset_settings", op_ids2)
        self.assertIn("mozi.refresh_save_mesh", op_ids2)

        # 3. Meshing options also remain available in the standalone SSOT Meshing Settings panel
        from MoziToolKit.ui.panel_meshing import MOZI_PT_view3d_meshing_options

        layout3 = _DummyLayout()
        panel_stub = types.SimpleNamespace(layout=layout3)
        MOZI_PT_view3d_meshing_options.draw(panel_stub, ctx)
        mesh_prop_names = [p[1] for p in layout3.all_props()]
        self.assertIn("enable_ao", mesh_prop_names)
        self.assertIn("mesh_fluids", mesh_prop_names)
        self.assertIn("weld_mode", mesh_prop_names)
        self.assertIn("region_chunks", mesh_prop_names)
        self.assertIn("enable_ctm", mesh_prop_names)
        self.assertIn("enable_animated_textures", mesh_prop_names)
        mesh_op_ids = [op[0] for op in layout3.all_operators()]
        self.assertIn("mozi.anchor_begin_edit", mesh_op_ids)


if __name__ == "__main__":
    unittest.main()
