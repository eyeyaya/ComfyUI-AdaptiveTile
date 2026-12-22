"""adaptive_tile.py 的纯逻辑回归测试（不依赖 torch / ComfyUI 运行时）。

运行：python tests/test_adaptive_tile.py
"""
import importlib.util
import os
import sys
import types
import unittest
from unittest import mock


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_MISSING = object()


def _load_module():
    """在隔离环境加载 adaptive_tile：临时注入 torch / comfy 替身，加载后恢复 sys.modules。

    不能把假 torch 留在 sys.modules 里：同进程跑全部测试时，后续
    test_color_match / test_image_color_match 会拿到假 torch 而被静默跳过。
    """
    torch_stub = types.ModuleType("torch")
    torch_stub.Tensor = type("Tensor", (), {})
    comfy_stub = types.ModuleType("comfy")
    utils_stub = types.ModuleType("comfy.utils")
    utils_stub.common_upscale = lambda *args, **kwargs: None

    stubs = {"torch": torch_stub, "comfy": comfy_stub, "comfy.utils": utils_stub}
    previous = {name: sys.modules.get(name, _MISSING) for name in stubs}
    sys.modules.update(stubs)
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    try:
        path = os.path.join(ROOT, "adaptive_tile.py")
        spec = importlib.util.spec_from_file_location("adaptive_tile_under_test", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        for name, old in previous.items():
            if old is _MISSING:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old
    return module


at = _load_module()


class TestAdaptiveTile(unittest.TestCase):

    def test_default_formula(self):
        p = at.compute_tile_params(2048, 2048)
        self.assertEqual(
            (p["cols"], p["rows"], p["overlap"], p["tile_width"], p["tile_height"]),
            (3, 3, 85, 740, 740),
        )
        self.assertEqual((p["source_width"], p["source_height"]), (2048, 2048))

    def test_edge_cases_have_full_tiles_and_no_duplicates(self):
        cases = [
            (1, 1, 1024, 128, 3, 8, 8),
            (1, 2048, 1024, 128, 3, 8, 8),
            (512, 768, 64, 512, 16, 2, 2),
            (7000, 5000, 1024, 128, 3, 8, 8),
            (12000, 300, 64, 0, 2, 2, 2),
            (8192, 8192, 1024, 128, 3, 8, 8),
        ]
        for W, H, bt, bo, mt, dx, dy in cases:
            with self.subTest(case=(W, H, bt, bo, mt, dx, dy)):
                p = at.compute_tile_params(W, H, bt, bo, mt, dx, dy)
                coords = at.get_grid_coords(
                    W, H, p["tile_width"], p["tile_height"], p["overlap"]
                )
                self.assertTrue(coords)
                self.assertEqual(len(set(coords)), len(coords), "出现重复坐标")
                self.assertTrue(
                    all(x1 - x0 == p["tile_width"] and y1 - y0 == p["tile_height"]
                        for x0, y0, x1, y1 in coords),
                    "存在不足一块的边缘切片",
                )
                self.assertGreaterEqual(max(x1 for _, _, x1, _ in coords), W)
                self.assertGreaterEqual(max(y1 for _, _, _, y1 in coords), H)
                actual_cols = len(set(x0 for x0, _, _, _ in coords))
                actual_rows = len(set(y0 for _, y0, _, _ in coords))
                self.assertEqual(actual_cols * actual_rows, len(coords))

    def test_overlap_clamp_prevents_oversized_tile(self):
        p = at.compute_tile_params(12000, 300, 64, 0, 2, 2, 2)
        self.assertLessEqual(p["overlap"], 299)
        self.assertLessEqual(p["tile_width"], 12000)
        self.assertLessEqual(p["tile_height"], 300)

    def test_compute_params_only_geometry_fields(self):
        p = at.compute_tile_params(2048, 2048)
        for removed in (
            "align", "min_tile_size", "target_tile",
            "proc_width", "proc_height",
        ):
            self.assertNotIn(removed, p)

    def test_params_node_reports_actual_grid_and_deprecated_slots(self):
        node = at.AdaptiveTileParams()
        result = node.calculate(512, 768, 64, 512, 16, 2, 2)
        tile_w, tile_h, overlap, proc_w, proc_h, cols, rows, count, planned, info = result
        self.assertEqual((tile_w, tile_h), (512, 288))
        self.assertEqual((proc_w, proc_h), (0, 0))
        self.assertEqual((cols, rows, count, planned), (1, 8, 8, 16))
        self.assertIn("宽高比极端", info)

    def test_params_output_names_keep_slot_indexes(self):
        """2.0 用弃用占位保持 10 个输出槽位，旧工作流连线不会静默错位。"""
        names = at.AdaptiveTileParams.RETURN_NAMES
        self.assertEqual(len(names), 10)
        self.assertEqual(
            names,
            (
                "tile_width", "tile_height", "overlap",
                "deprecated_proc_width", "deprecated_proc_height",
                "cols", "rows", "tile_count", "planned_grid_cells", "info",
            ),
        )

    def test_params_input_types_drop_removed_params(self):
        spec = at.AdaptiveTileParams.INPUT_TYPES()["required"]
        self.assertEqual(
            list(spec),
            ["width", "height", "base_tile", "base_overlap",
             "max_tiles", "overlap_div_x", "overlap_div_y"],
        )

    def test_describe_only_mentions_slice_geometry(self):
        p = at.compute_tile_params(2504, 3351, 1048, 160, 3, 8, 29)
        coords = at.get_grid_coords(
            p["source_width"], p["source_height"],
            p["tile_width"], p["tile_height"], p["overlap"],
        )
        text = at._describe(p, coords, 1)
        self.assertIn(f"实际块 {p['tile_width']}x{p['tile_height']}", text)
        self.assertIn(f"重叠 {p['overlap']}px", text)
        self.assertNotIn("处理块", text)
        self.assertNotIn("对齐", text)
        self.assertNotIn("target_tile", text)

    def test_overlap_zero_note(self):
        p = at.compute_tile_params(1, 2048)
        coords = at.get_grid_coords(
            p["source_width"], p["source_height"],
            p["tile_width"], p["tile_height"], p["overlap"],
        )
        self.assertIn("overlap=0，羽化已禁用", at._describe(p, coords, 1))

    def test_split_input_types_only_geometry_params(self):
        spec = at.AdaptiveTileSplit.INPUT_TYPES()["required"]
        self.assertEqual(
            list(spec),
            ["image", "base_tile", "base_overlap", "max_tiles",
             "overlap_div_x", "overlap_div_y"],
        )
        for removed in (
            "align", "min_tile_size", "target_tile",
            "target_megapixels", "upscale_method",
        ):
            self.assertNotIn(removed, spec)

    def test_split_node_shape_and_registration(self):
        self.assertEqual(at.AdaptiveTileSplit.RETURN_TYPES, ("IMAGE", "TILE_INFO", "STRING"))
        self.assertEqual(at.AdaptiveTileSplit.RETURN_NAMES, ("tiles", "tile_info", "info"))
        self.assertEqual(at.AdaptiveTileSplitList.OUTPUT_IS_LIST, (True, False, False))
        self.assertEqual(at.AdaptiveTileSplitList.FUNCTION, "split_list")
        self.assertEqual(
            at.AdaptiveTileSplitList.RETURN_NAMES, ("tiles", "tile_info", "info")
        )

    def test_split_list_returns_v2_tile_info(self):
        class FakeTensor:
            shape = (1, 1024, 1024, 3)

            def __getitem__(self, key):
                return self

        node = at.AdaptiveTileSplitList()
        with mock.patch.object(at, "_as_image_tensor", lambda image: FakeTensor()):
            result = node.split_list(image=None)
        self.assertEqual(len(result), 3)
        tiles, tile_info, info = result
        self.assertIsInstance(tiles, list)
        self.assertEqual(len(tiles), 1)
        self.assertEqual(tile_info["version"], 2)
        self.assertEqual(tile_info["source_width"], 1024)
        self.assertEqual(tile_info["source_height"], 1024)
        self.assertEqual(tile_info["tile_count"], 1)
        self.assertEqual(
            list(tile_info.keys()),
            [
                "version", "source_width", "source_height", "tile_width", "tile_height",
                "overlap", "batch_size", "actual_cols", "actual_rows", "tile_count",
                "coords",
            ],
        )
        self.assertIsInstance(info, str)
        self.assertIn("共 1 块", info)

    def test_merge_list_unwraps_inputs_and_reuses_merge(self):
        node = at.AdaptiveTileMergeList()
        self.assertEqual(node.INPUT_IS_LIST, True)
        self.assertEqual(node.FUNCTION, "merge_list")
        sentinel = object()
        with mock.patch.object(at, "_merge_impl", return_value=sentinel) as merge_mock:
            result = node.merge_list(
                tiles=["tile1", "tile2"],
                tile_info=[{"version": 2}],
                blend_mode=["none"],
                feather_strength=[0.5],
                resample_method=["bilinear"],
            )
        self.assertIs(result, sentinel)
        merge_mock.assert_called_once_with(
            ["tile1", "tile2"], {"version": 2}, "none", 0.5, "split", "bilinear"
        )

    def test_merge_list_accepts_unwrapped_scalars(self):
        """模拟 widget 直传原值（未被包成 list）时也能兼容。"""
        node = at.AdaptiveTileMergeList()
        sentinel = object()
        with mock.patch.object(at, "_merge_impl", return_value=sentinel) as merge_mock:
            result = node.merge_list(
                tiles=[],
                tile_info={"version": 2},
                blend_mode="sine",
                feather_strength=1.0,
            )
        self.assertIs(result, sentinel)
        merge_mock.assert_called_once_with(
            [], {"version": 2}, "sine", 1.0, "split", "lanczos"
        )

    def test_batch_and_list_merge_share_one_impl(self):
        """batch 版与 list 版委托同一实现，保证数值等价。"""
        batch_node = at.AdaptiveTileMerge()
        list_node = at.AdaptiveTileMergeList()
        sentinel = object()
        with mock.patch.object(at, "_merge_impl", return_value=sentinel) as merge_mock:
            batch_result = batch_node.merge("TILES", {"k": 1}, "sine", 1.0)
            list_result = list_node.merge_list(
                ["TILES"], [{"k": 1}], ["sine"], [1.0]
            )
        self.assertIs(batch_result, sentinel)
        self.assertIs(list_result, sentinel)
        self.assertEqual(merge_mock.call_count, 2)
        call_batch = merge_mock.call_args_list[0]
        call_list = merge_mock.call_args_list[1]
        # 除 tiles 外的参数一致（tile_info / blend_mode / feather_strength）。
        self.assertEqual(call_batch.args[1:], call_list.args[1:])
        # tiles 形态不同是预期的：batch 版传 batch 张量，list 版传 list，
        # 二者在 _merge_impl 内经 _as_image_tensor 归一为同样的 batch，
        # 因此从同一实现出发，数值结果等价。
        self.assertEqual(call_batch.args[0], "TILES")
        self.assertEqual(call_list.args[0], ["TILES"])

    def test_registration_includes_merge_list(self):
        spec = importlib.util.spec_from_file_location(
            "adaptive_tile_pkg_init",
            os.path.join(ROOT, "__init__.py"),
        )
        # 直接读源码文本断言，避免包内相对导入在无 ComfyUI 环境失败。
        with open(spec.origin, encoding="utf-8") as f:
            source = f.read()
        self.assertIn('"AdaptiveTileMergeList": AdaptiveTileMergeList', source)
        self.assertIn('"AdaptiveTileMergeList": "自适应分块拼图-逐块版', source)


def _make_tile_info(width=2048, height=2048, **overrides):
    """用纯 Python 的参数计算构造一份合法的 tile_info v2（不依赖 torch）。"""
    params = at.compute_tile_params(width, height)
    coords = at.get_grid_coords(
        params["source_width"], params["source_height"],
        params["tile_width"], params["tile_height"], params["overlap"],
    )
    info = at.build_tile_info(
        width, height, params["tile_width"], params["tile_height"],
        params["overlap"], coords, 1,
    )
    info.update(overrides)
    return info


class TestTileInfoValidation(unittest.TestCase):

    def test_tile_info_version_is_v2(self):
        self.assertEqual(at.TILE_INFO_VERSION, 2)

    def test_validate_tile_info_accepts_split_output(self):
        info = _make_tile_info()
        meta = at.validate_tile_info(info)
        self.assertEqual(meta["version"], at.TILE_INFO_VERSION)
        self.assertEqual(meta["source_width"], 2048)
        self.assertEqual(meta["source_height"], 2048)
        self.assertEqual(meta["tile_width"], 740)
        self.assertEqual(meta["tile_height"], 740)
        self.assertEqual(meta["overlap"], 85)
        self.assertEqual(meta["batch_size"], 1)
        self.assertEqual(meta["actual_cols"], 3)
        self.assertEqual(meta["actual_rows"], 3)
        self.assertEqual(meta["tile_count"], 9)
        self.assertIsInstance(meta["coords"], list)
        self.assertEqual(meta["coords"], [tuple(c) for c in info["coords"]])
        self.assertEqual(len(meta["coords"]), 9)

    def test_v2_forbids_legacy_proc_fields(self):
        """v2 只保留纯几何白名单字段，处理尺寸等旧字段不再出现。"""
        meta = at.validate_tile_info(_make_tile_info())
        for removed in (
            "final_width", "final_height", "proc_width", "proc_height",
            "target_tile", "upscale_method", "original_final_size",
            "target_megapixels",
        ):
            self.assertNotIn(removed, meta)

    def test_validate_rejects_non_dict(self):
        for bad in (None, [], "tile_info", 1):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(TypeError, "tile_info"):
                    at.validate_tile_info(bad)

    def test_missing_required_fields_name_the_field(self):
        for key in (
            "version", "source_width", "source_height", "tile_width",
            "tile_height", "overlap", "batch_size", "actual_cols",
            "actual_rows", "tile_count", "coords",
        ):
            with self.subTest(key=key):
                info = _make_tile_info()
                info.pop(key)
                with self.assertRaisesRegex(ValueError, key):
                    at.validate_tile_info(info)

    def test_v1_tile_info_rejected_with_rerun_hint(self):
        info = _make_tile_info(version=1)
        with self.assertRaisesRegex(ValueError, "重新运行 AdaptiveTileSplit"):
            at.validate_tile_info(info)

    def test_future_version_rejected(self):
        info = _make_tile_info(version=at.TILE_INFO_VERSION + 1)
        with self.assertRaisesRegex(ValueError, "高于当前插件支持的版本"):
            at.validate_tile_info(info)

    def test_inconsistent_geometry_rejected(self):
        info = _make_tile_info()
        with self.assertRaisesRegex(ValueError, "必须小于块尺寸"):
            at.validate_tile_info(dict(info, overlap=info["tile_width"]))
        with self.assertRaisesRegex(ValueError, "不能大于原图"):
            at.validate_tile_info(dict(info, tile_width=4096))

    def test_merge_rejects_bad_params_before_processing_tiles(self):
        info = _make_tile_info()
        bad_info = dict(info)
        bad_info.pop("source_height")
        with self.assertRaisesRegex(ValueError, "source_height"):
            at._merge_impl(None, bad_info)
        with self.assertRaisesRegex(TypeError, "tile_info"):
            at._merge_impl(None, None)
        with self.assertRaisesRegex(ValueError, "blend_mode"):
            at._merge_impl(None, info, "linear", 1.0)
        with self.assertRaisesRegex(ValueError, "resample_method"):
            at._merge_impl(None, info, "sine", 1.0, "split", "bogus")
        with self.assertRaisesRegex(ValueError, "output_scale"):
            at._merge_impl(None, info, "sine", 1.0, "bogus")
        for bad_feather in (1.5, -0.1, float("nan"), True, "x"):
            with self.subTest(feather=bad_feather):
                with self.assertRaisesRegex(ValueError, "feather_strength"):
                    at._merge_impl(None, info, "sine", bad_feather)

    def test_merge_nodes_expose_resample_method_last(self):
        for node_cls in (at.AdaptiveTileMerge, at.AdaptiveTileMergeList):
            with self.subTest(node=node_cls.__name__):
                spec = node_cls.INPUT_TYPES()["required"]
                self.assertEqual(
                    list(spec),
                    [
                        "tiles", "tile_info", "blend_mode",
                        "feather_strength", "output_scale", "resample_method",
                    ],
                )
                self.assertEqual(spec["resample_method"][0], at.UPSCALE_METHODS)
                self.assertEqual(spec["resample_method"][1]["default"], "lanczos")

    def test_mask_edge_flags_suppress_1px_overlap(self):
        """实际重叠 < 2px 的边不启用羽化；>= 2px 的邻接边保留。"""
        geom = at._geometry.resolve_output_geometry(
            {
                "version": 2, "source_width": 199, "source_height": 100,
                "tile_width": 100, "tile_height": 100, "overlap": 1,
                "batch_size": 1, "actual_cols": 2, "actual_rows": 1,
                "tile_count": 2,
                "coords": [(0, 0, 100, 100), (99, 0, 199, 100)],
            },
            100, 100, "split",
        )
        self.assertTrue(geom["has_actual_overlap"])
        flags = at._mask_edge_flags(geom["regions"])
        self.assertEqual(flags[0], {
            "left": False, "right": False, "top": False, "bottom": False,
        })
        self.assertEqual(flags[1], {
            "left": False, "right": False, "top": False, "bottom": False,
        })

        geom2 = at._geometry.resolve_output_geometry(
            {
                "version": 2, "source_width": 198, "source_height": 100,
                "tile_width": 100, "tile_height": 100, "overlap": 2,
                "batch_size": 1, "actual_cols": 2, "actual_rows": 1,
                "tile_count": 2,
                "coords": [(0, 0, 100, 100), (98, 0, 198, 100)],
            },
            100, 100, "split",
        )
        flags2 = at._mask_edge_flags(geom2["regions"])
        self.assertTrue(flags2[0]["right"])
        self.assertFalse(flags2[0]["left"])
        self.assertTrue(flags2[1]["left"])
        self.assertFalse(flags2[1]["right"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
