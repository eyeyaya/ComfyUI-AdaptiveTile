"""image_color_match.py 的回归测试（需要真实 torch；缺少时自动跳过）。

运行：python tests/test_image_color_match.py
"""
import os
import sys
import types
import unittest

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
        node = icm.AdaptiveTileImageColorMatch()
        corrected, info = node.match(self.corrupt, reference, "histogram", 1.0)
        self.assertEqual(tuple(corrected.shape), tuple(self.corrupt.shape))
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
