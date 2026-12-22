"""
Real-Blender tests for the World Coordinate Anchor system (`mtk:anchor_world`),
3-mode creation origin resolution, temporary Helper Empty workflow (transform locks,
hierarchy/panel inheritance, bidirectional sync, lossless Blender Snap backup/restore,
Keep User Snap toggle, orphan/save_pre safety cleanup), and dual-mode "Apply as Center".
"""

from __future__ import annotations

import unittest

import bpy
from mathutils import Euler, Vector

from MoziToolKit.bridge.meshing_options import (
    blender_local_to_mc,
    mc_to_blender_local,
    read_container_anchor,
    resolve_bounds_bottom_center,
    resolve_origin_anchor_for_bounds,
    write_container_anchor,
)
from MoziToolKit.operators.anchor import (
    MOZI_OT_anchor_apply,
    MOZI_OT_anchor_begin_edit,
    MOZI_OT_anchor_cancel_edit,
    MOZI_OT_anchor_snap_preset,
    apply_anchor_as_center,
    cleanup_anchor_edit,
    collect_mtk_and_external_children,
    get_anchor_edit_state,
    get_anchor_helper,
    is_overlay_registered,
    register as register_anchor,
    remove_all_anchor_helpers,
    snap_mc_anchor,
    sync_preview_from_helper,
)
from MoziToolKit.operators.anchor.helper import _on_depsgraph_update, _on_save_pre
from MoziToolKit.ui.panel_meshing import (
    MOZI_PT_container_meshing_options_data,
    MOZI_PT_object_meshing_options,
    MOZI_PT_view3d_meshing_options,
    register as register_meshing_panels,
)
from MoziToolKit.utils.world.hierarchy import is_mtk_container, resolve_hierarchy
from MoziToolKit.utils.world.regions import PROP_ROLE, ROLE_MESH_GROUP, is_anchor_helper


class TestWorldAnchorAndGizmo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        register_anchor()
        register_meshing_panels()

    def setUp(self):
        self._created_objects = []
        self._created_meshes = []
        self._created_lights = []
        self._created_cameras = []
        ts = bpy.context.scene.tool_settings
        self._orig_snap = (
            bool(ts.use_snap),
            set(ts.snap_elements),
            str(ts.snap_target),
            bool(ts.use_snap_translate),
            bool(ts.use_snap_grid_absolute),
        )

    def tearDown(self):
        cleanup_anchor_edit(context=bpy.context, restore_selection=False)
        remove_all_anchor_helpers()
        state = get_anchor_edit_state(bpy.context)
        if state is not None:
            state.keep_user_snap = False
            state.snap_step = "1.0"
            state.show_overlay = True
            state.compensate_in_place = True

        ts = bpy.context.scene.tool_settings
        ts.use_snap, ts.snap_elements, ts.snap_target, ts.use_snap_translate, ts.use_snap_grid_absolute = (
            self._orig_snap
        )

        for obj in reversed(self._created_objects):
            if obj and obj.name in bpy.data.objects:
                bpy.data.objects.remove(obj, do_unlink=True)
        for m in reversed(self._created_meshes):
            if m and m.name in bpy.data.meshes:
                bpy.data.meshes.remove(m, do_unlink=True)
        for l in reversed(self._created_lights):
            if l and l.name in bpy.data.lights:
                bpy.data.lights.remove(l, do_unlink=True)
        for c in reversed(self._created_cameras):
            if c and c.name in bpy.data.cameras:
                bpy.data.cameras.remove(c, do_unlink=True)

    def _link(self, obj):
        bpy.context.collection.objects.link(obj)
        self._created_objects.append(obj)
        return obj

    def _build_test_container(self, initial_anchor=(10.0, 64.0, 20.0)):
        """Creates a realistic MTK container with Region mesh, companion cloud, and non-MTK children."""
        root = self._link(bpy.data.objects.new("Save_AnchorTest_overworld", None))
        root["mtk:is_container"] = True
        root["mtk:container_type"] = "SAVE"
        root["mtk:container_id"] = "anchor-test-uuid"
        root["mtk_bounds"] = [0, 64, 0, 20, 16, 40]
        write_container_anchor([root], initial_anchor)

        # Apply non-trivial world transform (location + rotation + non-uniform scale)
        root.location = Vector((5.0, -3.0, 2.0))
        root.rotation_euler = Euler((0.15, -0.25, 0.7), "XYZ")
        root.scale = Vector((1.5, 1.5, 2.0))

        # MTK sub-container + region mesh
        mesh_grp = self._link(bpy.data.objects.new("Save_AnchorTest_overworld_Meshes", None))
        mesh_grp.parent = root
        mesh_grp[PROP_ROLE] = ROLE_MESH_GROUP

        b_mesh = bpy.data.meshes.new("AnchorTest_R_0_0_Data")
        self._created_meshes.append(b_mesh)
        b_mesh.from_pydata([(0.0, 0.0, 0.0), (2.0, -4.0, 3.0), (2.0, 0.0, 3.0)], [], [(0, 1, 2)])
        b_mesh.update()
        mesh_obj = self._link(bpy.data.objects.new("Save_AnchorTest_overworld_R_0_0", b_mesh))
        mesh_obj.parent = mesh_grp
        mesh_obj["mtk:is_save_mesh"] = True
        write_container_anchor([mesh_obj], initial_anchor)

        # Companion point cloud directly under root
        c_mesh = bpy.data.meshes.new("AnchorTest_Cloud_Data")
        self._created_meshes.append(c_mesh)
        c_mesh.from_pydata([(0.5, -0.5, 0.5), (1.5, -2.5, 1.5)], [], [])
        c_mesh.update()
        cloud_obj = self._link(bpy.data.objects.new("Save_AnchorTest_overworld_VoxelCloud", c_mesh))
        cloud_obj.parent = root
        cloud_obj["mtk:is_voxel_cloud"] = True
        write_container_anchor([cloud_obj], initial_anchor)

        # Non-MTK user children attached to root (Light + Camera)
        light_data = bpy.data.lights.new("UserKeyLight", type="POINT")
        self._created_lights.append(light_data)
        light_obj = self._link(bpy.data.objects.new("UserKeyLight", light_data))
        light_obj.parent = root
        light_obj.location = Vector((4.0, 2.0, 6.0))
        light_obj.rotation_euler = Euler((0.2, 0.1, -0.3), "XYZ")

        cam_data = bpy.data.cameras.new("UserCam")
        self._created_cameras.append(cam_data)
        cam_obj = self._link(bpy.data.objects.new("UserCam", cam_data))
        cam_obj.parent = root
        cam_obj.location = Vector((-8.0, -10.0, 5.0))

        bpy.context.view_layer.update()
        return root, mesh_obj, cloud_obj, light_obj, cam_obj

    def test_origin_mode_resolution_and_ssot_transforms(self):
        bounds = (0, 64, 0, 20, 16, 40)
        self.assertEqual(resolve_bounds_bottom_center(bounds), (10.0, 64.0, 20.0))
        self.assertEqual(
            resolve_origin_anchor_for_bounds("bottom_center", (99, 99, 99), bounds=bounds),
            (10.0, 64.0, 20.0),
        )
        self.assertEqual(
            resolve_origin_anchor_for_bounds("manual", (12.5, 70.0, -4.5), bounds=bounds),
            (12.5, 70.0, -4.5),
        )
        self.assertEqual(
            resolve_origin_anchor_for_bounds("world_origin", (12.5, 70.0, -4.5), bounds=bounds),
            (0.0, 0.0, 0.0),
        )
        # Locked existing anchor always wins over mode/bounds to prevent drift
        self.assertEqual(
            resolve_origin_anchor_for_bounds(
                "bottom_center", (0, 0, 0), bounds=(100, 0, 100, 50, 50, 50), existing_anchor=(10.0, 64.0, 20.0)
            ),
            (10.0, 64.0, 20.0),
        )

        # Forward + inverse Rust SSOT transform round-trip
        anchor = (100.5, 64.0, -20.0)
        mc_pt = (105.5, 70.0, -16.0)
        local = mc_to_blender_local(mc_pt, anchor)
        self.assertAlmostEqual(local[0], 5.0, places=5)
        self.assertAlmostEqual(local[1], -4.0, places=5)
        self.assertAlmostEqual(local[2], 6.0, places=5)
        roundtrip = blender_local_to_mc(local, anchor)
        for a, b in zip(roundtrip, mc_pt):
            self.assertAlmostEqual(a, b, places=5)

    def test_snap_mc_anchor_increments(self):
        self.assertEqual(snap_mc_anchor((10.3, 64.7, -2.6), 1.0), (10.0, 65.0, -3.0))
        self.assertEqual(snap_mc_anchor((10.3, 64.7, -2.6), 0.5), (10.5, 64.5, -2.5))
        self.assertEqual(snap_mc_anchor((10.3, 64.7, -2.6), 0.0), (10.3, 64.7, -2.6))

    def test_apply_anchor_compensate_in_place_preserves_world_positions_and_children(self):
        root, mesh_obj, cloud_obj, light_obj, cam_obj = self._build_test_container(initial_anchor=(10.0, 64.0, 20.0))

        mesh_world_before = [mesh_obj.matrix_world @ v.co.copy() for v in mesh_obj.data.vertices]
        cloud_world_before = [cloud_obj.matrix_world @ v.co.copy() for v in cloud_obj.data.vertices]
        light_world_before = light_obj.matrix_world.copy()
        light_basis_before = light_obj.matrix_basis.copy()
        cam_world_before = cam_obj.matrix_world.copy()
        cam_basis_before = cam_obj.matrix_basis.copy()

        new_anchor = (14.0, 67.0, 18.0)  # MC delta = (+4, +3, -2) -> Blender local delta = (+4, +2, +3)
        expected_root_world = root.matrix_world @ Vector((4.0, 2.0, 3.0))

        report = apply_anchor_as_center(root, new_anchor, compensate_in_place=True, context=bpy.context)
        self.assertTrue(report["changed"])
        self.assertEqual(report["shifted_meshes"], 1)
        self.assertEqual(report["shifted_clouds"], 1)
        self.assertEqual(report["compensated_children"], 2)

        self.assertLess((root.matrix_world.translation - expected_root_world).length, 1e-4)

        for i, v in enumerate(mesh_obj.data.vertices):
            after = mesh_obj.matrix_world @ v.co
            self.assertLess((after - mesh_world_before[i]).length, 1e-4, f"Mesh vertex {i} drifted")
        for i, v in enumerate(cloud_obj.data.vertices):
            after = cloud_obj.matrix_world @ v.co
            self.assertLess((after - cloud_world_before[i]).length, 1e-4, f"Cloud point {i} drifted")

        for col_a, col_b in zip(light_obj.matrix_world, light_world_before):
            self.assertLess((Vector(col_a) - Vector(col_b)).length, 1e-4)
        for col_a, col_b in zip(light_obj.matrix_basis, light_basis_before):
            self.assertLess((Vector(col_a) - Vector(col_b)).length, 1e-5)
        for col_a, col_b in zip(cam_obj.matrix_world, cam_world_before):
            self.assertLess((Vector(col_a) - Vector(col_b)).length, 1e-4)
        for col_a, col_b in zip(cam_obj.matrix_basis, cam_basis_before):
            self.assertLess((Vector(col_a) - Vector(col_b)).length, 1e-5)

        self.assertEqual(read_container_anchor(root), new_anchor)
        self.assertEqual(read_container_anchor(mesh_obj), new_anchor)
        self.assertEqual(read_container_anchor(cloud_obj), new_anchor)

    def test_apply_anchor_recenter_without_compensation_keeps_root_stationary(self):
        root, mesh_obj, cloud_obj, _light_obj, _cam_obj = self._build_test_container(initial_anchor=(10.0, 64.0, 20.0))
        root_world_before = root.matrix_world.copy()
        v0_local_before = mesh_obj.data.vertices[0].co.copy()

        new_anchor = (13.0, 66.0, 19.0)  # MC delta = (+3, +2, -1) -> local delta = (+3, +1, +2)
        report = apply_anchor_as_center(root, new_anchor, compensate_in_place=False, context=bpy.context)
        self.assertTrue(report["changed"])
        self.assertEqual(report["compensated_children"], 0)

        for col_a, col_b in zip(root.matrix_world, root_world_before):
            self.assertLess((Vector(col_a) - Vector(col_b)).length, 1e-5)

        expected_v0 = v0_local_before - Vector((3.0, 1.0, 2.0))
        self.assertLess((mesh_obj.data.vertices[0].co - expected_v0).length, 1e-5)
        self.assertEqual(read_container_anchor(root), new_anchor)

    def test_helper_empty_lifecycle_hierarchy_and_bidirectional_sync(self):
        root, _mesh_obj, _cloud_obj, _light_obj, _cam_obj = self._build_test_container(initial_anchor=(10.0, 64.0, 20.0))
        bpy.context.view_layer.objects.active = root
        self.assertTrue(is_overlay_registered())

        # Begin Edit spawns & selects the temporary Helper Empty
        ret = bpy.ops.mozi.anchor_begin_edit(target_container=root.name)
        self.assertEqual(ret, {"FINISHED"})
        state = get_anchor_edit_state(bpy.context)
        self.assertTrue(state.is_editing)
        self.assertEqual(state.target_container, root.name)
        self.assertEqual(tuple(round(v, 3) for v in state.preview_anchor_mc), (10.0, 64.0, 20.0))

        helper = get_anchor_helper(bpy.context)
        self.assertIsNotNone(helper)
        self.assertEqual(helper.type, "EMPTY")
        self.assertEqual(helper.empty_display_type, "SPHERE")
        self.assertTrue(helper.show_in_front)
        self.assertTrue(helper.hide_render)
        self.assertEqual(tuple(helper.lock_rotation), (True, True, True))
        self.assertEqual(tuple(helper.lock_scale), (True, True, True))
        self.assertIs(helper.parent, root)
        self.assertTrue(is_anchor_helper(helper))
        self.assertFalse(is_mtk_container(helper))
        self.assertIs(bpy.context.view_layer.objects.active, helper)

        # Hierarchy inheritance: selecting Helper Empty keeps Sidebar & Properties panels visible
        hctx = resolve_hierarchy(bpy.context)
        self.assertTrue(hctx.is_mtk)
        self.assertTrue(hctx.is_anchor_helper)
        self.assertFalse(hctx.is_container)
        self.assertIs(hctx.root, root)
        self.assertTrue(MOZI_PT_view3d_meshing_options.poll(bpy.context))
        self.assertTrue(MOZI_PT_object_meshing_options.poll(bpy.context))
        self.assertTrue(MOZI_PT_container_meshing_options_data.poll(bpy.context))

        # Helper Empty is excluded from non-MTK external user children
        _, _, non_mtk = collect_mtk_and_external_children(root)
        self.assertNotIn(helper, non_mtk)
        self.assertEqual(len(non_mtk), 2)

        # Panel / Preset -> Helper Empty sync
        bpy.ops.mozi.anchor_snap_preset(preset="WORLD_ORIGIN")
        self.assertEqual(tuple(state.preview_anchor_mc), (0.0, 0.0, 0.0))
        expected_wo_local = Vector(mc_to_blender_local((0.0, 0.0, 0.0), (10.0, 64.0, 20.0)))
        self.assertLess((helper.location - expected_wo_local).length, 1e-4)

        bpy.ops.mozi.anchor_snap_preset(preset="BOTTOM_CENTER")
        self.assertEqual(tuple(round(v, 3) for v in state.preview_anchor_mc), (10.0, 64.0, 20.0))
        self.assertLess(helper.location.length, 1e-4)

        # Helper Empty -> Panel sync (simulating user pressing G and moving Empty)
        # Local (+2.3, -1.7, +0.4) -> MC (12.3, 64.4, 21.7) -> snapped at 1.0m to (12.0, 64.0, 22.0)
        state.snap_step = "1.0"
        state.keep_user_snap = False
        helper.location = Vector((2.3, -1.7, 0.4))
        sync_preview_from_helper(bpy.context.scene)
        self.assertEqual(tuple(state.preview_anchor_mc), (12.0, 64.0, 22.0))

        # Apply commits anchor, deletes Helper Empty, and restores selection back to root
        helper_name = helper.name
        state.compensate_in_place = True
        ret_apply = bpy.ops.mozi.anchor_apply(target_container=root.name)
        self.assertEqual(ret_apply, {"FINISHED"})
        self.assertFalse(state.is_editing)
        self.assertNotIn(helper_name, bpy.data.objects)
        self.assertIs(bpy.context.view_layer.objects.active, root)
        self.assertEqual(read_container_anchor(root), (12.0, 64.0, 22.0))

        # Begin + Cancel deletes Helper Empty and leaves container anchor untouched
        bpy.ops.mozi.anchor_begin_edit(target_container=root.name)
        helper2 = get_anchor_helper(bpy.context)
        self.assertIsNotNone(helper2)
        helper2_name = helper2.name
        helper2.location = Vector((50.0, 50.0, 50.0))
        bpy.ops.mozi.anchor_cancel_edit()
        self.assertFalse(state.is_editing)
        self.assertNotIn(helper2_name, bpy.data.objects)
        self.assertIs(bpy.context.view_layer.objects.active, root)
        self.assertEqual(read_container_anchor(root), (12.0, 64.0, 22.0))

    def test_lossless_snap_backup_restore_and_keep_user_snap_option(self):
        root, *_ = self._build_test_container(initial_anchor=(10.0, 64.0, 20.0))
        bpy.context.view_layer.objects.active = root

        # Configure distinctive custom user snap settings before editing
        ts = bpy.context.scene.tool_settings
        ts.use_snap = True
        ts.snap_elements = {"VERTEX", "FACE"}
        ts.snap_target = "MEDIAN"
        ts.use_snap_translate = False

        state = get_anchor_edit_state(bpy.context)
        state.keep_user_snap = False
        state.snap_step = "1.0"

        # Entering edit mode snapshots user snap & switches to Grid snap
        bpy.ops.mozi.anchor_begin_edit(target_container=root.name)
        self.assertTrue(state.has_saved_snap)
        self.assertTrue(ts.use_snap)
        self.assertTrue(ts.use_snap_translate)
        self.assertIn(next(iter(ts.snap_elements)), {"GRID", "INCREMENT"})

        # Toggling Keep User Snap ON mid-edit restores user snap immediately & preserves floats
        state.keep_user_snap = True
        self.assertFalse(state.has_saved_snap)
        self.assertEqual(set(ts.snap_elements), {"VERTEX", "FACE"})
        self.assertEqual(ts.snap_target, "MEDIAN")
        self.assertFalse(ts.use_snap_translate)

        helper = get_anchor_helper(bpy.context)
        helper.location = Vector((1.25, -0.75, 0.375))
        sync_preview_from_helper(bpy.context.scene)
        self.assertAlmostEqual(state.preview_anchor_mc[0], 11.25, places=4)
        self.assertAlmostEqual(state.preview_anchor_mc[1], 64.375, places=4)
        self.assertAlmostEqual(state.preview_anchor_mc[2], 20.75, places=4)

        # Toggling Keep User Snap OFF re-backups and overrides snap again; Cancel restores losslessly
        state.keep_user_snap = False
        self.assertTrue(state.has_saved_snap)
        self.assertTrue(ts.use_snap_translate)

        bpy.ops.mozi.anchor_cancel_edit()
        self.assertFalse(state.has_saved_snap)
        self.assertTrue(ts.use_snap)
        self.assertEqual(set(ts.snap_elements), {"VERTEX", "FACE"})
        self.assertEqual(ts.snap_target, "MEDIAN")
        self.assertFalse(ts.use_snap_translate)

    def test_manual_helper_deletion_and_save_pre_safety_cleanup(self):
        root, *_ = self._build_test_container(initial_anchor=(10.0, 64.0, 20.0))
        bpy.context.view_layer.objects.active = root

        ts = bpy.context.scene.tool_settings
        ts.use_snap = False
        ts.snap_elements = {"EDGE"}

        state = get_anchor_edit_state(bpy.context)
        state.keep_user_snap = False

        # 1. Manual deletion of the helper Empty auto-exits edit mode & restores user snap
        bpy.ops.mozi.anchor_begin_edit(target_container=root.name)
        helper = get_anchor_helper(bpy.context)
        self.assertIsNotNone(helper)
        self.assertTrue(ts.use_snap)
        bpy.data.objects.remove(helper, do_unlink=True)

        _on_depsgraph_update(bpy.context.scene)
        self.assertFalse(state.is_editing)
        self.assertFalse(ts.use_snap)
        self.assertEqual(set(ts.snap_elements), {"EDGE"})

        # 2. save_pre cleans up active helper Empty & restores user snap before saving .blend
        bpy.ops.mozi.anchor_begin_edit(target_container=root.name)
        helper2 = get_anchor_helper(bpy.context)
        self.assertIsNotNone(helper2)
        helper2_name = helper2.name
        self.assertTrue(ts.use_snap)

        _on_save_pre()
        self.assertFalse(state.is_editing)
        self.assertNotIn(helper2_name, bpy.data.objects)
        self.assertFalse(ts.use_snap)
        self.assertEqual(set(ts.snap_elements), {"EDGE"})

    def test_bottom_center_preset_resolves_across_sync_zeroed_and_mesh_fallback_containers(self):
        # 1. Live Sync container using `mtk_sync_bounds` only
        sync_root = self._link(bpy.data.objects.new("Sync_BoundsTest", None))
        sync_root["mtk:is_container"] = True
        sync_root["mtk:container_type"] = "SYNC"
        sync_root["mtk_sync_bounds"] = [-10, 50, 20, 20, 30, 40]
        write_container_anchor([sync_root], (0.0, 0.0, 0.0))

        bpy.context.view_layer.objects.active = sync_root
        bpy.ops.mozi.anchor_begin_edit(target_container=sync_root.name)
        ret = bpy.ops.mozi.anchor_snap_preset(preset="BOTTOM_CENTER")
        self.assertEqual(ret, {"FINISHED"})
        state = get_anchor_edit_state(bpy.context)
        self.assertEqual(tuple(round(v, 3) for v in state.preview_anchor_mc), (0.0, 50.0, 40.0))
        bpy.ops.mozi.anchor_cancel_edit()

        # 2. Save container with zeroed `mtk_bounds=[0,0,0,0,0,0]` falls through cleanly to `mtk_min_coord`/`mtk_max_coord`
        save_root = self._link(bpy.data.objects.new("Save_ZeroBoundsFallback", None))
        save_root["mtk:is_container"] = True
        save_root["mtk:container_type"] = "SAVE"
        save_root["mtk_bounds"] = [0, 0, 0, 0, 0, 0]
        save_root["mtk_min_coord"] = [10, 60, -20]
        save_root["mtk_max_coord"] = [29, 80, -1]
        write_container_anchor([save_root], (0.0, 0.0, 0.0))

        bpy.context.view_layer.objects.active = save_root
        bpy.ops.mozi.anchor_begin_edit(target_container=save_root.name)
        ret2 = bpy.ops.mozi.anchor_snap_preset(preset="BOTTOM_CENTER")
        self.assertEqual(ret2, {"FINISHED"})
        self.assertEqual(tuple(round(v, 3) for v in state.preview_anchor_mc), (20.0, 60.0, -10.0))
        bpy.ops.mozi.anchor_cancel_edit()

        # 3. Container with NO bounds metadata falls back to geometric child mesh AABB bottom-center
        bare_root = self._link(bpy.data.objects.new("Bare_MeshFallback", None))
        bare_root["mtk:is_container"] = True
        bare_root["mtk:container_type"] = "SCENE"
        write_container_anchor([bare_root], (100.0, 64.0, 200.0))
        b_mesh = bpy.data.meshes.new("Bare_Mesh_Data")
        self._created_meshes.append(b_mesh)
        # Local Blender box X in [0..4], Y in [-6..0], Z in [2..10] -> local bottom-center (2, -3, 2)
        # -> MC (100 + 2, 64 + 2, 200 - (-3)) = (102, 66, 203)
        b_mesh.from_pydata([(0.0, -6.0, 2.0), (4.0, 0.0, 10.0)], [], [])
        b_mesh.update()
        mesh_obj = self._link(bpy.data.objects.new("Bare_Mesh_Child", b_mesh))
        mesh_obj.parent = bare_root
        mesh_obj["mtk:is_scene_mesh"] = True
        bpy.context.view_layer.update()

        bpy.context.view_layer.objects.active = bare_root
        bpy.ops.mozi.anchor_begin_edit(target_container=bare_root.name)
        ret3 = bpy.ops.mozi.anchor_snap_preset(preset="BOTTOM_CENTER")
        self.assertEqual(ret3, {"FINISHED"})
        self.assertEqual(tuple(round(v, 3) for v in state.preview_anchor_mc), (102.0, 66.0, 203.0))
        bpy.ops.mozi.anchor_cancel_edit()
