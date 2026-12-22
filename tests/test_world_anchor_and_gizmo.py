"""
Real-Blender tests for the World Coordinate Anchor system (`mtk:anchor_world`),
3-mode creation origin resolution, interactive 3D Anchor Gizmo editing state,
and dual-mode "Apply as Center" recentering (in-place compensation & re-centering).
"""

from __future__ import annotations

import math
import unittest

import bpy
from mathutils import Euler, Matrix, Vector

from MoziToolKit.bridge.meshing_options import (
    CONTAINER_ANCHOR_PROP,
    blender_local_to_mc,
    mc_to_blender_local,
    read_container_anchor,
    resolve_bounds_bottom_center,
    resolve_origin_anchor_for_bounds,
    write_container_anchor,
)
from MoziToolKit.operators.anchor import (
    MOZI_GGT_world_anchor,
    MOZI_GT_world_anchor,
    MOZI_OT_anchor_apply,
    MOZI_OT_anchor_begin_edit,
    MOZI_OT_anchor_cancel_edit,
    MOZI_OT_anchor_snap_preset,
    apply_anchor_as_center,
    get_anchor_edit_state,
    register as register_anchor,
    snap_mc_anchor,
)
from MoziToolKit.utils.world.regions import PROP_ROLE, ROLE_MESH_GROUP


class TestWorldAnchorAndGizmo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        register_anchor()

    def setUp(self):
        self._created_objects = []
        self._created_meshes = []
        self._created_lights = []
        self._created_cameras = []

    def tearDown(self):
        state = get_anchor_edit_state(bpy.context)
        if state is not None:
            state.is_editing = False
            state.target_container = ""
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

        # Snapshot exact world-space positions of every MTK vertex, cloud point, and non-MTK child BEFORE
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

        # 1. Container root moved to the new anchor in world space
        self.assertLess((root.matrix_world.translation - expected_root_world).length, 1e-4)

        # 2. Every MTK mesh vertex & point cloud vertex stays visually stationary in world space
        for i, v in enumerate(mesh_obj.data.vertices):
            after = mesh_obj.matrix_world @ v.co
            self.assertLess((after - mesh_world_before[i]).length, 1e-4, f"Mesh vertex {i} drifted")
        for i, v in enumerate(cloud_obj.data.vertices):
            after = cloud_obj.matrix_world @ v.co
            self.assertLess((after - cloud_world_before[i]).length, 1e-4, f"Cloud point {i} drifted")

        # 3. Non-MTK children stay bit-exact in world space AND keep their local matrix_basis (keyframes)
        for col_a, col_b in zip(light_obj.matrix_world, light_world_before):
            self.assertLess((Vector(col_a) - Vector(col_b)).length, 1e-4)
        for col_a, col_b in zip(light_obj.matrix_basis, light_basis_before):
            self.assertLess((Vector(col_a) - Vector(col_b)).length, 1e-5)
        for col_a, col_b in zip(cam_obj.matrix_world, cam_world_before):
            self.assertLess((Vector(col_a) - Vector(col_b)).length, 1e-4)
        for col_a, col_b in zip(cam_obj.matrix_basis, cam_basis_before):
            self.assertLess((Vector(col_a) - Vector(col_b)).length, 1e-5)

        # 4. mtk:anchor_world persisted across root, mesh, and cloud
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

        # Root world matrix stays completely unchanged
        for col_a, col_b in zip(root.matrix_world, root_world_before):
            self.assertLess((Vector(col_a) - Vector(col_b)).length, 1e-5)

        # Mesh vertices shifted by -delta_local so new anchor is now local (0, 0, 0)
        expected_v0 = v0_local_before - Vector((3.0, 1.0, 2.0))
        self.assertLess((mesh_obj.data.vertices[0].co - expected_v0).length, 1e-5)
        self.assertEqual(read_container_anchor(root), new_anchor)

    def test_gizmo_edit_workflow_and_presets_operators(self):
        root, _mesh_obj, _cloud_obj, _light_obj, _cam_obj = self._build_test_container(initial_anchor=(10.0, 64.0, 20.0))
        bpy.context.view_layer.objects.active = root

        # GizmoGroup & Gizmo registered cleanly
        self.assertTrue(getattr(MOZI_GT_world_anchor, "bl_rna", None) is not None)
        self.assertTrue(getattr(MOZI_GGT_world_anchor, "bl_rna", None) is not None)

        # Begin Edit
        ret = bpy.ops.mozi.anchor_begin_edit(target_container=root.name)
        self.assertEqual(ret, {"FINISHED"})
        state = get_anchor_edit_state(bpy.context)
        self.assertTrue(state.is_editing)
        self.assertEqual(state.target_container, root.name)
        self.assertEqual(tuple(round(v, 3) for v in state.preview_anchor_mc), (10.0, 64.0, 20.0))
        self.assertTrue(MOZI_GGT_world_anchor.poll(bpy.context))

        # Snap presets
        bpy.ops.mozi.anchor_snap_preset(preset="WORLD_ORIGIN")
        self.assertEqual(tuple(state.preview_anchor_mc), (0.0, 0.0, 0.0))

        bpy.ops.mozi.anchor_snap_preset(preset="BOTTOM_CENTER")
        self.assertEqual(tuple(round(v, 3) for v in state.preview_anchor_mc), (10.0, 64.0, 20.0))

        # Apply edited preview via operator
        state.preview_anchor_mc = (12.0, 64.0, 22.0)
        state.compensate_in_place = True
        ret_apply = bpy.ops.mozi.anchor_apply(target_container=root.name)
        self.assertEqual(ret_apply, {"FINISHED"})
        self.assertFalse(state.is_editing)
        self.assertEqual(read_container_anchor(root), (12.0, 64.0, 22.0))
        self.assertFalse(MOZI_GGT_world_anchor.poll(bpy.context))

        # Begin + Cancel leaves container anchor untouched
        bpy.ops.mozi.anchor_begin_edit(target_container=root.name)
        state.preview_anchor_mc = (999.0, 0.0, -999.0)
        bpy.ops.mozi.anchor_cancel_edit()
        self.assertFalse(state.is_editing)
        self.assertEqual(read_container_anchor(root), (12.0, 64.0, 22.0))
