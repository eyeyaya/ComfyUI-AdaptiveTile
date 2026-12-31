"""tile_geometry.py（2.0 几何契约）单元测试，纯 Python 不依赖 torch / ComfyUI。"""
import importlib.util
import os
import unittest
from unittest import mock


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_module():
    path = os.path.join(ROOT, "tile_geometry.py")
    spec = importlib.util.spec_from_file_location("tile_geometry_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tg = _load_module()


def _grid_coords(xs, ys, tile_w, tile_h):
    coords = []
    for y in ys:
        for x in xs:
            coords.append((x, y, x + tile_w, y + tile_h))
    return coords


def _sample_info():
    """2048x2048 / 740x740 / overlap 85 的 3x3 真实网格（实际重叠 85 与 87 不等）。"""
    xs = [0, 655, 1308]
    ys = [0, 655, 1308]
    return tg.build_tile_info(
        2048, 2048, 740, 740, 85, _grid_coords(xs, ys, 740, 740)
    )


def _tile100_info(source_w, source_h, xs, ys, overlap):
    return tg.build_tile_info(
        source_w, source_h, 100, 100, overlap,
        _grid_coords(xs, ys, 100, 100),
    )


class TestMapCoord(unittest.TestCase):
    def test_half_up_rounding(self):
        # 2.5 -> 3（half-up；Python round(2.5) 会得到 2）
        self.assertEqual(tg.map_coord(5, 0.5), 3)
        self.assertEqual(tg.map_coord(1, 0.5), 1)
        self.assertEqual(tg.map_coord(0, 0.5), 0)
        self.assertEqual(tg.map_coord(3, 2.0), 6)
        self.assertEqual(tg.map_coord(100, 0.0049), 0)

    def test_no_bankers_rounding(self):
        for value, scale, expected in [
            (1, 0.5, 1),    # 0.5 -> 1
            (5, 0.5, 3),    # 2.5 -> 3
            (9, 0.5, 5),    # 4.5 -> 5（Python round 的 ties-to-even 会得到 4）
            (3, 0.5, 2),    # 1.5 -> 2
        ]:
            self.assertEqual(tg.map_coord(value, scale), expected)

    def test_invalid_arguments(self):
        with self.assertRaises(ValueError):
            tg.map_coord(-1, 2.0)
        with self.assertRaises(ValueError):
            tg.map_coord(True, 2.0)
        with self.assertRaises(ValueError):
            tg.map_coord(10, 0)
        with self.assertRaises(ValueError):
            tg.map_coord(10, -1.0)
        with self.assertRaises(ValueError):
            tg.map_coord(10, float("nan"))
        with self.assertRaises(ValueError):
            tg.map_coord(10, float("inf"))
        with self.assertRaises(ValueError):
            tg.map_coord(10, True)

    def test_map_rect(self):
        self.assertEqual(tg.map_rect((0, 655, 740, 1395), 2.0), (0, 1310, 1480, 2790))
        with self.assertRaises(ValueError):
            tg.map_rect((0, 0, 10), 2.0)


class TestResolveUniformScale(unittest.TestCase):
    def test_exact_integer_scales(self):
        self.assertAlmostEqual(tg.resolve_uniform_scale(740, 740, 1480, 1480), 2.0)
        self.assertAlmostEqual(tg.resolve_uniform_scale(740, 740, 2960, 2960), 4.0)
        self.assertAlmostEqual(tg.resolve_uniform_scale(100, 50, 150, 75), 1.5)
        self.assertAlmostEqual(tg.resolve_uniform_scale(100, 100, 100, 100), 1.0)

    def test_non_integer_scale(self):
        scale = tg.resolve_uniform_scale(740, 500, 1110, 750)
        self.assertAlmostEqual(scale, 1.5)

    def test_rounding_tolerance_1px_and_2px(self):
        # 100x100 tile -> 202x200：LS S=2.01，期望 201x201，误差 +1 / -1
        s1 = tg.resolve_uniform_scale(100, 100, 202, 200)
        self.assertAlmostEqual(s1, 2.01)
        # 100x100 -> 204x200：LS S=2.02，期望 202x202，误差 +2 / -2
        s2 = tg.resolve_uniform_scale(100, 100, 204, 200)
        self.assertAlmostEqual(s2, 2.02)

    def test_zero_tolerance_rejects_any_rounding_error(self):
        with self.assertRaisesRegex(ValueError, "allowed tolerance"):
            tg.resolve_uniform_scale(100, 100, 202, 200, tolerance_px=0)

    def test_mismatch_reports_diagnostics(self):
        with self.assertRaises(ValueError) as ctx:
            tg.resolve_uniform_scale(100, 100, 205, 200)
        message = str(ctx.exception)
        self.assertIn("estimated uniform scale", message)
        self.assertIn("expected output size", message)
        self.assertIn("actual output size", message)
        self.assertIn("width error", message)
        self.assertIn("height error", message)
        self.assertIn("allowed tolerance", message)

    def test_aspect_change_rejected(self):
        with self.assertRaisesRegex(ValueError, "非等比|不一致"):
            tg.resolve_uniform_scale(100, 50, 200, 200)

    def test_invalid_arguments(self):
        with self.assertRaises(ValueError):
            tg.resolve_uniform_scale(0, 100, 200, 200)
        with self.assertRaises(ValueError):
            tg.resolve_uniform_scale(100, 100, 200, 200, tolerance_px=-1)
        with self.assertRaises(ValueError):
            tg.resolve_uniform_scale(100, 100, 200, 200, tolerance_px=True)


class TestCanvasAndBuild(unittest.TestCase):
    def test_canvas_size(self):
        self.assertEqual(tg.get_output_canvas_size(2048, 2048, 2.0), (4096, 4096))
        self.assertEqual(tg.get_output_canvas_size(199, 100, 0.5), (100, 50))
        with self.assertRaises(ValueError):
            tg.get_output_canvas_size(100, 100, 0.001)
        with self.assertRaises(ValueError):
            tg.get_output_canvas_size(0, 100, 1.0)

    def test_build_tile_info_whitelist_and_derivation(self):
        info = _sample_info()
        self.assertEqual(info["version"], 2)
        self.assertEqual(info["actual_cols"], 3)
        self.assertEqual(info["actual_rows"], 3)
        self.assertEqual(info["tile_count"], 9)
        self.assertEqual(
            set(info.keys()),
            {
                "version", "source_width", "source_height",
                "tile_width", "tile_height", "overlap", "batch_size",
                "actual_cols", "actual_rows", "tile_count", "coords",
            },
        )
        self.assertEqual(info["coords"][0], (0, 0, 740, 740))
        self.assertEqual(info["coords"][-1], (1308, 1308, 2048, 2048))

    def test_validate_ignores_extra_fields(self):
        raw = dict(_sample_info())
        raw.update({"proc_width": 736, "proc_height": 736, "target_tile": 768})
        normalized = tg.validate_tile_info(raw)
        self.assertNotIn("proc_width", normalized)
        self.assertNotIn("target_tile", normalized)
        self.assertEqual(normalized["version"], 2)

    def test_build_rejects_bad_coords(self):
        with self.assertRaises(ValueError):
            tg.build_tile_info(200, 100, 100, 100, 0, [(0, 0, 99, 100)])
        with self.assertRaises(ValueError):
            tg.build_tile_info(200, 100, 100, 100, 0, [])


class TestValidateTileInfo(unittest.TestCase):
    REQUIRED = [
        "version", "source_width", "source_height", "tile_width", "tile_height",
        "overlap", "batch_size", "actual_cols", "actual_rows", "tile_count", "coords",
    ]

    def test_non_dict(self):
        with self.assertRaises(TypeError):
            tg.validate_tile_info(None)

    def test_missing_required_fields(self):
        base = _sample_info()
        for key in self.REQUIRED:
            raw = dict(base)
            del raw[key]
            with self.subTest(key=key):
                with self.assertRaisesRegex(ValueError, "缺少必填字段"):
                    tg.validate_tile_info(raw)

    def test_version_rejections(self):
        base = _sample_info()
        v1 = dict(base, version=1)
        with self.assertRaisesRegex(ValueError, "过旧.*重新运行 AdaptiveTileSplit"):
            tg.validate_tile_info(v1)
        v3 = dict(base, version=3)
        with self.assertRaisesRegex(ValueError, "高于当前插件支持"):
            tg.validate_tile_info(v3)

    def test_field_types_and_ranges(self):
        base = _sample_info()
        for key, value in [
            ("source_width", 0),
            ("tile_width", 0),
            ("batch_size", 0),
            ("actual_cols", 0),
            ("tile_count", 0),
            ("tile_width", True),
            ("overlap", -1),
            ("overlap", 740),
            ("tile_width", 2049),  # 大于 source_width
        ]:
            with self.subTest(key=key, value=value):
                raw = dict(base)
                raw[key] = value
                with self.assertRaises(ValueError):
                    tg.validate_tile_info(raw)

    def test_coords_bounds_and_exact_tile_size(self):
        base = _sample_info()
        # 尺寸不等于 tile_width/tile_height（即使小于等于也不接受）
        bad = list(base["coords"])
        bad[0] = (0, 0, 739, 740)
        with self.assertRaisesRegex(ValueError, "严格等于块尺寸"):
            tg.validate_tile_info(dict(base, coords=bad))
        # 越界
        bad = list(base["coords"])
        bad[8] = (1308, 1308, 2049, 2048)
        with self.assertRaisesRegex(ValueError, "超出原图"):
            tg.validate_tile_info(dict(base, coords=bad))

    def test_duplicate_coords(self):
        base = _sample_info()
        bad = list(base["coords"])
        bad[1] = bad[0]
        with self.assertRaisesRegex(ValueError, "重复坐标"):
            tg.validate_tile_info(dict(base, coords=bad))

    def test_row_major_order_required(self):
        base = _sample_info()
        bad = list(base["coords"])
        bad[0], bad[3] = bad[3], bad[0]  # 交换第 0 列上下两块
        with self.assertRaisesRegex(ValueError, "行优先|Row-major"):
            tg.validate_tile_info(dict(base, coords=bad))

    def test_actual_counts_mismatch(self):
        base = _sample_info()
        with self.assertRaisesRegex(ValueError, "actual_cols"):
            tg.validate_tile_info(dict(base, actual_cols=2))
        with self.assertRaisesRegex(ValueError, "actual_rows"):
            tg.validate_tile_info(dict(base, actual_rows=2))
        with self.assertRaisesRegex(ValueError, "tile_count"):
            tg.validate_tile_info(dict(base, tile_count=8))
        with self.assertRaisesRegex(ValueError, "网格不完整|tile_count"):
            tg.validate_tile_info(dict(base, tile_count=8, coords=base["coords"][:-1]))

    def test_horizontal_coverage_gap(self):
        # 3 块：0-100、150-250、200-300，在 [100,150) 出现空洞
        info = {
            "version": 2,
            "source_width": 300,
            "source_height": 100,
            "tile_width": 100,
            "tile_height": 100,
            "overlap": 50,
            "batch_size": 1,
            "actual_cols": 3,
            "actual_rows": 1,
            "tile_count": 3,
            "coords": [(0, 0, 100, 100), (150, 0, 250, 100), (200, 0, 300, 100)],
        }
        with self.assertRaisesRegex(ValueError, "覆盖空洞"):
            tg.validate_tile_info(info)

    def test_vertical_coverage_gap(self):
        info = {
            "version": 2,
            "source_width": 100,
            "source_height": 300,
            "tile_width": 100,
            "tile_height": 100,
            "overlap": 50,
            "batch_size": 1,
            "actual_cols": 1,
            "actual_rows": 3,
            "tile_count": 3,
            "coords": [(0, 0, 100, 100), (0, 150, 100, 250), (0, 200, 100, 300)],
        }
        with self.assertRaisesRegex(ValueError, "覆盖空洞"):
            tg.validate_tile_info(info)

    def test_actual_overlap_may_differ_from_nominal(self):
        # 示例数据名义 overlap=85，实际相邻重叠为 85 与 87
        info = _sample_info()
        normalized = tg.validate_tile_info(info)
        self.assertEqual(normalized["overlap"], 85)

    def test_touching_tiles_without_overlap_allowed(self):
        info = _tile100_info(200, 200, [0, 100], [0, 100], 0)
        normalized = tg.validate_tile_info(info)
        self.assertEqual(normalized["tile_count"], 4)


class TestResolveOutputGeometry(unittest.TestCase):
    def test_split_mode_keeps_original_geometry(self):
        info = _sample_info()
        geom = tg.resolve_output_geometry(info, 1536, 1536, "split")
        self.assertEqual(geom["mode"], "split")
        self.assertEqual(geom["scale"], 1.0)
        self.assertEqual((geom["out_w"], geom["out_h"]), (2048, 2048))
        self.assertEqual(geom["out_coords"], info["coords"])
        self.assertTrue(geom["has_actual_overlap"])
        self.assertEqual(len(geom["regions"]), 9)
        for region in geom["regions"]:
            self.assertEqual((region["w"], region["h"]), (740, 740))
        # 角块只有右/下邻接，中心块四边都有邻接
        self.assertEqual(
            geom["regions"][0]["neighbors"],
            {"left": False, "right": True, "top": False, "bottom": True},
        )
        self.assertEqual(
            geom["regions"][4]["neighbors"],
            {"left": True, "right": True, "top": True, "bottom": True},
        )
        self.assertEqual(
            geom["regions"][8]["neighbors"],
            {"left": True, "right": False, "top": True, "bottom": False},
        )
        for region in geom["regions"]:
            for flag in region["neighbors"].values():
                self.assertIsInstance(flag, bool)

    def test_none_output_scale_defaults_to_split(self):
        geom = tg.resolve_output_geometry(_sample_info(), 1480, 1480, None)
        self.assertEqual(geom["mode"], "split")
        self.assertEqual(geom["scale"], 1.0)

    def test_auto_2x(self):
        geom = tg.resolve_output_geometry(_sample_info(), 1480, 1480, "auto")
        self.assertEqual(geom["mode"], "auto")
        self.assertAlmostEqual(geom["scale"], 2.0)
        self.assertEqual((geom["out_w"], geom["out_h"]), (4096, 4096))
        self.assertEqual(
            geom["out_coords"][:3],
            [(0, 0, 1480, 1480), (1310, 0, 2790, 1480), (2616, 0, 4096, 1480)],
        )
        self.assertEqual(geom["out_coords"][-1], (2616, 2616, 4096, 4096))
        for region in geom["regions"]:
            self.assertEqual((region["w"], region["h"]), (1480, 1480))
        self.assertTrue(geom["has_actual_overlap"])

    def test_auto_4x(self):
        geom = tg.resolve_output_geometry(_sample_info(), 2960, 2960, "auto")
        self.assertAlmostEqual(geom["scale"], 4.0)
        self.assertEqual((geom["out_w"], geom["out_h"]), (8192, 8192))
        self.assertEqual(geom["out_coords"][1], (2620, 0, 5580, 2960))

    def test_auto_non_integer_scale(self):
        geom = tg.resolve_output_geometry(_sample_info(), 1110, 1110, "auto")
        self.assertAlmostEqual(geom["scale"], 1.5)
        self.assertEqual((geom["out_w"], geom["out_h"]), (3072, 3072))
        self.assertEqual(
            geom["out_coords"][:3],
            [(0, 0, 1110, 1110), (983, 0, 2093, 1110), (1962, 0, 3072, 1110)],
        )
        self.assertTrue(geom["has_actual_overlap"])

    def test_auto_rounding_tolerance_accepted(self):
        info = _tile100_info(200, 200, [0, 100], [0, 100], 0)
        geom = tg.resolve_output_geometry(info, 202, 200, "auto")
        self.assertAlmostEqual(geom["scale"], 2.01)
        self.assertEqual((geom["out_w"], geom["out_h"]), (402, 402))
        self.assertEqual(geom["out_coords"][0], (0, 0, 201, 201))

        geom2 = tg.resolve_output_geometry(info, 204, 200, "auto")
        self.assertAlmostEqual(geom2["scale"], 2.02)
        self.assertEqual((geom2["out_w"], geom2["out_h"]), (404, 404))
        self.assertEqual(geom2["out_coords"][0], (0, 0, 202, 202))

    def test_auto_rejects_beyond_tolerance(self):
        info = _tile100_info(200, 200, [0, 100], [0, 100], 0)
        with self.assertRaisesRegex(ValueError, "width error|height error"):
            tg.resolve_output_geometry(info, 205, 200, "auto")

    def test_auto_rejects_aspect_change(self):
        with self.assertRaisesRegex(ValueError, "expected output size|width error|height error"):
            tg.resolve_output_geometry(_sample_info(), 1480, 1500, "auto")

    def test_auto_rejects_non_square_aspect_change(self):
        info = tg.build_tile_info(
            100, 100, 100, 50, 0, [(0, 0, 100, 50), (0, 50, 100, 100)]
        )
        with self.assertRaisesRegex(ValueError, "expected output size|width error|height error"):
            tg.resolve_output_geometry(info, 200, 200, "auto")

    def test_touching_tiles_have_no_neighbors(self):
        info = _tile100_info(200, 200, [0, 100], [0, 100], 0)
        geom = tg.resolve_output_geometry(info, 200, 200, "auto")
        self.assertFalse(geom["has_actual_overlap"])
        for region in geom["regions"]:
            self.assertEqual(
                region["neighbors"],
                {"left": False, "right": False, "top": False, "bottom": False},
            )

    def test_1px_overlap_maps_to_overlap_or_touch(self):
        # 199x100 / 100x100，两块实际重叠 1px
        info = tg.build_tile_info(
            199, 100, 100, 100, 1,
            [(0, 0, 100, 100), (99, 0, 199, 100)],
        )
        geom = tg.resolve_output_geometry(info, 200, 200, "auto")
        self.assertAlmostEqual(geom["scale"], 2.0)
        self.assertEqual(geom["out_coords"], [(0, 0, 200, 200), (198, 0, 398, 200)])
        self.assertTrue(geom["has_actual_overlap"])
        self.assertEqual(
            geom["regions"][0]["neighbors"],
            {"left": False, "right": True, "top": False, "bottom": False},
        )
        self.assertEqual(
            geom["regions"][1]["neighbors"],
            {"left": True, "right": False, "top": False, "bottom": False},
        )

        # 缩小 0.5x：1px 重叠映射后变为首尾相接，不再算正面积重叠
        geom_small = tg.resolve_output_geometry(info, 50, 50, "auto")
        self.assertAlmostEqual(geom_small["scale"], 0.5)
        self.assertEqual(
            geom_small["out_coords"], [(0, 0, 50, 50), (50, 0, 100, 50)]
        )
        self.assertFalse(geom_small["has_actual_overlap"])
        for region in geom_small["regions"]:
            self.assertEqual(
                region["neighbors"],
                {"left": False, "right": False, "top": False, "bottom": False},
            )

    def test_single_tile_no_overlap(self):
        info = tg.build_tile_info(100, 100, 100, 100, 0, [(0, 0, 100, 100)])
        geom = tg.resolve_output_geometry(info, 200, 200, "auto")
        self.assertFalse(geom["has_actual_overlap"])
        self.assertEqual(geom["regions"][0]["neighbors"], {
            "left": False, "right": False, "top": False, "bottom": False,
        })

    def test_invalid_output_scale(self):
        for value in ["bogus", "original", "2", ""]:
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "output_scale"):
                    tg.resolve_output_geometry(_sample_info(), 1480, 1480, value)

    def test_zero_size_region_rejected(self):
        # 110x110 / 100x100 的 2x2 网格；模拟过小倍率 0.0049 使 100px 映射为 0
        info = _tile100_info(110, 110, [0, 10], [0, 10], 90)
        with mock.patch.object(
            tg, "resolve_uniform_scale", return_value=0.0049
        ):
            with self.assertRaisesRegex(ValueError, "零尺寸 Region"):
                tg.resolve_output_geometry(info, 100, 100, "auto")

    def test_invalid_input_dims(self):
        with self.assertRaises(ValueError):
            tg.resolve_output_geometry(_sample_info(), 0, 100, "auto")
        with self.assertRaises(ValueError):
            tg.resolve_output_geometry(_sample_info(), 100, 0, "split")

    def test_regions_match_out_coords(self):
        geom = tg.resolve_output_geometry(_sample_info(), 1480, 1480, "auto")
        for rect, region in zip(geom["out_coords"], geom["regions"]):
            self.assertEqual((region["x0"], region["y0"], region["x1"], region["y1"]), rect)
            self.assertEqual(region["w"], rect[2] - rect[0])
            self.assertEqual(region["h"], rect[3] - rect[1])


class TestActualOverlapStats(unittest.TestCase):
    def test_sample_grid_overlaps_use_grid_adjacency(self):
        info = _sample_info()
        geom = tg.resolve_output_geometry(info, 740, 740, "split")
        stats = tg.actual_overlap_stats(info, geom["regions"])
        self.assertTrue(stats["has_actual_overlap"])
        self.assertFalse(stats["has_zero_overlap_boundary"])
        self.assertFalse(stats["has_thin_overlap"])
        expected_h = [
            (0, 1, 85), (1, 2, 87),
            (3, 4, 85), (4, 5, 87),
            (6, 7, 85), (7, 8, 87),
        ]
        # 垂直邻接按列遍历（每列自上而下）
        expected_v = [
            (0, 3, 85), (3, 6, 87),
            (1, 4, 85), (4, 7, 87),
            (2, 5, 85), (5, 8, 87),
        ]
        self.assertEqual(stats["horizontal_overlaps"], expected_h)
        self.assertEqual(stats["vertical_overlaps"], expected_v)

        bounds = tg._grid_boundary_overlaps(info, geom["regions"])
        self.assertEqual(
            bounds["directional"][0],
            {"left": 0, "right": 85, "top": 0, "bottom": 85},
        )
        self.assertEqual(
            bounds["directional"][4],
            {"left": 85, "right": 87, "top": 85, "bottom": 87},
        )
        self.assertEqual(
            bounds["directional"][8],
            {"left": 87, "right": 0, "top": 87, "bottom": 0},
        )

    def test_touching_grid_reports_zero_boundaries(self):
        info = _tile100_info(200, 200, [0, 100], [0, 100], 0)
        geom = tg.resolve_output_geometry(info, 100, 100, "split")
        stats = tg.actual_overlap_stats(info, geom["regions"])
        self.assertFalse(stats["has_actual_overlap"])
        self.assertTrue(stats["has_zero_overlap_boundary"])
        self.assertFalse(stats["has_thin_overlap"])
        self.assertEqual(stats["horizontal_overlaps"], [(0, 1, 0), (2, 3, 0)])
        self.assertEqual(stats["vertical_overlaps"], [(0, 2, 0), (1, 3, 0)])

    def test_1px_overlap_marks_thin(self):
        info = tg.build_tile_info(
            199, 100, 100, 100, 1,
            [(0, 0, 100, 100), (99, 0, 199, 100)],
        )
        geom = tg.resolve_output_geometry(info, 100, 100, "split")
        stats = tg.actual_overlap_stats(info, geom["regions"])
        self.assertTrue(stats["has_actual_overlap"])
        self.assertFalse(stats["has_zero_overlap_boundary"])
        self.assertTrue(stats["has_thin_overlap"])
        self.assertEqual(stats["horizontal_overlaps"], [(0, 1, 1)])
        self.assertEqual(stats["vertical_overlaps"], [])

    def test_2px_overlap_is_not_thin(self):
        info = tg.build_tile_info(
            198, 100, 100, 100, 2,
            [(0, 0, 100, 100), (98, 0, 198, 100)],
        )
        geom = tg.resolve_output_geometry(info, 100, 100, "split")
        stats = tg.actual_overlap_stats(info, geom["regions"])
        self.assertTrue(stats["has_actual_overlap"])
        self.assertFalse(stats["has_zero_overlap_boundary"])
        self.assertFalse(stats["has_thin_overlap"])
        self.assertEqual(stats["horizontal_overlaps"], [(0, 1, 2)])

    def test_mapped_touching_reports_no_actual_overlap(self):
        # 1px 重叠在 0.5x 映射后变为首尾相接
        info = tg.build_tile_info(
            199, 100, 100, 100, 1,
            [(0, 0, 100, 100), (99, 0, 199, 100)],
        )
        geom = tg.resolve_output_geometry(info, 50, 50, "auto")
        stats = tg.actual_overlap_stats(info, geom["regions"])
        self.assertFalse(stats["has_actual_overlap"])
        self.assertTrue(stats["has_zero_overlap_boundary"])
        self.assertFalse(stats["has_thin_overlap"])
        self.assertEqual(stats["horizontal_overlaps"], [(0, 1, 0)])

    def test_single_tile_has_no_boundaries(self):
        info = tg.build_tile_info(100, 100, 100, 100, 0, [(0, 0, 100, 100)])
        geom = tg.resolve_output_geometry(info, 100, 100, "split")
        stats = tg.actual_overlap_stats(info, geom["regions"])
        self.assertFalse(stats["has_actual_overlap"])
        self.assertFalse(stats["has_zero_overlap_boundary"])
        self.assertFalse(stats["has_thin_overlap"])
        self.assertEqual(stats["horizontal_overlaps"], [])
        self.assertEqual(stats["vertical_overlaps"], [])

    def test_mismatched_regions_count_rejected(self):
        info = _sample_info()
        geom = tg.resolve_output_geometry(info, 740, 740, "split")
        with self.assertRaisesRegex(ValueError, "regions 数量"):
            tg.actual_overlap_stats(info, geom["regions"][:-1])


    def test_resolve_output_geometry_validate_flag_and_once(self):
        info = _sample_info()
        real = tg.validate_tile_info
        calls = []

        def spy(tile_info):
            calls.append(tile_info)
            return real(tile_info)

        with mock.patch.object(tg, "validate_tile_info", side_effect=spy):
            geom = tg.resolve_output_geometry(info, 740, 740, "split")
        self.assertEqual(len(calls), 1)
        meta = real(info)
        calls.clear()
        with mock.patch.object(tg, "validate_tile_info", side_effect=spy):
            geom_reused = tg.resolve_output_geometry(
                meta, 740, 740, "split", validate=False
            )
        self.assertEqual(calls, [])
        self.assertEqual(geom, geom_reused)

    def test_grid_boundary_overlaps_validate_flag(self):
        info = _sample_info()
        geom = tg.resolve_output_geometry(info, 740, 740, "split")
        real = tg.validate_tile_info
        calls = []

        def spy(tile_info):
            calls.append(tile_info)
            return real(tile_info)

        with mock.patch.object(tg, "validate_tile_info", side_effect=spy):
            bounds = tg._grid_boundary_overlaps(info, geom["regions"])
        self.assertEqual(len(calls), 1)
        calls.clear()
        meta = real(info)
        with mock.patch.object(tg, "validate_tile_info", side_effect=spy):
            bounds_reused = tg._grid_boundary_overlaps(
                meta, geom["regions"], validate=False
            )
        self.assertEqual(calls, [])
        self.assertEqual(bounds, bounds_reused)

    def test_actual_overlap_stats_reuses_bounds_without_revalidate(self):
        info = _sample_info()
        geom = tg.resolve_output_geometry(info, 740, 740, "split")
        bounds = tg._grid_boundary_overlaps(info, geom["regions"])
        meta = tg.validate_tile_info(info)
        with mock.patch.object(
            tg, "validate_tile_info", side_effect=AssertionError("should not validate")
        ), mock.patch.object(
            tg, "_grid_boundary_overlaps", side_effect=AssertionError("should not recompute")
        ):
            stats = tg.actual_overlap_stats(
                meta, geom["regions"], validate=False, bounds=bounds
            )
        self.assertEqual(stats["horizontal_overlaps"], bounds["horizontal"])
        self.assertEqual(stats["vertical_overlaps"], bounds["vertical"])
        direct = tg.actual_overlap_stats(info, geom["regions"])
        self.assertEqual(stats, direct)

if __name__ == "__main__":
    unittest.main()
