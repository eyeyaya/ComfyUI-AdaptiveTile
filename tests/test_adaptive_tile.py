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

    def test_min_tile_size_only_affects_proc_size(self):
        p = at.compute_tile_params(32, 32, 1024, 128, 3, 8, 8, 16, 64)
        self.assertEqual((p["tile_width"], p["tile_height"]), (32, 32))
        self.assertGreaterEqual(p["proc_width"], 64)
        self.assertGreaterEqual(p["proc_height"], 64)

    def test_params_node_reports_actual_grid(self):
        node = at.AdaptiveTileParams()
        result = node.calculate(512, 768, 64, 512, 16, 2, 2)
        tile_w, tile_h, overlap, proc_w, proc_h, cols, rows, count, planned, info = result
        self.assertEqual((tile_w, tile_h), (512, 288))
        self.assertEqual((cols, rows, count, planned), (1, 8, 8, 16))
        self.assertIn("宽高比极端", info)

    def test_describe_reflects_align(self):
        """align 必须体现在 info 里：对齐倍数与缩放误差说明都要动态。"""
        def desc_for(align):
            p = at.compute_tile_params(2504, 3351, 1048, 160, 3, 8, 29, align, 64)
            coords = at.get_grid_coords(
                p["final_width"], p["final_height"],
                p["tile_width"], p["tile_height"], p["overlap"],
            )
            return at._describe(p, coords, 1)

        d16, d54 = desc_for(16), desc_for(54)
        self.assertIn("对齐 16", d16)
        self.assertIn("对齐 54", d54)
        self.assertIn("align=16", d16)
        self.assertIn("align=54", d54)
        self.assertNotIn("round(a/16)*16", d54)

    def test_overlap_zero_note(self):
        p = at.compute_tile_params(1, 2048)
        coords = at.get_grid_coords(
            p["final_width"], p["final_height"],
            p["tile_width"], p["tile_height"], p["overlap"],
        )
        self.assertIn("overlap=0，羽化已禁用", at._describe(p, coords, 1))

    def test_split_list_node_shape_and_registration(self):
        self.assertEqual(at.AdaptiveTileSplitList.OUTPUT_IS_LIST, (True, False, False, False))
        self.assertEqual(at.AdaptiveTileSplitList.FUNCTION, "split_list")

        class FakeTensor:
            shape = (1, 1024, 1024, 3)

            def __getitem__(self, key):
                return self

        node = at.AdaptiveTileSplitList()
        with mock.patch.object(at, "_as_image_tensor", lambda image: FakeTensor()):
            tiles, tile_info, info, scaled_image = node.split_list(image=None)
        self.assertIsInstance(tiles, list)
        self.assertEqual(len(tiles), 1)
        self.assertEqual(tile_info["actual_tile_count"], 1)
        self.assertIsInstance(scaled_image, FakeTensor)

    def test_native_merge_coords_mismatch_motivates_merge_list(self):
        """原生节点从 proc 尺寸反推坐标，与 split 的真实网格不一致。"""
        W = H = 2048
        p = at.compute_tile_params(W, H)
        split_coords = at.get_grid_coords(
            W, H, p["tile_width"], p["tile_height"], p["overlap"]
        )
        native_coords = at.get_grid_coords(
            W, H, p["proc_width"], p["proc_height"], p["overlap"]
        )
        self.assertEqual(len(split_coords), 9)
        self.assertNotEqual(len(split_coords), len(native_coords))
        self.assertNotEqual(split_coords[1], native_coords[1])

    def test_merge_list_unwraps_inputs_and_reuses_merge(self):
        node = at.AdaptiveTileMergeList()
        self.assertEqual(node.INPUT_IS_LIST, True)
        self.assertEqual(node.FUNCTION, "merge_list")
        sentinel = object()
        with mock.patch.object(at, "_merge_impl", return_value=sentinel) as merge_mock:
            result = node.merge_list(
                tiles=["tile1", "tile2"],
                tile_info=[{"final_width": 1}],
                blend_mode=["none"],
                feather_strength=[0.5],
            )
        self.assertIs(result, sentinel)
        merge_mock.assert_called_once_with(
            ["tile1", "tile2"], {"final_width": 1}, "none", 0.5, "split"
        )

    def test_merge_list_accepts_unwrapped_scalars(self):
        """模拟 widget 直传原值（未被包成 list）时也能兼容。"""
        node = at.AdaptiveTileMergeList()
        sentinel = object()
        with mock.patch.object(at, "_merge_impl", return_value=sentinel) as merge_mock:
            result = node.merge_list(
                tiles=[],
                tile_info={"final_width": 1},
                blend_mode="sine",
                feather_strength=1.0,
            )
        self.assertIs(result, sentinel)
        merge_mock.assert_called_once_with([], {"final_width": 1}, "sine", 1.0, "split")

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

    def test_proc_much_larger_than_tile_note(self):
        p = at.compute_tile_params(1, 2048, min_tile_size=64)
        coords = at.get_grid_coords(
            p["final_width"], p["final_height"],
            p["tile_width"], p["tile_height"], p["overlap"],
        )
        self.assertIn("处理块远大于真实块", at._describe(p, coords, 1))


def _make_tile_info(width=2048, height=2048, **overrides):
    """用纯 Python 的参数计算构造一份合法的 tile_info（不依赖 torch）。"""
    params = at.compute_tile_params(width, height)
    coords = at.get_grid_coords(
        params["final_width"], params["final_height"],
        params["tile_width"], params["tile_height"], params["overlap"],
    )
    info = dict(params)
    info.update({
        "version": at.TILE_INFO_VERSION,
        "coords": coords,
        "batch_size": 1,
        "upscale_method": "lanczos",
        "original_final_size": [width, height],
        "target_megapixels": 0.0,
        "actual_cols": len(set(x0 for x0, _, _, _ in coords)),
        "actual_rows": len(set(y0 for _, y0, _, _ in coords)),
        "actual_tile_count": len(coords),
    })
    info.update(overrides)
    return info


class TestTileInfoValidation(unittest.TestCase):

    def test_split_output_carries_version(self):
        class FakeTensor:
            shape = (1, 1024, 1024, 3)

            def __getitem__(self, key):
                return self

        node = at.AdaptiveTileSplitList()
        with mock.patch.object(at, "_as_image_tensor", lambda image: FakeTensor()):
            _, tile_info, _, _ = node.split_list(image=None)
        self.assertEqual(at.TILE_INFO_VERSION, 1)
        self.assertEqual(tile_info["version"], at.TILE_INFO_VERSION)

    def test_validate_tile_info_accepts_split_output(self):
        info = _make_tile_info()
        meta = at.validate_tile_info(info)
        self.assertEqual(meta["version"], at.TILE_INFO_VERSION)
        self.assertEqual(meta["final_width"], 2048)
        self.assertEqual(meta["final_height"], 2048)
        self.assertEqual(meta["tile_width"], 740)
        self.assertEqual(meta["tile_height"], 740)
        self.assertEqual(meta["overlap"], 85)
        self.assertEqual(meta["batch_size"], 1)
        self.assertEqual(meta["proc_width"], info["proc_width"])
        self.assertEqual(meta["proc_height"], info["proc_height"])
        self.assertEqual(meta["upscale_method"], "lanczos")
        self.assertEqual(meta["original_final_size"], (2048, 2048))
        self.assertEqual(meta["target_megapixels"], 0.0)
        self.assertIsInstance(meta["coords"], list)
        self.assertEqual(meta["coords"], [tuple(c) for c in info["coords"]])
        self.assertEqual(len(meta["coords"]), 9)

    def test_optional_fields_get_defaults(self):
        info = _make_tile_info()
        for key in ("version", "batch_size", "proc_width", "proc_height",
                    "upscale_method", "original_final_size", "target_megapixels"):
            info.pop(key)
        meta = at.validate_tile_info(info)
        self.assertEqual(meta["version"], at.TILE_INFO_VERSION)
        self.assertEqual(meta["batch_size"], 1)
        self.assertEqual(meta["proc_width"], meta["tile_width"])
        self.assertEqual(meta["proc_height"], meta["tile_height"])
        self.assertEqual(meta["upscale_method"], "lanczos")
        self.assertIsNone(meta["original_final_size"])
        self.assertEqual(meta["target_megapixels"], 0.0)

    def test_validate_rejects_non_dict(self):
        for bad in (None, [], "tile_info", 1):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(TypeError, "tile_info"):
                    at.validate_tile_info(bad)

    def test_missing_required_fields_name_the_field(self):
        for key in ("final_width", "final_height", "tile_width",
                    "tile_height", "overlap", "coords"):
            with self.subTest(key=key):
                info = _make_tile_info()
                info.pop(key)
                with self.assertRaisesRegex(ValueError, key):
                    at.validate_tile_info(info)

    def test_invalid_field_values_rejected(self):
        cases = [
            ("final_width string", {"final_width": "2048"}, "final_width"),
            ("final_height float", {"final_height": 2048.5}, "final_height"),
            ("tile_width bool", {"tile_width": True}, "tile_width"),
            ("tile_height zero", {"tile_height": 0}, "tile_height"),
            ("overlap negative", {"overlap": -1}, "overlap"),
            ("batch_size zero", {"batch_size": 0}, "batch_size"),
            ("proc_width zero", {"proc_width": 0}, "proc_width"),
            ("proc_height string", {"proc_height": "740"}, "proc_height"),
            ("upscale_method unknown", {"upscale_method": "magic"}, "upscale_method"),
            ("original_size bad len", {"original_final_size": [10]}, "original_final_size"),
            ("original_size zero", {"original_final_size": [0, 10]}, "original_final_size"),
            ("megapixels string", {"target_megapixels": "1.0"}, "target_megapixels"),
            ("megapixels negative", {"target_megapixels": -1.0}, "target_megapixels"),
            ("megapixels nan", {"target_megapixels": float("nan")}, "target_megapixels"),
            ("coords not list", {"coords": "bad"}, "coords"),
            ("coords empty", {"coords": []}, "coords"),
            ("coords item len", {"coords": [(0, 0, 740)]}, "coords"),
            ("coords float item", {"coords": [(0, 0, 740.5, 740)]}, "coords"),
            ("coords out of bounds", {"coords": [(0, 0, 2049, 740)]}, "超出最终图"),
            ("coords reversed", {"coords": [(740, 0, 0, 740)]}, "超出最终图"),
            ("coords bigger than tile", {"coords": [(0, 0, 741, 740)]}, "大于块尺寸"),
        ]
        for label, overrides, pattern in cases:
            with self.subTest(case=label):
                info = _make_tile_info()
                info.update(overrides)
                with self.assertRaisesRegex(ValueError, pattern):
                    at.validate_tile_info(info)

    def test_inconsistent_geometry_rejected(self):
        info = _make_tile_info()
        with self.assertRaisesRegex(ValueError, "不能大于最终图"):
            at.validate_tile_info(dict(
                info, final_width=10, final_height=10, coords=[(0, 0, 10, 10)]
            ))
        with self.assertRaisesRegex(ValueError, "必须小于块尺寸"):
            at.validate_tile_info(dict(info, overlap=info["tile_width"]))

    def test_version_handling(self):
        legacy = _make_tile_info()
        legacy.pop("version")
        self.assertEqual(at.validate_tile_info(legacy)["version"], 1)

        future = _make_tile_info(version=at.TILE_INFO_VERSION + 1)
        with self.assertRaisesRegex(ValueError, "高于当前插件支持的版本"):
            at.validate_tile_info(future)

        for bad in (0, -1, "1", True, 1.5):
            with self.subTest(version=bad):
                info = _make_tile_info()
                info["version"] = bad
                with self.assertRaisesRegex(ValueError, "version"):
                    at.validate_tile_info(info)

    def test_merge_rejects_bad_params_before_processing_tiles(self):
        info = _make_tile_info()
        bad_info = dict(info)
        bad_info.pop("final_height")
        with self.assertRaisesRegex(ValueError, "final_height"):
            at._merge_impl(None, bad_info)
        with self.assertRaisesRegex(TypeError, "tile_info"):
            at._merge_impl(None, None)
        with self.assertRaisesRegex(ValueError, "blend_mode"):
            at._merge_impl(None, info, "linear", 1.0)
        for bad_feather in (1.5, -0.1, float("nan"), True, "x"):
            with self.subTest(feather=bad_feather):
                with self.assertRaisesRegex(ValueError, "feather_strength"):
                    at._merge_impl(None, info, "sine", bad_feather)


if __name__ == "__main__":
    unittest.main(verbosity=2)
