"""
Tests for Atlas Material Builders and in-memory image streaming.
Executed inside the real headless Blender host environment.
"""

import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).parent.parent.resolve()
PARENT_DIR = PROJECT_DIR.parent
libmtk_release_path = PROJECT_DIR.parent / "libmozitoolkit" / "target" / "release"

for p in [str(libmtk_release_path), str(PROJECT_DIR), str(PARENT_DIR)]:
    if p not in sys.path:
        sys.path.insert(0, p)

import bpy

from MoziToolKit.utils.materials.builder.atlas_builder import build_atlas_chunk_material


def _write_dummy_png(path: Path):
    """Helper to write a valid PNG file."""
    img = bpy.data.images.new(path.name, width=16, height=16)
    img.filepath_raw = str(path)
    img.file_format = "PNG"
    img.save()
    bpy.data.images.remove(img)


class TestMaterialPipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import MoziToolKit.ui as ui
        import MoziToolKit.ui.panel_biome

        ui.panel_biome.register()

    def test_atlas_chunk_material_construction_in_blender(self):
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp_path = Path(tmpdir)
                albedo_file = tmp_path / "blocks_chunk_001.png"
                _write_dummy_png(albedo_file)

                mat = build_atlas_chunk_material(
                    chunk_id=0,
                    albedo_path=albedo_file,
                    category="blocks",
                    category_chunk_index=1,
                    stack_fingerprint="test_fp_456",
                )

                self.assertIsNotNone(mat)
                self.assertEqual(mat.name, "MTK:Atlas:blocks:001")
                self.assertEqual(mat["mtk_material_mode"], "ATLAS")
                self.assertEqual(mat["mtk_atlas_category"], "blocks")
                self.assertEqual(mat["mtk_atlas_chunk_id"], 0)
                self.assertEqual(mat["mtk_atlas_chunk_index"], 1)
                self.assertEqual(mat["mtk_stack_fingerprint"], "test_fp_456")
                self.assertFalse(mat["mtk_is_animated"])

                node_names = [n.name for n in mat.node_tree.nodes]
                self.assertIn("Atlas Albedo Texture", node_names)
                self.assertIn("UV Map", node_names)
                self.assertIn("MTK UV Bounds", node_names)
                self.assertIn("Atlas UV Bounds Tiling", node_names)
                self.assertIn("Principled BSDF", node_names)
                self.assertNotIn("MTK UV Rotation", node_names)
                self.assertNotIn("Atlas UV Tiling", node_names)
                self.assertNotIn("LabPBR Decoder", node_names)
                self.assertNotIn("Attr Material Props", node_names)
        finally:
            if "MTK:Atlas:blocks:001" in bpy.data.materials:
                bpy.data.materials.remove(bpy.data.materials["MTK:Atlas:blocks:001"])
            for img in list(bpy.data.images):
                if "blocks_chunk_001" in img.name or "blocks_001" in img.name:
                    bpy.data.images.remove(img)

    def test_atlas_uv_bounds_tiling_v3_allows_unit_span_in_blender(self):
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp_path = Path(tmpdir)
                albedo_file = tmp_path / "blocks_chunk_002.png"
                _write_dummy_png(albedo_file)

                mat = build_atlas_chunk_material(
                    chunk_id=1,
                    albedo_path=albedo_file,
                    category="blocks",
                    category_chunk_index=2,
                    stack_fingerprint="test_fp_uvb",
                )

                self.assertIsNotNone(mat)
                node_names = [n.name for n in mat.node_tree.nodes]
                self.assertIn("MTK UV Bounds", node_names)
                self.assertIn("Atlas UV Bounds Tiling", node_names)
                bounds_node = mat.node_tree.nodes["Atlas UV Bounds Tiling"]
                group_node_names = [n.name for n in bounds_node.node_tree.nodes]
                self.assertIn("U Size > 0", group_node_names)
                self.assertIn("V Size > 0", group_node_names)
                self.assertNotIn("U Size < 1", group_node_names)
                self.assertNotIn("V Size < 1", group_node_names)
                self.assertNotIn("MTK UV Rotation", node_names)
                self.assertNotIn("Atlas UV Tiling", node_names)
        finally:
            if "MTK:Atlas:blocks:002" in bpy.data.materials:
                bpy.data.materials.remove(bpy.data.materials["MTK:Atlas:blocks:002"])
            for img in list(bpy.data.images):
                if "blocks_chunk_002" in img.name or "blocks_002" in img.name:
                    bpy.data.images.remove(img)

    def test_atlas_chunk_material_with_overlay_in_blender(self):
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp_path = Path(tmpdir)
                albedo_file = tmp_path / "blocks_chunk_001.png"
                overlay_file = tmp_path / "blocks_chunk_001_overlay.png"
                _write_dummy_png(albedo_file)
                _write_dummy_png(overlay_file)

                mat = build_atlas_chunk_material(
                    chunk_id=0,
                    albedo_path=albedo_file,
                    overlay_path=overlay_file,
                    category="blocks",
                    category_chunk_index=1,
                    stack_fingerprint="test_fp_overlay",
                )

                self.assertIsNotNone(mat)
                self.assertEqual(mat.name, "MTK:Atlas:blocks:001")
                self.assertTrue(mat["mtk_has_overlay"])

                node_names = [n.name for n in mat.node_tree.nodes]
                self.assertIn("Atlas Albedo Texture", node_names)
                self.assertIn("Atlas Overlay Texture", node_names)
                self.assertIn("MC Biome Tint", node_names)
                self.assertIn("Attr Biome Tint Color", node_names)
                self.assertNotIn("MC Biome Colormap Decoder", node_names)
                self.assertNotIn("Colormap Grass", node_names)
                self.assertIn("Principled BSDF", node_names)
                self.assertNotIn("LabPBR Decoder", node_names)

                tint_node = mat.node_tree.nodes["MC Biome Tint"]
                self.assertTrue(tint_node.inputs["Tint Color"].is_linked)
                from_node = tint_node.inputs["Tint Color"].links[0].from_node
                self.assertEqual(from_node.name, "Attr Biome Tint Color")
        finally:
            if "MTK:Atlas:blocks:001" in bpy.data.materials:
                bpy.data.materials.remove(bpy.data.materials["MTK:Atlas:blocks:001"])
            for img in list(bpy.data.images):
                if "blocks_chunk_001" in img.name or "blocks_001" in img.name or img.name == "grass.png":
                    bpy.data.images.remove(img)

    def test_memory_image_pixel_orientation_matches_blender_convention(self):
        """
        Verify that in-memory image streaming via get_or_create_image_from_rgba
        vertically flips incoming top-to-bottom RGBA buffers to align with
        Blender's bottom-to-top img.pixels layout, matching bpy.data.images.load identically.
        """
        import struct
        import zlib
        from MoziToolKit.utils.materials.builder.image_utils import get_or_create_image_from_rgba

        def make_png(width, height, raw_rgba):
            line_bytes = width * 4
            raw_data = bytearray()
            for y in range(height):
                raw_data.append(0)
                raw_data.extend(raw_rgba[y * line_bytes : (y + 1) * line_bytes])
            compressed = zlib.compress(bytes(raw_data))

            def chunk(tag, data):
                return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

            header = b"\x89PNG\r\n\x1a\n"
            ihdr = chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            idat = chunk(b"IDAT", compressed)
            iend = chunk(b"IEND", b"")
            return header + ihdr + idat + iend

        top_row = bytes([255, 0, 0, 255, 255, 0, 0, 255])
        bot_row = bytes([0, 0, 255, 255, 0, 0, 255, 255])
        raw_rgba = top_row + bot_row

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_png = Path(tmpdir) / "test_orientation.png"
            tmp_png.write_bytes(make_png(2, 2, raw_rgba))

            file_img = bpy.data.images.load(str(tmp_png))
            file_pixels = list(file_img.pixels)

            mem_img = get_or_create_image_from_rgba("MTK_Test_Orientation_Mem", 2, 2, raw_rgba, force_reload=True)
            self.assertIsNotNone(mem_img)
            mem_pixels = list(mem_img.pixels)

            self.assertAlmostEqual(mem_pixels[0], 0.0, places=2)
            self.assertAlmostEqual(mem_pixels[1], 0.0, places=2)
            self.assertAlmostEqual(mem_pixels[2], 1.0, places=2)

            self.assertAlmostEqual(mem_pixels[8], 1.0, places=2)
            self.assertAlmostEqual(mem_pixels[9], 0.0, places=2)
            self.assertAlmostEqual(mem_pixels[10], 0.0, places=2)

            for fp, mp in zip(file_pixels, mem_pixels):
                self.assertAlmostEqual(fp, mp, places=4)

            bpy.data.images.remove(file_img)
            bpy.data.images.remove(mem_img)

    def test_f32_memory_image_pixel_orientation_matches_blender_convention(self):
        """
        Verify that direct float32 streaming via get_or_create_image_from_f32
        streams bottom-to-top pixels directly into Blender matching bpy.data.images.load.
        """
        import struct
        import zlib
        from MoziToolKit.utils.materials.builder.image_utils import get_or_create_image_from_f32

        def make_png(width, height, raw_rgba):
            line_bytes = width * 4
            raw_data = bytearray()
            for y in range(height):
                raw_data.append(0)
                raw_data.extend(raw_rgba[y * line_bytes : (y + 1) * line_bytes])
            compressed = zlib.compress(bytes(raw_data))

            def chunk(tag, data):
                return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

            header = b"\x89PNG\r\n\x1a\n"
            ihdr = chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            idat = chunk(b"IDAT", compressed)
            iend = chunk(b"IEND", b"")
            return header + ihdr + idat + iend

        top_row = bytes([255, 0, 0, 255, 255, 0, 0, 255])
        bot_row = bytes([0, 0, 255, 255, 0, 0, 255, 255])
        raw_rgba = top_row + bot_row

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_png = Path(tmpdir) / "test_orientation_f32.png"
            tmp_png.write_bytes(make_png(2, 2, raw_rgba))

            file_img = bpy.data.images.load(str(tmp_png))
            file_pixels = list(file_img.pixels)

            f32_data = struct.pack(
                "<16f",
                0.0, 0.0, 1.0, 1.0,  0.0, 0.0, 1.0, 1.0,
                1.0, 0.0, 0.0, 1.0,  1.0, 0.0, 0.0, 1.0,
            )
            f32_img = get_or_create_image_from_f32("MTK_Test_Orientation_F32", 2, 2, f32_data, force_reload=True)
            self.assertIsNotNone(f32_img)
            f32_pixels = list(f32_img.pixels)

            for fp, mp in zip(file_pixels, f32_pixels):
                self.assertAlmostEqual(fp, mp, places=4)

            bpy.data.images.remove(file_img)
            bpy.data.images.remove(f32_img)


if __name__ == "__main__":
    if "--" in sys.argv:
        argv = [sys.argv[0]] + sys.argv[sys.argv.index("--") + 1 :]
    else:
        argv = [sys.argv[0]]
    unittest.main(argv=argv)
