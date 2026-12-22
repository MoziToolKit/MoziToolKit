"""Regression tests for greedy-meshing UV bounds tiling and meshing-option cache invalidation.

Verifies:
1. `ensure_world_materials` never fast-paths a stale Atlas material missing
   `Atlas UV Bounds Tiling` (e.g. legacy `.blend` files or rebuild/live-sync upgrades).
2. `mesh_voxel_storage` invalidates `_WORLD_SESSIONS` whenever any meshing config
   option changes (`enable_greedy_meshing`, `enable_ao`, `weld_mode`, etc.), while
   reusing the cached session when the config signature is unchanged.
3. `LiveSyncBridge.update_meshing_config` triggers `hot_reload` when
   `enable_greedy_meshing` or `unknown_block_strategy` changes.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PROJECT_DIR = Path(__file__).parent.parent.resolve()
PARENT_DIR = PROJECT_DIR.parent
for p in (str(PROJECT_DIR), str(PARENT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

try:
    import bpy
    HAS_BPY = True
except ImportError:
    bpy = None
    HAS_BPY = False

from MoziToolKit.bridge.world import clear_world_sessions, mesher as world_mesher
from MoziToolKit.bridge.sync.lifecycle import SyncLifecycleMixin


def _write_dummy_png(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00"
        b"\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
    )


class TestWorldSessionConfigInvalidation(unittest.TestCase):
    def setUp(self):
        clear_world_sessions()

    def tearDown(self):
        clear_world_sessions()

    def _run_cached_mesh(self, fake_mtk, **kwargs):
        with (
            patch.object(world_mesher, "require_libmtk", return_value=fake_mtk),
            patch.object(world_mesher, "get_cache_fingerprint", return_value="fp_const"),
            patch.object(world_mesher, "get_cache_timestamp", return_value=1234.0),
        ):
            return world_mesher.mesh_voxel_storage(
                storage=object(),
                model_db=None,
                atlas=None,
                world_session_key="test_session",
                resolve_prefs=False,
                resolve_ctm=False,
                **kwargs,
            )

    def test_config_changes_invalidate_cached_world_session(self):
        created_worlds = []

        def _make_config(**kwargs):
            ns = SimpleNamespace(**kwargs)
            ns.set_ctm_solver = lambda s: setattr(ns, "ctm_solver", s)
            ns.set_smooth_biome_blend = lambda v: setattr(ns, "smooth_biome_blend", v)
            ns.set_colormaps = lambda c: setattr(ns, "colormaps", c)
            return ns

        class _FakeWorld:
            def __init__(self, config):
                self.config = config
                self.sync_calls = 0
                self.cleared = False

            def sync_from_storage(self, _storage):
                self.sync_calls += 1
                return 0

            def rebuild_all(self, callback=None):
                return SimpleNamespace(name="mesh", profile=None)

            def get_world_mesh(self):
                return SimpleNamespace(name="cached_mesh", profile=None, vertex_count=10)

            def clear_cache(self):
                self.cleared = True

        def _from_storage(**kwargs):
            world = _FakeWorld(kwargs["config"])
            created_worlds.append((world, kwargs["config"]))
            return world

        fake_mtk = SimpleNamespace(
            MesherConfig=_make_config,
            VoxelWorld=SimpleNamespace(from_storage=_from_storage),
        )

        # 1. Initial build: creates cached world #1
        self._run_cached_mesh(fake_mtk, enable_greedy_meshing=False, enable_ao=True, weld_mode="manifold")
        self.assertEqual(len(created_worlds), 1)

        # 2. Identical options: hits cache, does NOT recreate VoxelWorld
        self._run_cached_mesh(fake_mtk, enable_greedy_meshing=False, enable_ao=True, weld_mode="manifold")
        self.assertEqual(len(created_worlds), 1)
        self.assertEqual(created_worlds[0][0].sync_calls, 1)

        # 3. Toggle enable_greedy_meshing -> invalidates cache and creates world #2
        self._run_cached_mesh(fake_mtk, enable_greedy_meshing=True, enable_ao=True, weld_mode="manifold")
        self.assertEqual(len(created_worlds), 2)
        self.assertTrue(created_worlds[1][1].enable_greedy_meshing)

        # 4. Toggle enable_ao -> invalidates cache and creates world #3
        self._run_cached_mesh(fake_mtk, enable_greedy_meshing=True, enable_ao=False, weld_mode="manifold")
        self.assertEqual(len(created_worlds), 3)
        self.assertFalse(created_worlds[2][1].enable_ao)

        # 5. Change weld_mode -> invalidates cache and creates world #4
        self._run_cached_mesh(fake_mtk, enable_greedy_meshing=True, enable_ao=False, weld_mode="per_vertex")
        self.assertEqual(len(created_worlds), 4)
        self.assertEqual(created_worlds[3][1].weld_mode, "per_vertex")


class TestLiveSyncUpdateMeshingConfig(unittest.TestCase):
    def test_update_meshing_config_detects_greedy_and_unknown_strategy(self):
        class _FakeSession:
            def __init__(self):
                self.reloads = []

            def hot_reload(self, config, model_db):
                self.reloads.append((config, model_db))

        class _DummyBridge(SyncLifecycleMixin):
            def set_region_chunks(self, _rc):
                pass

            def __init__(self):
                self._session = _FakeSession()
                self._atlas = None
                self._model_db = None
                self._biome_resolver = None
                self._colormaps = None
                self._custom_aliases = None
                self._config_params = {
                    "enable_ao": True,
                    "mesh_fluids": True,
                    "weld_mode": "manifold",
                    "origin_mode": "bottom_center", "origin_anchor": (0.0, 0.0, 0.0),
                    "enable_ctm": True,
                    "enable_animated_textures": True,
                    "smooth_biome_blend": True,
                    "enable_greedy_meshing": False,
                    "region_chunks": "4",
                    "unknown_block_strategy": "FALLBACK_CUBE",
                }

        bridge = _DummyBridge()
        fake_mtk = SimpleNamespace(MesherConfig=lambda **kw: SimpleNamespace(**kw))

        with patch("MoziToolKit.bridge.sync.lifecycle._get_sync_mod", return_value=SimpleNamespace(get_libmtk=lambda: fake_mtk, get_configured_ctm_solver=None)):
            # Unchanged -> returns False, no hot_reload
            self.assertFalse(bridge.update_meshing_config({"enable_greedy_meshing": False}))
            self.assertEqual(len(bridge._session.reloads), 0)

            # Enable greedy meshing -> triggers hot_reload
            self.assertTrue(bridge.update_meshing_config({"enable_greedy_meshing": True}))
            self.assertEqual(len(bridge._session.reloads), 1)

            # Change unknown_block_strategy -> triggers hot_reload
            self.assertTrue(
                bridge.update_meshing_config(
                    {"enable_greedy_meshing": True, "unknown_block_strategy": "SKIP"}
                )
            )
            self.assertEqual(len(bridge._session.reloads), 2)


@unittest.skipUnless(HAS_BPY, "Requires Blender bpy runtime")
class TestEnsureWorldMaterialsUpgradesLegacyMaterial(unittest.TestCase):
    def test_fast_path_upgrades_material_missing_uv_bounds_tiling(self):
        from MoziToolKit.utils.materials.builder.atlas_builder import PBR_LAYOUT_VERSION
        from MoziToolKit.utils.materials.builder.world_binding import ensure_world_materials

        mat_name = "MTK:Atlas:blocks:001"
        mesh = bpy.data.meshes.new("MTK_Test_Greedy_Upgrade_Mesh")
        obj = bpy.data.objects.new("MTK_Test_Greedy_Upgrade_Obj", mesh)
        mesh.from_pydata([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], [], [(0, 1, 2, 3)])
        mesh.update()

        legacy_mat = None
        try:
            # Simulate a pre-fix material that matches layout & fingerprint but lacks
            # the `Atlas UV Bounds Tiling` node.
            if mat_name in bpy.data.materials:
                bpy.data.materials.remove(bpy.data.materials[mat_name])
            from MoziToolKit.utils.compat import ensure_material_node_tree
            legacy_mat = bpy.data.materials.new(mat_name)
            ensure_material_node_tree(legacy_mat)
            legacy_mat["mtk_atlas_chunk_id"] = 0
            legacy_mat["mtk_pbr_layout"] = PBR_LAYOUT_VERSION
            legacy_mat["mtk_stack_fingerprint"] = "fp_upgrade_test"
            mesh.materials.append(legacy_mat)

            with tempfile.TemporaryDirectory() as tmpdir:
                atlas_dir = Path(tmpdir)
                _write_dummy_png(atlas_dir / "blocks_chunk_001.png")
                mapping = {
                    "chunks": [
                        {
                            "chunk_id": 0,
                            "category": "blocks",
                            "category_chunk_index": 1,
                            "width": 16,
                            "height": 16,
                            "is_animated": False,
                            "file_stem": "blocks_chunk_001",
                        }
                    ]
                }
                (atlas_dir / "atlas_mapping.json").write_text(json.dumps(mapping), encoding="utf-8")

                with (
                    patch("MoziToolKit.utils.materials.builder.world_binding.ensure_atlas_textures_extracted", return_value=atlas_dir),
                    patch("MoziToolKit.utils.materials.builder.world_binding.load_baked_atlas_from_cache", return_value=None),
                    patch("MoziToolKit.utils.materials.builder.world_binding.load_atlas_mapping_from_cache", return_value=mapping),
                    patch("MoziToolKit.utils.materials.builder.world_binding.get_cache_fingerprint", return_value="fp_upgrade_test"),
                ):
                    ensure_world_materials(
                        obj,
                        used_chunk_ids=[0],
                        expected_fingerprint="fp_upgrade_test",
                    )

                upgraded = mesh.materials[0]
                self.assertIsNotNone(upgraded)
                self.assertIn("Atlas UV Bounds Tiling", [n.name for n in upgraded.node_tree.nodes])
        finally:
            bpy.data.objects.remove(obj, do_unlink=True)
            bpy.data.meshes.remove(mesh, do_unlink=True)
            if mat_name in bpy.data.materials:
                bpy.data.materials.remove(bpy.data.materials[mat_name])
            for img in list(bpy.data.images):
                if "blocks_chunk_001" in img.name:
                    bpy.data.images.remove(img)


if __name__ == "__main__":
    unittest.main()
