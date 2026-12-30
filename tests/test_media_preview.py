"""media_preview.py 的单元测试（payload v2 媒体生成与编码降级）。

运行：python tests/test_media_preview.py
"""
import gc
import importlib.util
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock
import weakref
from fractions import Fraction

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

path = os.path.join(ROOT, "media_preview.py")
spec = importlib.util.spec_from_file_location("media_preview_under_test", path)
mp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mp)

try:
    import numpy as np
    from PIL import Image
except ModuleNotFoundError:  # pragma: no cover
    np = None
    Image = None

try:
    import av as _av
except Exception:  # pragma: no cover
    _av = None

try:
    import video_preview as vp
except Exception:  # pragma: no cover
    vp = None


def _decode(path):
    """用 PyAV 解码 MP4，返回 (video_stream_info, [rgb24 ndarray, ...])。"""
    with _av.open(path) as container:
        stream = container.streams.video[0]
        info = {
            "width": stream.width,
            "height": stream.height,
            "pix_fmt": stream.codec_context.pix_fmt,
            "frames": stream.frames,
            "fps": float(stream.average_rate) if stream.average_rate else None,
        }
        frames = [f.to_ndarray(format="rgb24") for f in container.decode(stream)]
    return info, frames


def _assert_pixel_close(test, actual, expected, tolerance=8):
    test.assertEqual(len(actual), len(expected))
    for a, e in zip(actual, expected):
        test.assertLessEqual(
            abs(int(a) - int(e)),
            tolerance,
            f"pixel {actual.tolist()} != {expected}",
        )


@unittest.skipIf(np is None, "需要 numpy / Pillow（ComfyUI 自带依赖）")
class TestMediaPreviewHelpers(unittest.TestCase):

    def test_validate_fps(self):
        self.assertEqual(mp.validate_fps(None), 24)
        self.assertEqual(mp.validate_fps(24), 24)
        self.assertEqual(mp.validate_fps(1), 1)
        self.assertEqual(mp.validate_fps(60), 60)
        for bad in (0, 61, -1, 24.5, True, "abc", float("nan")):
            with self.assertRaisesRegex(ValueError, "fps"):
                mp.validate_fps(bad)

    def test_validate_preview_start(self):
        self.assertEqual(mp.validate_preview_start(None), 1)
        self.assertEqual(mp.validate_preview_start(1), 1)
        self.assertEqual(mp.validate_preview_start(300), 300)
        self.assertEqual(mp.validate_preview_start(3.0), 3)
        for bad in (0, -1, 1.5, True, "abc", float("nan"), float("inf")):
            with self.assertRaisesRegex(ValueError, "preview_start"):
                mp.validate_preview_start(bad)

    def test_count_frames_and_iter_preview_frames(self):
        batch = np.zeros((3, 4, 5, 3), dtype=np.float32)
        single = np.ones((2, 2, 3), dtype=np.float32)
        tensors = [batch, single, np.zeros((0, 4, 4, 3), dtype=np.float32)]
        self.assertEqual(mp.count_frames(tensors), 4)
        frames = list(mp.iter_preview_frames(tensors, 2))
        self.assertEqual(len(frames), 2)
        self.assertEqual(tuple(frames[0].shape), (4, 5, 3))
        self.assertTrue(np.shares_memory(frames[0], batch))
        self.assertEqual(len(list(mp.iter_preview_frames(tensors, 10))), 4)

    def test_iter_and_sizes_support_start_offset(self):
        batch = np.zeros((2, 4, 5, 3), dtype=np.float32)
        batch[1] = 0.25
        single = np.full((2, 2, 3), 0.5, dtype=np.float32)
        tail = np.full((2, 6, 7, 3), 1.0, dtype=np.float32)  # 2 帧 6x7
        tensors = [batch, single, tail]
        self.assertEqual(mp.count_frames(tensors), 5)

        frames = list(mp.iter_preview_frames(tensors, 10, start=1))
        self.assertEqual(len(frames), 4)
        self.assertTrue(np.shares_memory(frames[0], batch))
        self.assertAlmostEqual(float(frames[0][0, 0, 0]), 0.25, places=5)
        self.assertEqual(tuple(frames[1].shape), (2, 2, 3))
        self.assertEqual(tuple(frames[2].shape), (6, 7, 3))

        # 步长跨容器：start 落在第二个容器、第三个容器中间。
        limited = list(mp.iter_preview_frames(tensors, 2, start=2))
        self.assertEqual(len(limited), 2)
        self.assertAlmostEqual(float(limited[0][0, 0, 0]), 0.5, places=5)
        self.assertEqual(tuple(limited[1].shape), (6, 7, 3))
        self.assertEqual(len(list(mp.iter_preview_frames(tensors, 10, start=4))), 1)
        self.assertEqual(list(mp.iter_preview_frames(tensors, 10, start=5)), [])

        self.assertEqual(
            mp._preview_sizes(tensors, 3, start=1),
            [(5, 4), (2, 2), (7, 6)],
        )
        self.assertEqual(mp._preview_sizes(tensors, 5, start=4), [(7, 6)])
        for bad in (-1, 1.5, True, "x"):
            with self.assertRaisesRegex(ValueError, "start"):
                mp._coerce_start_offset(bad)

    def test_invalid_rank_raises(self):
        with self.assertRaisesRegex(ValueError, "IMAGE 输入必须是"):
            mp.count_frames([np.zeros((4, 5), dtype=np.float32)])
        with self.assertRaisesRegex(ValueError, "IMAGE 输入必须是"):
            list(mp.iter_preview_frames([np.zeros((1, 1, 2, 2, 2, 3), dtype=np.float32)], 2))

    def test_frame_to_uint8_clips_and_cleans(self):
        frame = np.array([[[np.nan, -1.0, 2.0]]], dtype=np.float32)
        self.assertEqual(mp.frame_to_uint8(frame).tolist(), [[[0, 0, 255]]])

    def test_frame_to_uint8_preserves_channel_semantics(self):
        gray = mp.frame_to_uint8(np.full((2, 3, 1), 0.5, dtype=np.float32))
        self.assertEqual(gray.shape, (2, 3))
        self.assertEqual(int(gray[0, 0]), 127)
        gray_alpha = mp.frame_to_uint8(np.full((2, 3, 2), 0.5, dtype=np.float32))
        self.assertEqual(gray_alpha.shape, (2, 3, 2))
        rgba = mp.frame_to_uint8(np.full((2, 3, 4), 0.5, dtype=np.float32))
        self.assertEqual(rgba.shape, (2, 3, 4))
        # 超过 4 通道只保留前 4 通道（RGB + Alpha）。
        extra = mp.frame_to_uint8(np.full((2, 3, 6), 0.5, dtype=np.float32))
        self.assertEqual(extra.shape, (2, 3, 4))

    def test_to_rgb_composites_alpha_over_black(self):
        def rgba(r, g, b, a):
            frame = np.array([[[r, g, b, a]]], dtype=np.float32)
            return mp._to_rgb(mp.frame_to_uint8(frame))

        # 全透明白 -> 黑；不透明白保持白；半透明红按黑底预乘。
        self.assertEqual(rgba(1.0, 1.0, 1.0, 0.0)[0, 0].tolist(), [0, 0, 0])
        self.assertEqual(rgba(1.0, 1.0, 1.0, 1.0)[0, 0].tolist(), [255, 255, 255])
        half_red = rgba(1.0, 0.0, 0.0, 0.5)[0, 0].tolist()
        self.assertLessEqual(abs(half_red[0] - 127), 1)
        self.assertEqual(half_red[1:], [0, 0])
        # 灰度 + Alpha 同样黑底合成；2 通道不再被当成纯灰度。
        ga = mp.frame_to_uint8(np.array([[[1.0, 0.0], [0.5, 0.5]]], dtype=np.float32))
        rgb = mp._to_rgb(ga)
        self.assertEqual(rgb[0, 0].tolist(), [0, 0, 0])
        self.assertTrue(all(abs(int(v) - 64) <= 1 for v in rgb[0, 1]))
        # 3 通道原样输出。
        rgb3 = mp._to_rgb(np.array([[[1, 2, 3]]], dtype=np.uint8))
        self.assertEqual(rgb3[0, 0].tolist(), [1, 2, 3])

    def test_fit_preview_size(self):
        self.assertEqual(mp.fit_preview_size(1280, 720, max_edge=2048), (1280, 720, False))
        self.assertEqual(mp.fit_preview_size(2048, 1024, max_edge=2048), (2048, 1024, False))
        # 横图超限：长边缩到上限，另一侧等比
        self.assertEqual(mp.fit_preview_size(9984, 4992, max_edge=2048), (2048, 1024, True))
        # 竖图超限
        self.assertEqual(mp.fit_preview_size(2496, 3344, max_edge=2048)[0], 1529)
        self.assertEqual(mp.fit_preview_size(2496, 3344, max_edge=2048)[1], 2048)
        self.assertTrue(mp.fit_preview_size(2496, 3344, max_edge=2048)[2])
        self.assertEqual(mp.fit_preview_size(4000, 13376, max_edge=2048)[:2], (612, 2048))
        with self.assertRaises(mp.EncodeError):
            mp.fit_preview_size(0, 10)

    def test_probe_encoder_shape(self):
        mp._reset_encoder_cache()
        ok, reason = mp.probe_encoder()
        self.assertIsInstance(ok, bool)
        if not ok:
            self.assertIsInstance(reason, str)
        # 第二次调用命中缓存
        self.assertEqual(mp.probe_encoder(), (ok, reason))

    def test_canvas_frame_centers_mixed_sizes_within_one_pixel(self):
        frame = np.ones((5, 7, 3), dtype=np.float32)
        canvas = mp._canvas_frame(frame, 10, 8)
        self.assertEqual(canvas.shape, (8, 10, 3))
        # 7x5 居中进 10x8：左 1 右 2、上 1 下 2，偏差 1px 以内。
        self.assertTrue((canvas[:, 0] == 0).all())
        self.assertTrue((canvas[:, 8:] == 0).all())
        self.assertTrue((canvas[0, :] == 0).all())
        self.assertTrue((canvas[6:, :] == 0).all())
        self.assertTrue((canvas[1:6, 1:8] == 255).all())
        self.assertEqual((canvas > 0).any(axis=(1, 2)).nonzero()[0].tolist()[0], 1)
        self.assertEqual((canvas > 0).any(axis=(1, 2)).nonzero()[0].tolist()[-1], 5)

    def test_downscaled_mixed_sizes_keep_symmetric_black_bars(self):
        frame_a = np.ones((8, 16, 3), dtype=np.float32)  # 16x8
        frame_b = np.ones((16, 8, 3), dtype=np.float32)  # 8x16
        canvas_a = mp._canvas_frame(frame_a, 16, 16, 8, 8)
        self.assertTrue((canvas_a[:2] == 0).all())
        self.assertTrue((canvas_a[2:6] == 255).all())
        self.assertTrue((canvas_a[6:] == 0).all())
        canvas_b = mp._canvas_frame(frame_b, 16, 16, 8, 8)
        self.assertTrue((canvas_b[:, :2] == 0).all())
        self.assertTrue((canvas_b[:, 2:6] == 255).all())
        self.assertTrue((canvas_b[:, 6:] == 0).all())


@unittest.skipIf(np is None, "需要 numpy / Pillow（ComfyUI 自带依赖）")
class TestBuildSideMedia(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="adaptive_media_test_")
        self._encoder = mp.probe_encoder()
        if not self._encoder[0]:
            self.skipTest(f"PyAV / libx264 不可用：{self._encoder[1]}")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _frames(self, count, height=8, width=12, value=0.0):
        batch = np.full((count, height, width, 3), value, dtype=np.float32)
        return [batch]

    def test_empty_input_returns_empty_kind(self):
        self.assertEqual(mp.build_side_media([], "a", 24, temp_dir=self.temp_dir), {"kind": "empty"})
        empty_batch = [np.zeros((0, 4, 4, 3), dtype=np.float32)]
        self.assertEqual(
            mp.build_side_media(empty_batch, "a", 24, temp_dir=self.temp_dir),
            {"kind": "empty"},
        )

    def test_single_frame_uses_png(self):
        frames = [np.full((1, 6, 8, 3), 0.5, dtype=np.float32)]
        side = mp.build_side_media(frames, "a", 24, temp_dir=self.temp_dir)
        self.assertEqual(side["kind"], "image")
        self.assertEqual(side["total"], 1)
        self.assertEqual((side["width"], side["height"]), (8, 6))
        self.assertNotIn("fallback", side)
        self.assertEqual(len(side["images"]), 1)
        ref = side["images"][0]
        self.assertEqual((ref["width"], ref["height"], ref["index"]), (8, 6, 0))
        path = os.path.join(self.temp_dir, side["filename"])
        self.assertTrue(os.path.isfile(path))
        with Image.open(path) as saved:
            self.assertEqual(saved.format, "PNG")
            self.assertEqual(saved.size, (8, 6))
            self.assertEqual(saved.getpixel((0, 0))[0], 127)

    def test_single_frame_rgba_png_keeps_alpha(self):
        frame = np.zeros((1, 2, 2, 4), dtype=np.float32)
        frame[0, 0, 0] = [1.0, 1.0, 1.0, 0.0]  # 全透明白
        frame[0, 1, 1] = [1.0, 0.0, 0.0, 1.0]  # 不透红
        side = mp.build_side_media([frame], "a", 24, temp_dir=self.temp_dir)
        self.assertEqual(side["kind"], "image")
        with Image.open(os.path.join(self.temp_dir, side["filename"])) as saved:
            self.assertEqual(saved.mode, "RGBA")
            self.assertEqual(saved.getpixel((0, 0)), (255, 255, 255, 0))
            self.assertEqual(saved.getpixel((1, 1)), (255, 0, 0, 255))

    def test_single_frame_gray_alpha_png_keeps_alpha(self):
        frame = np.zeros((1, 2, 2, 2), dtype=np.float32)
        frame[0, 0, 0] = [1.0, 0.0]
        frame[0, 1, 1] = [1.0, 1.0]
        side = mp.build_side_media([frame], "a", 24, temp_dir=self.temp_dir)
        self.assertEqual(side["kind"], "image")
        with Image.open(os.path.join(self.temp_dir, side["filename"])) as saved:
            self.assertEqual(saved.mode, "LA")
            self.assertEqual(saved.getpixel((0, 0)), (255, 0))
            self.assertEqual(saved.getpixel((1, 1)), (255, 255))

    def test_rgba_multi_frame_composites_alpha_over_black(self):
        batch = np.zeros((3, 8, 8, 4), dtype=np.float32)
        batch[0] = [1.0, 1.0, 1.0, 0.0]  # 全透明白 -> 黑
        batch[1] = [1.0, 0.0, 0.0, 0.5]  # 半透红 -> 暗红
        batch[2] = [0.0, 1.0, 0.0, 1.0]  # 不透绿 -> 不变
        side = mp.build_side_media([batch], "a", 24, temp_dir=self.temp_dir)
        self.assertEqual(side["kind"], "video")
        _, decoded = _decode(os.path.join(self.temp_dir, side["filename"]))
        self.assertEqual(len(decoded), 3)
        _assert_pixel_close(self, decoded[0][4, 4], [0, 0, 0], tolerance=8)
        _assert_pixel_close(self, decoded[1][4, 4], [127, 0, 0], tolerance=12)
        _assert_pixel_close(self, decoded[2][4, 4], [0, 255, 0], tolerance=12)

    def test_gray_alpha_multi_frame_composites_alpha_over_black(self):
        batch = np.zeros((2, 8, 8, 2), dtype=np.float32)
        batch[0] = [1.0, 0.0]
        batch[1] = [1.0, 0.5]
        side = mp.build_side_media([batch], "a", 24, temp_dir=self.temp_dir)
        self.assertEqual(side["kind"], "video")
        _, decoded = _decode(os.path.join(self.temp_dir, side["filename"]))
        self.assertEqual(len(decoded), 2)
        _assert_pixel_close(self, decoded[0][4, 4], [0, 0, 0], tolerance=8)
        _assert_pixel_close(self, decoded[1][4, 4], [127, 127, 127], tolerance=12)

    def test_fallback_png_keeps_alpha(self):
        batch = np.zeros((2, 4, 6, 4), dtype=np.float32)
        batch[0, 0, 0] = [1.0, 1.0, 1.0, 0.0]
        batch[1] = [0.0, 1.0, 0.0, 1.0]
        with unittest.mock.patch.object(mp, "probe_encoder", return_value=(False, "missing")):
            side = mp.build_side_media([batch], "a", 24, temp_dir=self.temp_dir)
        self.assertEqual(side["kind"], "image")
        self.assertEqual(side["fallback"]["code"], "encoder_missing")
        with Image.open(os.path.join(self.temp_dir, side["filename"])) as saved:
            self.assertEqual(saved.mode, "RGBA")
            self.assertEqual(saved.getpixel((0, 0))[3], 0)

    def test_multi_frame_holds_rgb_unchanged(self):
        batch = np.zeros((2, 8, 8, 3), dtype=np.float32)
        batch[..., 0] = 0.2
        batch[..., 1] = 0.6
        batch[..., 2] = 1.0
        side = mp.build_side_media([batch], "a", 24, temp_dir=self.temp_dir)
        self.assertEqual(side["kind"], "video")
        _, decoded = _decode(os.path.join(self.temp_dir, side["filename"]))
        _assert_pixel_close(self, decoded[0][4, 4], [51, 153, 255], tolerance=12)

    def test_multi_frame_encodes_mp4(self):
        frames = self._frames(3, value=0.5)
        side = mp.build_side_media(frames, "b", 24, temp_dir=self.temp_dir)
        self.assertEqual(side["kind"], "video")
        self.assertEqual(side["filename"].rsplit(".", 1)[-1], "mp4")
        self.assertEqual((side["width"], side["height"]), (12, 8))
        self.assertEqual(side["fps"], 24)
        self.assertEqual(side["frame_count"], 3)
        self.assertEqual(side["total"], 3)
        self.assertAlmostEqual(side["duration"], 3 / 24, places=6)
        self.assertFalse(side["truncated"])
        self.assertFalse(side["mixed_sizes"])
        self.assertNotIn("fallback", side)

        path = os.path.join(self.temp_dir, side["filename"])
        self.assertTrue(os.path.isfile(path))
        with open(path, "rb") as handle:
            data = handle.read()
        self.assertLess(data.find(b"moov"), data.find(b"mdat"))
        info, decoded = _decode(path)
        self.assertEqual(len(decoded), 3)
        self.assertEqual(info["frames"], 3)
        self.assertEqual(info["pix_fmt"], "yuv420p")
        self.assertEqual((info["width"], info["height"]), (12, 8))
        _assert_pixel_close(self, decoded[0][4, 6], [127, 127, 127])

    def test_truncated_by_frame_limit(self):
        with unittest.mock.patch.object(mp, "MAX_PREVIEW_FRAMES", 5):
            side = mp.build_side_media(self._frames(7), "a", 24, temp_dir=self.temp_dir)
        self.assertEqual(side["kind"], "video")
        self.assertEqual(side["frame_count"], 5)
        self.assertEqual(side["total"], 7)
        self.assertTrue(side["truncated"])
        self.assertAlmostEqual(side["duration"], 5 / 24, places=6)

    def test_truncated_by_duration_limit(self):
        with unittest.mock.patch.object(mp, "MAX_PREVIEW_SECONDS", 1):
            side = mp.build_side_media(self._frames(8), "a", 5, temp_dir=self.temp_dir)
        self.assertEqual(side["frame_count"], 5)
        self.assertEqual(side["total"], 8)
        self.assertTrue(side["truncated"])

    def test_preview_start_offsets_encoded_range(self):
        # 每帧亮度递增，便于确认编码的是 [start, start + limit) 窗口。
        levels = [0.0, 0.2, 0.4, 0.6, 0.8, 1.0]
        frames = [np.full((1, 8, 12, 3), level, dtype=np.float32) for level in levels]
        default_side = mp.build_side_media(frames, "a", 24, temp_dir=self.temp_dir)
        self.assertEqual(default_side["start"], 0)
        self.assertFalse(default_side["truncated"])

        side = mp.build_side_media(frames, "a", 24, temp_dir=self.temp_dir, start=2)
        self.assertEqual(side["kind"], "video")
        self.assertEqual(side["start"], 2)
        self.assertEqual(side["frame_count"], 4)
        self.assertEqual(side["total"], 6)
        self.assertTrue(side["truncated"])
        self.assertAlmostEqual(side["duration"], 4 / 24, places=6)
        _, decoded = _decode(os.path.join(self.temp_dir, side["filename"]))
        self.assertEqual(len(decoded), 4)
        for decoded_frame, expected in zip(decoded, levels[2:]):
            expected_value = int(round(expected * 255))
            _assert_pixel_close(self, decoded_frame[4, 6], [expected_value] * 3, tolerance=10)

    def test_preview_start_truncation_and_clamp(self):
        levels = [0.0, 0.15, 0.3, 0.45, 0.6, 0.75, 0.9, 1.0]
        frames = [np.full((1, 8, 12, 3), level, dtype=np.float32) for level in levels]
        with unittest.mock.patch.object(mp, "MAX_PREVIEW_FRAMES", 3):
            side = mp.build_side_media(frames, "a", 24, temp_dir=self.temp_dir, start=4)
        self.assertEqual(side["kind"], "video")
        self.assertEqual((side["start"], side["frame_count"], side["total"]), (4, 3, 8))
        self.assertTrue(side["truncated"])
        _, decoded = _decode(os.path.join(self.temp_dir, side["filename"]))
        self.assertEqual(len(decoded), 3)
        for decoded_frame, expected in zip(decoded, levels[4:7]):
            expected_value = int(round(expected * 255))
            _assert_pixel_close(self, decoded_frame[4, 6], [expected_value] * 3, tolerance=10)

        # 起点超出总帧数：夹到最后一帧，按单帧 PNG 输出并保留 total / start。
        clamped = mp.build_side_media(frames, "b", 24, temp_dir=self.temp_dir, start=99)
        self.assertEqual(clamped["kind"], "image")
        self.assertEqual((clamped["start"], clamped["total"]), (7, 8))
        self.assertNotIn("fallback", clamped)
        with Image.open(os.path.join(self.temp_dir, clamped["filename"])) as saved:
            self.assertGreaterEqual(saved.getpixel((0, 0))[0], 245)

        # 单帧输入即使指定起点也固定为第 1 帧。
        single = mp.build_side_media(frames[:1], "a", 24, temp_dir=self.temp_dir, start=5)
        self.assertEqual((single["kind"], single["start"], single["total"]), ("image", 0, 1))
        # 起点落在倒数第 1 帧：窗口仅 1 帧，按 PNG 输出。
        last_only = mp.build_side_media(frames, "a", 24, temp_dir=self.temp_dir, start=7)
        self.assertEqual((last_only["kind"], last_only["start"], last_only["total"]), ("image", 7, 8))

    def test_mixed_sizes_use_max_canvas_with_black_centered_padding(self):
        first = np.full((1, 4, 8, 3), 0.5, dtype=np.float32)   # 8x4
        second = np.zeros((1, 8, 4, 3), dtype=np.float32)      # 4x8 红
        second[..., 0] = 1.0
        side = mp.build_side_media([first, second], "a", 24, temp_dir=self.temp_dir)
        self.assertEqual(side["kind"], "video")
        self.assertEqual((side["width"], side["height"]), (8, 8))
        self.assertTrue(side["mixed_sizes"])
        _, decoded = _decode(os.path.join(self.temp_dir, side["filename"]))
        self.assertEqual(len(decoded), 2)

        frame0 = decoded[0]  # 8x4 居中 -> 上下各 2px 黑边
        _assert_pixel_close(self, frame0[0, 0], [0, 0, 0], tolerance=4)
        _assert_pixel_close(self, frame0[2, 0], [127, 127, 127])
        _assert_pixel_close(self, frame0[7, 0], [0, 0, 0], tolerance=4)

        frame1 = decoded[1]  # 4x8 居中 -> 左右各 2px 黑边
        _assert_pixel_close(self, frame1[0, 0], [0, 0, 0], tolerance=4)
        _assert_pixel_close(self, frame1[0, 2], [255, 0, 0])
        _assert_pixel_close(self, frame1[0, 7], [0, 0, 0], tolerance=4)

    def test_odd_canvas_padded_to_even_for_encoder(self):
        frames = self._frames(2, height=9, width=15, value=1.0)  # 蓝
        side = mp.build_side_media(frames, "a", 24, temp_dir=self.temp_dir)
        self.assertEqual((side["width"], side["height"]), (15, 9))
        info, decoded = _decode(os.path.join(self.temp_dir, side["filename"]))
        self.assertEqual((info["width"], info["height"]), (16, 10))
        self.assertEqual(len(decoded), 2)

    def test_odd_canvas_visible_pixels_unchanged_and_padding_is_one_pixel(self):
        # 15x9：左 7 列红、右 8 列蓝，验证补边不改变可见区域内容与位置。
        batch = np.zeros((2, 9, 15, 3), dtype=np.float32)
        batch[:, :, :7, 0] = 1.0
        batch[:, :, 7:, 2] = 1.0
        side = mp.build_side_media([batch], "a", 24, temp_dir=self.temp_dir)
        self.assertEqual(side["kind"], "video")
        self.assertEqual((side["width"], side["height"]), (15, 9))
        info, decoded = _decode(os.path.join(self.temp_dir, side["filename"]))
        # 流尺寸只比可见尺寸多 1px（奇数补偶），每轴最多补 1px。
        self.assertEqual(info["width"] - side["width"], 1)
        self.assertEqual(info["height"] - side["height"], 1)
        frame = decoded[0]
        _assert_pixel_close(self, frame[4, 2], [255, 0, 0], tolerance=12)
        _assert_pixel_close(self, frame[4, 12], [0, 0, 255], tolerance=12)
        # 补齐行 / 列是边缘像素复制，不是黑边。
        _assert_pixel_close(self, frame[4, 15], frame[4, 14], tolerance=12)
        _assert_pixel_close(self, frame[9, 2], frame[8, 2], tolerance=12)
        _assert_pixel_close(self, frame[9, 12], frame[8, 12], tolerance=12)

    def test_odd_canvas_aspect_error_is_bounded_at_typical_sizes(self):
        # 常规尺寸（约 400px 以上）下补 1px 带来的宽高比相对误差 < 0.2%，不可察觉。
        for width, height in ((1023, 1025), (925, 1209), (401, 1001)):
            self.assertEqual(mp.fit_preview_size(width, height), (width, height, False))
            enc_w = width + (width & 1)
            enc_h = height + (height & 1)
            visible_ratio = width / height
            encoded_ratio = enc_w / enc_h
            self.assertLess(abs(encoded_ratio - visible_ratio) / visible_ratio, 0.002)

    def test_downscaled_subject_keeps_center_and_bar_symmetry(self):
        batch = np.zeros((2, 16, 32, 3), dtype=np.float32)
        batch[:, 4:12, 12:20, :] = 1.0  # 8x8 白色主体居中
        with unittest.mock.patch.object(mp, "MAX_PREVIEW_EDGE", 16):
            side = mp.build_side_media([batch], "a", 24, temp_dir=self.temp_dir)
        self.assertEqual((side["width"], side["height"]), (16, 8))
        self.assertTrue(side["downscaled"])
        _, decoded = _decode(os.path.join(self.temp_dir, side["filename"]))
        frame = decoded[0]
        bright = frame.mean(axis=-1) > 150
        ys, xs = bright.nonzero()
        self.assertGreater(len(xs), 0)
        center_x = (int(xs.min()) + int(xs.max())) / 2.0
        center_y = (int(ys.min()) + int(ys.max())) / 2.0
        self.assertLessEqual(abs(center_x - 7.5), 1.0)
        self.assertLessEqual(abs(center_y - 3.5), 1.0)
        left = int(xs.min())
        right = (16 - 1) - int(xs.max())
        top = int(ys.min())
        bottom = (8 - 1) - int(ys.max())
        self.assertLessEqual(abs(left - right), 1)
        self.assertLessEqual(abs(top - bottom), 1)

    def test_oversized_preview_geometry_matches_fit_preview_size(self):
        frames = self._frames(3, height=24, width=40, value=0.5)
        with unittest.mock.patch.object(mp, "MAX_PREVIEW_EDGE", 16):
            side_a = mp.build_side_media(frames, "a", 24, temp_dir=self.temp_dir)
            side_b = mp.build_side_media(frames, "b", 24, temp_dir=self.temp_dir)
            expected = mp.fit_preview_size(40, 24, 16)
        self.assertEqual((side_a["width"], side_a["height"], side_a["downscaled"]), expected)
        # A / B 相同源画布得到完全相同的预览几何。
        for key in ("width", "height", "source_width", "source_height", "downscaled"):
            self.assertEqual(side_a[key], side_b[key])
        self.assertEqual((side_a["source_width"], side_a["source_height"]), (40, 24))
        info, decoded = _decode(os.path.join(self.temp_dir, side_a["filename"]))
        self.assertEqual((info["width"], info["height"]), expected[:2])
        _assert_pixel_close(self, decoded[0][4, 8], [127, 127, 127])

    def test_encoder_missing_falls_back_to_first_frame_png(self):
        frames = [np.full((1, 4, 6, 3), 0.5, dtype=np.float32),
                  np.full((1, 4, 6, 3), 1.0, dtype=np.float32)]
        with unittest.mock.patch.object(mp, "probe_encoder", return_value=(False, "missing")):
            side = mp.build_side_media(frames, "a", 24, temp_dir=self.temp_dir)
        self.assertEqual(side["kind"], "image")
        self.assertEqual(side["total"], 2)
        self.assertEqual(side["fallback"]["code"], "encoder_missing")
        self.assertEqual(len(side["images"]), 1)
        self.assertTrue(side["filename"].endswith(".png"))
        self.assertTrue(os.path.isfile(os.path.join(self.temp_dir, side["filename"])))
        mp4_files = [name for name in os.listdir(self.temp_dir) if name.endswith(".mp4")]
        self.assertEqual(mp4_files, [])
        with Image.open(os.path.join(self.temp_dir, side["filename"])) as saved:
            self.assertEqual(saved.getpixel((0, 0))[0], 127)

    def test_encode_failure_falls_back_and_removes_partial_output(self):
        frames = [np.full((1, 4, 6, 3), 0.5, dtype=np.float32),
                  np.full((1, 4, 6, 3), 1.0, dtype=np.float32)]
        with unittest.mock.patch.object(mp, "probe_encoder", return_value=(True, None)), \
                unittest.mock.patch.object(mp, "encode_sequence", side_effect=mp.EncodeError("boom")):
            side = mp.build_side_media(frames, "b", 24, temp_dir=self.temp_dir)
        self.assertEqual(side["kind"], "image")
        self.assertEqual(side["total"], 2)
        self.assertEqual(side["fallback"]["code"], "encode_failed")
        self.assertTrue(side["filename"].endswith(".png"))
        leftover = [name for name in os.listdir(self.temp_dir) if name.endswith(".mp4")]
        self.assertEqual(leftover, [])

    def test_fallback_with_preview_start_uses_window_first_frame(self):
        frames = [np.full((1, 4, 6, 3), 0.0, dtype=np.float32),
                  np.full((1, 4, 6, 3), 0.5, dtype=np.float32),
                  np.full((1, 4, 6, 3), 1.0, dtype=np.float32),
                  np.full((1, 4, 6, 3), 1.0, dtype=np.float32)]
        with unittest.mock.patch.object(mp, "probe_encoder", return_value=(False, "missing")):
            side = mp.build_side_media(frames, "a", 24, temp_dir=self.temp_dir, start=2)
        self.assertEqual(side["kind"], "image")
        self.assertEqual((side["start"], side["total"]), (2, 4))
        self.assertEqual(side["fallback"]["code"], "encoder_missing")
        with Image.open(os.path.join(self.temp_dir, side["filename"])) as saved:
            self.assertGreaterEqual(saved.getpixel((0, 0))[0], 250)

    def test_single_frame_does_not_require_encoder(self):
        frames = [np.full((1, 4, 6, 3), 0.5, dtype=np.float32)]
        with unittest.mock.patch.object(mp, "probe_encoder", return_value=(False, "missing")):
            side = mp.build_side_media(frames, "a", 24, temp_dir=self.temp_dir)
        self.assertEqual(side["kind"], "image")
        self.assertNotIn("fallback", side)

    def test_non_oversized_video_is_not_downscaled(self):
        side = mp.build_side_media(self._frames(2, height=8, width=12), "a", 24, temp_dir=self.temp_dir)
        self.assertEqual(side["kind"], "video")
        self.assertEqual((side["width"], side["height"]), (12, 8))
        self.assertEqual((side["source_width"], side["source_height"]), (12, 8))
        self.assertFalse(side["downscaled"])

    def test_oversized_canvas_downscales_video_preview_only(self):
        frames = self._frames(3, height=16, width=32, value=0.5)
        with unittest.mock.patch.object(mp, "MAX_PREVIEW_EDGE", 16):
            side = mp.build_side_media(frames, "a", 24, temp_dir=self.temp_dir)
        self.assertEqual(side["kind"], "video")
        self.assertEqual((side["width"], side["height"]), (16, 8))
        self.assertEqual((side["source_width"], side["source_height"]), (32, 16))
        self.assertTrue(side["downscaled"])
        info, decoded = _decode(os.path.join(self.temp_dir, side["filename"]))
        self.assertEqual((info["width"], info["height"]), (16, 8))
        self.assertEqual(len(decoded), 3)
        _assert_pixel_close(self, decoded[0][4, 8], [127, 127, 127])

    def test_oversized_portrait_downscale_preserves_aspect(self):
        frames = self._frames(2, height=32, width=16, value=1.0)
        with unittest.mock.patch.object(mp, "MAX_PREVIEW_EDGE", 16):
            side = mp.build_side_media(frames, "a", 24, temp_dir=self.temp_dir)
        self.assertEqual((side["width"], side["height"]), (8, 16))
        self.assertTrue(side["downscaled"])
        info, decoded = _decode(os.path.join(self.temp_dir, side["filename"]))
        self.assertEqual((info["width"], info["height"]), (8, 16))
        self.assertEqual(len(decoded), 2)

    def test_oversized_mixed_sizes_keep_black_padding_after_downscale(self):
        first = np.full((1, 8, 16, 3), 0.5, dtype=np.float32)   # 16x8 -> 红? 灰
        second = np.zeros((1, 16, 8, 3), dtype=np.float32)
        second[..., 0] = 1.0                                     # 8x16 红
        with unittest.mock.patch.object(mp, "MAX_PREVIEW_EDGE", 8):
            side = mp.build_side_media([first, second], "a", 24, temp_dir=self.temp_dir)
        self.assertEqual(side["kind"], "video")
        self.assertEqual((side["width"], side["height"]), (8, 8))
        self.assertEqual((side["source_width"], side["source_height"]), (16, 16))
        self.assertTrue(side["downscaled"])
        self.assertTrue(side["mixed_sizes"])
        _, decoded = _decode(os.path.join(self.temp_dir, side["filename"]))
        frame0 = decoded[0]  # 16x8 居中 -> 缩到 8x8 后上下各约 2px 黑边
        _assert_pixel_close(self, frame0[0, 4], [0, 0, 0], tolerance=6)
        _assert_pixel_close(self, frame0[4, 4], [127, 127, 127], tolerance=10)
        _assert_pixel_close(self, frame0[7, 4], [0, 0, 0], tolerance=6)
        frame1 = decoded[1]  # 8x16 居中 -> 左右各约 2px 黑边
        _assert_pixel_close(self, frame1[4, 0], [0, 0, 0], tolerance=6)
        _assert_pixel_close(self, frame1[4, 4], [255, 0, 0], tolerance=10)
        _assert_pixel_close(self, frame1[4, 7], [0, 0, 0], tolerance=6)

    def test_single_frame_png_is_not_downscaled(self):
        frames = [np.full((1, 16, 32, 3), 0.5, dtype=np.float32)]
        with unittest.mock.patch.object(mp, "MAX_PREVIEW_EDGE", 16):
            side = mp.build_side_media(frames, "a", 24, temp_dir=self.temp_dir)
        self.assertEqual(side["kind"], "image")
        self.assertEqual((side["width"], side["height"]), (32, 16))
        with Image.open(os.path.join(self.temp_dir, side["filename"])) as saved:
            self.assertEqual(saved.size, (32, 16))

    def test_fallback_png_is_not_downscaled(self):
        frames = [np.full((1, 16, 32, 3), 0.5, dtype=np.float32),
                  np.full((1, 16, 32, 3), 1.0, dtype=np.float32)]
        with unittest.mock.patch.object(mp, "MAX_PREVIEW_EDGE", 16), \
                unittest.mock.patch.object(mp, "probe_encoder", return_value=(False, "missing")):
            side = mp.build_side_media(frames, "a", 24, temp_dir=self.temp_dir)
        self.assertEqual(side["kind"], "image")
        self.assertEqual(side["fallback"]["code"], "encoder_missing")
        self.assertEqual((side["width"], side["height"]), (32, 16))
        with Image.open(os.path.join(self.temp_dir, side["filename"])) as saved:
            self.assertEqual(saved.size, (32, 16))

    def test_output_and_error_kinds_are_explicit(self):
        frames = [np.full((1, 4, 6, 3), 0.5, dtype=np.float32)]
        side = mp.build_side_media(frames, "a", 24, temp_dir=self.temp_dir)
        self.assertIn(side["kind"], {"image"})
        # 连续两次执行生成不同 token 的临时文件（不复用上一次结果）
        second = mp.build_side_media(frames, "a", 24, temp_dir=self.temp_dir)
        self.assertNotEqual(side["filename"], second["filename"])

    def test_build_side_media_reports_encoding_progress(self):
        ok, reason = mp.probe_encoder()
        if not ok:
            self.skipTest(f"PyAV / libx264 不可用：{reason}")
        frames = [np.full((1, 4, 4, 3), level, dtype=np.float32) for level in (0.0, 0.5, 1.0)]
        calls = []
        side = mp.build_side_media(
            frames, "a", 24, temp_dir=self.temp_dir,
            progress=lambda done, total: calls.append((done, total)),
        )
        self.assertEqual(side["kind"], "video")
        self.assertEqual(calls[-1], (3, 3))
        self.assertEqual([done for done, _ in calls], [1, 2, 3])
        self.assertTrue(all(total == 3 for _, total in calls))

        # 进度回调抛错不影响编码结果。
        broken_calls = []

        def broken(done, total):
            broken_calls.append(done)
            raise RuntimeError("progress failed")

        side = mp.build_side_media(frames, "a", 24, temp_dir=self.temp_dir, progress=broken)
        self.assertEqual(side["kind"], "video")
        self.assertEqual(side["frame_count"], 3)
        self.assertEqual(broken_calls, [1, 2, 3])


@unittest.skipIf(np is None, "需要 numpy / Pillow（ComfyUI 自带依赖）")
class TestEncodeSequence(unittest.TestCase):

    def setUp(self):
        ok, reason = mp.probe_encoder()
        if not ok:
            self.skipTest(f"PyAV / libx264 不可用：{reason}")
        self.temp_dir = tempfile.mkdtemp(prefix="adaptive_encode_test_")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_accepts_generator_and_returns_written_count(self):
        def gen():
            for value in (0.0, 0.5, 1.0):
                yield np.full((4, 6, 3), value, dtype=np.float32)

        output = os.path.join(self.temp_dir, "gen.mp4")
        written = mp.encode_sequence(gen(), output, 12, 6, 4)
        self.assertEqual(written, 3)
        info, frames = _decode(output)
        self.assertEqual(len(frames), 3)
        self.assertEqual(info["fps"], 12.0)

    def test_odd_dimensions_are_edge_padded_to_even(self):
        output = os.path.join(self.temp_dir, "odd.mp4")
        frames = [np.ones((5, 7, 3), dtype=np.float32), np.ones((5, 7, 3), dtype=np.float32)]
        written = mp.encode_sequence(iter(frames), output, 24, 7, 5)
        self.assertEqual(written, 2)
        info, decoded = _decode(output)
        self.assertEqual((info["width"], info["height"]), (8, 6))
        self.assertEqual(len(decoded), 2)

    def test_failure_cleans_partial_file(self):
        output = os.path.join(self.temp_dir, "bad.mp4")
        good = np.zeros((4, 4, 3), dtype=np.float32)
        bad = np.zeros((4, 4, 0), dtype=np.float32)
        with self.assertRaises(mp.EncodeError):
            mp.encode_sequence(iter([good, bad]), output, 24, 4, 4)
        self.assertFalse(os.path.exists(output))

    def test_preview_size_downscales_stream_dimensions(self):
        output = os.path.join(self.temp_dir, "small.mp4")
        frames = [np.ones((16, 32, 3), dtype=np.float32)] * 2
        written = mp.encode_sequence(
            iter(frames), output, 24, 32, 16,
            preview_width=16, preview_height=8,
        )
        self.assertEqual(written, 2)
        info, decoded = _decode(output)
        self.assertEqual((info["width"], info["height"]), (16, 8))
        self.assertEqual(len(decoded), 2)
        _assert_pixel_close(self, decoded[0][4, 8], [255, 255, 255], tolerance=10)

    def test_invalid_canvas_raises(self):
        output = os.path.join(self.temp_dir, "zero.mp4")
        with self.assertRaises(mp.EncodeError):
            mp.encode_sequence(iter([]), output, 24, 0, 4)
        with self.assertRaises(mp.EncodeError):
            mp.encode_sequence(iter([]), output, 24, 4, 4, preview_width=0)

    def test_encode_sequence_reports_progress_per_frame(self):
        output = os.path.join(self.temp_dir, "progress.mp4")
        frames = [np.full((4, 4, 3), level, dtype=np.float32) for level in (0.0, 0.5, 1.0)]
        seen = []
        written = mp.encode_sequence(
            iter(frames), output, 12, 4, 4, progress=lambda done: seen.append(done),
        )
        self.assertEqual(written, 3)
        self.assertEqual(seen, [1, 2, 3])

        # 回调异常不中断编码。
        def broken(done):
            raise RuntimeError("boom")

        written = mp.encode_sequence(iter(frames), output, 12, 4, 4, progress=broken)
        self.assertEqual(written, 3)


class _RecordingStream:
    """PyAV 编码流代理：记录逐帧/无参 flush 调用次数，可注入逐帧失败。"""

    def __init__(self, real, on_encode=None):
        object.__setattr__(self, "_real", real)
        object.__setattr__(self, "_on_encode", on_encode)
        object.__setattr__(self, "stats", {"frame_calls": 0, "flush_calls": 0})

    def encode(self, *args, **kwargs):
        is_frame = bool(args or kwargs)
        key = "frame_calls" if is_frame else "flush_calls"
        self.stats[key] += 1
        if self._on_encode is not None:
            self._on_encode(self.stats, is_frame)
        return self._real.encode(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._real, name)

    def __setattr__(self, name, value):
        setattr(self._real, name, value)


class _RecordingContainer:
    """PyAV 容器代理：记录 add_stream / mux / close 调用次数，可在真实关闭后注入异常。"""

    def __init__(self, real, *, on_close=None, on_mux=None, stream_wrapper=None):
        object.__setattr__(self, "_real", real)
        object.__setattr__(self, "_on_close", on_close)
        object.__setattr__(self, "_on_mux", on_mux)
        object.__setattr__(self, "_stream_wrapper", stream_wrapper)
        object.__setattr__(
            self,
            "stats",
            {"add_stream_calls": 0, "mux_calls": 0, "close_calls": 0, "stream": None},
        )

    def add_stream(self, *args, **kwargs):
        self.stats["add_stream_calls"] += 1
        real_stream = self._real.add_stream(*args, **kwargs)
        if self._stream_wrapper is not None:
            stream = self._stream_wrapper(real_stream)
        else:
            stream = _RecordingStream(real_stream)
        self.stats["stream"] = stream
        return stream

    def mux(self, packet):
        self.stats["mux_calls"] += 1
        if self._on_mux is not None:
            self._on_mux(self.stats)
        return self._real.mux(packet)

    def close(self):
        self.stats["close_calls"] += 1
        try:
            return self._real.close()
        finally:
            if self._on_close is not None:
                self._on_close(self.stats)

    def __getattr__(self, name):
        return getattr(self._real, name)


def _patch_av_open(wrapper):
    """临时包装 av.open：把真实容器交给 wrapper 返回代理对象。"""
    real_open = _av.open

    def fake_open(*args, **kwargs):
        return wrapper(real_open(*args, **kwargs))

    return unittest.mock.patch.object(_av, "open", new=fake_open)


def _rgb_plane(height, width, r, g, b):
    """生成单色 RGB uint8 帧（逐通道写入，避免 np.full 对元组填充值的标量转换）。"""
    frame = np.empty((height, width, 3), dtype=np.uint8)
    frame[..., 0] = r
    frame[..., 1] = g
    frame[..., 2] = b
    return frame


def _decode_error(message):
    """构造帧源解码异常：优先使用真实 VideoPreviewError，独立加载时退回替身。"""
    if vp is not None:
        return vp.VideoPreviewError("decode_failed", message)
    class _DecodeError(Exception):
        code = "decode_failed"
    return _DecodeError(message)


@unittest.skipIf(np is None or _av is None, "需要 numpy / PyAV（ComfyUI 自带依赖）")
class TestEncodeRgb24Sequence(unittest.TestCase):
    """encode_rgb24_sequence：uint8 直通、严格帧尺寸、单编码器与异常分包。"""

    def setUp(self):
        ok, reason = mp.probe_encoder()
        if not ok:
            self.skipTest(f"PyAV / libx264 不可用：{reason}")
        self.temp_dir = tempfile.mkdtemp(prefix="adaptive_rgb24_test_")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _frames(self, count, height=4, width=6, value=None):
        frames = []
        for index in range(count):
            level = index * 40 if value is None else value
            frames.append(np.full((height, width, 3), level, dtype=np.uint8))
        return frames

    def test_uint8_passthrough_color_not_rescaled(self):
        output = os.path.join(self.temp_dir, "color.mp4")
        frames = [np.full((8, 8, 3), value, dtype=np.uint8) for value in (0, 128, 255)]
        written = mp.encode_rgb24_sequence(iter(frames), output, 12, 8, 8)
        self.assertEqual(written, 3)
        info, decoded = _decode(output)
        self.assertEqual(len(decoded), 3)
        self.assertEqual((info["width"], info["height"]), (8, 8))
        for frame, expected in zip(decoded, (0, 128, 255)):
            mean = float(frame[2:6, 2:6].astype(np.int32).mean())
            self.assertLessEqual(abs(mean - expected), 6, f"expected ~{expected}, got {mean}")

    def test_non_uint8_rejected(self):
        for dtype in (np.float32, np.float64, np.uint16, np.int32):
            output = os.path.join(self.temp_dir, f"dtype_{np.dtype(dtype).name}.mp4")
            with self.subTest(dtype=dtype):
                frame = np.zeros((4, 6, 3), dtype=dtype)
                with self.assertRaises(mp.EncodeError):
                    mp.encode_rgb24_sequence(iter([frame]), output, 12, 6, 4)
                self.assertFalse(os.path.exists(output))
        # 列表/非数组同样不满足 uint8 ndarray 契约
        output = os.path.join(self.temp_dir, "dtype_list.mp4")
        with self.assertRaises(mp.EncodeError):
            mp.encode_rgb24_sequence(iter([[[0, 0, 0]] * 6] * 4), output, 12, 6, 4)
        self.assertFalse(os.path.exists(output))

    def test_strict_frame_size_rejected(self):
        good = np.zeros((4, 6, 3), dtype=np.uint8)
        bad_frames = {
            "wider": np.zeros((4, 7, 3), dtype=np.uint8),
            "narrower": np.zeros((4, 5, 3), dtype=np.uint8),
            "taller": np.zeros((5, 6, 3), dtype=np.uint8),
            "shorter": np.zeros((3, 6, 3), dtype=np.uint8),
            "rgba": np.zeros((4, 6, 4), dtype=np.uint8),
            "gray": np.zeros((4, 6), dtype=np.uint8),
            "flat": np.zeros((1, 4, 6, 3), dtype=np.uint8),
        }
        for name, bad in bad_frames.items():
            output = os.path.join(self.temp_dir, f"strict_{name}.mp4")
            with self.subTest(name=name):
                with self.assertRaises(mp.EncodeError):
                    mp.encode_rgb24_sequence(iter([good, bad]), output, 12, 6, 4)
                self.assertFalse(os.path.exists(output))

    def test_odd_dimensions_edge_padded_to_even(self):
        output = os.path.join(self.temp_dir, "odd.mp4")
        frames = [np.full((241, 321, 3), 160, dtype=np.uint8) for _ in range(2)]
        written = mp.encode_rgb24_sequence(iter(frames), output, 12, 321, 241)
        self.assertEqual(written, 2)
        info, decoded = _decode(output)
        self.assertEqual((info["width"], info["height"]), (322, 242))
        self.assertEqual(len(decoded), 2)
        self.assertLessEqual(abs(float(decoded[0][100:140, 100:140, 0].mean()) - 160), 10)

    def test_single_encoder_flush_and_progress(self):
        output = os.path.join(self.temp_dir, "single.mp4")
        seen = []
        captured = {}

        def wrapper(real):
            container = _RecordingContainer(real)
            captured["container"] = container
            return container

        with _patch_av_open(wrapper):
            written = mp.encode_rgb24_sequence(
                iter(self._frames(3)),
                output,
                12,
                6,
                4,
                progress=lambda done: seen.append(done),
            )
        self.assertEqual(written, 3)
        self.assertEqual(seen, [1, 2, 3])
        stats = captured["container"].stats
        self.assertEqual(stats["add_stream_calls"], 1)
        self.assertEqual(stats["stream"].stats["frame_calls"], 3)
        self.assertEqual(stats["stream"].stats["flush_calls"], 1)
        self.assertEqual(stats["close_calls"], 1)
        self.assertGreaterEqual(stats["mux_calls"], 1)

        # 进度回调异常不影响编码结果。
        broken_calls = []

        def broken(done):
            broken_calls.append(done)
            raise RuntimeError("progress boom")

        output = os.path.join(self.temp_dir, "broken_progress.mp4")
        with _patch_av_open(lambda real: _RecordingContainer(real)):
            written = mp.encode_rgb24_sequence(
                iter(self._frames(2)), output, 12, 6, 4, progress=broken
            )
        self.assertEqual(written, 2)
        self.assertEqual(broken_calls, [1, 2])

    def test_encoder_unavailable_propagates(self):
        output = os.path.join(self.temp_dir, "missing.mp4")
        with unittest.mock.patch.object(mp, "probe_encoder", return_value=(False, "missing")):
            with self.assertRaises(mp.EncoderUnavailable):
                mp.encode_rgb24_sequence(iter(self._frames(1)), output, 12, 6, 4)
        self.assertFalse(os.path.exists(output))

    def test_encoder_init_failure_wrapped(self):
        output = os.path.join(self.temp_dir, "init_fail.mp4")
        with unittest.mock.patch.object(mp, "probe_encoder", return_value=(True, None)), \
                unittest.mock.patch.object(_av, "open", side_effect=RuntimeError("open boom")):
            with self.assertRaises(mp.EncodeError) as ctx:
                mp.encode_rgb24_sequence(iter(self._frames(1)), output, 12, 6, 4)
        self.assertIsInstance(ctx.exception.__cause__, RuntimeError)
        self.assertIn("open boom", str(ctx.exception.__cause__))
        self.assertFalse(os.path.exists(output))

    def test_from_ndarray_failure_wrapped(self):
        output = os.path.join(self.temp_dir, "ndarray_fail.mp4")

        class _FailingVideoFrame:
            @staticmethod
            def from_ndarray(*args, **kwargs):
                raise RuntimeError("ndarray boom")

        with unittest.mock.patch.object(_av, "VideoFrame", _FailingVideoFrame):
            with self.assertRaises(mp.EncodeError) as ctx:
                mp.encode_rgb24_sequence(iter(self._frames(2)), output, 12, 6, 4)
        self.assertIsInstance(ctx.exception.__cause__, RuntimeError)
        self.assertIn("ndarray boom", str(ctx.exception.__cause__))
        self.assertFalse(os.path.exists(output))

    def test_stream_encode_failure_wrapped_and_cleaned(self):
        output = os.path.join(self.temp_dir, "encode_fail.mp4")
        captured = {}

        def stream_wrapper(real):
            def on_encode(stats, is_frame):
                if is_frame and stats["frame_calls"] == 2:
                    raise RuntimeError("encode boom")

            return _RecordingStream(real, on_encode=on_encode)

        def container_wrapper(real):
            container = _RecordingContainer(real, stream_wrapper=stream_wrapper)
            captured["container"] = container
            return container

        with _patch_av_open(container_wrapper):
            with self.assertRaises(mp.EncodeError) as ctx:
                mp.encode_rgb24_sequence(iter(self._frames(3)), output, 12, 6, 4)
        self.assertIsInstance(ctx.exception.__cause__, RuntimeError)
        self.assertIn("encode boom", str(ctx.exception.__cause__))
        self.assertFalse(os.path.exists(output))
        stats = captured["container"].stats
        self.assertEqual(stats["stream"].stats["frame_calls"], 2)
        self.assertEqual(stats["stream"].stats["flush_calls"], 0)
        self.assertGreaterEqual(stats["close_calls"], 1)

    def test_mux_failure_wrapped_and_cleaned(self):
        output = os.path.join(self.temp_dir, "mux_fail.mp4")

        def container_wrapper(real):
            def on_mux(stats):
                raise RuntimeError("mux boom")

            return _RecordingContainer(real, on_mux=on_mux)

        with _patch_av_open(container_wrapper):
            with self.assertRaises(mp.EncodeError) as ctx:
                mp.encode_rgb24_sequence(iter(self._frames(4)), output, 12, 6, 4)
        self.assertIsInstance(ctx.exception.__cause__, RuntimeError)
        self.assertIn("mux boom", str(ctx.exception.__cause__))
        self.assertFalse(os.path.exists(output))

    def test_frame_source_exception_propagates_unwrapped(self):
        decode_error = _decode_error("第二帧解码失败")
        output = os.path.join(self.temp_dir, "source_fail.mp4")

        def gen():
            yield np.zeros((4, 6, 3), dtype=np.uint8)
            raise decode_error

        with self.assertRaises(type(decode_error)) as ctx:
            mp.encode_rgb24_sequence(gen(), output, 12, 6, 4)
        self.assertIs(ctx.exception, decode_error)
        self.assertEqual(getattr(ctx.exception, "code", None), "decode_failed")
        self.assertEqual(str(ctx.exception), "第二帧解码失败")
        self.assertIsNone(ctx.exception.__cause__)
        self.assertFalse(os.path.exists(output))

        # 第一帧即抛出的任意自定义异常同样原样传播、不包装为 EncodeError。
        class CustomBoom(Exception):
            pass

        custom = CustomBoom("first frame boom")

        def gen_first():
            raise custom
            yield  # pragma: no cover

        output = os.path.join(self.temp_dir, "source_fail_first.mp4")
        with self.assertRaises(CustomBoom) as ctx2:
            mp.encode_rgb24_sequence(gen_first(), output, 12, 6, 4)
        self.assertIs(ctx2.exception, custom)
        self.assertIsNone(ctx2.exception.__cause__)
        self.assertFalse(os.path.exists(output))

    def test_cleanup_exception_does_not_override_source_error(self):
        decode_error = _decode_error("第二帧失败")
        output = os.path.join(self.temp_dir, "close_boom.mp4")

        def gen():
            yield np.zeros((4, 6, 3), dtype=np.uint8)
            raise decode_error

        def container_wrapper(real):
            def on_close(stats):
                raise RuntimeError("close boom")

            return _RecordingContainer(real, on_close=on_close)

        with _patch_av_open(container_wrapper):
            with self.assertLogs(mp.logger, level="WARNING") as logs:
                with self.assertRaises(type(decode_error)) as ctx:
                    mp.encode_rgb24_sequence(gen(), output, 12, 6, 4)
        self.assertIs(ctx.exception, decode_error)
        self.assertEqual(str(ctx.exception), "第二帧失败")
        self.assertIsNone(ctx.exception.__cause__)
        self.assertFalse(os.path.exists(output))
        self.assertTrue(any("close boom" in line for line in logs.output))

        # 半成品删除也失败时仍不覆盖原始异常。
        output = os.path.join(self.temp_dir, "remove_boom.mp4")
        with _patch_av_open(container_wrapper), \
                unittest.mock.patch.object(mp.os.path, "exists", return_value=True), \
                unittest.mock.patch.object(mp.os, "remove", side_effect=OSError("remove boom")):
            with self.assertLogs(mp.logger, level="WARNING") as logs2:
                with self.assertRaises(type(decode_error)) as ctx2:
                    mp.encode_rgb24_sequence(gen(), output, 12, 6, 4)
        self.assertIs(ctx2.exception, decode_error)
        self.assertEqual(str(ctx2.exception), "第二帧失败")
        self.assertTrue(any("remove boom" in line for line in logs2.output))

    def test_close_failure_without_prior_error_wrapped(self):
        output = os.path.join(self.temp_dir, "close_fail.mp4")

        def container_wrapper(real):
            def on_close(stats):
                raise RuntimeError("close boom")

            return _RecordingContainer(real, on_close=on_close)

        with _patch_av_open(container_wrapper):
            with self.assertLogs(mp.logger, level="WARNING"):
                with self.assertRaises(mp.EncodeError) as ctx:
                    mp.encode_rgb24_sequence(iter(self._frames(2)), output, 12, 6, 4)
        self.assertIsInstance(ctx.exception.__cause__, RuntimeError)
        self.assertIn("close boom", str(ctx.exception.__cause__))
        self.assertFalse(os.path.exists(output))

    def test_failure_explicitly_closes_frame_iterator(self):
        events = []

        class _TrackingIterator:
            def __init__(self, items):
                self._items = list(items)
                self._index = 0
                self.closed = False

            def __iter__(self):
                return self

            def __next__(self):
                if self._index >= len(self._items):
                    raise StopIteration
                item = self._items[self._index]
                self._index += 1
                return item

            def close(self):
                self.closed = True
                events.append("iterator_close")
                raise RuntimeError("iter close boom")

        good = np.zeros((4, 6, 3), dtype=np.uint8)
        iterator = _TrackingIterator([good, np.zeros((4, 6, 3), dtype=np.float32)])
        output = os.path.join(self.temp_dir, "iter_close.mp4")

        def container_wrapper(real):
            return _RecordingContainer(real, on_close=lambda stats: events.append("container_close"))

        with _patch_av_open(container_wrapper):
            with self.assertLogs(mp.logger, level="WARNING") as logs:
                with self.assertRaises(mp.EncodeError) as ctx:
                    mp.encode_rgb24_sequence(iterator, output, 12, 6, 4)
        # REV-6：失败清理中显式关闭帧迭代器（容器关闭、半成品删除之后）；关闭异常只记
        # warning，不覆盖原始 EncodeError。
        self.assertTrue(iterator.closed)
        self.assertIn("dtype", str(ctx.exception))
        self.assertNotIn("iter close boom", str(ctx.exception))
        self.assertIn("iter close boom", "\n".join(logs.output))
        self.assertIn("iterator_close", events)
        self.assertIn("container_close", events)
        self.assertLess(events.index("container_close"), events.index("iterator_close"))
        self.assertFalse(os.path.exists(output))

        # 帧源异常同样在清理中显式关闭迭代器并原样传播
        class _SourceError(Exception):
            pass

        source_error = _SourceError("source boom")

        class _RaisingIterator:
            def __init__(self):
                self.step = 0
                self.closed = False

            def __iter__(self):
                return self

            def __next__(self):
                self.step += 1
                if self.step == 1:
                    return good
                raise source_error

            def close(self):
                self.closed = True
                events.append("source_iterator_close")

        raising = _RaisingIterator()
        output2 = os.path.join(self.temp_dir, "source_iter_close.mp4")
        with _patch_av_open(lambda real: _RecordingContainer(real)):
            with self.assertRaises(_SourceError) as ctx2:
                mp.encode_rgb24_sequence(raising, output2, 12, 6, 4)
        self.assertIs(ctx2.exception, source_error)
        self.assertTrue(raising.closed)
        self.assertIn("source_iterator_close", events)
        self.assertFalse(os.path.exists(output2))


@unittest.skipIf(np is None or _av is None, "需要 numpy / PyAV（ComfyUI 自带依赖）")
class TestBuildWindowMediaStream(unittest.TestCase):
    """build_window_media_stream：payload v2、异常分包与首帧缓存降级。"""

    def setUp(self):
        ok, reason = mp.probe_encoder()
        if not ok:
            self.skipTest(f"PyAV / libx264 不可用：{reason}")
        self.temp_dir = tempfile.mkdtemp(prefix="adaptive_stream_test_")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _frames(self, count, height=4, width=6):
        return [
            np.full((height, width, 3), index * 60, dtype=np.uint8)
            for index in range(count)
        ]

    def test_single_frame_png_does_not_start_encoder(self):
        frame = _rgb_plane(4, 6, 10, 120, 240)
        with unittest.mock.patch.object(
            mp, "encode_rgb24_sequence", side_effect=AssertionError("encoder must not start")
        ):
            payload = mp.build_window_media_stream(
                iter([frame]),
                "a",
                Fraction(24000, 1001),
                total=5,
                total_frames_exact=False,
                start=0,
                width=6,
                height=4,
                expected_frame_count=1,
                temp_dir=self.temp_dir,
            )
        self.assertEqual(payload["kind"], "image")
        self.assertNotIn("fallback", payload)
        self.assertEqual(payload["frame_count"], 1)
        self.assertEqual((payload["start"], payload["total"]), (0, 5))
        self.assertEqual(payload["fps"], 24000 / 1001)
        self.assertEqual(payload["source_fps"], {"numerator": 24000, "denominator": 1001})
        self.assertTrue(payload["truncated"])  # 0 + 1 < 5
        self.assertFalse(payload["total_frames_exact"])
        self.assertEqual(len(payload["images"]), 1)
        self.assertEqual(payload["images"][0]["index"], 0)
        png_path = os.path.join(self.temp_dir, payload["filename"])
        self.assertTrue(os.path.isfile(png_path))
        with Image.open(png_path) as saved:
            self.assertEqual(saved.size, (6, 4))
            self.assertEqual(saved.convert("RGB").getpixel((0, 0)), (10, 120, 240))
        self.assertEqual([n for n in os.listdir(self.temp_dir) if n.endswith(".mp4")], [])

        # 末帧窗口：truncated False
        payload = mp.build_window_media_stream(
            iter([frame]),
            "b",
            24,
            total=1,
            total_frames_exact=True,
            start=0,
            width=6,
            height=4,
            expected_frame_count=1,
            temp_dir=self.temp_dir,
        )
        self.assertEqual(payload["kind"], "image")
        self.assertFalse(payload["truncated"])
        self.assertTrue(payload["total_frames_exact"])

    def test_multi_frame_video_payload_fields_and_decode(self):
        frames = [np.full((4, 6, 3), value, dtype=np.uint8) for value in (0, 128, 255)]
        calls = []
        payload = mp.build_window_media_stream(
            iter(frames),
            "b",
            Fraction(24000, 1001),
            total=10,
            total_frames_exact=False,
            start=2,
            width=6,
            height=4,
            expected_frame_count=3,
            temp_dir=self.temp_dir,
            progress=lambda done, total: calls.append((done, total)),
        )
        self.assertEqual(payload["kind"], "video")
        self.assertEqual(
            set(payload),
            {
                "kind", "filename", "subfolder", "type", "width", "height",
                "source_width", "source_height", "downscaled", "fps",
                "source_fps", "frame_count", "duration", "start", "total",
                "truncated", "mixed_sizes", "total_frames_exact",
            },
        )
        self.assertNotIn("side", payload)  # payload 不输出 side 字段（REV-11：删除恒真断言）
        self.assertEqual((payload["width"], payload["height"]), (6, 4))
        self.assertEqual((payload["source_width"], payload["source_height"]), (6, 4))
        self.assertFalse(payload["downscaled"])
        self.assertFalse(payload["mixed_sizes"])
        self.assertEqual(payload["fps"], float(Fraction(24000, 1001)))
        self.assertEqual(payload["source_fps"], {"numerator": 24000, "denominator": 1001})
        self.assertEqual(payload["frame_count"], 3)
        self.assertEqual(
            payload["duration"],
            round(float(Fraction(3) / Fraction(24000, 1001)), 6),
        )
        self.assertEqual((payload["start"], payload["total"]), (2, 10))
        self.assertTrue(payload["truncated"])
        self.assertFalse(payload["total_frames_exact"])
        self.assertEqual(calls, [(1, 3), (2, 3), (3, 3)])
        self.assertEqual(payload["subfolder"], "")
        self.assertEqual(payload["type"], "temp")
        self.assertTrue(payload["filename"].endswith(".mp4"))
        info, decoded = _decode(os.path.join(self.temp_dir, payload["filename"]))
        self.assertEqual((info["width"], info["height"]), (6, 4))
        self.assertEqual(len(decoded), 3)
        self.assertAlmostEqual(info["fps"], 24000 / 1001, places=2)
        for frame, expected in zip(decoded, (0, 128, 255)):
            mean = float(frame[1:3, 1:5].astype(np.int32).mean())
            self.assertLessEqual(abs(mean - expected), 7, f"expected ~{expected}, got {mean}")

        # 完整窗口（start=0, total=frame_count）→ truncated False
        payload = mp.build_window_media_stream(
            iter(frames[:2]),
            "a",
            24,
            total=2,
            total_frames_exact=True,
            start=0,
            width=6,
            height=4,
            expected_frame_count=2,
            temp_dir=self.temp_dir,
        )
        self.assertEqual(payload["kind"], "video")
        self.assertFalse(payload["truncated"])
        self.assertTrue(payload["total_frames_exact"])
        self.assertEqual(payload["duration"], round(2 / 24, 6))

    def test_total_nonpositive_returns_empty_and_does_not_consume_frames(self):
        consumed = []

        def gen():
            consumed.append(True)
            yield np.zeros((4, 6, 3), dtype=np.uint8)

        for total in (0, -3):
            with self.subTest(total=total):
                payload = mp.build_window_media_stream(
                    gen(),
                    "a",
                    24,
                    total=total,
                    total_frames_exact=False,
                    start=0,
                    width=6,
                    height=4,
                    expected_frame_count=0,
                    temp_dir=self.temp_dir,
                )
                self.assertEqual(payload, {"kind": "empty"})
        self.assertEqual(consumed, [])
        self.assertEqual(os.listdir(self.temp_dir), [])

    def test_empty_frames_returns_empty_frames_error(self):
        payload = mp.build_window_media_stream(
            iter([]),
            "a",
            24,
            total=5,
            total_frames_exact=True,
            start=1,
            width=6,
            height=4,
            expected_frame_count=2,
            temp_dir=self.temp_dir,
        )
        self.assertEqual(payload["kind"], "error")
        self.assertEqual(payload["code"], "empty_frames")
        self.assertEqual((payload["start"], payload["total"]), (1, 5))
        self.assertTrue(payload["total_frames_exact"])
        self.assertEqual(payload["frame_count"], 0)
        self.assertTrue(payload["truncated"])
        self.assertEqual(os.listdir(self.temp_dir), [])

    def test_invalid_params_raise_value_error(self):
        base = {
            "total": 5,
            "total_frames_exact": False,
            "start": 0,
            "width": 6,
            "height": 4,
            "expected_frame_count": 2,
            "temp_dir": self.temp_dir,
        }
        bad_overrides = [
            ("fps", 0), ("fps", None), ("fps", "abc"), ("fps", True), ("fps", float("nan")),
            ("start", -1), ("start", 1.5), ("start", "x"), ("start", None), ("start", True),
            ("width", 0), ("width", -2), ("width", 2.5), ("width", True),
            ("height", 0), ("height", -1), ("height", None),
            ("expected_frame_count", -1), ("expected_frame_count", 1.5),
            ("expected_frame_count", None),
            ("total", "x"), ("total", 1.5), ("total", None),
        ]
        for key, value in bad_overrides:
            with self.subTest(key=key, value=value):
                kwargs = dict(base)
                if key == "fps":
                    args = (iter([]), "a", value)
                else:
                    args = (iter([]), "a", 24)
                    kwargs[key] = value
                with self.assertRaises(ValueError):
                    mp.build_window_media_stream(*args, **kwargs)

        # 即使 total <= 0，非法参数仍先抛 ValueError。
        with self.assertRaises(ValueError):
            mp.build_window_media_stream(
                iter([]), "a", 0, **{**base, "total": 0}
            )

    def test_first_frame_contract_violation_raises_not_fallback(self):
        closed = []

        def gen():
            try:
                yield np.zeros((4, 6, 3), dtype=np.float32)  # shape 合法但 dtype 错误
            finally:
                closed.append(True)

        with self.assertRaises(mp.EncodeError):
            mp.build_window_media_stream(
                gen(), "a", 24, total=3, total_frames_exact=True, start=0,
                width=6, height=4, expected_frame_count=2, temp_dir=self.temp_dir,
            )
        self.assertEqual(closed, [True])
        self.assertEqual(os.listdir(self.temp_dir), [])

        with self.assertRaises(mp.EncodeError):
            mp.build_window_media_stream(
                iter([np.zeros((4, 7, 3), dtype=np.uint8), np.zeros((4, 7, 3), dtype=np.uint8)]),
                "a", 24, total=3, total_frames_exact=True, start=0,
                width=6, height=4, expected_frame_count=2, temp_dir=self.temp_dir,
            )
        self.assertEqual(os.listdir(self.temp_dir), [])

    def test_source_error_at_first_frame_propagates(self):
        decode_error = _decode_error("首帧失败")

        def gen():
            raise decode_error
            yield  # pragma: no cover

        with self.assertRaises(type(decode_error)) as ctx:
            mp.build_window_media_stream(
                gen(), "a", 24, total=3, total_frames_exact=True, start=0,
                width=6, height=4, expected_frame_count=2, temp_dir=self.temp_dir,
            )
        self.assertIs(ctx.exception, decode_error)
        self.assertEqual(str(ctx.exception), "首帧失败")
        self.assertEqual(os.listdir(self.temp_dir), [])

    def test_source_error_at_second_frame_propagates_without_png(self):
        decode_error = _decode_error("第二帧失败")
        closed = []

        def gen():
            try:
                yield np.zeros((4, 6, 3), dtype=np.uint8)
                raise decode_error
            finally:
                closed.append(True)

        with unittest.mock.patch.object(
            mp, "encode_rgb24_sequence", side_effect=AssertionError("should not encode")
        ):
            with self.assertRaises(type(decode_error)) as ctx:
                mp.build_window_media_stream(
                    gen(), "a", 24, total=3, total_frames_exact=True, start=0,
                    width=6, height=4, expected_frame_count=2, temp_dir=self.temp_dir,
                )
        self.assertIs(ctx.exception, decode_error)
        self.assertEqual(closed, [True])
        self.assertEqual(os.listdir(self.temp_dir), [])

    def test_source_error_during_encoding_propagates_no_fallback(self):
        decode_error = _decode_error("第三帧失败")
        yielded = []
        closed = []

        def gen():
            try:
                for index in range(4):
                    if index == 2:
                        raise decode_error
                    yielded.append(index)
                    yield np.full((4, 6, 3), index * 60, dtype=np.uint8)
            finally:
                closed.append(True)

        with self.assertRaises(type(decode_error)) as ctx:
            mp.build_window_media_stream(
                gen(), "a", 24, total=4, total_frames_exact=True, start=0,
                width=6, height=4, expected_frame_count=4, temp_dir=self.temp_dir,
            )
        self.assertIs(ctx.exception, decode_error)
        self.assertEqual(str(ctx.exception), "第三帧失败")
        self.assertIsNone(ctx.exception.__cause__)
        self.assertEqual(yielded, [0, 1])
        self.assertEqual(closed, [True])
        self.assertEqual(os.listdir(self.temp_dir), [])
        self.assertFalse(any(name.endswith(".png") for name in os.listdir(self.temp_dir)))

    def test_source_error_with_close_failure_still_propagates(self):
        decode_error = _decode_error("第三帧失败")

        def gen():
            yield np.zeros((4, 6, 3), dtype=np.uint8)
            yield np.zeros((4, 6, 3), dtype=np.uint8)
            raise decode_error

        def container_wrapper(real):
            def on_close(stats):
                raise RuntimeError("close boom")

            return _RecordingContainer(real, on_close=on_close)

        with _patch_av_open(container_wrapper):
            with self.assertLogs(mp.logger, level="WARNING") as logs:
                with self.assertRaises(type(decode_error)) as ctx:
                    mp.build_window_media_stream(
                        gen(), "a", 24, total=3, total_frames_exact=True, start=0,
                        width=6, height=4, expected_frame_count=3, temp_dir=self.temp_dir,
                    )
        self.assertIs(ctx.exception, decode_error)
        self.assertEqual(str(ctx.exception), "第三帧失败")
        self.assertIsNone(ctx.exception.__cause__)
        self.assertEqual(os.listdir(self.temp_dir), [])
        self.assertTrue(any("close boom" in line for line in logs.output))

    def test_encoder_missing_falls_back_to_first_frame_png(self):
        frames = [_rgb_plane(4, 6, r, g, b) for r, g, b in ((20, 140, 240), (100, 30, 200), (240, 10, 90))]
        consumed = []
        closed = []

        def gen():
            try:
                for index, frame in enumerate(frames):
                    consumed.append(index)
                    yield frame
            finally:
                closed.append(True)

        with unittest.mock.patch.object(mp, "probe_encoder", return_value=(False, "missing")):
            with self.assertLogs(mp.logger, level="WARNING"):
                payload = mp.build_window_media_stream(
                    gen(), "a", Fraction(25, 1), total=6, total_frames_exact=False,
                    start=4, width=6, height=4, expected_frame_count=2,
                    temp_dir=self.temp_dir,
                )
        self.assertEqual(payload["kind"], "image")
        self.assertEqual(
            payload["fallback"],
            {"code": "encoder_missing", "message": "Video preview unavailable"},
        )
        self.assertEqual(payload["frame_count"], 1)
        self.assertEqual((payload["start"], payload["total"]), (4, 6))
        self.assertEqual(payload["fps"], 25.0)
        self.assertEqual(payload["source_fps"], {"numerator": 25, "denominator": 1})
        self.assertTrue(payload["truncated"])
        self.assertFalse(payload["total_frames_exact"])
        self.assertEqual(payload["images"][0]["index"], 0)
        with Image.open(os.path.join(self.temp_dir, payload["filename"])) as saved:
            self.assertEqual(saved.size, (6, 4))
            self.assertEqual(saved.convert("RGB").getpixel((0, 0)), (20, 140, 240))
        self.assertEqual(consumed, [0, 1])  # 降级不重读源：只取到决策所需的前两帧
        self.assertEqual(closed, [True])
        self.assertEqual([n for n in os.listdir(self.temp_dir) if n.endswith(".mp4")], [])

    def test_encode_failure_falls_back_to_png_and_removes_mp4(self):
        frames = [_rgb_plane(4, 6, r, g, b) for r, g, b in ((30, 130, 250), (100, 30, 200), (240, 10, 90))]

        def stream_wrapper(real):
            def on_encode(stats, is_frame):
                if is_frame and stats["frame_calls"] == 2:
                    raise RuntimeError("encoder boom")

            return _RecordingStream(real, on_encode=on_encode)

        def container_wrapper(real):
            return _RecordingContainer(real, stream_wrapper=stream_wrapper)

        with _patch_av_open(container_wrapper):
            with self.assertLogs(mp.logger, level="WARNING"):
                payload = mp.build_window_media_stream(
                    iter(frames), "b", 12, total=3, total_frames_exact=True,
                    start=0, width=6, height=4, expected_frame_count=3,
                    temp_dir=self.temp_dir,
                )
        self.assertEqual(payload["kind"], "image")
        self.assertEqual(payload["fallback"]["code"], "encode_failed")
        self.assertEqual(payload["fallback"]["message"], "Video preview unavailable")
        self.assertEqual(payload["frame_count"], 1)
        self.assertEqual((payload["start"], payload["total"]), (0, 3))
        self.assertTrue(payload["truncated"])  # 0 + 1 < 3
        self.assertTrue(payload["total_frames_exact"])
        with Image.open(os.path.join(self.temp_dir, payload["filename"])) as saved:
            self.assertEqual(saved.size, (6, 4))
            self.assertEqual(saved.convert("RGB").getpixel((0, 0)), (30, 130, 250))
        self.assertEqual([n for n in os.listdir(self.temp_dir) if n.endswith(".mp4")], [])

    def test_close_failure_without_source_error_falls_back_encode_failed(self):
        frames = [_rgb_plane(4, 6, r, g, b) for r, g, b in ((15, 75, 135), (100, 30, 200), (240, 10, 90))]

        def container_wrapper(real):
            def on_close(stats):
                raise RuntimeError("close boom")

            return _RecordingContainer(real, on_close=on_close)

        with _patch_av_open(container_wrapper):
            with self.assertLogs(mp.logger, level="WARNING"):
                payload = mp.build_window_media_stream(
                    iter(frames), "a", 24, total=3, total_frames_exact=True,
                    start=0, width=6, height=4, expected_frame_count=3,
                    temp_dir=self.temp_dir,
                )
        self.assertEqual(payload["kind"], "image")
        self.assertEqual(payload["fallback"]["code"], "encode_failed")
        self.assertEqual([n for n in os.listdir(self.temp_dir) if n.endswith(".mp4")], [])
        with Image.open(os.path.join(self.temp_dir, payload["filename"])) as saved:
            self.assertEqual(saved.convert("RGB").getpixel((0, 0)), (15, 75, 135))

    def test_fallback_png_failure_returns_error_payload(self):
        frames = [_rgb_plane(4, 6, 10, 20, 30), _rgb_plane(4, 6, 40, 50, 60)]
        with unittest.mock.patch.object(mp, "probe_encoder", return_value=(False, "missing")), \
                unittest.mock.patch.object(mp, "_save_png", side_effect=OSError("disk full")):
            with self.assertLogs(mp.logger, level="WARNING"):
                payload = mp.build_window_media_stream(
                    iter(frames), "a", 24, total=2, total_frames_exact=False,
                    start=1, width=6, height=4, expected_frame_count=1,
                    temp_dir=self.temp_dir,
                )
        self.assertEqual(
            payload,
            {
                "kind": "error",
                "code": "encoder_missing",
                "message": "Video preview unavailable",
                "start": 1,
                "total": 2,
                "total_frames_exact": False,
                "frame_count": 0,
                "truncated": True,
            },
        )

    def test_single_frame_png_failure_returns_preview_failed(self):
        with unittest.mock.patch.object(mp, "_save_png", side_effect=OSError("disk full")):
            with self.assertLogs(mp.logger, level="WARNING"):
                payload = mp.build_window_media_stream(
                    iter([np.zeros((4, 6, 3), dtype=np.uint8)]), "a", 24,
                    total=1, total_frames_exact=True, start=0,
                    width=6, height=4, expected_frame_count=1,
                    temp_dir=self.temp_dir,
                )
        self.assertEqual(payload["kind"], "error")
        self.assertEqual(payload["code"], "preview_failed")
        self.assertIn("disk full", payload["message"])
        self.assertEqual((payload["start"], payload["total"]), (0, 1))
        self.assertTrue(payload["total_frames_exact"])
        self.assertEqual(payload["frame_count"], 0)
        self.assertTrue(payload["truncated"])

    def test_odd_dimensions_padded_only_in_encoder(self):
        frames = [np.full((241, 321, 3), 160, dtype=np.uint8) for _ in range(2)]
        payload = mp.build_window_media_stream(
            iter(frames), "a", 12, total=2, total_frames_exact=True, start=0,
            width=321, height=241, expected_frame_count=2, temp_dir=self.temp_dir,
        )
        self.assertEqual(payload["kind"], "video")
        self.assertEqual((payload["width"], payload["height"]), (321, 241))
        self.assertEqual((payload["source_width"], payload["source_height"]), (321, 241))
        self.assertFalse(payload["downscaled"])
        info, decoded = _decode(os.path.join(self.temp_dir, payload["filename"]))
        self.assertEqual((info["width"], info["height"]), (322, 242))
        self.assertEqual(len(decoded), 2)

    def test_wide_canvas_not_downscaled(self):
        frames = [
            np.zeros((4, 2500, 3), dtype=np.uint8),
            np.full((4, 2500, 3), 200, dtype=np.uint8),
        ]
        payload = mp.build_window_media_stream(
            iter(frames), "a", 24, total=2, total_frames_exact=True, start=0,
            width=2500, height=4, expected_frame_count=2, temp_dir=self.temp_dir,
        )
        self.assertEqual(payload["kind"], "video")
        self.assertEqual((payload["width"], payload["height"]), (2500, 4))
        self.assertFalse(payload["downscaled"])
        info, decoded = _decode(os.path.join(self.temp_dir, payload["filename"]))
        self.assertEqual((info["width"], info["height"]), (2500, 4))
        self.assertEqual(len(decoded), 2)

    def test_progress_reports_written_and_expected(self):
        frames = [np.zeros((4, 6, 3), dtype=np.uint8) for _ in range(3)]
        calls = []
        payload = mp.build_window_media_stream(
            iter(frames), "a", 24, total=3, total_frames_exact=True, start=0,
            width=6, height=4, expected_frame_count=5, temp_dir=self.temp_dir,
            progress=lambda done, expected: calls.append((done, expected)),
        )
        self.assertEqual(payload["kind"], "video")
        self.assertEqual(calls, [(1, 5), (2, 5), (3, 5)])

        broken = []

        def raising(done, expected):
            broken.append(done)
            raise RuntimeError("progress boom")

        payload = mp.build_window_media_stream(
            iter(frames), "a", 24, total=3, total_frames_exact=True, start=0,
            width=6, height=4, expected_frame_count=3, temp_dir=self.temp_dir,
            progress=raising,
        )
        self.assertEqual(payload["kind"], "video")
        self.assertEqual(payload["frame_count"], 3)
        self.assertEqual(broken, [1, 2, 3])

    def test_first_frame_cache_released_after_success(self):
        refs = []

        def gen():
            for index in range(3):
                frame = np.full((4, 6, 3), index * 50, dtype=np.uint8)
                refs.append(weakref.ref(frame))
                yield frame

        payload = mp.build_window_media_stream(
            gen(), "a", 24, total=3, total_frames_exact=True, start=0,
            width=6, height=4, expected_frame_count=3, temp_dir=self.temp_dir,
        )
        self.assertEqual(payload["kind"], "video")
        gc.collect()
        self.assertEqual(len(refs), 3)
        self.assertTrue(
            all(ref() is None for ref in refs),
            "编码成功后不应保留源帧或首帧降级缓存引用",
        )

    def test_generator_closed_after_single_frame_png(self):
        closed = []

        def gen():
            try:
                yield np.full((4, 6, 3), 90, dtype=np.uint8)
            finally:
                closed.append(True)

        payload = mp.build_window_media_stream(
            gen(), "a", 24, total=3, total_frames_exact=True, start=2,
            width=6, height=4, expected_frame_count=1, temp_dir=self.temp_dir,
        )
        self.assertEqual(payload["kind"], "image")
        self.assertEqual((payload["start"], payload["total"]), (2, 3))
        self.assertTrue(payload["truncated"])
        self.assertEqual(closed, [True])

    def test_encode_failure_closes_frame_source_before_fallback_png(self):
        events = []
        frames = [_rgb_plane(4, 6, r, g, b) for r, g, b in ((30, 130, 250), (100, 30, 200), (240, 10, 90))]

        class _TrackingIterator:
            def __init__(self, items):
                self._items = list(items)
                self._index = 0
                self.closed = False

            def __iter__(self):
                return self

            def __next__(self):
                if self._index >= len(self._items):
                    raise StopIteration
                item = self._items[self._index]
                self._index += 1
                return item

            def close(self):
                self.closed = True
                events.append("source_close")
                raise RuntimeError("iter close boom")

        iterator = _TrackingIterator(frames)
        real_save_png = mp._save_png

        def recording_save_png(*args, **kwargs):
            events.append("save_png")
            return real_save_png(*args, **kwargs)

        def stream_wrapper(real):
            def on_encode(stats, is_frame):
                if is_frame and stats["frame_calls"] == 2:
                    raise RuntimeError("encoder boom")

            return _RecordingStream(real, on_encode=on_encode)

        def container_wrapper(real):
            return _RecordingContainer(real, stream_wrapper=stream_wrapper)

        with _patch_av_open(container_wrapper), \
                unittest.mock.patch.object(mp, "_save_png", side_effect=recording_save_png):
            with self.assertLogs(mp.logger, level="WARNING") as logs:
                payload = mp.build_window_media_stream(
                    iterator, "a", 24, total=3, total_frames_exact=True,
                    start=0, width=6, height=4, expected_frame_count=3,
                    temp_dir=self.temp_dir,
                )
        # REV-6：降级 PNG 保存前必须先显式关闭帧源迭代器（不依赖 GC）；关闭异常只记
        # warning，不改变 fallback.code。
        self.assertEqual(payload["kind"], "image")
        self.assertEqual(payload["fallback"]["code"], "encode_failed")
        self.assertTrue(iterator.closed)
        self.assertIn("source_close", events)
        self.assertIn("save_png", events)
        self.assertLess(events.index("source_close"), events.index("save_png"))
        self.assertIn("iter close boom", "\n".join(logs.output))
        self.assertEqual([n for n in os.listdir(self.temp_dir) if n.endswith(".mp4")], [])
        with Image.open(os.path.join(self.temp_dir, payload["filename"])) as saved:
            self.assertEqual(saved.convert("RGB").getpixel((0, 0)), (30, 130, 250))

    def test_encoder_missing_closes_frame_source_before_fallback_png(self):
        events = []

        class _TrackingIterator:
            def __init__(self, items):
                self._items = list(items)
                self._index = 0
                self.closed = False

            def __iter__(self):
                return self

            def __next__(self):
                if self._index >= len(self._items):
                    raise StopIteration
                item = self._items[self._index]
                self._index += 1
                return item

            def close(self):
                self.closed = True
                events.append("source_close")

        iterator = _TrackingIterator([_rgb_plane(4, 6, 10, 20, 30), _rgb_plane(4, 6, 40, 50, 60)])
        real_save_png = mp._save_png

        def recording_save_png(*args, **kwargs):
            events.append("save_png")
            return real_save_png(*args, **kwargs)

        with unittest.mock.patch.object(mp, "probe_encoder", return_value=(False, "missing")), \
                unittest.mock.patch.object(mp, "_save_png", side_effect=recording_save_png):
            with self.assertLogs(mp.logger, level="WARNING"):
                payload = mp.build_window_media_stream(
                    iterator, "a", 24, total=2, total_frames_exact=False,
                    start=1, width=6, height=4, expected_frame_count=1,
                    temp_dir=self.temp_dir,
                )
        self.assertEqual(payload["kind"], "image")
        self.assertEqual(payload["fallback"]["code"], "encoder_missing")
        self.assertTrue(iterator.closed)
        self.assertLess(events.index("source_close"), events.index("save_png"))

    def test_save_png_cleans_partial_file_and_cleanup_failure_warns(self):
        array = np.zeros((4, 6, 3), dtype=np.uint8)

        class _PartialImage:
            def save(self, path, format=None, compress_level=None):
                with open(path, "wb") as handle:
                    handle.write(b"partial-png")
                raise OSError("disk full")

        with unittest.mock.patch.object(mp.Image, "fromarray", return_value=_PartialImage()):
            with self.assertRaises(OSError) as ctx:
                mp._save_png(array, self.temp_dir, "a", "tok")
        self.assertIn("disk full", str(ctx.exception))
        self.assertEqual(os.listdir(self.temp_dir), [])

        # 清理半成品本身失败只记 warning，原始 OSError 保持
        with unittest.mock.patch.object(mp.Image, "fromarray", return_value=_PartialImage()), \
                unittest.mock.patch.object(mp.os.path, "exists", return_value=True), \
                unittest.mock.patch.object(mp.os, "remove", side_effect=OSError("remove boom")):
            with self.assertLogs(mp.logger, level="WARNING") as logs:
                with self.assertRaises(OSError) as ctx2:
                    mp._save_png(array, self.temp_dir, "a", "tok2")
        self.assertIn("disk full", str(ctx2.exception))
        self.assertIn("remove boom", "\n".join(logs.output))

    def test_remove_quietly_logs_warning_on_failure(self):
        target = os.path.join(self.temp_dir, "exists.tmp")
        with open(target, "wb") as handle:
            handle.write(b"x")
        with unittest.mock.patch.object(mp.os, "remove", side_effect=OSError("remove boom")):
            with self.assertLogs(mp.logger, level="WARNING") as logs:
                self.assertIsNone(mp._remove_quietly(target))
        self.assertIn("remove boom", "\n".join(logs.output))
        self.assertTrue(os.path.exists(target))

    def test_fallback_png_partial_write_cleans_and_returns_error_payload(self):
        frames = [_rgb_plane(4, 6, 10, 20, 30), _rgb_plane(4, 6, 40, 50, 60)]

        class _PartialImage:
            def save(self, path, format=None, compress_level=None):
                with open(path, "wb") as handle:
                    handle.write(b"partial")
                raise OSError("disk full")

        with unittest.mock.patch.object(mp, "probe_encoder", return_value=(False, "missing")), \
                unittest.mock.patch.object(mp.Image, "fromarray", return_value=_PartialImage()):
            with self.assertLogs(mp.logger, level="WARNING"):
                payload = mp.build_window_media_stream(
                    iter(frames), "a", 24, total=2, total_frames_exact=False,
                    start=1, width=6, height=4, expected_frame_count=1,
                    temp_dir=self.temp_dir,
                )
        self.assertEqual(payload["kind"], "error")
        self.assertEqual(payload["code"], "encoder_missing")
        self.assertEqual(payload["message"], "Video preview unavailable")
        self.assertEqual(os.listdir(self.temp_dir), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
