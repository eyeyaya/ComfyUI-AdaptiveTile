"""真实张量的像素级回归测试（需要真实 torch；缺少时自动跳过）。

与 test_color_match / test_image_color_match 互补：这里用真实张量跑通
AdaptiveTileSplit → AdaptiveTileMerge 的切块、羽化与拼接，而不是只验证
参数与坐标，覆盖：
  - Split 纯切片：每个 tile 与原图对应坐标区域逐像素一致（无插值误差）
  - Split → Merge 像素往返误差（无缩放精确还原）
  - 多 batch、极端宽高比、overlap=0、blend_mode=none、feather_strength
  - Batch 与 List 两条路径逐元素一致（Split / Merge / ColorMatch）
  - 模型链改变块分辨率后仍按真实块尺寸拼接
  - float32 / float16 / bfloat16 精度行为

运行：python tests/test_pixel_regression.py
"""
import os
import re
import sys
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

try:
    import torch
    import torch.nn.functional as F
except ModuleNotFoundError:  # 无 torch 的环境跳过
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


def _gradient(width=128, height=96, batch=1):
    """平滑三通道渐变底图 [B, H, W, 3]，数值在 0.10–0.85，多帧彼此不同。"""
    yy, xx = torch.meshgrid(
        torch.linspace(0.0, 1.0, height),
        torch.linspace(0.0, 1.0, width),
        indexing="ij",
    )
    frame = torch.stack(
        [0.10 + 0.70 * xx, 0.10 + 0.70 * yy, 0.15 + 0.35 * (xx + yy) / 2.0],
        dim=-1,
    )
    frames = [frame * (1.0 + 0.05 * i) + 0.01 * i for i in range(batch)]
    return torch.stack(frames, dim=0).float()


def _params(**overrides):
    """小图分块参数（2.0 的 Split 只接受 5 个纯几何参数）。"""
    values = dict(
        base_tile=64,
        base_overlap=8,
        max_tiles=3,
        overlap_div_x=8,
        overlap_div_y=8,
    )
    values.update(overrides)
    return values


def _split(image, **overrides):
    return at.AdaptiveTileSplit().split(image, **_params(**overrides))


def _split_list(image, **overrides):
    return at.AdaptiveTileSplitList().split_list(image, **_params(**overrides))


def _merge(tiles, tile_info, blend_mode="sine", feather_strength=1.0, output_scale="split"):
    return at.AdaptiveTileMerge().merge(tiles, tile_info, blend_mode, feather_strength, output_scale)


def _merge_list(tiles, tile_info, blend_mode="sine", feather_strength=1.0):
    # 统一后的 Merge 按 ComfyUI List 链路形态传入控件包装。
    return at.AdaptiveTileMerge().merge(
        tiles, [tile_info], [blend_mode], [feather_strength]
    )


def _corrupt_tiles(tiles, batch_size, positions):
    """给每块叠加不同增益 / 偏置，模拟模型链造成的块间色差。"""
    gains = [0.86, 1.08, 0.93, 1.05, 0.90, 1.10]
    biases = [0.02, -0.015, 0.01, -0.01, 0.015, -0.02]
    frames = []
    for index in range(tiles.shape[0]):
        position = index % max(1, positions)
        frame = index // max(1, positions)
        gain = gains[position % len(gains)]
        bias = biases[(position + frame) % len(biases)]
        frames.append(tiles[index:index + 1] * gain + bias)
    return torch.cat(frames, dim=0)


@unittest.skipIf(torch is None, "需要 torch（ComfyUI 自带依赖）")
class TestPixelRegression(unittest.TestCase):

    # ---------- Split 纯切片 ----------

    def test_split_tiles_are_exact_source_slices(self):
        """2.0 核心契约：每个 tile 与原图对应坐标区域逐像素一致，无插值误差。"""
        for width, height in ((128, 96), (127, 95), (200, 150), (65, 33)):
            with self.subTest(size=(width, height)):
                image = _gradient(width, height)
                tiles, tile_info, _ = _split(image, max_tiles=3)
                self.assertEqual(tile_info["version"], 2)
                self.assertEqual(tile_info["source_width"], width)
                self.assertEqual(tile_info["source_height"], height)
                self.assertEqual(tiles.shape[0], tile_info["tile_count"])
                self.assertEqual(
                    tuple(tiles.shape[1:3]),
                    (tile_info["tile_height"], tile_info["tile_width"]),
                )
                for index, (x0, y0, x1, y1) in enumerate(tile_info["coords"]):
                    expected = image[:, y0:y1, x0:x1, :]
                    self.assertTrue(
                        torch.equal(tiles[index:index + 1], expected),
                        f"tile {index} 与原图 {(x0, y0, x1, y1)} 不一致",
                    )

    def test_split_list_tiles_are_exact_source_slices(self):
        image = _gradient(160, 128, batch=2)
        tiles_l, tile_info, _ = _split_list(image, max_tiles=3)
        self.assertIsInstance(tiles_l, list)
        coords = tile_info["coords"]
        self.assertEqual(len(tiles_l), tile_info["batch_size"] * len(coords))
        index = 0
        for batch_index in range(tile_info["batch_size"]):
            source = image[batch_index:batch_index + 1]
            for x0, y0, x1, y1 in coords:
                self.assertTrue(
                    torch.equal(tiles_l[index], source[:, y0:y1, x0:x1, :]),
                    f"list tile {index} 与原图不一致",
                )
                index += 1

    def test_split_no_align_padding_even_for_odd_sizes(self):
        """不再做 16 倍数对齐：奇数/非 16 倍数尺寸的块保持真实切片尺寸。"""
        for width, height in ((127, 95), (61, 37)):
            with self.subTest(size=(width, height)):
                image = _gradient(width, height)
                tiles, tile_info, text = _split(
                    image, base_tile=64, base_overlap=8, max_tiles=2
                )
                tw, th = tile_info["tile_width"], tile_info["tile_height"]
                self.assertEqual(tuple(tiles.shape[1:3]), (th, tw))
                # coords 的每块尺寸严格等于 tile 尺寸
                self.assertTrue(all(x1 - x0 == tw and y1 - y0 == th
                                    for x0, y0, x1, y1 in tile_info["coords"]))
                self.assertIn(f"实际块 {tw}x{th}", text)
                self.assertNotIn("对齐", text)
                self.assertNotIn("处理块", text)

    # ---------- Split → Merge 像素往返 ----------

    def test_split_merge_roundtrip_exact_without_scaling(self):
        """纯切片 + 原尺寸拼接应逐像素还原原图。"""
        image = _gradient(128, 96)
        tiles, tile_info, text = _split(image)
        self.assertEqual(tile_info["tile_count"], 6)
        self.assertEqual(tile_info["batch_size"], 1)
        self.assertEqual(tiles.shape[1:3],
                         (tile_info["tile_height"], tile_info["tile_width"]))
        self.assertEqual(
            list(tile_info.keys()),
            [
                "version", "source_width", "source_height", "tile_width", "tile_height",
                "overlap", "batch_size", "actual_cols", "actual_rows", "tile_count",
                "coords",
            ],
        )

        merged, merge_info = _merge(tiles, tile_info, "sine", 1.0)
        self.assertEqual(tuple(merged.shape), tuple(image.shape))
        self.assertEqual(tuple(merged.shape), (1, 96, 128, 3))
        self.assertTrue(torch.isfinite(merged).all())
        max_err = (merged - image).abs().max().item()
        self.assertLess(max_err, 1e-5, f"roundtrip max error {max_err}")
        self.assertIn("合并 128x96", merge_info)
        self.assertIn("输入块 6", merge_info)
        self.assertNotIn("已缩放", merge_info)
        self.assertNotIn("块重采样", merge_info)
        self.assertIn("共 6 块", text)

    def test_multibatch_roundtrip_keeps_frame_order(self):
        """回归：_merge_impl 曾用 canvas[:, ...] += tile_crop 把单块广播到所有 batch，
        导致 batch>1 时各帧被混成同一份平均结果；这里锁定逐帧写入与帧顺序。"""
        image = _gradient(96, 80, batch=3)
        tiles, tile_info, _ = _split(image, base_tile=40, base_overlap=6, max_tiles=2)
        self.assertEqual(tile_info["batch_size"], 3)
        self.assertEqual(tile_info["tile_count"] * 3, tiles.shape[0])

        merged, _ = _merge(tiles, tile_info, "sine", 1.0)
        self.assertEqual(tuple(merged.shape), (3, 80, 96, 3))
        for index in range(3):
            self.assertLess(
                (merged[index] - image[index]).abs().max().item(),
                1e-5,
                f"frame {index} order or values mismatch",
            )

        # List 链路走同一个 _merge_impl，多 batch 同样必须逐帧还原。
        tiles_l, info_l, _ = _split_list(
            image, base_tile=40, base_overlap=6, max_tiles=2
        )
        self.assertEqual(info_l, tile_info)
        merged_l, _ = _merge_list(tiles_l, info_l, "sine", 1.0)
        self.assertEqual(tuple(merged_l.shape), (3, 80, 96, 3))
        for index in range(3):
            self.assertLess(
                (merged_l[index] - image[index]).abs().max().item(),
                1e-5,
                f"list frame {index} order or values mismatch",
            )

    def test_extreme_aspect_ratios_roundtrip(self):
        for width, height in ((1200, 40), (40, 1200), (1, 500), (500, 1)):
            with self.subTest(size=(width, height)):
                image = _gradient(width, height)
                tiles, tile_info, _ = _split(
                    image, base_tile=64, base_overlap=8, max_tiles=3
                )
                self.assertEqual(
                    tuple(tiles.shape),
                    (tile_info["tile_count"], tile_info["tile_height"],
                     tile_info["tile_width"], 3),
                )
                merged, _ = _merge(tiles, tile_info, "sine", 1.0)
                self.assertEqual(tuple(merged.shape), (1, height, width, 3))
                self.assertTrue(torch.isfinite(merged).all())
                self.assertLess((merged - image).abs().max().item(), 1e-5)

    def test_overlap_zero_and_blend_variants_roundtrip(self):
        image = _gradient(96, 96)
        # overlap_div 大于边长/网格 → overlap=0，块间无重叠。
        tiles, tile_info, _ = _split(
            image, base_tile=48, base_overlap=0, max_tiles=3,
            overlap_div_x=64, overlap_div_y=64,
        )
        self.assertEqual(tile_info["overlap"], 0)
        self.assertEqual(tile_info["tile_count"], 4)
        merged, info = _merge(tiles, tile_info, "sine", 1.0)
        self.assertIn("overlap=0", info)
        self.assertLess((merged - image).abs().max().item(), 1e-5)

        # 有重叠时：sine 羽化强度 0、blend_mode=none 都应退化为归一化平均并还原原图。
        tiles, tile_info, _ = _split(image, base_tile=48, base_overlap=8, max_tiles=3)
        self.assertGreater(tile_info["overlap"], 0)
        for blend_mode, feather in (("sine", 0.5), ("sine", 0.0), ("none", 1.0)):
            with self.subTest(blend_mode=blend_mode, feather=feather):
                merged, _ = _merge(tiles, tile_info, blend_mode, feather)
                self.assertLess((merged - image).abs().max().item(), 1e-5)

    # ---------- Batch / List 两条路径一致性 ----------

    def test_batch_and_list_split_merge_are_equivalent(self):
        image = _gradient(160, 128, batch=2)
        tiles_b, info_b, text_b = _split(image)
        tiles_l, info_l, text_l = _split_list(image)

        self.assertIsInstance(tiles_l, list)
        self.assertEqual(len(tiles_l), tiles_b.shape[0])
        self.assertTrue(all(tuple(t.shape) == (1,) + tuple(tiles_b.shape[1:]) for t in tiles_l))
        self.assertEqual(info_b, info_l)
        self.assertEqual(text_b, text_l)

        stacked = torch.cat(tiles_l, dim=0)
        self.assertTrue(torch.allclose(stacked, tiles_b, atol=1e-6, rtol=0),
                        f"split list vs batch max diff {(stacked - tiles_b).abs().max().item()}")
        self.assertGreater(tiles_b.shape[0], 1)

        merged_b, merge_info_b = _merge(tiles_b, info_b, "sine", 1.0)
        merged_l, merge_info_l = _merge_list(tiles_l, info_l, "sine", 1.0)
        self.assertEqual(tuple(merged_l.shape), tuple(merged_b.shape))
        self.assertEqual(merge_info_b, merge_info_l)
        self.assertTrue(torch.allclose(merged_l, merged_b, atol=1e-6, rtol=0),
                        f"merge list vs batch max diff {(merged_l - merged_b).abs().max().item()}")

    def test_color_match_batch_and_list_are_equivalent(self):
        image = _gradient(160, 128, batch=2)
        tiles, tile_info, _ = _split(image)
        positions = tile_info["tile_count"]
        corrupt = _corrupt_tiles(tiles, tile_info["batch_size"], positions)
        corrupt_list = [corrupt[i:i + 1] for i in range(corrupt.shape[0])]

        out_b = None
        for method, reference in (("auto", image), ("overlap", None)):
            with self.subTest(method=method):
                out_b, info_b = cm.AdaptiveTileColorMatch().match(
                    corrupt, tile_info, method, 1.0, reference
                )
                out_l, info_l = cm.AdaptiveTileColorMatch().match(
                    corrupt_list, [tile_info], [method], [1.0],
                    [reference] if reference is not None else None,
                )
                self.assertIsInstance(out_l, list)
                self.assertEqual(len(out_l), out_b.shape[0])
                self.assertEqual(info_b, info_l)

                stacked = torch.cat(out_l, dim=0)
                self.assertTrue(torch.allclose(stacked, out_b, atol=1e-6, rtol=0),
                                f"color match list vs batch max diff {(stacked - out_b).abs().max().item()}")

                # 两条链路接各自的拼图节点后仍一致。
                merged_b, _ = _merge(out_b, tile_info, "sine", 1.0)
                merged_l, _ = _merge_list(out_l, tile_info, "sine", 1.0)
                self.assertTrue(torch.allclose(merged_l, merged_b, atol=1e-6, rtol=0))

        # 校正确实降低了块间色差造成的拼图误差。
        baseline, _ = _merge(corrupt, tile_info, "sine", 1.0)
        corrected, _ = _merge(out_b, tile_info, "sine", 1.0)
        baseline_mae = (baseline - image).abs().mean().item()
        corrected_mae = (corrected - image).abs().mean().item()
        self.assertLess(corrected_mae, baseline_mae * 0.5)

    # ---------- 模型链改变块分辨率 ----------

    def test_merge_rescales_model_changed_tile_resolution(self):
        image = _gradient(160, 160)
        tiles, tile_info, _ = _split(image)
        # 模拟模型链把块改成了第三种分辨率（既不是原始块尺寸也不是 2x）。
        changed_h = max(1, tile_info["tile_height"] * 3 // 4)
        changed_w = max(1, tile_info["tile_width"] * 3 // 4)
        changed = at._scale_image(tiles, changed_w, changed_h, "bilinear")
        self.assertEqual(tuple(changed.shape[1:3]), (changed_h, changed_w))

        merged, info = _merge(changed, tile_info, "sine", 1.0)
        self.assertEqual(tuple(merged.shape), tuple(image.shape))
        self.assertTrue(torch.isfinite(merged).all())
        self.assertIn("已缩放回", info)
        self.assertIn("模型链改变了块分辨率", info)
        total = int(changed.shape[0])
        self.assertIn(f"{total}/{total} 块重采样", info)

    def test_merge_rejects_wrong_tile_count(self):
        image = _gradient(128, 96)
        tiles, tile_info, _ = _split(image)
        with self.assertRaisesRegex(ValueError, "块数量不匹配"):
            _merge(tiles[:-1], tile_info, "sine", 1.0)

    # ---------- output_scale：保留放大模型分辨率 ----------

    def test_merge_output_scale_split_is_default_backcompat(self):
        """默认 output_scale='split' 行为与历史版本一致：块缩放回 tile 尺寸。"""
        image = _gradient(160, 160)
        tiles, tile_info, _ = _split(image)
        upscaled = at._scale_image(tiles, tiles.shape[2] * 2, tiles.shape[1] * 2, "bilinear")
        merged, info = _merge(upscaled, tile_info, "sine", 1.0)
        self.assertEqual(tuple(merged.shape), tuple(image.shape))
        self.assertIn("已缩放回", info)

    def test_merge_output_scale_auto_preserves_model_upscale(self):
        """auto：块被放大模型 2x 放大后，合并输出 2x 分辨率而非缩回原尺寸。"""
        image = _gradient(256, 256)
        tiles, tile_info, _ = _split(image, base_tile=128, base_overlap=16, max_tiles=3)
        upscaled = at._scale_image(tiles, tiles.shape[2] * 2, tiles.shape[1] * 2, "bilinear")
        merged, info = _merge(upscaled, tile_info, "sine", 1.0, "auto")
        self.assertEqual(tuple(merged.shape), (1, 512, 512, 3))
        self.assertIn("保留放大模型分辨率", info)

    def test_merge_output_scale_batch_and_list_equivalent(self):
        """放大模式下 batch 与 list 两条链路输出逐元素一致。"""
        image = _gradient(256, 256)
        tiles_b, info_b, _ = _split(image, base_tile=128, base_overlap=16, max_tiles=3)
        tiles_l, info_l, _ = _split_list(image, base_tile=128, base_overlap=16, max_tiles=3)
        up_b = at._scale_image(tiles_b, tiles_b.shape[2] * 2, tiles_b.shape[1] * 2, "bilinear")
        up_l = [at._scale_image(t, t.shape[2] * 2, t.shape[1] * 2, "bilinear") for t in tiles_l]
        merged_b, _ = _merge(up_b, info_b, "sine", 1.0, "auto")
        merged_l, _ = at.AdaptiveTileMerge().merge(
            up_l, [info_l], ["sine"], [1.0], ["auto"]
        )
        self.assertEqual(tuple(merged_b.shape), tuple(merged_l.shape))
        self.assertTrue(torch.allclose(merged_b, merged_l, atol=1e-6, rtol=0))

    def test_merge_output_scale_invalid_rejected(self):
        image = _gradient(128, 96)
        tiles, tile_info, _ = _split(image)
        with self.assertRaisesRegex(ValueError, "output_scale"):
            _merge(tiles, tile_info, "sine", 1.0, "bogus")
        with self.assertRaisesRegex(ValueError, "output_scale"):
            _merge(tiles, tile_info, "sine", 1.0, "2")
        with self.assertRaisesRegex(ValueError, "output_scale"):
            _merge(tiles, tile_info, "sine", 1.0, "2x2")

    def test_merge_output_scale_auto_rejects_nonuniform_scale(self):
        """auto：模型把横纵放大成不同倍率（改变宽高比）时应明确报错。"""
        image = _gradient(160, 160)
        tiles, tile_info, _ = _split(image)
        nonuniform = at._scale_image(
            tiles, tiles.shape[2] * 2, int(tiles.shape[1] * 1.5), "bilinear"
        )
        with self.assertRaisesRegex(ValueError, "统一倍率不一致"):
            _merge(nonuniform, tile_info, "sine", 1.0, "auto")

    def test_merge_output_scale_auto_tolerates_pixel_rounding(self):
        """auto：模型输出尺寸取整造成 1 像素差异（在容差内）时仍正常拼接。"""
        image = _gradient(160, 160)
        tiles, tile_info, _ = _split(image)
        upscaled = at._scale_image(tiles, tiles.shape[2] * 2, tiles.shape[1] * 2, "bilinear")
        rounded = upscaled[:, :-1, :, :]  # 高度少 1 像素，模拟输出取整
        merged, info = _merge(rounded, tile_info, "sine", 1.0, "auto")
        # 统一倍率 S = (58*116 + 58*115) / (2*58^2) = 115.5/58
        # 画布 160 * S = 318.62 → map_coord half-up 为 319。
        self.assertEqual(tuple(merged.shape), (1, 319, 319, 3))
        self.assertIn("保留放大模型分辨率", info)
        self.assertIn("已按 Region 尺寸缩放", info)
        self.assertIn("auto 取整对齐", info)
        count_match = re.search(r"(\d+)/(\d+) 块重采样", info)
        self.assertIsNotNone(count_match, info)
        self.assertEqual(int(count_match.group(2)), int(rounded.shape[0]))
        self.assertGreaterEqual(int(count_match.group(1)), 1)
        self.assertLess(int(count_match.group(1)), int(count_match.group(2)))
        self.assertTrue(torch.isfinite(merged).all())

    # ---------- 输入校验 ----------

    def test_non_floating_image_is_rejected(self):
        image = _gradient(64, 64)
        with self.assertRaisesRegex(TypeError, "浮点"):
            _split(image.mul(255).to(torch.uint8))
        tiles, tile_info, _ = _split(image)
        with self.assertRaisesRegex(TypeError, "浮点"):
            _merge(tiles.to(torch.uint8), tile_info, "sine", 1.0)

    def test_image_frames_input_validation(self):
        with self.assertRaisesRegex(TypeError, "浮点"):
            at._image_frames(torch.zeros(1, 4, 4, 3, dtype=torch.uint8))
        with self.assertRaisesRegex(ValueError, "batch 为 0"):
            at._image_frames(torch.zeros(0, 4, 4, 3))
        with self.assertRaisesRegex(ValueError, "通道数必须大于 0"):
            at._image_frames(torch.zeros(1, 4, 4, 0))
        with self.assertRaisesRegex(ValueError, "尺寸不一致"):
            at._image_frames([torch.zeros(1, 4, 4, 3), torch.zeros(1, 5, 4, 3)])
        with self.assertRaisesRegex(ValueError, "dtype 不一致"):
            at._image_frames([
                torch.zeros(1, 4, 4, 3),
                torch.zeros(1, 4, 4, 3, dtype=torch.float16),
            ])

    def test_merge_rejects_invalid_tile_info_and_blend_params(self):
        image = _gradient(128, 96)
        tiles, tile_info, _ = _split(image)
        bad = {k: v for k, v in tile_info.items() if k != "source_width"}
        with self.assertRaisesRegex(ValueError, "source_width"):
            _merge(tiles, bad)
        with self.assertRaisesRegex(ValueError, "blend_mode"):
            _merge(tiles, tile_info, "average", 1.0)
        with self.assertRaisesRegex(ValueError, "feather_strength"):
            _merge(tiles, tile_info, "sine", 1.5)

    # ---------- dtype 行为 ----------

    def test_bf16_roundtrip(self):
        image = _gradient(128, 96).to(torch.bfloat16)
        tiles, tile_info, _ = _split(image)
        self.assertEqual(tiles.dtype, torch.bfloat16)
        merged, _ = _merge(tiles, tile_info, "sine", 1.0)
        self.assertEqual(merged.dtype, torch.bfloat16)
        self.assertEqual(tuple(merged.shape), tuple(image.shape))
        self.assertTrue(torch.isfinite(merged).all())
        self.assertLess((merged.float() - image.float()).abs().max().item(), 2e-2)

    def test_fp16_roundtrip_interior_accuracy(self):
        image = _gradient(128, 96).to(torch.float16)
        tiles, tile_info, _ = _split(image)
        self.assertEqual(tiles.dtype, torch.float16)
        merged, _ = _merge(tiles, tile_info, "sine", 1.0)
        self.assertEqual(merged.dtype, torch.float16)
        self.assertEqual(tuple(merged.shape), tuple(image.shape))
        self.assertTrue(torch.isfinite(merged).all())
        # 四角见下方已知缺陷用例；其余像素的精度应正常。
        interior = merged[:, 1:-1, 1:-1, :].float()
        expected = image[:, 1:-1, 1:-1, :].float()
        self.assertLess((interior - expected).abs().max().item(), 2e-2)

    def test_fp16_roundtrip_has_no_black_corner_pixels(self):
        """回归：fp16 下 sine 权重在四角乘积（约 1e-10）曾下溢为 0，weights 兜底成 1
        后角落像素变黑；改为 FP32 生成权重并累加后，全图都在误差界内。"""
        image = _gradient(128, 96).to(torch.float16)
        tiles, tile_info, _ = _split(image)
        merged, _ = _merge(tiles, tile_info, "sine", 1.0)
        self.assertLess((merged.float() - image.float()).abs().max().item(), 2e-2)

    # ---------- List 链路内存优化：不整批 cat / clone ----------

    @staticmethod
    def _forbid_list_concat(original):
        """只允许对单张参考图张量调用原实现；list 输入一旦被拼接就报错。"""
        def guarded(image):
            if isinstance(image, (list, tuple)):
                raise AssertionError("List 链路不应把整批分块 cat 成一个张量")
            return original(image)
        return guarded

    @staticmethod
    def _forbid_image_cat(original):
        """直接拦截 torch.cat：只要输入里有 4D 图像张量就报错。

        统计量（增益 / 偏置等 1D/2D 小张量）的 cat 仍放行；但整批 4D 分块
        被 cat 成一个大张量会被立刻抓到，不依赖实现是否经过 _as_image_tensor。
        """
        def guarded(tensors, *args, **kwargs):
            items = list(tensors)
            if any(isinstance(t, torch.Tensor) and t.ndim >= 4 for t in items):
                raise AssertionError("List 链路不应调用 torch.cat 合并图像分块")
            return original(tensors, *args, **kwargs)
        return guarded

    def test_split_list_returns_source_views(self):
        """List 分块是原图的切片视图，不额外分配整图副本。"""
        image = _gradient(128, 96)
        tiles_l, tile_info, _ = _split_list(image)
        self.assertEqual(tiles_l[0].shape[1], tile_info["tile_height"])
        base_ptr = image.untyped_storage().data_ptr()
        for tile in tiles_l:
            self.assertEqual(tile.untyped_storage().data_ptr(), base_ptr)

    def test_list_merge_does_not_concatenate_tiles(self):
        image = _gradient(160, 128, batch=2)
        tiles_b, info_b, _ = _split(image)
        tiles_l, info_l, _ = _split_list(image)

        original_cat = torch.cat
        with mock.patch.object(
            at, "_as_image_tensor", side_effect=self._forbid_list_concat(at._as_image_tensor)
        ), mock.patch.object(
            torch, "cat", side_effect=self._forbid_image_cat(original_cat)
        ):
            merged_l, merge_info_l = _merge_list(tiles_l, info_l, "sine", 1.0)
        merged_b, merge_info_b = _merge(tiles_b, info_b, "sine", 1.0)
        self.assertEqual(merge_info_l, merge_info_b)
        self.assertTrue(torch.allclose(merged_l, merged_b, atol=1e-6, rtol=0),
                        f"list vs batch max diff {(merged_l - merged_b).abs().max().item()}")

    def test_list_merge_resizes_per_tile_without_cat(self):
        image = _gradient(160, 160)
        tiles_b, tile_info, _ = _split(image)
        tiles_l = [tiles_b[i:i + 1] for i in range(tiles_b.shape[0])]
        changed_h = max(1, tile_info["tile_height"] * 3 // 4)
        changed_w = max(1, tile_info["tile_width"] * 3 // 4)
        changed_b = at._scale_image(tiles_b, changed_w, changed_h, "bilinear")
        changed_l = [at._scale_image(t, changed_w, changed_h, "bilinear") for t in tiles_l]

        original_cat = torch.cat
        with mock.patch.object(
            at, "_as_image_tensor", side_effect=self._forbid_list_concat(at._as_image_tensor)
        ), mock.patch.object(
            torch, "cat", side_effect=self._forbid_image_cat(original_cat)
        ):
            merged_l, info_l = _merge_list(changed_l, tile_info, "sine", 1.0)
        merged_b, info_b = _merge(changed_b, tile_info, "sine", 1.0)
        self.assertEqual(tuple(merged_l.shape), tuple(image.shape))
        self.assertEqual(info_l, info_b)
        self.assertIn("已缩放回", info_l)
        self.assertTrue(torch.allclose(merged_l, merged_b, atol=1e-6, rtol=0),
                        f"list vs batch max diff {(merged_l - merged_b).abs().max().item()}")

    def test_list_color_match_does_not_concatenate_tiles(self):
        image = _gradient(160, 128, batch=2)
        tiles, tile_info, _ = _split(image)
        positions = tile_info["tile_count"]
        corrupt = _corrupt_tiles(tiles, tile_info["batch_size"], positions)
        corrupt_list = [corrupt[i:i + 1] for i in range(corrupt.shape[0])]

        guard = self._forbid_list_concat(cm._as_image_tensor)
        original_cat = torch.cat
        cat_guard = self._forbid_image_cat(original_cat)
        for method, reference in (("auto", image), ("overlap", None)):
            with self.subTest(method=method):
                with mock.patch.object(cm, "_as_image_tensor", side_effect=guard), \
                        mock.patch.object(torch, "cat", side_effect=cat_guard):
                    out_l, info_l = cm.AdaptiveTileColorMatch().match(
                        corrupt_list, [tile_info], [method], [1.0],
                        [reference] if reference is not None else None,
                    )
                out_b, info_b = cm.AdaptiveTileColorMatch().match(
                    corrupt, tile_info, method, 1.0, reference
                )
                self.assertEqual(info_l, info_b)
                stacked = torch.cat(out_l, dim=0)
                self.assertTrue(torch.allclose(stacked, out_b, atol=1e-6, rtol=0),
                                f"{method} list vs batch max diff {(stacked - out_b).abs().max().item()}")
                merged_l, _ = _merge_list(out_l, tile_info, "sine", 1.0)
                merged_b, _ = _merge(out_b, tile_info, "sine", 1.0)
                self.assertTrue(torch.allclose(merged_l, merged_b, atol=1e-6, rtol=0))

        # 强度为 0 时原样复用输入视图，不分配输出副本。
        with mock.patch.object(torch, "cat", side_effect=cat_guard):
            still, _ = cm.AdaptiveTileColorMatch().match(
                corrupt_list, [tile_info], ["overlap"], [0.0]
            )
        for index in range(len(corrupt_list)):
            self.assertEqual(still[index].data_ptr(), corrupt_list[index].data_ptr())

    def test_list_color_match_single_tile_reuses_input_views(self):
        """单块（overlap 无约束）时 List 颜色匹配原样返回视图，不复制整批。"""
        image = _gradient(64, 64)
        tiles_l, tile_info, _ = _split_list(image, base_tile=128)
        self.assertEqual(tile_info["tile_count"], 1)
        out_l, info = cm.AdaptiveTileColorMatch().match(
            tiles_l, [tile_info], ["overlap"], [1.0]
        )
        self.assertIn("没有可用的重叠区域", info)
        self.assertEqual(out_l[0].data_ptr(), tiles_l[0].data_ptr())

    # ---------- 阶段 3：Region 级 Mask 与 1px 重叠安全 ----------

    def test_region_mask_feathers_only_adjacent_edges_and_caches(self):
        device = torch.device("cpu")
        dtype = torch.float32
        cache = {}
        ones = at._get_region_mask(
            4, 5, False, False, False, False, "sine", 1.0, device, dtype, cache
        )
        self.assertTrue(torch.equal(ones, torch.ones_like(ones)))

        left = at._get_region_mask(
            4, 4, True, False, False, False, "sine", 1.0, device, dtype, cache
        )
        x_left = left[0, 0, :, 0]
        self.assertAlmostEqual(x_left[0].item(), 0.0, places=6)
        self.assertAlmostEqual(x_left[-1].item(), 1.0, places=6)
        self.assertTrue(bool((x_left[1:] > x_left[:-1]).all()))

        right = at._get_region_mask(
            4, 4, False, True, False, False, "sine", 1.0, device, dtype, cache
        )
        x_right = right[0, 0, :, 0]
        self.assertAlmostEqual(x_right[0].item(), 1.0, places=6)
        self.assertAlmostEqual(x_right[-1].item(), 0.0, places=6)
        self.assertTrue(bool((x_right[:-1] > x_right[1:]).all()))

        both = at._get_region_mask(
            4, 4, True, True, True, True, "sine", 1.0, device, dtype, cache
        )
        self.assertAlmostEqual(both[0, 0, 0, 0].item(), 0.0, places=6)
        self.assertTrue(bool((both[:, 1:-1, 1:-1, :] > 0).all()))
        cached = at._get_region_mask(
            4, 4, True, True, True, True, "sine", 1.0, device, dtype, cache
        )
        self.assertIs(cached, both)
        self.assertEqual(len(cache), 4)

        none_blend = at._get_region_mask(
            4, 4, True, True, True, True, "none", 1.0, device, dtype, cache
        )
        self.assertTrue(torch.equal(none_blend, torch.ones_like(none_blend)))

    def test_merge_1px_overlap_roundtrip_is_safe(self):
        """实际重叠 1px 的边界不启用正弦羽化，不会产生 0 权重。"""
        image = _gradient(199, 100)
        tile_info = at.build_tile_info(
            199, 100, 100, 100, 1,
            [(0, 0, 100, 100), (99, 0, 199, 100)],
        )
        tiles = torch.cat(
            [image[:, y0:y1, x0:x1, :] for x0, y0, x1, y1 in tile_info["coords"]],
            dim=0,
        )
        self.assertEqual(tiles.shape[0], 2)
        flags = at._mask_edge_flags(
            tile_info,
            at._geometry.resolve_output_geometry(tile_info, 100, 100, "split")["regions"],
        )
        self.assertFalse(any(any(flag.values()) for flag in flags))

        merged, info = _merge(tiles, tile_info, "sine", 1.0)
        self.assertEqual(tuple(merged.shape), tuple(image.shape))
        self.assertTrue(torch.isfinite(merged).all())
        self.assertLess((merged - image).abs().max().item(), 1e-5)
        self.assertNotIn("overlap=0", info)
        self.assertIn("映射后实际重叠不足 2px，接缝羽化已退化为均值融合", info)

    def test_merge_2px_overlap_roundtrip_is_safe(self):
        """重叠 >= 2px 时正弦羽化在重叠列上始终有正权重。"""
        image = _gradient(198, 100)
        tile_info = at.build_tile_info(
            198, 100, 100, 100, 2,
            [(0, 0, 100, 100), (98, 0, 198, 100)],
        )
        tiles = torch.cat(
            [image[:, y0:y1, x0:x1, :] for x0, y0, x1, y1 in tile_info["coords"]],
            dim=0,
        )
        flags = at._mask_edge_flags(
            tile_info,
            at._geometry.resolve_output_geometry(tile_info, 100, 100, "split")["regions"],
        )
        self.assertTrue(flags[0]["right"])
        self.assertTrue(flags[1]["left"])
        merged, info = _merge(tiles, tile_info, "sine", 1.0)
        self.assertEqual(tuple(merged.shape), tuple(image.shape))
        self.assertTrue(torch.isfinite(merged).all())
        self.assertLess((merged - image).abs().max().item(), 1e-5)
        self.assertNotIn("映射后实际重叠不足 2px", info)
        self.assertNotIn("映射后无实际重叠", info)

    def test_merge_reports_mapped_no_actual_overlap(self):
        """名义 overlap>0 但映射后首尾相接时，info 提示羽化未生效。"""
        image = _gradient(199, 100)
        tile_info = at.build_tile_info(
            199, 100, 100, 100, 1,
            [(0, 0, 100, 100), (99, 0, 199, 100)],
        )
        tiles = torch.cat(
            [image[:, y0:y1, x0:x1, :] for x0, y0, x1, y1 in tile_info["coords"]],
            dim=0,
        )
        small = at._scale_image(tiles, 50, 50, "bilinear")
        merged, info = at.AdaptiveTileMerge().merge(
            small, [tile_info], ["sine"], [1.0], ["auto"], ["bilinear"]
        )
        self.assertEqual(tuple(merged.shape), (1, 50, 100, 3))
        self.assertTrue(torch.isfinite(merged).all())
        self.assertIn("映射后无实际重叠，接缝羽化未生效", info)
        self.assertNotIn("映射后实际重叠不足 2px", info)

    def test_merge_rejects_zero_weight_or_nonfinite_result(self):
        image = _gradient(128, 96)
        tiles, tile_info, _ = _split(image)
        with mock.patch.object(
            at, "_get_region_mask",
            side_effect=lambda rh, rw, *args, **kwargs: torch.zeros(
                (1, rh, rw, 1), dtype=torch.float32
            ),
        ):
            with self.assertRaises(ValueError) as ctx:
                _merge(tiles, tile_info, "sine", 1.0)
        message = str(ctx.exception)
        self.assertIn("权重无效", message)
        self.assertIn("包围盒", message)
        self.assertIn(f"{96 * 128} 个输出像素", message)

        nan_tiles = tiles.clone()
        nan_tiles[0, 0, 0, 0] = float("nan")
        with self.assertRaisesRegex(ValueError, "权重无效|非有限"):
            _merge(nan_tiles, tile_info, "sine", 1.0)

    def test_merge_resample_method_controls_region_scaling(self):
        image = _gradient(160, 160)
        tiles, tile_info, _ = _split(image)
        changed_h = max(1, tile_info["tile_height"] * 3 // 4)
        changed_w = max(1, tile_info["tile_width"] * 3 // 4)
        changed = at._scale_image(tiles, changed_w, changed_h, "bilinear")
        merged, info = at.AdaptiveTileMerge().merge(
            changed, tile_info, "sine", 1.0, "split", "bilinear"
        )
        self.assertEqual(tuple(merged.shape), tuple(image.shape))
        self.assertTrue(torch.isfinite(merged).all())
        self.assertIn("bilinear", info)

        changed_l = [changed[i:i + 1] for i in range(changed.shape[0])]
        merged_l, info_l = at.AdaptiveTileMerge().merge(
            changed_l, [tile_info], ["sine"], [1.0], ["split"], ["bilinear"]
        )
        self.assertEqual(info_l, info)
        self.assertTrue(torch.allclose(merged_l, merged, atol=1e-6, rtol=0))

        with self.assertRaisesRegex(ValueError, "resample_method"):
            at.AdaptiveTileMerge().merge(
                changed, tile_info, "sine", 1.0, "split", "bogus"
            )

    def test_unified_merge_accepts_raw_tensor_wrapped_batch_and_tile_list(self):
        """统一 Merge：裸 batch 张量、[batch_tensor]、[tile1, ...] 三种形态结果一致。"""
        image = _gradient(192, 160, batch=2)
        tiles_b, info_b, _ = _split(image, base_tile=96, base_overlap=12, max_tiles=3)
        tiles_l, info_l, _ = _split_list(image, base_tile=96, base_overlap=12, max_tiles=3)

        direct, info_direct = _merge(tiles_b, info_b, "sine", 1.0)
        wrapped, info_wrapped = at.AdaptiveTileMerge().merge(
            [tiles_b], [info_b], ["sine"], [1.0], ["split"], ["lanczos"]
        )
        listed, info_listed = at.AdaptiveTileMerge().merge(
            tiles_l, [info_l], ["sine"], [1.0], ["split"], ["lanczos"]
        )
        for output in (wrapped, listed):
            self.assertEqual(tuple(output.shape), tuple(direct.shape))
            self.assertEqual(output.dtype, direct.dtype)
            self.assertEqual(output.device, direct.device)
            self.assertTrue(torch.equal(output, direct))
        self.assertEqual(info_wrapped, info_direct)
        self.assertEqual(info_listed, info_direct)

    def test_unified_merge_input_error_cases(self):
        image = _gradient(160, 128)
        tiles, tile_info, _ = _split(image)
        node = at.AdaptiveTileMerge()

        # 上游为空 list
        with self.assertRaisesRegex(ValueError, "输入图像列表为空"):
            node.merge([], [tile_info], ["sine"], [1.0])
        # 块数量不匹配
        with self.assertRaisesRegex(ValueError, "块数量不匹配"):
            node.merge(tiles[:-1], [tile_info], ["sine"], [1.0])
        # tile_info 的 batch_size 与 tiles 帧数不匹配
        mismatched = dict(tile_info, batch_size=tile_info["batch_size"] + 1)
        with self.assertRaisesRegex(ValueError, "块数量不匹配"):
            node.merge([tiles], [mismatched], ["sine"], [1.0])
        # List 中混入不同尺寸的块
        bad_list = [tiles[i:i + 1] for i in range(tiles.shape[0])]
        bad_list[0] = bad_list[0][:, :-1, :, :]
        with self.assertRaisesRegex(ValueError, "尺寸不一致"):
            node.merge(bad_list, [tile_info], ["sine"], [1.0])
        # 1 元素 list 内的 batch 帧数不足
        with self.assertRaisesRegex(ValueError, "块数量不匹配"):
            node.merge([tiles[:-1]], [tile_info], ["sine"], [1.0])


    def test_merge_validates_tile_info_and_bounds_once(self):
        """B3：单次 Merge 只校验 tile_info 一次、只计算 _grid_boundary_overlaps 一次。"""
        image = _gradient(160, 160)
        tiles, tile_info, _ = _split(image)
        real_tg_validate = at._geometry.validate_tile_info
        validate_calls = []

        def validate_spy(info):
            validate_calls.append(info)
            return real_tg_validate(info)

        real_bounds = at._geometry._grid_boundary_overlaps
        bounds_flags = []

        def bounds_spy(tile_info_arg, regions, *, validate=True):
            bounds_flags.append(validate)
            return real_bounds(tile_info_arg, regions, validate=validate)

        with mock.patch.object(at, "validate_tile_info", side_effect=validate_spy), \
                mock.patch.object(
                    at._geometry, "validate_tile_info", side_effect=validate_spy
                ), \
                mock.patch.object(
                    at._geometry, "_grid_boundary_overlaps", side_effect=bounds_spy
                ):
            merged, info = at.AdaptiveTileMerge().merge(tiles, tile_info, "sine", 1.0)
        self.assertEqual(len(validate_calls), 1)
        self.assertEqual(len(bounds_flags), 1)
        self.assertFalse(bounds_flags[0])
        self.assertEqual(tuple(merged.shape), tuple(image.shape))

    def test_color_match_validates_tile_info_once(self):
        """B3：ColorMatch 自身校验一次，resolve_output_geometry 复用不再校验。"""
        image = _gradient(160, 160)
        tiles, tile_info, _ = _split(image)
        real_tg_validate = cm._geometry.validate_tile_info
        calls = []

        def spy(info):
            calls.append(info)
            return real_tg_validate(info)

        with mock.patch.object(cm, "validate_tile_info", side_effect=spy), \
                mock.patch.object(
                    cm._geometry, "validate_tile_info", side_effect=spy
                ):
            cm._color_match_core(
                tiles, tile_info, "reference", 1.0, image, False, "split"
            )
        self.assertEqual(len(calls), 1)

    def test_merge_validation_result_still_checked_for_bad_tile_info(self):
        """B3：validate=False 的复用不削弱公共入口校验。"""
        image = _gradient(160, 160)
        tiles, tile_info, _ = _split(image)
        bad = dict(tile_info, tile_count=999)
        with self.assertRaisesRegex(ValueError, "tile_count"):
            at.AdaptiveTileMerge().merge(tiles, bad, "sine", 1.0)
        with self.assertRaisesRegex(ValueError, "tile_count"):
            cm._color_match_core(
                tiles, bad, "reference", 1.0, image, False, "split"
            )

    def test_validate_merge_accumulation_matches_legacy_mask(self):
        """B3：分块有限性检测的计数 / 包围盒 / 文案与旧全量掩码实现逐字一致。"""
        def legacy_message(canvas, weights, out_w, out_h):
            invalid = (
                (~torch.isfinite(weights))
                | (weights <= 0)
                | (~torch.isfinite(canvas)).any(dim=-1, keepdim=True)
            )
            if not bool(invalid.any()):
                return None
            indices = invalid.nonzero(as_tuple=False)
            bad_pixels = int(indices.shape[0])
            ys = indices[:, 1]
            xs = indices[:, 2]
            y_min = int(ys.min().item())
            y_max = int(ys.max().item()) + 1
            x_min = int(xs.min().item())
            x_max = int(xs.max().item()) + 1
            return (
                f"合并失败：{bad_pixels} 个输出像素权重无效（<= 0 或非有限值）或结果非有限，"
                f"包围盒 x=[{x_min}, {x_max})、y=[{y_min}, {y_max})，"
                f"输出画布 {out_w}x{out_h}。"
                "请检查 tile_info 的块几何与 output_scale 设置。"
            )

        shape = (2, 37, 45, 3)
        canvas = torch.zeros(shape, dtype=torch.float32)
        weights = torch.ones((2, 37, 45, 1), dtype=torch.float32)

        # 全部有效 → 不抛错
        self.assertIsNone(at._validate_merge_accumulation(canvas, weights, 45, 37))

        canvas[0, 2, 5, 1] = float("nan")
        canvas[1, 35, 44, 0] = float("inf")
        canvas[1, 20, 40, 2] = float("-inf")
        weights[0, 10, 3, 0] = 0.0
        weights[1, 10, 3, 0] = -1.0
        weights[1, 12, 7, 0] = float("nan")
        expected = legacy_message(canvas, weights, 45, 37)
        self.assertIsNotNone(expected)

        for chunk_rows in (1, 2, 3, 7, 36, 37, 256, 1000):
            with self.subTest(chunk_rows=chunk_rows):
                with self.assertRaises(ValueError) as ctx:
                    at._validate_merge_accumulation(
                        canvas, weights, 45, 37, chunk_rows=chunk_rows
                    )
                self.assertEqual(str(ctx.exception), expected)

        # 同一像素在多个 batch 都无效：坏点数按 batch 累加，包围盒相同
        canvas2 = torch.zeros((2, 8, 6, 3), dtype=torch.float32)
        weights2 = torch.ones((2, 8, 6, 1), dtype=torch.float32)
        weights2[0, 1, 2, 0] = 0.0
        weights2[1, 1, 2, 0] = 0.0
        expected2 = legacy_message(canvas2, weights2, 6, 8)
        with self.assertRaises(ValueError) as ctx2:
            at._validate_merge_accumulation(canvas2, weights2, 6, 8, chunk_rows=3)
        self.assertEqual(str(ctx2.exception), expected2)
        self.assertIn("2 个输出像素", expected2)
        self.assertIn("x=[2, 3)、y=[1, 2)", expected2)

        # 非法 chunk_rows 报错
        with self.assertRaisesRegex(ValueError, "chunk_rows"):
            at._validate_merge_accumulation(canvas, weights, 45, 37, chunk_rows=0)

@unittest.skipIf(torch is None, "需要 torch（ComfyUI 自带依赖）")
class TestMergeDtypeAndWeightsCompat(unittest.TestCase):
    """2.9.2 R1-5 / R1-6：CPU float64 权重曲线、dtype 守卫与原地归一化等价性。"""

    def test_axis_blend_weights_matches_cpu_float64_reference(self):
        import math

        devices = ["cpu"]
        if torch.cuda.is_available():
            devices.append("cuda")
        for length in (64, 256, 1024):
            t = torch.linspace(0.0, 1.0, length, device="cpu", dtype=torch.float64)
            cases = {
                (True, True): torch.sin(math.pi * t),
                (True, False): torch.sin(0.5 * math.pi * t),
                (False, True): torch.sin(0.5 * math.pi * (1.0 - t)),
            }
            for (low, high), expected64 in cases.items():
                for device in devices:
                    for dtype in (torch.float32, torch.float64):
                        with self.subTest(
                            length=length, low=low, high=high,
                            device=device, dtype=dtype,
                        ):
                            weights = at._axis_blend_weights(
                                length, low, high, device, dtype
                            )
                            self.assertEqual(weights.device.type, torch.device(device).type)
                            self.assertEqual(weights.dtype, dtype)
                            expected = expected64.to(dtype)
                            self.assertTrue(torch.equal(weights.cpu(), expected))
                            if device == "cuda":
                                self.assertTrue(weights.is_cuda)

        for device in devices:
            for dtype in (torch.float32, torch.float64):
                ones = at._axis_blend_weights(8, False, False, device, dtype)
                self.assertEqual(ones.dtype, dtype)
                self.assertTrue(torch.equal(ones, torch.ones(8, dtype=dtype, device=device)))

    def test_validate_accum_dtype_rejects_only_mps_float64(self):
        at._validate_accum_dtype(torch.device("cpu"), torch.float64)
        at._validate_accum_dtype(torch.device("cpu"), torch.float32)
        at._validate_accum_dtype(torch.device("mps"), torch.float32)
        if torch.cuda.is_available():
            at._validate_accum_dtype(torch.device("cuda"), torch.float64)
        with self.assertRaisesRegex(ValueError, "MPS"):
            at._validate_accum_dtype(torch.device("mps"), torch.float64)

    def test_inplace_normalization_bit_exact_with_independent_reference(self):
        """参考值来自独立张量的非原地表达式，验证原地 div_ 与旧写法逐位一致。"""
        torch.manual_seed(31)
        for accum_dtype in (torch.float32, torch.float64):
            for output_dtype in (
                torch.float16, torch.bfloat16, torch.float32, torch.float64
            ):
                with self.subTest(accum=accum_dtype, output=output_dtype):
                    base_canvas = (
                        torch.rand((2, 24, 32, 3), dtype=accum_dtype) * 4.0 + 0.25
                    )
                    base_weights = (
                        torch.rand((2, 24, 32, 1), dtype=accum_dtype) * 3.0 + 0.5
                    )
                    # 独立张量：参考路径与待测路径互不影响。
                    canvas_ref = base_canvas.clone()
                    weights_ref = base_weights.clone()
                    canvas_test = base_canvas.clone()
                    weights_test = base_weights.clone()
                    reference = (canvas_ref / weights_ref).to(output_dtype)
                    canvas_test.div_(weights_test)
                    actual = (
                        canvas_test
                        if canvas_test.dtype == output_dtype
                        else canvas_test.to(output_dtype)
                    )
                    self.assertEqual(actual.dtype, output_dtype)
                    self.assertTrue(torch.equal(actual, reference))
                    # 参考张量未被原地操作修改，确保比较对象独立。
                    self.assertTrue(torch.equal(canvas_ref, base_canvas))
                    self.assertTrue(torch.equal(weights_ref, base_weights))

    def test_merge_preserves_float_input_dtypes(self):
        for dtype in (torch.float16, torch.bfloat16, torch.float32, torch.float64):
            with self.subTest(dtype=dtype):
                image = _gradient(64, 48).to(dtype)
                tiles, tile_info, _ = _split(image)
                merged, _ = _merge(tiles, tile_info, "sine", 1.0)
                self.assertEqual(merged.dtype, dtype)
                self.assertEqual(tuple(merged.shape), tuple(image.shape))
                self.assertTrue(torch.isfinite(merged).all())
                self.assertLess(
                    (merged.float() - image.float()).abs().max().item(), 3e-2
                )


if __name__ == "__main__":
    unittest.main(verbosity=2)
