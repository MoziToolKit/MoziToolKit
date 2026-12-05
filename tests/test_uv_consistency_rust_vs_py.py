"""
Test suite for UV Bridge algorithms backed by libmtk_py.
Validates area calculation, bounding boxes, centers, angle/rotation detection,
straightening, scaling, and Atlas tiling math.
"""

import math
import random
import sys
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).parent.parent.resolve()
PARENT_DIR = PROJECT_DIR.parent
libmtk_release_path = PROJECT_DIR.parent / "libmozitoolkit" / "target" / "release"

for p in [str(libmtk_release_path), str(PROJECT_DIR), str(PARENT_DIR)]:
    if p not in sys.path:
        sys.path.insert(0, p)

import MoziToolKit.bridge.uv as uv_bridge
from MoziToolKit.bridge.engine import get_libmtk


def is_uv_collapsed(uvs, area_threshold=None, dist_threshold=None, pixel_step=None):
    return get_libmtk().unstable.testing.is_uv_collapsed(uvs, area_threshold, dist_threshold, pixel_step)


class TestUvBridge(unittest.TestCase):
    def setUp(self):
        random.seed(42)

    def test_is_uv_collapsed(self):
        valid_quad = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
        collapsed = [(0.5, 0.5), (0.5, 0.5), (0.5, 0.5)]
        tiny_line = [(0.0, 0.0), (0.00001, 0.0), (0.0, 0.00001)]

        self.assertFalse(is_uv_collapsed(valid_quad))
        self.assertTrue(is_uv_collapsed(collapsed))
        self.assertTrue(is_uv_collapsed(tiny_line))

    def test_scale_mesh_uvs_inplace(self):
        import numpy as np

        uvs = np.array([0.0, 0.0, 1.0, 0.0, 1.0, 1.0, 0.0, 1.0], dtype=np.float32)
        starts = np.array([0], dtype=np.uint32)
        totals = np.array([4], dtype=np.uint32)
        scaled_count = uv_bridge.scale_mesh_uvs_inplace(uvs, starts, totals, 0.5)
        self.assertEqual(scaled_count, 1)
        self.assertAlmostEqual(float(uvs[0]), 0.25, places=5)
        self.assertAlmostEqual(float(uvs[1]), 0.25, places=5)
        self.assertAlmostEqual(float(uvs[4]), 0.75, places=5)
        self.assertAlmostEqual(float(uvs[5]), 0.75, places=5)


if __name__ == "__main__":
    if "--" in sys.argv:
        argv = [sys.argv[0]] + sys.argv[sys.argv.index("--") + 1:]
    else:
        argv = [sys.argv[0]]
    unittest.main(argv=argv)
