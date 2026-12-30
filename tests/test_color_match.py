"""tile_color_match.py 的回归测试（需要真实 torch；缺少时自动跳过）。

运行：python tests/test_color_match.py
"""
import os
import sys
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

try:
    import torch
    import torch.nn.functional as F
except ModuleNotFoundError:  # 无 torch 的环境（如仅装了纯 Python 的 CI）跳过
    torch = None
    F = None


def _common_upscale(samples, width, height, upscale_method, crop):
    """测试用 common_upscale 替身：按 upscale_method 做 4D 插值。"""
    mode = {
        "nearest": "nearest",
        "nearest-exact": "nearest",
        "bilinear": "bilinear",
        "bicubic": "bicubic",
        "area": "area",
        "lanczos": "bicubic",
    }.get(upscale_method, "bilinear")
    kwargs = {} if mode in ("nearest", "area") else {"align_corners": False}
    return F.interpolate(samples, size=(int(height), int(width)), mode=mode, **kwargs)


if torch is not None:
    # 临时注入 comfy 替身完成模块导入，随后恢复 sys.modules，避免污染同进程的其它测试。
    _stubs = {}
    comfy_stub = types.ModuleType("comfy")
    utils_stub = types.ModuleType("comfy.utils")
    utils_stub.common_upscale = _common_upscale
    _stubs["comfy"] = comfy_stub
    _stubs["comfy.utils"] = utils_stub
    _missing = object()
    _previous = {name: sys.modules.get(name, _missing) for name in _stubs}
    sys.modules.update(_stubs)
    try:
        if ROOT not in sys.path:
            sys.path.insert(0, ROOT)
        import adaptive_tile as at
        import tile_color_match as cm
    finally:
        for name, old in _previous.items():
            if old is _missing:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old
else:
    at = None
    cm = None


def _make_base(width=192, height=192):
    """平滑渐变底图，数值保持在 0.12–0.80，便于色差扰动后仍不截断。"""
    yy, xx = torch.meshgrid(
        torch.linspace(0.0, 1.0, height),
        torch.linspace(0.0, 1.0, width),
        indexing="ij",
    )
    red = 0.12 + 0.66 * xx
    green = 0.12 + 0.66 * yy
    blue = 0.12 + 0.34 * (xx + yy)
    return torch.stack([red, green, blue], dim=-1).unsqueeze(0).float()


def _split(image, **overrides):
    kwargs = dict(
        base_tile=96, base_overlap=16, max_tiles=2,
        overlap_div_x=8, overlap_div_y=8,
    )
    kwargs.update(overrides)
    node = at.AdaptiveTileSplit()
    tiles, tile_info, _ = node.split(image, **kwargs)
    return tiles, tile_info


def _corrupt(tiles):
    """给每块叠加不同的增益 / 偏置，模拟模型链导致的块间色差。"""
    gains = [0.84, 1.10, 0.92, 1.06]
    biases = [0.03, -0.025, 0.015, -0.02]
    frames = []
    for index in range(tiles.shape[0]):
        gain = gains[index % len(gains)]
        bias = biases[index % len(biases)]
        frames.append(tiles[index:index + 1] * gain + bias)
    return torch.cat(frames, dim=0)


def _merge(tiles, tile_info, feather=1.0):
    merged, _ = at._merge_impl(tiles, tile_info, "sine", feather)
    return merged


@unittest.skipIf(torch is None, "需要 torch（ComfyUI 自带依赖）")
class TestTileColorMatch(unittest.TestCase):

    def setUp(self):
        torch.manual_seed(0)
        self.base = _make_base()
        self.tiles, self.tile_info = _split(self.base)
        self.corrupt = _corrupt(self.tiles)
        self.baseline_mae = (_merge(self.corrupt, self.tile_info) - self.base).abs().mean().item()
        self.assertTrue(self.baseline_mae > 0.01, self.baseline_mae)

    # ---------- 参考图对齐 ----------

    def test_reference_restores_corrupted_tiles(self):
        node = cm.AdaptiveTileColorMatch()
        corrected, info = node.match(
            self.corrupt, self.tile_info, "reference", 1.0, self.base,
        )
        self.assertEqual(tuple(corrected.shape), tuple(self.corrupt.shape))
        self.assertIn("参考图对齐", info)
        self.assertIn("参考图 192x192", info)
        # 校正结果应几乎还原为原始块（允许浮点误差）。
        mae_tiles = (corrected - self.tiles).abs().mean().item()
        self.assertLess(mae_tiles, 1e-3, mae_tiles)
        merged = _merge(corrected, self.tile_info)
        mae = (merged - self.base).abs().mean().item()
        self.assertLess(mae, self.baseline_mae * 0.2, (mae, self.baseline_mae))

    def test_auto_uses_reference_when_provided(self):
        node = cm.AdaptiveTileColorMatch()
        corrected, info = node.match(self.corrupt, self.tile_info, "auto", 1.0, self.base)
        self.assertIn("参考图对齐", info)
        self.assertNotIn("回退", info)
        manual, _ = node.match(self.corrupt, self.tile_info, "reference", 1.0, self.base)
        self.assertTrue(torch.allclose(corrected, manual))

    def test_reference_falls_back_to_overlap_without_reference(self):
        node = cm.AdaptiveTileColorMatch()
        corrected, info = node.match(self.corrupt, self.tile_info, "reference", 1.0, None)
        self.assertIn("重叠区自洽", info)
        self.assertIn("未接入 reference", info)
        self.assertEqual(tuple(corrected.shape), tuple(self.corrupt.shape))

    def test_reference_is_resized_when_smaller(self):
        small_ref = F.interpolate(
            self.base.movedim(-1, 1), size=(96, 96), mode="bilinear", align_corners=False,
        ).movedim(1, -1)
        node = cm.AdaptiveTileColorMatch()
        corrected, info = node.match(self.corrupt, self.tile_info, "reference", 1.0, small_ref)
        self.assertIn("参考图 96x96", info)
        mae = (_merge(corrected, self.tile_info) - self.base).abs().mean().item()
        self.assertLess(mae, self.baseline_mae * 0.3, (mae, self.baseline_mae))

    def test_reference_channel_mismatch_keeps_extra_channels(self):
        tiles_rgba = torch.cat([self.corrupt, torch.ones_like(self.corrupt[..., :1])], dim=-1)
        info_tiles = dict(self.tile_info)
        node = cm.AdaptiveTileColorMatch()
        corrected, _ = node.match(tiles_rgba, info_tiles, "reference", 1.0, self.base)
        self.assertEqual(corrected.shape[-1], 4)
        self.assertTrue(torch.allclose(corrected[..., 3], torch.ones_like(corrected[..., 3])))
        mae = (corrected[..., :3] - self.tiles).abs().mean().item()
        self.assertLess(mae, 1e-3, mae)

    def test_constant_tile_only_adjusts_bias(self):
        tile = torch.full((1, 8, 8, 3), 0.5)
        target = torch.full((1, 8, 8, 3), 0.25)
        out, gain, bias = cm._match_frame(tile, target, 1.0)
        self.assertTrue(torch.allclose(gain, torch.ones(3)), gain)
        self.assertTrue(torch.allclose(bias, torch.full((3,), -0.25)), bias)
        self.assertTrue(torch.allclose(out, target))

    def test_gain_is_clamped(self):
        tile = torch.full((1, 8, 8, 3), 0.1)
        tile[:, :, :4, :] = 0.2
        target = torch.full((1, 8, 8, 3), 0.1)
        target[:, :, :4, :] = 0.9  # 目标方差远超输入，要求增益 > 1，需被限幅
        _, gain, _ = cm._match_frame(tile, target, 1.0)
        self.assertTrue(torch.all(gain <= cm.GAIN_LIMIT + 1e-6), gain)
        self.assertTrue(torch.all(gain >= 1.0 / cm.GAIN_LIMIT - 1e-6), gain)

    # ---------- 重叠区自洽 ----------

    def test_overlap_reduces_seams_without_reference(self):
        node = cm.AdaptiveTileColorMatch()
        corrected, info = node.match(self.corrupt, self.tile_info, "overlap", 1.0)
        self.assertIn("重叠区自洽", info)
        self.assertIn("重叠对", info)
        self.assertNotIn("回退", info)
        merged = _merge(corrected, self.tile_info)
        mae = (merged - self.base).abs().mean().item()
        self.assertLess(mae, self.baseline_mae * 0.45, (mae, self.baseline_mae))
        # 整体亮度不应明显漂移（正则项生效）。
        shift = (merged.mean(dim=(1, 2)) - self.base.mean(dim=(1, 2))).abs().max().item()
        self.assertLess(shift, 0.03, shift)

    def test_overlap_makes_neighbour_overlap_statistics_match(self):
        node = cm.AdaptiveTileColorMatch()
        corrected, _ = node.match(self.corrupt, self.tile_info, "overlap", 1.0)
        coords = self.tile_info["coords"]
        overlap = self.tile_info["overlap"]
        # 任意两个横向相邻块的重叠区域，校正后均值应基本一致。
        for i in range(len(coords)):
            ax0, ay0, ax1, ay1 = coords[i]
            for j in range(i + 1, len(coords)):
                bx0, by0, bx1, by1 = coords[j]
                ox0, oy0 = max(ax0, bx0), max(ay0, by0)
                ox1, oy1 = min(ax1, bx1), min(ay1, by1)
                if ox1 <= ox0 or oy1 <= oy0:
                    continue
                ix0, iy0, ix1, iy1 = cm._local_rect(
                    coords[i], (ox0, oy0, ox1, oy1), corrected.shape[1], corrected.shape[2],
                )
                jx0, jy0, jx1, jy1 = cm._local_rect(
                    coords[j], (ox0, oy0, ox1, oy1), corrected.shape[1], corrected.shape[2],
                )
                mu_i = corrected[i, iy0:iy1, ix0:ix1, :].mean(dim=(0, 1))
                mu_j = corrected[j, jy0:jy1, jx0:jx1, :].mean(dim=(0, 1))
                # 校正前差值明显，校正后应显著缩小。
                raw_i = self.corrupt[i, iy0:iy1, ix0:ix1, :].mean(dim=(0, 1))
                raw_j = self.corrupt[j, jy0:jy1, jx0:jx1, :].mean(dim=(0, 1))
                self.assertLess(
                    (mu_i - mu_j).abs().max().item(),
                    (raw_i - raw_j).abs().max().item() * 0.3 + 1e-3,
                )
        self.assertGreater(overlap, 0)

    def test_overlap_solver_failure_falls_back_to_identity(self):
        node = cm.AdaptiveTileColorMatch()
        with mock.patch.object(
            torch.linalg, "solve", side_effect=RuntimeError("mock singular")
        ):
            corrected, info = node.match(self.corrupt, self.tile_info, "overlap", 1.0)
        self.assertTrue(torch.allclose(corrected, self.corrupt, atol=1e-6))
        self.assertIn("回退为恒等变换", info)

    def test_overlap_solver_non_finite_result_falls_back_to_identity(self):
        node = cm.AdaptiveTileColorMatch()

        def nan_solve(mat, vector):
            return torch.full_like(vector, float("nan"))

        with mock.patch.object(torch.linalg, "solve", side_effect=nan_solve):
            corrected, info = node.match(self.corrupt, self.tile_info, "overlap", 1.0)
        self.assertTrue(torch.allclose(corrected, self.corrupt, atol=1e-6))
        self.assertIn("回退为恒等变换", info)

    def test_overlap_transform_rejects_inconsistent_shapes(self):
        tiles = [torch.zeros(1, 4, 4, 3), torch.zeros(1, 5, 4, 3)]
        with self.assertRaisesRegex(ValueError, "块尺寸一致"):
            cm._overlap_transform(tiles, [(0, 0, 4, 4), (4, 0, 8, 4)])
        with self.assertRaisesRegex(ValueError, "块数量不足"):
            cm._overlap_transform([torch.zeros(1, 4, 4, 3)], [(0, 0, 4, 4), (4, 0, 8, 4)])

    def test_list_solver_failure_keeps_list_and_input(self):
        """List 链路求解抛异常：输出仍为逐块 list，数值与输入一致并提示回退。"""
        node = cm.AdaptiveTileColorMatch()
        list_tiles = [self.corrupt[i:i + 1] for i in range(self.corrupt.shape[0])]
        with mock.patch.object(
            torch.linalg, "solve", side_effect=RuntimeError("mock singular")
        ):
            out, info = node.match(
                list_tiles, [self.tile_info], ["overlap"], [1.0],
            )
        self.assertIsInstance(out, list)
        self.assertEqual(len(out), len(list_tiles))
        for index, (got, expected) in enumerate(zip(out, list_tiles)):
            self.assertEqual(tuple(got.shape), tuple(expected.shape), index)
            self.assertTrue(torch.equal(got, expected), index)
        self.assertIn("回退为恒等变换", info)

    def test_list_non_finite_solution_has_no_nan_or_inf(self):
        """List 链路求解返回 NaN：回退恒等，输出不含 NaN / Inf，且仍为 list。"""
        def nan_solve(mat, vector):
            return torch.full_like(vector, float("nan"))

        node = cm.AdaptiveTileColorMatch()
        list_tiles = [self.corrupt[i:i + 1] for i in range(self.corrupt.shape[0])]
        with mock.patch.object(torch.linalg, "solve", side_effect=nan_solve):
            out, info = node.match(
                list_tiles, [self.tile_info], ["overlap"], [1.0],
            )
        self.assertIsInstance(out, list)
        self.assertEqual(len(out), len(list_tiles))
        for index, (got, expected) in enumerate(zip(out, list_tiles)):
            self.assertTrue(torch.isfinite(got).all(), index)
            self.assertTrue(torch.equal(got, expected), index)
        self.assertIn("回退为恒等变换", info)

    def test_multi_batch_partial_fallback_preserves_failed_batch(self):
        """多 batch 仅第二批求解失败：失败批原样保留，另一批正常校正。"""
        base = torch.cat([self.base, self.base.flip(-1)], dim=0)
        tiles, tile_info = _split(base)
        self.assertEqual(tile_info["batch_size"], 2)
        corrupt = _corrupt(tiles)
        positions = len(tile_info["coords"])
        node = cm.AdaptiveTileColorMatch()
        real_solve = torch.linalg.solve
        calls = {"count": 0}

        def flaky_solve(mat, vector):
            calls["count"] += 1
            if calls["count"] == 2:
                raise RuntimeError("mock singular on second batch")
            return real_solve(mat, vector)

        with mock.patch.object(torch.linalg, "solve", side_effect=flaky_solve):
            corrected, info = node.match(corrupt, tile_info, "overlap", 1.0)
        self.assertEqual(calls["count"], 2)
        self.assertTrue(torch.isfinite(corrected).all())
        # 第一批正常求解，与独立单批调用一致
        first_normal, _ = node.match(
            corrupt[:positions], dict(tile_info, batch_size=1), "overlap", 1.0,
        )
        self.assertTrue(torch.allclose(corrected[:positions], first_normal))
        # 第二批求解失败：按输入原样透传
        self.assertTrue(torch.equal(corrected[positions:], corrupt[positions:]))
        # 两个 batch 共用一段提示，只出现一次
        self.assertEqual(info.count("回退为恒等变换"), 1)

    def test_multi_batch_all_fallback_passthrough_with_single_note(self):
        """多 batch 全部求解失败：整批原样透传，提示只出现一次，无增益统计。"""
        base = torch.cat([self.base, self.base.flip(-1)], dim=0)
        tiles, tile_info = _split(base)
        corrupt = _corrupt(tiles)
        node = cm.AdaptiveTileColorMatch()
        with mock.patch.object(
            torch.linalg, "solve", side_effect=RuntimeError("mock singular")
        ):
            corrected, info = node.match(corrupt, tile_info, "overlap", 1.0)
        self.assertEqual(tuple(corrected.shape), tuple(corrupt.shape))
        self.assertTrue(torch.equal(corrected, corrupt))
        self.assertEqual(info.count("回退为恒等变换"), 1)
        self.assertNotIn("增益 ", info)
        self.assertNotIn("偏置 ", info)

    def test_overlap_dtype_overflow_after_cast_falls_back_to_identity(self):
        """float64 下有限但转 float16 溢出的解：回退恒等，不得被 clamp 成全 1。"""
        tiles16 = self.corrupt.to(torch.float16)
        node = cm.AdaptiveTileColorMatch()

        def huge_solve(mat, vector):
            return torch.full_like(vector, 1e6)

        with mock.patch.object(torch.linalg, "solve", side_effect=huge_solve):
            corrected, info = node.match(tiles16, self.tile_info, "overlap", 1.0)
        self.assertEqual(corrected.dtype, torch.float16)
        self.assertTrue(torch.isfinite(corrected).all())
        self.assertTrue(torch.equal(corrected, tiles16))
        self.assertIn("回退为恒等变换", info)
        self.assertNotIn("inf", info)

        # 对照：未 mock 时 float16 正常求解，不应触发回退
        normal, normal_info = node.match(tiles16, self.tile_info, "overlap", 1.0)
        self.assertEqual(normal.dtype, torch.float16)
        self.assertTrue(torch.isfinite(normal).all())
        self.assertNotIn("回退为恒等变换", normal_info)

    def test_single_tile_skips_gracefully(self):
        base = _make_base(64, 64)
        tiles, tile_info = _split(base, base_tile=1024, max_tiles=1)
        self.assertEqual(tiles.shape[0], 1)
        corrupt = tiles * 1.2 + 0.03
        node = cm.AdaptiveTileColorMatch()
        corrected, info = node.match(corrupt, tile_info, "overlap", 1.0)
        self.assertTrue(torch.allclose(corrected, corrupt, atol=1e-6))
        self.assertIn("没有可用的重叠区域", info)

    def test_no_overlap_tiles_are_not_changed(self):
        base = _make_base(64, 64)
        tiles, tile_info = _split(
            base, base_tile=32, base_overlap=0, max_tiles=2,
            overlap_div_x=64, overlap_div_y=64,
        )
        self.assertEqual(tile_info["overlap"], 0)
        self.assertEqual(tiles.shape[0], 4)
        corrupt = tiles * 0.9 + 0.02
        node = cm.AdaptiveTileColorMatch()
        corrected, info = node.match(corrupt, tile_info, "overlap", 1.0)
        self.assertTrue(torch.allclose(corrected, corrupt, atol=1e-6))
        self.assertIn("没有可用的重叠区域", info)

    # ---------- 阶段 C：严格解包 / 共享校验 / 行为回归 ----------

    def test_list_node_strictly_unwraps_single_value_inputs(self):
        node = cm.AdaptiveTileColorMatch()
        list_tiles = [self.corrupt[i:i + 1] for i in range(self.corrupt.shape[0])]
        cases = {
            "tile_info": [self.tile_info, self.tile_info],
            "method": ["auto", "overlap"],
            "strength": [1.0, 0.5],
            "reference": [self.base, self.base],
            "output_scale": ["split", "auto"],
            "resample_method": ["lanczos", "bilinear"],
        }
        for name, value in cases.items():
            with self.subTest(field=name):
                kwargs = {"tiles": list_tiles, "tile_info": [self.tile_info]}
                kwargs[name] = value
                with self.assertRaisesRegex(ValueError, f"{name} 只接受单个输入值"):
                    node.match(**kwargs)

        # reference 收到多元素 List 时追加可操作的接法指引（解包行为不变）
        with self.assertRaises(ValueError) as ctx:
            node.match(
                list_tiles, [self.tile_info], ["reference"], [1.0],
                [self.base, self.base],
            )
        message = str(ctx.exception)
        self.assertIn("reference 只接受单个输入值，但收到 2 个元素。", message)
        self.assertIn("Load Image", message)
        self.assertIn("AdaptiveTileSplitList", message)
        self.assertIn("AdaptiveTileMerge", message)

        # 空 list：tile_info 必须报错，其余单值回落到默认值
        with self.assertRaisesRegex(ValueError, "tile_info 需要一个输入值"):
            node.match(list_tiles, [])
        out, info = node.match(
            list_tiles, [self.tile_info], [], [], [], [], [],
        )
        batch_out, batch_info = cm.AdaptiveTileColorMatch().match(
            self.corrupt, self.tile_info,
        )
        self.assertEqual(info, batch_info)
        self.assertTrue(torch.allclose(torch.cat(out, dim=0), batch_out))

        # 空 reference 等价于未接入参考图
        out_ref, info_ref = node.match(
            list_tiles, [self.tile_info], ["reference"], [1.0], [],
        )
        self.assertIn("未接入 reference", info_ref)
        self.assertTrue(torch.allclose(torch.cat(out_ref, dim=0), batch_out))
        self.assertFalse(hasattr(cm, "_unwrap"))

    def test_batch_and_list_equivalent_across_modes_and_strengths(self):
        """结构整理后 batch / list 的输出形状、dtype、device、info 与数值一致。"""
        list_tiles = [self.corrupt[i:i + 1] for i in range(self.corrupt.shape[0])]
        cases = [
            ("reference", 1.0, self.base),
            ("reference", 0.5, self.base),
            ("overlap", 1.0, None),
            ("auto", 1.0, self.base),
            ("auto", 1.0, None),
            ("overlap", 0.0, None),
        ]
        node = cm.AdaptiveTileColorMatch()
        for method, strength, reference in cases:
            with self.subTest(
                method=method, strength=strength, has_reference=reference is not None
            ):
                # 裸张量直接调用：batch 语义，张量进 → 张量出
                batch_out, batch_info = node.match(
                    self.corrupt, self.tile_info, method, strength, reference,
                )
                # ComfyUI 形态（单值参数包成 list）：List 语义，逐块 list 出
                list_out, list_info = node.match(
                    list_tiles, [self.tile_info], [method], [strength],
                    [reference] if reference is not None else None,
                )
                self.assertEqual(batch_info, list_info)
                self.assertIsInstance(list_out, list)
                self.assertEqual(len(list_out), len(list_tiles))
                joined = torch.cat(list_out, dim=0)
                self.assertEqual(tuple(joined.shape), tuple(batch_out.shape))
                self.assertEqual(joined.dtype, batch_out.dtype)
                self.assertEqual(joined.device, batch_out.device)
                self.assertTrue(torch.allclose(joined, batch_out))

    def test_shared_validation_rejects_bad_options(self):
        node = cm.AdaptiveTileColorMatch()
        with self.assertRaisesRegex(ValueError, "output_scale 必须是"):
            node.match(self.corrupt, self.tile_info, "overlap", 1.0, None, "bogus")
        with self.assertRaisesRegex(ValueError, "resample_method 必须是"):
            node.match(
                self.corrupt, self.tile_info, "overlap", 1.0, None, "split", "bogus"
            )
        for bad in (float("inf"), float("-inf"), 1.5, -0.1, True, "x", None):
            with self.subTest(strength=bad):
                with self.assertRaisesRegex(ValueError, "strength"):
                    node.match(self.corrupt, self.tile_info, "overlap", bad)

    # ---------- 强度与通用边界 ----------

    def test_strength_zero_returns_input_unchanged(self):
        node = cm.AdaptiveTileColorMatch()
        unchanged, info = node.match(self.corrupt, self.tile_info, "overlap", 0.0)
        self.assertTrue(torch.equal(unchanged, self.corrupt))
        self.assertIn("关闭", info)
        self.assertIn("未做校正", info)

    def test_strength_is_linear_blend(self):
        node = cm.AdaptiveTileColorMatch()
        full, _ = node.match(self.corrupt, self.tile_info, "reference", 1.0, self.base)
        half, _ = node.match(self.corrupt, self.tile_info, "reference", 0.5, self.base)
        expected = self.corrupt + 0.5 * (full - self.corrupt)
        self.assertTrue(torch.allclose(half, expected, atol=1e-4))

    def test_tile_count_mismatch_raises(self):
        node = cm.AdaptiveTileColorMatch()
        with self.assertRaises(ValueError):
            node.match(self.corrupt[:3], self.tile_info, "overlap", 1.0)

    def test_batch_size_greater_than_one(self):
        base = torch.cat([self.base, self.base.flip(-1)], dim=0)
        tiles, tile_info = _split(base)
        self.assertEqual(tile_info["batch_size"], 2)
        self.assertEqual(tiles.shape[0], 8)
        corrupt = _corrupt(tiles)
        node = cm.AdaptiveTileColorMatch()
        corrected, info = node.match(corrupt, tile_info, "reference", 1.0, base)
        self.assertEqual(tuple(corrected.shape), tuple(corrupt.shape))
        self.assertLess((corrected - tiles).abs().mean().item(), 1e-3)
        # 单帧参考图可广播到多 batch，不视为异常。
        corrected_b1, info_b1 = node.match(corrupt, tile_info, "reference", 1.0, self.base[0:1])
        self.assertEqual(tuple(corrected_b1.shape), tuple(corrupt.shape))
        self.assertNotIn("不一致", info_b1)
        self.assertTrue(torch.isfinite(corrected_b1).all())
        # 参考图 batch 既不是 1 也不等于分块 batch 时，按序号循环取帧并在 info 里说明。
        ref_three = torch.cat([self.base, self.base.flip(-1), self.base], dim=0)
        _, info_b3 = node.match(corrupt, tile_info, "reference", 1.0, ref_three)
        self.assertIn("不一致", info_b3)
        positions = len(tile_info["coords"])
        merged0 = _merge(corrected_b1[:positions], dict(tile_info, batch_size=1))
        base0 = self.base[0:1]
        self.assertLess((merged0 - base0).abs().mean().item(), self.baseline_mae * 0.35)

    def test_model_resized_tiles_keep_their_own_size(self):
        """模型链改变块分辨率后仍能校正，且输出保持输入块的实际尺寸。"""
        resized = F.interpolate(
            self.corrupt.movedim(-1, 1), size=(64, 64), mode="bilinear", align_corners=False,
        ).movedim(1, -1)
        node = cm.AdaptiveTileColorMatch()
        baseline = (_merge(resized, self.tile_info) - self.base).abs().mean().item()
        for method in ("reference", "overlap"):
            corrected, info = node.match(
                resized, self.tile_info, method, 1.0,
                self.base if method == "reference" else None,
            )
            self.assertEqual(tuple(corrected.shape), tuple(resized.shape), method)
            merged = _merge(corrected, self.tile_info)
            mae = (merged - self.base).abs().mean().item()
            self.assertLess(mae, baseline * 0.6, (method, mae, baseline, info))

    def test_output_scale_auto_preserves_upscaled_tile_size(self):
        """auto 模式：块被放大模型放大后，颜色匹配保持放大后的块尺寸并校正。"""
        # 模拟放大模型 2x：把块放大到 2 倍，参考图也用 2 倍分辨率。
        up = F.interpolate(
            self.corrupt.movedim(-1, 1), scale_factor=2.0, mode="bilinear",
            align_corners=False,
        ).movedim(1, -1)
        ref_up = F.interpolate(
            self.base.movedim(-1, 1), scale_factor=2.0, mode="bilinear",
            align_corners=False,
        ).movedim(1, -1)
        node = cm.AdaptiveTileColorMatch()
        for method in ("reference", "overlap"):
            corrected, info = node.match(
                up, self.tile_info, method, 1.0,
                ref_up if method == "reference" else None,
                "auto",
            )
            # 输出块尺寸应保持放大后的实际尺寸，而非缩回 tile_w x tile_h。
            self.assertEqual(tuple(corrected.shape), tuple(up.shape), method)
            self.assertIn("保留放大模型块尺寸", info)
            # reference 校正后每块应更接近参考图对应区域（用放大后的参考图裁切）。
            if method == "reference":
                ref_region = F.interpolate(
                    ref_up.movedim(-1, 1), size=(up.shape[1], up.shape[2]),
                    mode="bilinear", align_corners=False,
                ).movedim(1, -1)
                before = (up - ref_region).abs().mean().item()
                after = (corrected - ref_region).abs().mean().item()
                self.assertLess(after, before, (method, before, after))

    def test_output_scale_auto_batch_list_equivalent(self):
        """auto 模式下 batch 与 list 两条链路输出逐元素一致。"""
        up = F.interpolate(
            self.corrupt.movedim(-1, 1), scale_factor=2.0, mode="bilinear",
            align_corners=False,
        ).movedim(1, -1)
        ref_up = F.interpolate(
            self.base.movedim(-1, 1), scale_factor=2.0, mode="bilinear",
            align_corners=False,
        ).movedim(1, -1)
        batch_out, batch_info = cm.AdaptiveTileColorMatch().match(
            up, self.tile_info, "reference", 1.0, ref_up, "auto",
        )
        list_tiles = [up[i:i + 1] for i in range(up.shape[0])]
        list_out, list_info = cm.AdaptiveTileColorMatch().match(
            list_tiles, [self.tile_info], ["reference"], [1.0], [ref_up], ["auto"],
        )
        self.assertEqual(batch_info, list_info)
        self.assertTrue(torch.allclose(torch.cat(list_out, dim=0), batch_out))

    # ---------- 阶段 4：统一几何入口与 resample_method ----------

    def test_resample_method_validation_and_forwarding(self):
        with self.assertRaisesRegex(ValueError, "resample_method"):
            cm._color_match_core(
                self.corrupt, self.tile_info, "overlap", 1.0, None,
                False, "split", "bogus",
            )

        small_ref = F.interpolate(
            self.base.movedim(-1, 1), size=(96, 96), mode="bilinear", align_corners=False,
        ).movedim(1, -1)
        real_scale = cm._scale_image
        seen = []

        def spy(image, width, height, method):
            seen.append(method)
            return real_scale(image, width, height, method)

        with mock.patch.object(cm, "_scale_image", side_effect=spy):
            cm.AdaptiveTileColorMatch().match(
                self.corrupt, self.tile_info, "reference", 1.0, small_ref,
                "split", "nearest-exact",
            )
        self.assertTrue(seen)
        self.assertEqual(set(seen), {"nearest-exact"})

        # auto 取整场景：参考图缩放与 Region 目标尺寸适配都应使用指定方法。
        up = F.interpolate(
            self.corrupt.movedim(-1, 1), scale_factor=2.0, mode="bilinear",
            align_corners=False,
        ).movedim(1, -1)
        rounded = up[:, :-1, :, :]
        ref_up = F.interpolate(
            self.base.movedim(-1, 1), scale_factor=2.0, mode="bilinear",
            align_corners=False,
        ).movedim(1, -1)
        seen.clear()
        with mock.patch.object(cm, "_scale_image", side_effect=spy):
            cm.AdaptiveTileColorMatch().match(
                rounded, self.tile_info, "reference", 1.0, ref_up,
                "auto", "area",
            )
        self.assertTrue(seen)
        self.assertEqual(set(seen), {"area"})

    def test_merge_and_color_match_share_resolve_output_geometry(self):
        """Merge 与 ColorMatch 必须使用同一 geometry 结果（字段逐一相等）。"""
        changed = F.interpolate(
            self.corrupt.movedim(-1, 1), size=(64, 64), mode="bilinear",
            align_corners=False,
        ).movedim(1, -1)
        up = F.interpolate(
            self.corrupt.movedim(-1, 1), scale_factor=2.0, mode="bilinear",
            align_corners=False,
        ).movedim(1, -1)
        ref_up = F.interpolate(
            self.base.movedim(-1, 1), scale_factor=2.0, mode="bilinear",
            align_corners=False,
        ).movedim(1, -1)
        rounded = up[:, :-1, :, :]
        cases = [
            ("split_changed", changed, self.base, "split"),
            ("auto_2x", up, ref_up, "auto"),
            ("auto_rounding", rounded, ref_up, "auto"),
        ]
        real_resolve = cm._geometry.resolve_output_geometry
        for name, tiles, ref, output_scale in cases:
            with self.subTest(case=name):
                calls = []

                def spy(tile_info, in_h, in_w, scale_mode):
                    geom = real_resolve(tile_info, in_h, in_w, scale_mode)
                    calls.append((tile_info, in_h, in_w, scale_mode, geom))
                    return geom

                with mock.patch.object(
                    cm._geometry, "resolve_output_geometry", side_effect=spy
                ):
                    merged, _ = at.AdaptiveTileMerge().merge(
                        tiles, self.tile_info, "sine", 1.0, output_scale
                    )
                    matched, _ = cm.AdaptiveTileColorMatch().match(
                        tiles, self.tile_info, "reference", 1.0, ref, output_scale
                    )
                self.assertEqual(len(calls), 2)
                merge_call, match_call = calls
                self.assertEqual(merge_call[:4], match_call[:4])
                for key in (
                    "scale", "out_w", "out_h", "out_coords", "regions",
                    "has_actual_overlap",
                ):
                    self.assertEqual(
                        merge_call[4][key], match_call[4][key], (name, key)
                    )
                geom = merge_call[4]
                self.assertEqual(
                    tuple(merged.shape),
                    (1, geom["out_h"], geom["out_w"], 3),
                )
                self.assertEqual(tuple(matched.shape), tuple(tiles.shape))

    def test_output_scale_auto_rounding_batch_list_equivalent_with_resample(self):
        up = F.interpolate(
            self.corrupt.movedim(-1, 1), scale_factor=2.0, mode="bilinear",
            align_corners=False,
        ).movedim(1, -1)
        rounded = up[:, :-1, :, :]
        ref_up = F.interpolate(
            self.base.movedim(-1, 1), scale_factor=2.0, mode="bilinear",
            align_corners=False,
        ).movedim(1, -1)
        batch_out, batch_info = cm.AdaptiveTileColorMatch().match(
            rounded, self.tile_info, "reference", 1.0, ref_up, "auto", "bilinear",
        )
        list_tiles = [rounded[i:i + 1] for i in range(rounded.shape[0])]
        list_out, list_info = cm.AdaptiveTileColorMatch().match(
            list_tiles, [self.tile_info], ["reference"], [1.0], [ref_up],
            ["auto"], ["bilinear"],
        )
        self.assertEqual(batch_info, list_info)
        self.assertEqual(tuple(batch_out.shape), tuple(rounded.shape))
        self.assertIn("保留放大模型块尺寸", batch_info)
        self.assertTrue(torch.allclose(torch.cat(list_out, dim=0), batch_out))

    # ---------- 统一入口：Batch / List 双形态 ----------

    def test_list_node_matches_batch_node_and_feeds_unified_merge(self):
        node = cm.AdaptiveTileColorMatch()
        self.assertTrue(node.INPUT_IS_LIST)
        self.assertEqual(node.OUTPUT_IS_LIST, (True, False))
        self.assertEqual(node.FUNCTION, "match")

        batch_out, batch_info = node.match(self.corrupt, self.tile_info, "auto", 1.0, self.base)
        list_tiles = [self.corrupt[i:i + 1] for i in range(self.corrupt.shape[0])]
        list_out, list_info = node.match(
            list_tiles, [self.tile_info], ["auto"], [1.0], [self.base],
        )
        self.assertIsInstance(list_out, list)
        self.assertEqual(len(list_out), len(list_tiles))
        self.assertTrue(all(t.shape[0] == 1 for t in list_out))
        self.assertEqual(batch_info, list_info)
        self.assertTrue(torch.allclose(torch.cat(list_out, dim=0), batch_out))

        batch_merged = _merge(batch_out, self.tile_info)
        list_merged, _ = at.AdaptiveTileMerge().merge(
            list_out, [self.tile_info], ["sine"], [1.0],
        )
        self.assertTrue(torch.allclose(batch_merged, list_merged, atol=1e-6))

    def test_comfy_batch_input_returns_single_element_list(self):
        """ComfyUI Batch 链路：tiles 为 [batch_tensor] → 返回 [校正后整批张量]。"""
        node = cm.AdaptiveTileColorMatch()
        wrapped_out, info = node.match(
            [self.corrupt], [self.tile_info], ["overlap"], [1.0], None,
        )
        self.assertIsInstance(wrapped_out, list)
        self.assertEqual(len(wrapped_out), 1)
        batch_out, _ = node.match(self.corrupt, self.tile_info, "overlap", 1.0, None)
        self.assertTrue(torch.allclose(wrapped_out[0], batch_out))
        self.assertIn("重叠区自洽", info)

    def test_strength_zero_keeps_input_container(self):
        """strength=0 直通时 Batch 返回 [原张量]、List 返回原逐块视图列表。"""
        node = cm.AdaptiveTileColorMatch()
        batch_out, _ = node.match(
            [self.corrupt], [self.tile_info], ["overlap"], [0.0],
        )
        self.assertEqual(len(batch_out), 1)
        self.assertEqual(batch_out[0].data_ptr(), self.corrupt.data_ptr())

        list_tiles = [self.corrupt[i:i + 1] for i in range(self.corrupt.shape[0])]
        list_out, _ = node.match(
            list_tiles, [self.tile_info], ["overlap"], [0.0],
        )
        self.assertEqual(len(list_out), len(list_tiles))
        for index in range(len(list_tiles)):
            self.assertEqual(list_out[index].data_ptr(), list_tiles[index].data_ptr())

    def test_batch_tensor_wrapped_in_list_is_treated_as_batch(self):
        """ComfyUI Batch 链路把整批张量包成 [tensor]，按 Batch 处理并返回 [整批]（与直接调用结果一致）。"""
        node = cm.AdaptiveTileColorMatch()
        wrapped_out, info = node.match(
            [self.corrupt], [self.tile_info], ["overlap"], [1.0],
        )
        self.assertEqual(len(wrapped_out), 1)
        batch_out, _ = node.match(self.corrupt, self.tile_info, "overlap", 1.0, None)
        self.assertTrue(torch.allclose(wrapped_out[0], batch_out))
        self.assertIn("重叠区自洽", info)

    def test_auto_without_reference_uses_overlap(self):
        node = cm.AdaptiveTileColorMatch()
        corrected, info = node.match(self.corrupt, self.tile_info, "auto", 1.0, None)
        self.assertIn("重叠区自洽", info)
        mae = (_merge(corrected, self.tile_info) - self.base).abs().mean().item()
        self.assertLess(mae, self.baseline_mae * 0.45)

    # ---------- tile_info 校验 ----------

    def test_tile_info_carries_version(self):
        self.assertEqual(at.TILE_INFO_VERSION, 2)
        self.assertEqual(self.tile_info["version"], at.TILE_INFO_VERSION)

    def test_missing_tile_info_field_raises_friendly_error(self):
        for key in ("source_width", "coords", "tile_width"):
            with self.subTest(key=key):
                bad = dict(self.tile_info)
                bad.pop(key)
                with self.assertRaisesRegex(ValueError, key):
                    cm._color_match_core(self.corrupt, bad, "overlap", 1.0, None)
                with self.assertRaisesRegex(ValueError, key):
                    at._merge_impl(self.corrupt, bad, "sine", 1.0)

    def test_future_tile_info_version_rejected(self):
        bad = dict(self.tile_info, version=at.TILE_INFO_VERSION + 1)
        with self.assertRaisesRegex(ValueError, "高于当前插件支持的版本"):
            cm._color_match_core(self.corrupt, bad, "overlap", 1.0, None)
        with self.assertRaisesRegex(ValueError, "高于当前插件支持的版本"):
            at._merge_impl(self.corrupt, bad, "sine", 1.0)

    def test_v1_tile_info_rejected(self):
        """2.0 只接受 v2 纯几何元数据；v1 需重新运行 Split。"""
        legacy = dict(self.tile_info, version=1)
        with self.assertRaisesRegex(ValueError, "重新运行 AdaptiveTileSplit"):
            cm._color_match_core(self.corrupt, legacy, "overlap", 1.0, None)
        with self.assertRaisesRegex(ValueError, "重新运行 AdaptiveTileSplit"):
            at._merge_impl(self.corrupt, legacy, "sine", 1.0)

    def test_corrupted_coords_rejected(self):
        coords = list(self.tile_info["coords"])
        x0, y0, x1, y1 = coords[0]
        coords[0] = (x0, y0, x1 + 100000, y1)
        bad = dict(self.tile_info, coords=coords)
        with self.assertRaisesRegex(ValueError, "超出原图"):
            cm._color_match_core(self.corrupt, bad, "overlap", 1.0, None)
        with self.assertRaisesRegex(ValueError, "超出原图"):
            at._merge_impl(self.corrupt, bad, "sine", 1.0)

    def test_invalid_method_and_strength_raise(self):
        with self.assertRaisesRegex(ValueError, "method"):
            cm._color_match_core(self.corrupt, self.tile_info, "bogus", 1.0, None)
        for bad in (1.5, -0.1, float("nan"), True, "x"):
            with self.subTest(strength=bad):
                with self.assertRaisesRegex(ValueError, "strength"):
                    cm._color_match_core(self.corrupt, self.tile_info, "overlap", bad, None)

    # ---------- 注册信息 ----------

    def test_node_definitions_and_registration(self):
        batch = cm.AdaptiveTileColorMatch
        self.assertEqual(batch.RETURN_TYPES, ("IMAGE", "STRING"))
        self.assertEqual(batch.RETURN_NAMES, ("tiles", "info"))
        self.assertEqual(batch.FUNCTION, "match")
        inputs = batch.INPUT_TYPES()
        self.assertEqual(
            set(inputs["required"]),
            {"tiles", "tile_info", "method", "strength", "output_scale", "resample_method"},
        )
        self.assertEqual(list(inputs["required"])[-1], "resample_method")
        self.assertEqual(inputs["required"]["resample_method"][0], at.UPSCALE_METHODS)
        self.assertEqual(inputs["required"]["resample_method"][1]["default"], "lanczos")
        self.assertEqual(inputs["required"]["method"][0], ["auto", "reference", "overlap"])
        self.assertEqual(inputs["optional"]["reference"][0], "IMAGE")
        # 2.3 起统一入口：声明 INPUT_IS_LIST / OUTPUT_IS_LIST，兼容 Batch 与 List
        self.assertTrue(batch.INPUT_IS_LIST)
        self.assertEqual(batch.OUTPUT_IS_LIST, (True, False))
        self.assertFalse(hasattr(cm, "AdaptiveTileColorMatchList"))

        with open(os.path.join(ROOT, "__init__.py"), encoding="utf-8") as f:
            source = f.read()
        self.assertIn('"AdaptiveTileColorMatch": AdaptiveTileColorMatch', source)
        self.assertIn('"AdaptiveTileColorMatch": "分块颜色匹配', source)
        self.assertNotIn("AdaptiveTileColorMatchList", source)

    def test_overlap_gain_clamp_compensates_bias_to_preserve_mean(self):
        """P1-2：高增益 + 负偏置被限幅后按块均值补偿 bias，避免整块骤暗 / 截黑。"""
        tiles = torch.full((4, 96, 96, 3), 0.5, dtype=torch.float32)
        gain_raw = torch.full((4, 3), 2.5, dtype=torch.float32)
        bias_raw = torch.full((4, 3), -0.75, dtype=torch.float32)
        with mock.patch.object(cm, "_overlap_transform", return_value=(
            gain_raw, bias_raw, 4, 4, False,
        )):
            corrected, info = cm._color_match_core(
                tiles, self.tile_info, method="overlap", strength=1.0, as_list=True,
            )
        self.assertIn("增益已限幅并按块均值补偿偏置", info)
        for item in corrected:
            # 未补偿时 1.6 * 0.5 - 0.75 = 0.05；补偿后应仍等于 2.5 * 0.5 - 0.75 = 0.5。
            self.assertAlmostEqual(item.mean().item(), 0.5, places=4)

    def test_list_clamp_only_touches_modified_blocks(self):
        """P2-11：List 分支仅对实际校正块做 [0,1] 截断，跳过块复用原视图且保留原值。"""
        batch2, info2 = _split(torch.cat([self.base, self.base], dim=0))
        tiles = torch.cat([
            torch.full_like(batch2[:4], 0.8),
            torch.full_like(batch2[4:], 1.4),
        ], dim=0)
        gain = torch.full((4, 3), 2.0)
        bias = torch.zeros((4, 3))
        ident = torch.ones((4, 3))
        zero = torch.zeros((4, 3))
        calls = []

        def fake_overlap(tiles_b, coords):
            calls.append(len(tiles_b))
            if len(calls) == 1:
                return gain, bias, 4, 4, False
            return ident, zero, 0, 0, True

        frames = [tiles[i:i + 1] for i in range(tiles.shape[0])]
        with mock.patch.object(cm, "_overlap_transform", side_effect=fake_overlap):
            results, info = cm._color_match_core(
                frames, info2, method="overlap", strength=1.0, as_list=True,
            )
        self.assertIn("超出 [0,1] 的数值已截断", info)
        self.assertAlmostEqual(results[0].max().item(), 1.0, places=5)
        for index in (4, 5, 6, 7):
            # 跳过块复用原视图（共享 storage，不分配新张量），且合法 >1 值不被裁掉。
            self.assertEqual(results[index].data_ptr(), frames[index].data_ptr())
            self.assertAlmostEqual(results[index].max().item(), 1.4, places=5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
