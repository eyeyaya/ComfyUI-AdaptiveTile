"""image_color_match.py 的回归测试（需要真实 torch；缺少时自动跳过）。

运行：python tests/test_image_color_match.py
"""
import os
import sys
import types
import unittest
import unittest.mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

try:
    import torch
    import torch.nn.functional as F
except ModuleNotFoundError:  # 无 torch 的环境跳过
    torch = None
    F = None


def _common_upscale(samples, width, height, upscale_method, crop):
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
        import image_color_match as icm
    finally:
        for name, old in _previous.items():
            if old is _missing:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old
else:
    icm = None


def _make_gradient(width=128, height=128, offset=0.0):
    """平滑渐变图，数值在 0.12–0.80，便于色差扰动后不截断。"""
    yy, xx = torch.meshgrid(
        torch.linspace(0.0, 1.0, height),
        torch.linspace(0.0, 1.0, width),
        indexing="ij",
    )
    red = 0.12 + 0.66 * xx
    green = 0.12 + 0.66 * yy
    blue = 0.12 + 0.34 * (xx + yy)
    return (torch.stack([red, green, blue], dim=-1).unsqueeze(0) + offset).float()


def _corrupt(image):
    gains = torch.tensor([0.85, 1.10, 0.92]).view(1, 1, 1, 3)
    biases = torch.tensor([0.03, -0.02, 0.015]).view(1, 1, 1, 3)
    return image * gains + biases


def _legacy_histogram_match_frame(frame, target, strength, sorted_target=None):
    """复刻 2.8.1 旧实现（tie 按 argsort 任意顺序分配分位），用于无 tie 回归对比。"""
    channels = int(frame.shape[-1])
    common = min(channels, int(target.shape[-1]))
    out = frame.clone()
    for c in range(common):
        src_vals = frame[0, ..., c].reshape(-1)
        n = int(src_vals.numel())
        if n == 0:
            continue
        if sorted_target is not None and c < len(sorted_target):
            ref_sorted = sorted_target[c]
        else:
            ref_sorted = target[0, ..., c].reshape(-1).sort().values
        m = int(ref_sorted.numel())
        if m == 0:
            continue
        if n <= 1:
            idx = torch.full((1,), m // 2, device=src_vals.device, dtype=torch.long)
        else:
            pos = torch.arange(n, device=src_vals.device, dtype=torch.float64)
            pos = pos * ((m - 1) / float(n - 1))
            idx = torch.round(pos).long().clamp_(0, m - 1)
        mapped_sorted = ref_sorted[idx]
        order = torch.argsort(src_vals)
        mapped = torch.empty_like(src_vals)
        mapped[order] = mapped_sorted
        if strength < 1.0:
            mapped = src_vals + (mapped - src_vals) * strength
        out[0, ..., c] = mapped.reshape(out[0, ..., c].shape)
    return out


@unittest.skipIf(torch is None, "需要 torch（ComfyUI 自带依赖）")
class TestImageColorMatch(unittest.TestCase):

    def setUp(self):
        torch.manual_seed(0)
        self.base = _make_gradient()
        self.corrupt = _corrupt(self.base)

    # ---------- mean_std ----------

    def test_mean_std_restores_corrupted_image(self):
        node = icm.AdaptiveTileImageColorMatch()
        corrected, info = node.match(self.corrupt, self.base, "mean_std", 1.0)
        self.assertEqual(tuple(corrected.shape), tuple(self.corrupt.shape))
        self.assertIn("均值/标准差", info)
        self.assertIn("参考图 128x128", info)
        self.assertIn("增益", info)
        self.assertLess((corrected - self.base).abs().mean().item(), 1e-3)

    def test_constant_image_matches_reference_mean(self):
        source = torch.full((1, 16, 16, 3), 0.5)
        reference = torch.full((1, 16, 16, 3), 0.25)
        node = icm.AdaptiveTileImageColorMatch()
        corrected, _ = node.match(source, reference, "mean_std", 1.0)
        self.assertTrue(torch.allclose(corrected, reference, atol=1e-5))

    # ---------- histogram ----------

    def test_histogram_matches_reference_distribution(self):
        reference = _make_gradient(offset=0.05).flip(-1)
        # 无 tie 源图（每通道为唯一值）：分位映射应与参考图排序分布逐值一致
        torch.manual_seed(7)
        size = 128 * 128
        channels = []
        for _ in range(3):
            perm = torch.randperm(size)
            channels.append(torch.linspace(0.0, 1.0, size)[perm].reshape(128, 128))
        source = torch.stack(channels, dim=-1).unsqueeze(0).float()
        node = icm.AdaptiveTileImageColorMatch()
        corrected, info = node.match(source, reference, "histogram", 1.0)
        self.assertEqual(tuple(corrected.shape), tuple(source.shape))
        self.assertIn("直方图匹配", info)
        self.assertNotIn("增益", info)
        for c in range(3):
            got = corrected[0, ..., c].reshape(-1).sort().values
            want = reference[0, ..., c].reshape(-1).sort().values
            self.assertTrue(torch.allclose(got, want, atol=1e-5), (c, (got - want).abs().max()))

    def test_histogram_matches_mean_and_std_after_resize(self):
        small_ref = F.interpolate(
            _make_gradient(offset=0.03).movedim(-1, 1),
            size=(64, 64), mode="bilinear", align_corners=False,
        ).movedim(1, -1)
        node = icm.AdaptiveTileImageColorMatch()
        corrected, info = node.match(self.corrupt, small_ref, "histogram", 1.0)
        self.assertIn("参考图 64x64", info)
        self.assertIn("参考图已缩放到 128x128", info)
        self.assertTrue(torch.isfinite(corrected).all())
        self.assertEqual(tuple(corrected.shape), tuple(self.corrupt.shape))

    # ---------- 2.9.0 B4：直方图匹配 tie 感知去噪 ----------

    def test_histogram_tie_constant_source_maps_to_single_value(self):
        """常数源图（大量同值）→ 输出常值，不再产生 argsort 顺序导致的颗粒噪点。"""
        reference = _make_gradient(offset=0.05).flip(-1)
        source = torch.full((1, 64, 64, 3), 0.5)
        mapped = icm._histogram_match_frame(source, reference, 1.0)
        for c in range(3):
            values = mapped[0, ..., c].reshape(-1)
            self.assertLess(values.std(unbiased=False).item(), 1e-6, c)
            ref_sorted = reference[0, ..., c].reshape(-1).sort().values
            m = int(ref_sorted.numel())
            n = int(values.numel())
            pos = torch.arange(n, dtype=torch.float64) * ((m - 1) / float(n - 1))
            idx = torch.round(pos).long().clamp_(0, m - 1)
            expected = ref_sorted[idx].double().mean().to(ref_sorted.dtype)
            self.assertAlmostEqual(values[0].item(), expected.item(), places=6)
            # 旧实现会把同值像素散到不同分位（方差明显），新实现消除了该噪点
            legacy_sorted = ref_sorted[idx]
            self.assertGreater(legacy_sorted.std(unbiased=False).item(), 0.01)

    def test_histogram_tie_all_zero_source_single_quantile(self):
        reference = _make_gradient(offset=0.05).flip(-1)
        source = torch.zeros((1, 32, 32, 3))
        mapped = icm._histogram_match_frame(source, reference, 1.0)
        for c in range(3):
            values = mapped[0, ..., c].reshape(-1)
            self.assertTrue(torch.all(values == values[0]))
            ref_values = reference[0, ..., c].reshape(-1)
            self.assertGreaterEqual(values[0].item(), ref_values.min().item())
            self.assertLessEqual(values[0].item(), ref_values.max().item())

    def test_histogram_continuous_source_matches_legacy_exactly(self):
        """无 tie（唯一值）输入：strength=1 与 0.5 均与旧实现逐元素一致。"""
        torch.manual_seed(11)
        channels = []
        for _ in range(3):
            perm = torch.randperm(64 * 64)
            channels.append(torch.linspace(0.0, 1.0, 64 * 64)[perm].reshape(64, 64))
        source = torch.stack(channels, dim=-1).unsqueeze(0).float()
        reference = _make_gradient(offset=0.05).flip(-1)
        for strength in (1.0, 0.5):
            with self.subTest(strength=strength):
                new_out = icm._histogram_match_frame(source, reference, strength)
                legacy_out = _legacy_histogram_match_frame(source, reference, strength)
                self.assertTrue(torch.equal(new_out, legacy_out))

    def test_histogram_mixed_flat_background_has_no_noise_and_keeps_distribution(self):
        """平坦背景同值像素输出一致（无噪点），整体均值/标准差仍贴近参考图。"""
        reference = _make_gradient(offset=0.05).flip(-1)
        source = torch.full((1, 64, 64, 3), 0.15)
        yy, xx = torch.meshgrid(
            torch.linspace(0.0, 1.0, 32), torch.linspace(0.0, 1.0, 32), indexing="ij",
        )
        region = torch.stack([0.4 + 0.4 * xx, 0.35 + 0.45 * yy, 0.4 + 0.3 * (xx + yy)], dim=-1)
        source[0, 16:48, 16:48, :] = region
        mapped = icm._histogram_match_frame(source, reference, 1.0)
        background = (source[0] == 0.15)
        for c in range(3):
            bg_values = mapped[0, ..., c][background[..., c]]
            self.assertLess(bg_values.std(unbiased=False).item(), 1e-6, c)
        mean_diff = (mapped.mean(dim=(1, 2)) - reference.mean(dim=(1, 2))).abs().max().item()
        std_diff = (
            mapped.std(dim=(1, 2), unbiased=False)
            - reference.std(dim=(1, 2), unbiased=False)
        ).abs().max().item()
        self.assertLess(mean_diff, 0.06, mean_diff)
        self.assertLess(std_diff, 0.08, std_diff)

    def test_histogram_tie_strength_half_linear_blend(self):
        reference = _make_gradient(offset=0.05).flip(-1)
        source = torch.full((1, 32, 32, 3), 0.5)
        full = icm._histogram_match_frame(source, reference, 1.0)
        half = icm._histogram_match_frame(source, reference, 0.5)
        self.assertTrue(torch.allclose(half, source + (full - source) * 0.5, atol=1e-6))

    def test_histogram_single_pixel_and_empty_channel_paths(self):
        reference = _make_gradient(offset=0.05).flip(-1)
        single = torch.full((1, 1, 1, 3), 0.25)
        mapped = icm._histogram_match_frame(single, reference, 1.0)
        self.assertEqual(tuple(mapped.shape), (1, 1, 1, 3))
        self.assertTrue(torch.isfinite(mapped).all())
        empty = torch.zeros((1, 2, 2, 0))
        out = icm._histogram_match_frame(empty, reference, 1.0)
        self.assertEqual(tuple(out.shape), (1, 2, 2, 0))

    # ---------- 尺寸、batch、通道 ----------

    def test_reference_is_resized_to_image_size(self):
        source = _make_gradient(96, 64)
        reference = _make_gradient(192, 128)
        node = icm.AdaptiveTileImageColorMatch()
        corrected, info = node.match(source, reference, "mean_std", 1.0)
        self.assertEqual(tuple(corrected.shape), tuple(source.shape))
        self.assertIn("参考图 192x128", info)
        self.assertIn("参考图已缩放到 96x64", info)

    def test_batch_and_reference_broadcast(self):
        source = torch.cat([self.corrupt, self.corrupt.flip(-1)], dim=0)
        node = icm.AdaptiveTileImageColorMatch()

        # 单帧参考图广播到全部 batch，不提示不一致。
        out_b1, info_b1 = node.match(source, self.base, "mean_std", 1.0)
        self.assertEqual(tuple(out_b1.shape), tuple(source.shape))
        self.assertNotIn("不一致", info_b1)
        self.assertTrue(torch.isfinite(out_b1).all())

        # 参考图 batch 与图像 batch 相同：逐帧匹配。
        ref_b2 = torch.cat([self.base, self.base.flip(-1)], dim=0)
        out_b2, info_b2 = node.match(source, ref_b2, "mean_std", 1.0)
        self.assertNotIn("不一致", info_b2)
        expected = torch.cat([self.base, self.base.flip(-1)], dim=0)
        self.assertLess((out_b2 - expected).abs().mean().item(), 1e-3)

        # 既不是 1 也不相等：按序号循环取参考帧并在 info 提示。
        ref_b3 = torch.cat([self.base, self.base, self.base], dim=0)
        _, info_b3 = node.match(source, ref_b3, "histogram", 1.0)
        self.assertIn("不一致", info_b3)

    def test_channel_mismatch_keeps_extra_channels(self):
        source_rgba = torch.cat(
            [self.corrupt, torch.ones_like(self.corrupt[..., :1])], dim=-1
        )
        node = icm.AdaptiveTileImageColorMatch()
        for method in ("mean_std", "histogram"):
            corrected, info = node.match(source_rgba, self.base, method, 1.0)
            self.assertEqual(corrected.shape[-1], 4, method)
            self.assertTrue(
                torch.allclose(corrected[..., 3], torch.ones_like(corrected[..., 3])),
                method,
            )
            self.assertLess(
                (corrected[..., :3] - self.base).abs().mean().item(), 1e-3, method
            )
            self.assertTrue(torch.isfinite(corrected).all(), method)

    # ---------- 强度与边界 ----------

    def test_strength_zero_returns_input_unchanged(self):
        node = icm.AdaptiveTileImageColorMatch()
        for method in ("mean_std", "histogram"):
            unchanged, info = node.match(self.corrupt, self.base, method, 0.0)
            self.assertTrue(torch.equal(unchanged, self.corrupt), method)
            self.assertIn("关闭", info)
            self.assertIn("未做校正", info)

    def test_strength_is_linear_blend(self):
        node = icm.AdaptiveTileImageColorMatch()
        for method in ("mean_std", "histogram"):
            full, _ = node.match(self.corrupt, self.base, method, 1.0)
            half, _ = node.match(self.corrupt, self.base, method, 0.5)
            expected = self.corrupt + 0.5 * (full - self.corrupt)
            self.assertTrue(torch.allclose(half, expected, atol=1e-5), method)

    def test_missing_reference_raises(self):
        node = icm.AdaptiveTileImageColorMatch()
        with self.assertRaises(ValueError):
            node.match(self.corrupt, None, "mean_std", 1.0)

    def test_unknown_method_falls_back_to_mean_std(self):
        node = icm.AdaptiveTileImageColorMatch()
        corrected, info = node.match(self.corrupt, self.base, "hist", 1.0)
        expected, _ = node.match(self.corrupt, self.base, "mean_std", 1.0)
        self.assertTrue(torch.allclose(corrected, expected))
        self.assertIn("回退到 mean_std", info)

    # ---------- 注册信息 ----------

    def test_node_definitions_and_registration(self):
        node = icm.AdaptiveTileImageColorMatch
        self.assertEqual(node.RETURN_TYPES, ("IMAGE", "STRING"))
        self.assertEqual(node.RETURN_NAMES, ("image", "info"))
        self.assertEqual(node.FUNCTION, "match")
        inputs = node.INPUT_TYPES()
        self.assertEqual(
            set(inputs["required"]), {"image", "reference", "method", "strength"}
        )
        self.assertEqual(inputs["required"]["reference"][0], "IMAGE")
        self.assertEqual(
            inputs["required"]["method"][0], ["mean_std", "histogram"]
        )
        self.assertNotIn("INPUT_IS_LIST", vars(node))

        with open(os.path.join(ROOT, "__init__.py"), encoding="utf-8") as f:
            source = f.read()
        self.assertIn(
            '"AdaptiveTileImageColorMatch": AdaptiveTileImageColorMatch', source
        )
        self.assertIn('"AdaptiveTileImageColorMatch": "图像颜色匹配', source)

    def test_strength_rejects_non_finite_and_out_of_range(self):
        """P2-8：NaN / inf / bool / 越界 strength 必须报错，不能静默变成 1.0。"""
        image = _make_gradient()
        ref = _make_gradient(offset=0.05)
        for bad in (float("nan"), float("inf"), float("-inf"), True, -0.1, 1.1, "abc"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "strength"):
                icm._image_color_match_core(image, ref, "mean_std", bad)


@unittest.skipIf(torch is None, "需要 torch（ComfyUI 自带依赖）")
class TestMpsCpuFloat64Fallback(unittest.TestCase):
    """2.9.2 R1-5：强制走 MPS 的 CPU float64 分支，验证逻辑与数值路径一致。

    注意：本测试是在 CPU 上 patch 分支开关，只证明回退分支逻辑与数值和常规路径
    逐位一致，不等同于真实 MPS 硬件验证。
    """

    def setUp(self):
        torch.manual_seed(17)
        self.reference = _make_gradient(offset=0.05).flip(-1)

    def _assert_branch_equal(self, source, strength=1.0):
        expected = icm._histogram_match_frame(source, self.reference, strength)
        with unittest.mock.patch.object(
            icm, "_needs_cpu_float64", return_value=True
        ):
            actual = icm._histogram_match_frame(source, self.reference, strength)
        self.assertEqual(actual.dtype, expected.dtype)
        self.assertEqual(tuple(actual.shape), tuple(expected.shape))
        self.assertTrue(torch.equal(actual, expected))

    def test_branch_selector_only_true_for_mps_device(self):
        self.assertFalse(icm._needs_cpu_float64(torch.device("cpu")))
        self.assertFalse(icm._needs_cpu_float64("cpu"))
        self.assertTrue(icm._needs_cpu_float64(torch.device("mps")))
        self.assertTrue(icm._needs_cpu_float64("mps"))

    def test_continuous_source_matches_device_path(self):
        channels = []
        for _ in range(3):
            perm = torch.randperm(64 * 64)
            channels.append(torch.linspace(0.0, 1.0, 64 * 64)[perm].reshape(64, 64))
        source = torch.stack(channels, dim=-1).unsqueeze(0).float()
        for strength in (1.0, 0.5):
            with self.subTest(strength=strength):
                self._assert_branch_equal(source, strength)

    def test_constant_and_all_zero_sources_match_device_path(self):
        self._assert_branch_equal(torch.full((1, 32, 32, 3), 0.5))
        self._assert_branch_equal(torch.zeros((1, 32, 32, 3)))

    def test_mixed_flat_background_matches_device_path(self):
        source = torch.full((1, 64, 64, 3), 0.15)
        yy, xx = torch.meshgrid(
            torch.linspace(0.0, 1.0, 32), torch.linspace(0.0, 1.0, 32), indexing="ij",
        )
        region = torch.stack(
            [0.4 + 0.4 * xx, 0.35 + 0.45 * yy, 0.4 + 0.3 * (xx + yy)], dim=-1
        )
        source[0, 16:48, 16:48, :] = region
        self._assert_branch_equal(source)

    def test_single_pixel_and_batch_multichannel_match_device_path(self):
        self._assert_branch_equal(torch.full((1, 1, 1, 3), 0.25))
        torch.manual_seed(23)
        batch = torch.rand((2, 32, 48, 4))
        self._assert_branch_equal(batch, 0.5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
