"""media_preview.py 的单元测试（payload v2 媒体生成与编码降级）。

运行：python tests/test_media_preview.py
"""
import importlib.util
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
