"""Regression tests for Fluid UV origin guards and Adaptive Pixel Split UV-span gates."""

from __future__ import annotations

import types
import unittest

import bmesh
import bpy

from MoziToolKit.operators.op_pixel_split import MOZI_OT_adaptive_pixel_split
from MoziToolKit.operators.op_uv import MOZI_OT_repair_fluid_uv
from MoziToolKit.utils.compat import ensure_material_node_tree
from MoziToolKit.utils.mesh.ownership import (
    ORIGIN_POINT_CLOUD,
    ORIGIN_SAVE,
    ORIGIN_SCENE,
    ORIGIN_SYNC_WORLD,
    ORIGIN_VOXEL,
    stamp_geometry_origin,
)


def _create_quad_object(name: str, uv_bounds=(0.0, 0.0, 1.0, 1.0), tex_size=None):
    mesh = bpy.data.meshes.new(name)
    bm = bmesh.new()
    uv_layer = bm.loops.layers.uv.verify()
    v0 = bm.verts.new((-0.5, -0.5, 0.0))
    v1 = bm.verts.new((0.5, -0.5, 0.0))
    v2 = bm.verts.new((0.5, 0.5, 0.0))
    v3 = bm.verts.new((-0.5, 0.5, 0.0))
    face = bm.faces.new([v0, v1, v2, v3])
    face.select = True
    u0, v0_uv, u1, v1_uv = uv_bounds
    for loop, uv in zip(face.loops, [(u0, v0_uv), (u1, v0_uv), (u1, v1_uv), (u0, v1_uv)]):
        loop[uv_layer].uv = uv
    bm.to_mesh(mesh)
    bm.free()

    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)

    img = None
    mat = None
    if tex_size is not None:
        w, h = tex_size
        img = bpy.data.images.new(f"{name}_Img", width=w, height=h)
        mat = bpy.data.materials.new(f"{name}_Mat")
        node_tree = ensure_material_node_tree(mat)
        nodes = node_tree.nodes
        tex_node = nodes.new("ShaderNodeTexImage")
        tex_node.image = img
        nodes.active = tex_node
        obj.data.materials.append(mat)

    return obj, mesh, mat, img


def _cleanup_obj(obj, mesh, mat=None, img=None):
    if obj is not None:
        bpy.data.objects.remove(obj, do_unlink=True)
    if mesh is not None:
        bpy.data.meshes.remove(mesh)
    if mat is not None:
        bpy.data.materials.remove(mat)
    if img is not None:
        bpy.data.images.remove(img)


class _RecordingLayout:
    def __init__(self, calls=None):
        self.calls = calls if calls is not None else []
        self.alert = False
        self.scale_y = 1.0

    def _child(self):
        return _RecordingLayout(self.calls)

    def box(self):
        child = self._child()
        self.calls.append(("box", child))
        return child

    def column(self, align=False):
        return self._child()

    def label(self, text="", icon="NONE"):
        self.calls.append(("label", text, icon))

    def prop(self, data, name, **kwargs):
        self.calls.append(("prop", name))


class TestFluidUvOriginGuard(unittest.TestCase):
    def test_mtk_generated_meshes_are_blocked(self):
        for origin in (ORIGIN_SAVE, ORIGIN_SYNC_WORLD, ORIGIN_VOXEL, ORIGIN_POINT_CLOUD, ORIGIN_SCENE):
            obj, mesh, _m, _i = _create_quad_object(f"Mtk_{origin}")
            try:
                stamp_geometry_origin(obj, origin, overwrite=True)
                self.assertFalse(MOZI_OT_repair_fluid_uv.poll(bpy.context))
                with self.assertRaises(RuntimeError):
                    bpy.ops.mozi.repair_fluid_uv(selection_scope="ALL")

                dummy_op = types.SimpleNamespace(
                    selection_scope="ALL",
                    force=False,
                    min_slope_threshold=0.005,
                    reports=[],
                    report=lambda *a: dummy_op.reports.append(a),
                )
                self.assertEqual(MOZI_OT_repair_fluid_uv.execute(dummy_op, bpy.context), {"CANCELLED"})
            finally:
                _cleanup_obj(obj, mesh)

    def test_external_mesh_allowed_and_prompts_on_invoke(self):
        obj, mesh, _m, _i = _create_quad_object("ExternalFluid")
        try:
            self.assertTrue(MOZI_OT_repair_fluid_uv.poll(bpy.context))

            dialog_calls = []
            fake_ctx = types.SimpleNamespace(
                active_object=obj,
                window_manager=types.SimpleNamespace(
                    invoke_props_dialog=lambda op, width=420: dialog_calls.append(width) or {"RUNNING_MODAL"}
                ),
            )
            fake_op = types.SimpleNamespace(
                layout=_RecordingLayout(),
                selection_scope="AUTO",
                force=False,
                min_slope_threshold=0.005,
                reports=[],
                report=lambda *a: fake_op.reports.append(a),
            )
            res = MOZI_OT_repair_fluid_uv.invoke(fake_op, fake_ctx, None)
            self.assertEqual(res, {"RUNNING_MODAL"})
            self.assertEqual(dialog_calls, [420])

            MOZI_OT_repair_fluid_uv.draw(fake_op, fake_ctx)
            boxes = [c[1] for c in fake_op.layout.calls if c[0] == "box"]
            self.assertTrue(boxes and boxes[0].alert)
        finally:
            _cleanup_obj(obj, mesh)


class TestPixelSplitUvSpanGuards(unittest.TestCase):
    def test_large_atlas_with_small_uv_tile_executes_without_prompt(self):
        """A 16x16 tile inside a 4096x4096 Atlas must bypass soft/hard limits."""
        tile = 16.0 / 4096.0
        obj, mesh, mat, img = _create_quad_object(
            "AtlasTileSplit",
            uv_bounds=(0.0, 0.0, tile, tile),
            tex_size=(4096, 4096),
        )
        try:
            res = bpy.ops.mozi.adaptive_pixel_split("INVOKE_DEFAULT", selection_scope="ALL")
            self.assertEqual(res, {"FINISHED"})
            self.assertEqual(len(mesh.polygons), 256)  # 16x16
        finally:
            _cleanup_obj(obj, mesh, mat, img)

    def test_vertical_animation_strip_clamped_to_frame_size(self):
        """A 16x512 animated texture strip must be evaluated as 16x16 per frame."""
        obj, mesh, mat, img = _create_quad_object(
            "AnimStripSplit",
            uv_bounds=(0.0, 0.0, 1.0, 1.0),
            tex_size=(16, 512),
        )
        try:
            res = bpy.ops.mozi.adaptive_pixel_split("INVOKE_DEFAULT", selection_scope="ALL")
            self.assertEqual(res, {"FINISHED"})
            self.assertEqual(len(mesh.polygons), 256)
        finally:
            _cleanup_obj(obj, mesh, mat, img)

    def test_soft_limit_requires_three_confirmations(self):
        """256x256 and 512x512 full-UV faces require confirm_step == 3 to execute."""
        for size in (256, 512):
            obj, mesh, mat, img = _create_quad_object(
                f"SoftLimit_{size}",
                uv_bounds=(0.0, 0.0, 1.0, 1.0),
                tex_size=(size, size),
            )
            try:
                # Invoke opens confirmation 1/3 and draws red alert boxes for steps 1..3
                dialog_calls = []
                fake_ctx = types.SimpleNamespace(
                    mode="OBJECT",
                    selected_objects=[obj],
                    active_object=obj,
                    window_manager=types.SimpleNamespace(
                        invoke_props_dialog=lambda op, width=440: dialog_calls.append(op.confirm_step) or {"RUNNING_MODAL"}
                    ),
                )
                fake_op = types.SimpleNamespace(
                    pixels_per_face=1.0,
                    max_subdivisions=64,
                    auto_resolution=True,
                    manual_resolution=(16, 16),
                    selection_scope="ALL",
                    weld_dist=1e-4,
                    quadify=True,
                    confirm_step=0,
                    layout=_RecordingLayout(),
                    reports=[],
                    report=lambda *a: fake_op.reports.append(a),
                    _resolve_target_objects=lambda c: [obj],
                    _check_hard_limit=lambda s: MOZI_OT_adaptive_pixel_split._check_hard_limit(fake_op, s),
                )
                res_inv = MOZI_OT_adaptive_pixel_split.invoke(fake_op, fake_ctx, None)
                self.assertEqual(res_inv, {"RUNNING_MODAL"})
                self.assertEqual(dialog_calls, [1])

                for step in (1, 2, 3):
                    fake_op.confirm_step = step
                    fake_op.layout = _RecordingLayout()
                    MOZI_OT_adaptive_pixel_split.draw(fake_op, fake_ctx)
                    boxes = [c[1] for c in fake_op.layout.calls if c[0] == "box"]
                    self.assertTrue(boxes and boxes[0].alert)

                # Direct execute with step < 3 is blocked
                for step in (0, 1, 2):
                    res = bpy.ops.mozi.adaptive_pixel_split(
                        selection_scope="ALL",
                        max_subdivisions=4,
                        confirm_step=step,
                    )
                    self.assertEqual(res, {"CANCELLED"})
                    self.assertEqual(len(mesh.polygons), 1)

                # Step 3 succeeds
                res_ok = bpy.ops.mozi.adaptive_pixel_split(
                    selection_scope="ALL",
                    max_subdivisions=4,
                    confirm_step=3,
                )
                self.assertEqual(res_ok, {"FINISHED"})
                self.assertEqual(len(mesh.polygons), 16)
            finally:
                _cleanup_obj(obj, mesh, mat, img)

    def test_hard_limit_blocks_over_512_even_with_confirm_step_3(self):
        """UV span > 512 px must be unconditionally rejected even with confirm_step=3."""
        obj, mesh, mat, img = _create_quad_object(
            "HardLimit_1024",
            uv_bounds=(0.0, 0.0, 1.0, 1.0),
            tex_size=(1024, 1024),
        )
        try:
            with self.assertRaises(RuntimeError):
                bpy.ops.mozi.adaptive_pixel_split(
                    selection_scope="ALL",
                    max_subdivisions=4,
                    confirm_step=3,
                )

            dialog_calls = []
            fake_ctx = types.SimpleNamespace(
                mode="OBJECT",
                selected_objects=[obj],
                active_object=obj,
                window_manager=types.SimpleNamespace(
                    invoke_props_dialog=lambda op, width=440: dialog_calls.append(width) or {"RUNNING_MODAL"}
                ),
            )
            fake_op = types.SimpleNamespace(
                pixels_per_face=1.0,
                max_subdivisions=4,
                auto_resolution=True,
                manual_resolution=(16, 16),
                selection_scope="ALL",
                confirm_step=0,
                reports=[],
                report=lambda *a: fake_op.reports.append(a),
                _resolve_target_objects=lambda c: [obj],
                _check_hard_limit=lambda s: MOZI_OT_adaptive_pixel_split._check_hard_limit(fake_op, s),
            )
            self.assertEqual(MOZI_OT_adaptive_pixel_split.invoke(fake_op, fake_ctx, None), {"CANCELLED"})
            self.assertEqual(dialog_calls, [])
            self.assertEqual(len(mesh.polygons), 1)
        finally:
            _cleanup_obj(obj, mesh, mat, img)


if __name__ == "__main__":
    unittest.main()
