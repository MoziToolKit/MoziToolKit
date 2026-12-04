"""
Real-Blender tests for:
1. HMCL/PCL custom launcher directory scanning (root, versions/, single version dir, renamed *.minecraft).
2. Persistent custom instance directories and conditional deletion operator (only custom instances deletable).
3. Undo policy across heavy/sync operators, Live Sync undo_pre safety guard, and pack_textures + undo_post atlas recovery.
"""

from __future__ import annotations

import json
import tempfile
import types
import unittest
import zipfile
from pathlib import Path

import bpy

from MoziToolKit.operators.mesh.op_rebuild_mesh import MOZI_OT_rebuild_mesh
from MoziToolKit.operators.preferences.op_packs import (
    MOZI_OT_pick_custom_instance_dir,
    MOZI_OT_remove_custom_instance_dir,
)
from MoziToolKit.operators.save.op_import_save import MOZI_OT_import_minecraft_save
from MoziToolKit.operators.save.op_refresh_save import MOZI_OT_refresh_save_mesh
from MoziToolKit.operators.scene.op_import_scene import MOZI_OT_import_scene
from MoziToolKit.operators.sync.op_sync_clear_history import MOZI_OT_sync_clear_history
from MoziToolKit.operators.sync.op_sync_connect import (
    MOZI_OT_sync_connect,
    MOZI_OT_sync_disconnect,
    MOZI_OT_sync_refresh,
)
from MoziToolKit.operators.sync.watcher import on_sync_undo_redo_pre
from MoziToolKit.utils.assets.instance_scan import (
    _CACHED_DISCOVERED_INSTANCES,
    _CUSTOM_DIRECTORIES,
    add_custom_directory,
    load_persisted_custom_directories,
    remove_custom_directory,
)
from MoziToolKit.utils.config import get_config_manager
from MoziToolKit.utils.launcher.aggregate import scan_custom_directory
from MoziToolKit.utils.launcher.models import (
    ISOLATION_ISOLATED,
    ISOLATION_SHARED,
    LAUNCHER_CUSTOM,
    LAUNCHER_OFFICIAL,
    LAUNCHER_PCL,
    LOADER_FABRIC,
    LOADER_FORGE,
    LOADER_NEOFORGE,
    DiscoveredInstance,
    matches_launcher_filter,
)
from MoziToolKit.utils.materials.builder.atlas_refresh import (
    on_atlas_undo_redo_post,
    restore_unpacked_atlas_images_after_undo,
)
from MoziToolKit.utils.system.dependencies import get_prefs


def _make_vanilla_client_jar(path: Path, mc_version: str = "1.20.1") -> None:
    """Create a minimal valid vanilla client JAR recognized by detect_pack_kind."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("version.json", json.dumps({"id": mc_version, "name": mc_version, "world_version": 3465}))
        zf.writestr("assets/.mcassetsroot", "")
        zf.writestr("assets/minecraft/textures/block/stone.png", b"\x89PNG\r\n\x1a\n")
        zf.writestr("net/minecraft/client/main/Main.class", b"\xca\xfe\xba\xbe")
        zf.writestr("META-INF/MANIFEST.MF", "Main-Class: net.minecraft.client.main.Main\n")


class TestCustomPclLauncherScanning(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self._tmpdir.name)

    def tearDown(self):
        self._tmpdir.cleanup()

    def _build_pcl_tree(self) -> Path:
        mc_dir = self.root / "TYZM.minecraft"
        (mc_dir / "PCL.ini").parent.mkdir(parents=True, exist_ok=True)
        (mc_dir / "PCL.ini").write_text("Version:1.20.1-Forge_47.4.20\n", encoding="utf-8")

        v_fabric = mc_dir / "versions" / "1.20.1-Fabric 0.19.3"
        (v_fabric / "PCL").mkdir(parents=True, exist_ok=True)
        (v_fabric / "mods").mkdir(exist_ok=True)
        (v_fabric / "resourcepacks").mkdir(exist_ok=True)
        (v_fabric / "1.20.1-Fabric 0.19.3.json").write_text(
            json.dumps({
                "id": "1.20.1-Fabric 0.19.3",
                "mainClass": "net.fabricmc.loader.impl.launch.knot.KnotClient",
            }),
            encoding="utf-8",
        )
        _make_vanilla_client_jar(v_fabric / "1.20.1-Fabric 0.19.3.jar", "1.20.1")

        v_forge = mc_dir / "versions" / "1.20.1-Forge_47.4.20"
        (v_forge / "PCL").mkdir(parents=True, exist_ok=True)
        (v_forge / "mods").mkdir(exist_ok=True)
        (v_forge / "1.20.1-Forge_47.4.20.json").write_text(
            json.dumps({
                "id": "1.20.1-Forge_47.4.20",
                "mainClass": "cpw.mods.bootstraplauncher.BootstrapLauncher",
                "libraries": [{"name": "net.minecraftforge:forge:1.20.1-47.4.20"}],
            }),
            encoding="utf-8",
        )
        _make_vanilla_client_jar(v_forge / "1.20.1-Forge_47.4.20.jar", "1.20.1")

        v_neoforge = mc_dir / "versions" / "1.21.1-NeoForge"
        (v_neoforge / "PCL").mkdir(parents=True, exist_ok=True)
        (v_neoforge / "1.21.1-NeoForge.json").write_text(
            json.dumps({
                "id": "1.21.1-NeoForge",
                "mainClass": "cpw.mods.bootstraplauncher.BootstrapLauncher",
                "libraries": [{"name": "net.neoforged:neoforge:21.1.0"}],
            }),
            encoding="utf-8",
        )
        _make_vanilla_client_jar(v_neoforge / "1.21.1-NeoForge.jar", "1.21.1")
        return mc_dir

    def test_scan_pcl_root_versions_single_and_parent(self):
        mc_dir = self._build_pcl_tree()

        # 1. Selecting TYZM.minecraft root
        found_root = scan_custom_directory(mc_dir)
        self.assertEqual(len(found_root), 3)
        by_name = {i.name: i for i in found_root}

        fab = by_name["1.20.1-Fabric 0.19.3"]
        self.assertEqual(fab.launcher_kind, LAUNCHER_PCL)
        self.assertEqual(fab.loader, LOADER_FABRIC)
        self.assertEqual(fab.minecraft_version, "1.20.1")
        self.assertTrue(fab.has_client_jar)
        self.assertTrue(fab.is_custom_added)
        self.assertEqual(fab.custom_source_dir, mc_dir.resolve())

        forge = by_name["1.20.1-Forge_47.4.20"]
        self.assertEqual(forge.launcher_kind, LAUNCHER_PCL)
        self.assertEqual(forge.loader, LOADER_FORGE)
        self.assertTrue(forge.has_client_jar)

        neo = by_name["1.21.1-NeoForge"]
        self.assertEqual(neo.loader, LOADER_NEOFORGE)

        # 2. Selecting versions/ directory directly
        found_versions = scan_custom_directory(mc_dir / "versions")
        self.assertEqual(len(found_versions), 3)
        self.assertTrue(all(i.has_client_jar and i.is_custom_added for i in found_versions))

        # 3. Selecting a single isolated version directory directly
        single_dir = mc_dir / "versions" / "1.20.1-Fabric 0.19.3"
        found_single = scan_custom_directory(single_dir)
        self.assertEqual(len(found_single), 1)
        self.assertEqual(found_single[0].launcher_kind, LAUNCHER_PCL)
        self.assertEqual(found_single[0].loader, LOADER_FABRIC)
        self.assertEqual(found_single[0].minecraft_version, "1.20.1")
        self.assertTrue(found_single[0].has_client_jar)
        self.assertEqual(found_single[0].custom_source_dir, single_dir.resolve())

        # 4. Selecting parent folder containing TYZM.minecraft
        found_parent = scan_custom_directory(self.root)
        self.assertEqual(len(found_parent), 3)
        self.assertTrue(all(i.has_client_jar for i in found_parent))

        # 5. Filter matching: custom-added PCL instance matches ALL, OFFICIAL, and CUSTOM
        self.assertTrue(matches_launcher_filter(fab.launcher_kind, "ALL", is_custom=fab.is_custom_added))
        self.assertTrue(matches_launcher_filter(fab.launcher_kind, LAUNCHER_OFFICIAL, is_custom=fab.is_custom_added))
        self.assertTrue(matches_launcher_filter(fab.launcher_kind, LAUNCHER_CUSTOM, is_custom=fab.is_custom_added))


class TestCustomDirectoryPersistenceAndDeleteOperator(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self._tmpdir.name)
        self.mgr = get_config_manager()
        self._orig_custom_cfg = list(self.mgr.get_custom_instance_dirs())
        self._orig_custom_mem = list(_CUSTOM_DIRECTORIES)
        self._orig_cached = list(_CACHED_DISCOVERED_INSTANCES)

    def tearDown(self):
        self.mgr.set_custom_instance_dirs(self._orig_custom_cfg, save=True)
        _CUSTOM_DIRECTORIES.clear()
        _CUSTOM_DIRECTORIES.extend(self._orig_custom_mem)
        _CACHED_DISCOVERED_INSTANCES.clear()
        _CACHED_DISCOVERED_INSTANCES.extend(self._orig_cached)
        self._tmpdir.cleanup()

    def test_custom_dir_persistence_roundtrip(self):
        target = (self.root / "my_custom_mc").resolve()
        target.mkdir(parents=True)

        add_custom_directory(target)
        self.assertIn(str(target), self.mgr.get_custom_instance_dirs())

        # Simulate restart by clearing memory list and reloading from ConfigManager
        _CUSTOM_DIRECTORIES.clear()
        loaded = load_persisted_custom_directories()
        self.assertIn(target, loaded)

        # Remove and verify both memory and persisted config are cleaned
        removed = remove_custom_directory(target)
        self.assertTrue(removed)
        self.assertNotIn(str(target), self.mgr.get_custom_instance_dirs())
        self.assertNotIn(target, _CUSTOM_DIRECTORIES)

    def test_remove_operator_only_allows_custom_added_instances(self):
        prefs = get_prefs()
        if prefs is None:
            self.skipTest("AddonPreferences not available")

        orig_filter = getattr(prefs, "detected_instances_launcher_filter", "ALL")
        orig_id = getattr(prefs, "detected_instance_id", "NONE")
        orig_packs = [
            (p.name, p.path, p.pack_type, p.pack_type_source, p.detected_kind, p.enabled)
            for p in prefs.resource_packs
        ]

        auto_jar = self.root / "auto.jar"
        _make_vanilla_client_jar(auto_jar, "1.21.1")
        custom_root = (self.root / "custom_pcl").resolve()
        custom_root.mkdir(parents=True)
        custom_jar = custom_root / "custom.jar"
        _make_vanilla_client_jar(custom_jar, "1.20.1")

        auto_inst = DiscoveredInstance(
            name="Auto Official",
            launcher_kind=LAUNCHER_OFFICIAL,
            isolation_mode=ISOLATION_SHARED,
            game_dir=self.root / "auto_mc",
            minecraft_version="1.21.1",
            client_jar=auto_jar,
            custom_source_dir=None,
        )
        custom_inst = DiscoveredInstance(
            name="Custom PCL",
            launcher_kind=LAUNCHER_PCL,
            isolation_mode=ISOLATION_ISOLATED,
            game_dir=custom_root,
            minecraft_version="1.20.1",
            client_jar=custom_jar,
            custom_source_dir=custom_root,
        )

        add_custom_directory(custom_root)
        _CACHED_DISCOVERED_INSTANCES.clear()
        _CACHED_DISCOVERED_INSTANCES.extend([auto_inst, custom_inst])

        try:
            prefs.detected_instances_launcher_filter = "ALL"

            # Selecting auto-scanned instance: poll MUST be False
            prefs.detected_instance_id = auto_inst.instance_id
            self.assertFalse(MOZI_OT_remove_custom_instance_dir.poll(bpy.context))

            # Selecting custom-added instance: poll MUST be True
            prefs.detected_instance_id = custom_inst.instance_id
            self.assertTrue(MOZI_OT_remove_custom_instance_dir.poll(bpy.context))

            # Execute removal
            reports = []
            fake_op = types.SimpleNamespace(report=lambda lvl, msg: reports.append((lvl, msg)))
            res = MOZI_OT_remove_custom_instance_dir.execute(fake_op, bpy.context)
            self.assertEqual(res, {"FINISHED"})
            self.assertNotIn(str(custom_root), self.mgr.get_custom_instance_dirs())
            self.assertFalse(any(i.instance_id == custom_inst.instance_id for i in _CACHED_DISCOVERED_INSTANCES))
            # Auto-scanned instance remains untouched and becomes active fallback
            self.assertTrue(any(i.instance_id == auto_inst.instance_id for i in _CACHED_DISCOVERED_INSTANCES))
            self.assertEqual(prefs.detected_instance_id, auto_inst.instance_id)
        finally:
            prefs.detected_instances_launcher_filter = orig_filter
            try:
                if orig_id and any(i.instance_id == orig_id for i in self._orig_cached):
                    prefs.detected_instance_id = orig_id
            except Exception:
                pass
            from MoziToolKit.utils.assets.pack_probe import _set_is_reordering
            from MoziToolKit.utils.assets.guard import invalidate_guard_cache
            _set_is_reordering(True)
            try:
                prefs.resource_packs.clear()
                for name, path, p_type, p_source, d_kind, enabled in orig_packs:
                    elem = prefs.resource_packs.add()
                    elem.name = name
                    elem.path = path
                    elem.pack_type = p_type
                    elem.pack_type_source = p_source
                    elem.detected_kind = d_kind
                    elem.enabled = enabled
            finally:
                _set_is_reordering(False)
            self.mgr.sync_from_preferences(prefs)
            invalidate_guard_cache()


class TestUndoPolicyAndHandlers(unittest.TestCase):
    def test_heavy_and_sync_operators_opt_out_of_undo(self):
        for op_cls in (
            MOZI_OT_sync_connect,
            MOZI_OT_sync_disconnect,
            MOZI_OT_sync_refresh,
            MOZI_OT_sync_clear_history,
            MOZI_OT_rebuild_mesh,
            MOZI_OT_refresh_save_mesh,
        ):
            self.assertNotIn("UNDO", op_cls.bl_options, f"{op_cls.__name__} should not include UNDO")

        for op_cls in (MOZI_OT_import_minecraft_save, MOZI_OT_import_scene):
            self.assertIn("UNDO", op_cls.bl_options, f"{op_cls.__name__} should keep UNDO")

    def test_undo_handlers_registered_and_safe(self):
        self.assertIn(on_sync_undo_redo_pre, bpy.app.handlers.undo_pre)
        self.assertIn(on_sync_undo_redo_pre, bpy.app.handlers.redo_pre)
        self.assertIn(on_atlas_undo_redo_post, bpy.app.handlers.undo_post)
        self.assertIn(on_atlas_undo_redo_post, bpy.app.handlers.redo_post)

        # Calling guards directly when idle must be a safe no-op
        on_sync_undo_redo_pre()
        self.assertEqual(restore_unpacked_atlas_images_after_undo(), 0)


if __name__ == "__main__":
    unittest.main()
