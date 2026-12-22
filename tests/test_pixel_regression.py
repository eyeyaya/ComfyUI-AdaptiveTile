"""真实张量的像素级回归测试（需要真实 torch；缺少时自动跳过）。

与 test_color_match / test_image_color_match 互补：这里用真实张量跑通
AdaptiveTileSplit → AdaptiveTileMerge 的切块、羽化与拼接，而不是只验证
参数与坐标，覆盖：
  - Split → Merge 像素往返误差（无缩放精确还原；proc 对齐缩放后误差上界）
  - 多 batch、极端宽高比、overlap=0、blend_mode=none、feather_strength
  - Batch 与 List 两条路径逐元素一致（Split / Merge / ColorMatch）
  - 模型链改变块分辨率后仍按真实块尺寸拼接
  - float32 / float16 / bfloat16 精度行为

运行：python tests/test_pixel_regression.py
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
    """小图参数：默认 align=1、min_tile_size=0，proc 尺寸等于真实块尺寸（无缩放）。"""
    values = dict(
        base_tile=64,
        base_overlap=8,
        max_tiles=3,
        overlap_div_x=8,
        overlap_div_y=8,
        align=1,
        min_tile_size=0,
        target_megapixels=0.0,
        upscale_method="lanczos",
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
    return at.AdaptiveTileMergeList().merge_list(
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

    # ---------- Split → Merge 像素往返 ----------

    def test_split_merge_roundtrip_exact_without_scaling(self):
        """proc 尺寸等于真实块尺寸时，切块再拼接应逐像素还原原图。"""
        image = _gradient(128, 96)
        tiles, tile_info, text, scaled = _split(image)
        self.assertEqual(tile_info["proc_width"], tile_info["tile_width"])
        self.assertEqual(tile_info["proc_height"], tile_info["tile_height"])
        self.assertEqual(tile_info["actual_tile_count"], 6)
        self.assertTrue(torch.equal(scaled, image))

        merged, merge_info = _merge(tiles, tile_info, "sine", 1.0)
        self.assertEqual(tuple(merged.shape), tuple(image.shape))
        self.assertEqual(tuple(merged.shape), (1, 96, 128, 3))
        self.assertTrue(torch.isfinite(merged).all())
        max_err = (merged - image).abs().max().item()
        self.assertLess(max_err, 1e-5, f"roundtrip max error {max_err}")
        self.assertIn("合并 128x96", merge_info)
        self.assertIn("输入块 6", merge_info)
        self.assertIn("共 6 块", text)

    def test_roundtrip_with_proc_resampling(self):
        """有 proc 缩放（真实块 58 → 处理块 64）时几何仍对齐，平滑图误差有上界。"""
        image = _gradient(160, 160)
        tiles, tile_info, _, _ = _split(image, align=16)
        self.assertTrue(
            tile_info["proc_width"] != tile_info["tile_width"]
            or tile_info["proc_height"] != tile_info["tile_height"]
        )
        self.assertEqual(tiles.shape[0], tile_info["actual_tile_count"])
        self.assertEqual(tiles.shape[1:3], (tile_info["proc_height"], tile_info["proc_width"]))
        self.assertEqual(tiles.shape[-1], 3)

        merged, _ = _merge(tiles, tile_info, "sine", 1.0)
        self.assertEqual(tuple(merged.shape), tuple(image.shape))
        self.assertTrue(torch.isfinite(merged).all())
        error = (merged - image).abs()
        self.assertLess(error.mean().item(), 2e-3)
        self.assertLess(error.max().item(), 3e-2)

    def test_multibatch_roundtrip_keeps_frame_order(self):
        """回归：_merge_impl 曾用 canvas[:, ...] += tile_crop 把单块广播到所有 batch，
        导致 batch>1 时各帧被混成同一份平均结果；这里锁定逐帧写入与帧顺序。"""
        image = _gradient(96, 80, batch=3)
        tiles, tile_info, _, scaled = _split(image, base_tile=40, base_overlap=6, max_tiles=2)
        self.assertEqual(tile_info["batch_size"], 3)
        self.assertEqual(tile_info["actual_tile_count"] * 3, tiles.shape[0])
        self.assertEqual(tuple(scaled.shape), tuple(image.shape))

        merged, _ = _merge(tiles, tile_info, "sine", 1.0)
        self.assertEqual(tuple(merged.shape), (3, 80, 96, 3))
        for index in range(3):
            self.assertLess(
                (merged[index] - image[index]).abs().max().item(),
                1e-5,
                f"frame {index} order or values mismatch",
            )

        # List 链路走同一个 _merge_impl，多 batch 同样必须逐帧还原。
        tiles_l, info_l, _, _ = _split_list(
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
                tiles, tile_info, _, _ = _split(
                    image, base_tile=64, base_overlap=8, max_tiles=3
                )
                self.assertEqual(
                    tuple(tiles.shape),
                    (tile_info["actual_tile_count"], tile_info["proc_height"],
                     tile_info["proc_width"], 3),
                )
                merged, _ = _merge(tiles, tile_info, "sine", 1.0)
                self.assertEqual(tuple(merged.shape), (1, height, width, 3))
                self.assertTrue(torch.isfinite(merged).all())
                self.assertLess((merged - image).abs().max().item(), 1e-5)

    def test_overlap_zero_and_blend_variants_roundtrip(self):
        image = _gradient(96, 96)
        # overlap_div 大于边长/网格 → overlap=0，块间无重叠。
        tiles, tile_info, _, _ = _split(
            image, base_tile=48, base_overlap=0, max_tiles=3,
            overlap_div_x=64, overlap_div_y=64,
        )
        self.assertEqual(tile_info["overlap"], 0)
        self.assertEqual(tile_info["actual_tile_count"], 4)
        merged, info = _merge(tiles, tile_info, "sine", 1.0)
        self.assertIn("overlap=0", info)
        self.assertLess((merged - image).abs().max().item(), 1e-5)

        # 有重叠时：sine 羽化强度 0、blend_mode=none 都应退化为归一化平均并还原原图。
        tiles, tile_info, _, _ = _split(image, base_tile=48, base_overlap=8, max_tiles=3)
        self.assertGreater(tile_info["overlap"], 0)
        for blend_mode, feather in (("sine", 0.5), ("sine", 0.0), ("none", 1.0)):
            with self.subTest(blend_mode=blend_mode, feather=feather):
                merged, _ = _merge(tiles, tile_info, blend_mode, feather)
                self.assertLess((merged - image).abs().max().item(), 1e-5)

    # ---------- Batch / List 两条路径一致性 ----------

    def test_batch_and_list_split_merge_are_equivalent(self):
        image = _gradient(160, 128, batch=2)
        tiles_b, info_b, text_b, scaled_b = _split(image, align=16)
        tiles_l, info_l, text_l, scaled_l = _split_list(image, align=16)

        self.assertIsInstance(tiles_l, list)
        self.assertEqual(len(tiles_l), tiles_b.shape[0])
        self.assertTrue(all(tuple(t.shape) == (1,) + tuple(tiles_b.shape[1:]) for t in tiles_l))
        self.assertEqual(info_b, info_l)
        self.assertEqual(text_b, text_l)
        self.assertTrue(torch.equal(scaled_l, scaled_b))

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
        tiles, tile_info, _, _ = _split(image, align=16)
        positions = tile_info["actual_tile_count"]
        corrupt = _corrupt_tiles(tiles, tile_info["batch_size"], positions)
        corrupt_list = [corrupt[i:i + 1] for i in range(corrupt.shape[0])]

        for method, reference in (("auto", image), ("overlap", None)):
            with self.subTest(method=method):
                out_b, info_b = cm.AdaptiveTileColorMatch().match(
                    corrupt, tile_info, method, 1.0, reference
                )
                out_l, info_l = cm.AdaptiveTileColorMatchList().match_list(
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
        tiles, tile_info, _, _ = _split(image, align=16)
        # 模拟模型链把块改成了第三种分辨率（既不是 proc 也不是 tile）。
        changed_h = max(1, tile_info["proc_height"] * 3 // 4)
        changed_w = max(1, tile_info["proc_width"] * 3 // 4)
        changed = at._scale_image(tiles, changed_w, changed_h, "bilinear")
        self.assertEqual(tuple(changed.shape[1:3]), (changed_h, changed_w))

        merged, info = _merge(changed, tile_info, "sine", 1.0)
        self.assertEqual(tuple(merged.shape), tuple(image.shape))
        self.assertTrue(torch.isfinite(merged).all())
        self.assertIn("已缩放回", info)
        self.assertIn("模型链改变了块分辨率", info)

    def test_merge_rejects_wrong_tile_count(self):
        image = _gradient(128, 96)
        tiles, tile_info, _, _ = _split(image)
        with self.assertRaisesRegex(ValueError, "块数量不匹配"):
            _merge(tiles[:-1], tile_info, "sine", 1.0)

    # ---------- output_scale：保留放大模型分辨率 ----------

    def test_merge_output_scale_split_is_default_backcompat(self):
        """默认 output_scale='split' 行为与历史版本一致：块缩放回 tile 尺寸。"""
        image = _gradient(160, 160)
        tiles, tile_info, _, _ = _split(image, align=16)
        upscaled = at._scale_image(tiles, tiles.shape[2] * 2, tiles.shape[1] * 2, "bilinear")
        merged, info = _merge(upscaled, tile_info, "sine", 1.0)
        self.assertEqual(tuple(merged.shape), tuple(image.shape))
        self.assertIn("已缩放回", info)

    def test_merge_output_scale_auto_preserves_model_upscale(self):
        """auto：块被放大模型 2x 放大后，合并输出 2x 分辨率而非缩回原尺寸。"""
        image = _gradient(256, 256)
        tiles, tile_info, _, _ = _split(image, base_tile=128, base_overlap=16,
                                        max_tiles=3, align=1, min_tile_size=0)
        upscaled = at._scale_image(tiles, tiles.shape[2] * 2, tiles.shape[1] * 2, "bilinear")
        merged, info = _merge(upscaled, tile_info, "sine", 1.0, "auto")
        self.assertEqual(tuple(merged.shape), (1, 512, 512, 3))
        self.assertIn("保留放大模型分辨率", info)

    def test_merge_output_scale_auto_with_target_tile(self):
        """auto 应以「送模型的块尺寸 proc」为基准推导比例，而非真实块 tile。

        场景：split 时 target_tile=768 把块缩到 768 送模型，模型再 2x 放大到
        1536。真实块 tile=425，若用 in_w/tile_w 会得到 3.6x（错），
        用 in_w/proc_w=1536/768 得到 2x（对）。
        """
        image = _gradient(800, 800)
        tiles, tile_info, _, _ = _split(image, base_tile=512, base_overlap=64,
                                        max_tiles=2, align=1, min_tile_size=0,
                                        target_tile=768)
        self.assertEqual(tile_info["proc_width"], 768)
        upscaled = at._scale_image(tiles, tiles.shape[2] * 2, tiles.shape[1] * 2, "bilinear")
        merged, info = _merge(upscaled, tile_info, "sine", 1.0, "auto")
        self.assertEqual(tuple(merged.shape), (1, 1600, 1600, 3))
        self.assertIn("2x2", info)

    def test_merge_output_scale_batch_and_list_equivalent(self):
        """放大模式下 batch 与 list 两条链路输出逐元素一致。"""
        image = _gradient(256, 256)
        tiles_b, info_b, _, _ = _split(image, base_tile=128, base_overlap=16,
                                       max_tiles=3, align=1, min_tile_size=0)
        tiles_l, info_l, _, _ = _split_list(image, base_tile=128, base_overlap=16,
                                            max_tiles=3, align=1, min_tile_size=0)
        up_b = at._scale_image(tiles_b, tiles_b.shape[2] * 2, tiles_b.shape[1] * 2, "bilinear")
        up_l = [at._scale_image(t, t.shape[2] * 2, t.shape[1] * 2, "bilinear") for t in tiles_l]
        merged_b, info_b2 = _merge(up_b, info_b, "sine", 1.0, "auto")
        merged_l, info_l2 = at.AdaptiveTileMergeList().merge_list(
            up_l, [info_l], ["sine"], [1.0], ["auto"]
        )
        self.assertEqual(tuple(merged_b.shape), tuple(merged_l.shape))
        self.assertTrue(torch.allclose(merged_b, merged_l, atol=1e-6, rtol=0))

    def test_merge_output_scale_invalid_rejected(self):
        image = _gradient(128, 96)
        tiles, tile_info, _, _ = _split(image)
        with self.assertRaisesRegex(ValueError, "output_scale"):
            _merge(tiles, tile_info, "sine", 1.0, "bogus")
        with self.assertRaisesRegex(ValueError, "output_scale"):
            _merge(tiles, tile_info, "sine", 1.0, "2")
        with self.assertRaisesRegex(ValueError, "output_scale"):
            _merge(tiles, tile_info, "sine", 1.0, "2x2")

    def test_merge_output_scale_auto_rejects_nonuniform_scale(self):
        """auto：模型把横纵放大成不同倍率（改变宽高比）时应明确报错。"""
        image = _gradient(160, 160)
        tiles, tile_info, _, _ = _split(image)
        nonuniform = at._scale_image(
            tiles, tiles.shape[2] * 2, int(tiles.shape[1] * 1.5), "bilinear"
        )
        with self.assertRaisesRegex(ValueError, "横纵放大比例不一致"):
            _merge(nonuniform, tile_info, "sine", 1.0, "auto")

    def test_merge_output_scale_auto_tolerates_pixel_rounding(self):
        """auto：模型输出尺寸取整造成 1 像素差异（在容差内）时仍正常拼接。"""
        image = _gradient(160, 160)
        tiles, tile_info, _, _ = _split(image)
        upscaled = at._scale_image(tiles, tiles.shape[2] * 2, tiles.shape[1] * 2, "bilinear")
        rounded = upscaled[:, :-1, :, :]  # 高度少 1 像素，模拟输出取整
        merged, info = _merge(rounded, tile_info, "sine", 1.0, "auto")
        # 高度按实际推导比例 (2*tile_h-1)/tile_h 取整：160 * 115/58 ≈ 317
        self.assertEqual(tuple(merged.shape), (1, 317, 320, 3))
        self.assertIn("保留放大模型分辨率", info)

    def test_merge_output_scale_auto_non_square_target_tile(self):
        """target_tile 把非正方形块拉伸为正方形送模型后，auto 仍按 2x 还原几何。"""
        image = _gradient(800, 600)
        tiles, tile_info, text, _ = _split(
            image, base_tile=512, base_overlap=64, max_tiles=2,
            align=1, min_tile_size=0, target_tile=768,
        )
        self.assertEqual(tile_info["proc_width"], 768)
        self.assertEqual(tile_info["proc_height"], 768)
        self.assertNotEqual(tile_info["tile_width"], tile_info["tile_height"])
        self.assertIn("拉伸", text)
        upscaled = at._scale_image(tiles, tiles.shape[2] * 2, tiles.shape[1] * 2, "bilinear")
        merged, info = _merge(upscaled, tile_info, "sine", 1.0, "auto")
        self.assertEqual(tuple(merged.shape), (1, 1200, 1600, 3))
        self.assertIn("2x2", info)

    # ---------- 输入校验 ----------

    def test_non_floating_image_is_rejected(self):
        image = _gradient(64, 64)
        with self.assertRaisesRegex(TypeError, "浮点"):
            _split(image.mul(255).to(torch.uint8))
        tiles, tile_info, _, _ = _split(image)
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
        tiles, tile_info, _, _ = _split(image)
        bad = {k: v for k, v in tile_info.items() if k != "final_width"}
        with self.assertRaisesRegex(ValueError, "final_width"):
            _merge(tiles, bad)
        with self.assertRaisesRegex(ValueError, "blend_mode"):
            _merge(tiles, tile_info, "average", 1.0)
        with self.assertRaisesRegex(ValueError, "feather_strength"):
            _merge(tiles, tile_info, "sine", 1.5)

    # ---------- dtype 行为 ----------

    def test_bf16_roundtrip(self):
        image = _gradient(128, 96).to(torch.bfloat16)
        tiles, tile_info, _, _ = _split(image)
        self.assertEqual(tiles.dtype, torch.bfloat16)
        merged, _ = _merge(tiles, tile_info, "sine", 1.0)
        self.assertEqual(merged.dtype, torch.bfloat16)
        self.assertEqual(tuple(merged.shape), tuple(image.shape))
        self.assertTrue(torch.isfinite(merged).all())
        self.assertLess((merged.float() - image.float()).abs().max().item(), 2e-2)

    def test_fp16_roundtrip_interior_accuracy(self):
        image = _gradient(128, 96).to(torch.float16)
        tiles, tile_info, _, _ = _split(image)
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
        tiles, tile_info, _, _ = _split(image)
        merged, _ = _merge(tiles, tile_info, "sine", 1.0)
        self.assertLess((merged.float() - image.float()).abs().max().item(), 2e-2)

    def test_fp16_scaled_roundtrip_is_finite(self):
        image = _gradient(160, 160).to(torch.float16)
        tiles, tile_info, _, _ = _split(image, align=16)
        self.assertEqual(tiles.dtype, torch.float16)
        merged, _ = _merge(tiles, tile_info, "sine", 1.0)
        self.assertEqual(tuple(merged.shape), tuple(image.shape))
        self.assertTrue(torch.isfinite(merged).all())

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

    def test_split_list_without_scaling_returns_views(self):
        """无需缩放时 List 分块是原图的切片视图，不额外分配整图副本。"""
        image = _gradient(128, 96)
        tiles_l, tile_info, _, _ = _split_list(image)
        self.assertEqual(tile_info["proc_width"], tile_info["tile_width"])
        self.assertEqual(tile_info["proc_height"], tile_info["tile_height"])
        base_ptr = image.untyped_storage().data_ptr()
        for tile in tiles_l:
            self.assertEqual(tile.untyped_storage().data_ptr(), base_ptr)

    def test_list_merge_does_not_concatenate_tiles(self):
        image = _gradient(160, 128, batch=2)
        tiles_b, info_b, _, _ = _split(image, align=16)
        tiles_l, info_l, _, _ = _split_list(image, align=16)
        self.assertTrue(info_b["proc_width"] != info_b["tile_width"]
                        or info_b["proc_height"] != info_b["tile_height"])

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
        tiles_b, tile_info, _, _ = _split(image, align=16)
        tiles_l = [tiles_b[i:i + 1] for i in range(tiles_b.shape[0])]
        changed_h = max(1, tile_info["proc_height"] * 3 // 4)
        changed_w = max(1, tile_info["proc_width"] * 3 // 4)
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
        tiles, tile_info, _, _ = _split(image, align=16)
        positions = tile_info["actual_tile_count"]
        corrupt = _corrupt_tiles(tiles, tile_info["batch_size"], positions)
        corrupt_list = [corrupt[i:i + 1] for i in range(corrupt.shape[0])]

        guard = self._forbid_list_concat(cm._as_image_tensor)
        original_cat = torch.cat
        cat_guard = self._forbid_image_cat(original_cat)
        for method, reference in (("auto", image), ("overlap", None)):
            with self.subTest(method=method):
                with mock.patch.object(cm, "_as_image_tensor", side_effect=guard), \
                        mock.patch.object(torch, "cat", side_effect=cat_guard):
                    out_l, info_l = cm.AdaptiveTileColorMatchList().match_list(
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
            still, _ = cm.AdaptiveTileColorMatchList().match_list(
                corrupt_list, [tile_info], ["overlap"], [0.0]
            )
        for index in range(len(corrupt_list)):
            self.assertEqual(still[index].data_ptr(), corrupt_list[index].data_ptr())

    def test_list_color_match_single_tile_reuses_input_views(self):
        """单块（overlap 无约束）时 List 颜色匹配原样返回视图，不复制整批。"""
        image = _gradient(64, 64)
        tiles_l, tile_info, _, _ = _split_list(image, base_tile=128)
        self.assertEqual(tile_info["actual_tile_count"], 1)
        out_l, info = cm.AdaptiveTileColorMatchList().match_list(
            tiles_l, [tile_info], ["overlap"], [1.0]
        )
        self.assertIn("没有可用的重叠区域", info)
        self.assertEqual(out_l[0].data_ptr(), tiles_l[0].data_ptr())


if __name__ == "__main__":
    unittest.main(verbosity=2)
