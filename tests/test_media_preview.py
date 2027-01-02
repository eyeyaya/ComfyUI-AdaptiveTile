"""media_preview.py 的单元测试（payload v3：IMAGE PNG 帧序列 / VIDEO 流式编码）。

运行：python tests/test_media_preview.py
"""
import gc
import importlib.util
import os
import pathlib
import shutil
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import weakref
from fractions import Fraction

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

path = os.path.join(ROOT, "media_preview.py")
# 统一模块名并注册到 sys.modules，使 video_preview 的 import media_preview 复用同一实例。
spec = importlib.util.spec_from_file_location("media_preview", path)
mp = importlib.util.module_from_spec(spec)
sys.modules["media_preview"] = mp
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
def _expected_uint8(frame):
    """测试期望：与规格 §3.1 / frame_to_uint8 一致的 8-bit 转换结果。"""
    array = np.nan_to_num(
        np.asarray(frame, dtype=np.float32), nan=0.0, posinf=1.0, neginf=0.0
    )
    array = np.clip(array * 255.0, 0, 255).astype(np.uint8)
    if array.ndim == 3 and array.shape[-1] == 1:
        return array[..., 0]
    return array


def _read_png(path):
    with Image.open(path) as image:
        return image.mode, image.size, np.asarray(image)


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
        self.assertEqual(mp.validate_preview_start(mp.MAX_PREVIEW_START), mp.MAX_PREVIEW_START)
        for bad in (0, -1, 1.5, True, "abc", float("nan"), float("inf"), mp.MAX_PREVIEW_START + 1):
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

    def test_iter_supports_start_offset(self):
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
        for bad in (-1, 1.5, True, "x"):
            with self.assertRaisesRegex(ValueError, "start"):
                mp._coerce_start_offset(bad)

    def test_frame_errors_use_named_preview_frame_error(self):
        # 帧级错误是具名内部类型，不是节点级 ValueError（避免被外层按基类误归 A 类）。
        self.assertFalse(issubclass(mp.PreviewFrameError, ValueError))
        with self.assertRaises(mp.PreviewFrameError):
            mp.count_frames([np.zeros((4, 5), dtype=np.float32)])
        with self.assertRaises(mp.PreviewFrameError):
            list(mp.iter_preview_frames([np.zeros((1, 1, 2, 2, 2, 3), dtype=np.float32)], 2))
        for bad_channels in (0, 5, 6):
            with self.assertRaisesRegex(mp.PreviewFrameError, "通道数"):
                mp.count_frames([np.zeros((2, 4, 4, bad_channels), dtype=np.float32)])
            with self.assertRaisesRegex(mp.PreviewFrameError, "通道数"):
                mp.frame_to_uint8(np.zeros((4, 8, bad_channels), dtype=np.float32))
            with self.assertRaisesRegex(mp.PreviewFrameError, "通道数"):
                list(mp.iter_preview_frames(
                    [np.zeros((1, 4, 8, bad_channels), dtype=np.float32)], 1
                ))

    def test_frame_to_uint8_clips_and_cleans(self):
        frame = np.array([[[np.nan, -1.0, 2.0]]], dtype=np.float32)
        self.assertEqual(mp.frame_to_uint8(frame).tolist(), [[[0, 0, 255]]])

    def test_frame_to_uint8_preserves_channel_semantics(self):
        gray = mp.frame_to_uint8(np.full((2, 3, 1), 0.5, dtype=np.float32))
        self.assertEqual(gray.shape, (2, 3))
        self.assertEqual(int(gray[0, 0]), 127)
        gray_alpha = mp.frame_to_uint8(np.full((2, 3, 2), 0.5, dtype=np.float32))
        self.assertEqual(gray_alpha.shape, (2, 3, 2))
        rgb = mp.frame_to_uint8(np.full((2, 3, 3), 0.5, dtype=np.float32))
        self.assertEqual(rgb.shape, (2, 3, 3))
        rgba = mp.frame_to_uint8(np.full((2, 3, 4), 0.5, dtype=np.float32))
        self.assertEqual(rgba.shape, (2, 3, 4))
        # 超过 4 通道不再静默截取前 4 通道（2.8.0 通道规则冻结）。
        with self.assertRaisesRegex(mp.PreviewFrameError, "通道数"):
            mp.frame_to_uint8(np.full((2, 3, 6), 0.5, dtype=np.float32))
        # 2D / 非数值 / 非 3 维同样属于帧错误。
        with self.assertRaises(mp.PreviewFrameError):
            mp.frame_to_uint8(np.full((2, 3), 0.5, dtype=np.float32))
        with self.assertRaises(mp.PreviewFrameError):
            mp.frame_to_uint8(np.full((2, 3, 3), "abc"))
        with self.assertRaises(mp.PreviewFrameError):
            mp.frame_to_uint8(np.full((2, 3, 3), object(), dtype=object))

    def test_probe_encoder_shape(self):
        mp._reset_encoder_cache()
        ok, reason = mp.probe_encoder()
        self.assertIsInstance(ok, bool)
        if not ok:
            self.assertIsInstance(reason, str)
        # 第二次调用命中缓存
        self.assertEqual(mp.probe_encoder(), (ok, reason))

    def test_legacy_image_encode_path_removed(self):
        for name in (
            "MAX_PREVIEW_EDGE",
            "fit_preview_size",
            "encode_sequence",
            "build_side_media",
            "build_window_media",
            "_to_rgb",
            "_composite_black",
            "_canvas_frame",
            "_resize_rgb",
            "_preview_sizes",
            "_image_payload",
            "_fallback_image_payload",
            "_fallback_window_image_payload",
            "_cleanup_failed",
        ):
            self.assertFalse(hasattr(mp, name), name)
        self.assertEqual(mp.MEDIA_PAYLOAD_VERSION, 3)
        self.assertEqual(mp.SEQUENCE_TTL_SECONDS, 86400)
        self.assertEqual(mp.SEQUENCE_CLEANUP_INTERVAL_SECONDS, 3600)


@unittest.skipIf(np is None, "需要 numpy / Pillow（ComfyUI 自带依赖）")
class TestBuildImageSequence(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="adaptive_seq_test_")
        mp.reset_sequence_cleanup_throttle()

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _names(self):
        return sorted(os.listdir(self.temp_dir))

    def test_single_frame_payload_and_png_pixels(self):
        frame = np.zeros((1, 6, 8, 3), dtype=np.float32)
        frame[0, 0, 0] = [0.0, 0.5, 1.0]
        payload = mp.build_image_sequence([frame], "a", 24, temp_dir=self.temp_dir)
        self.assertEqual(payload["kind"], "image")
        self.assertEqual(payload["format"], "png_sequence")
        self.assertEqual(payload["frame_count"], 1)
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["start"], 0)
        self.assertEqual(payload["fps"], 24)
        self.assertEqual(payload["duration"], round(1 / 24, 6))
        self.assertFalse(payload["truncated"])
        self.assertFalse(payload["mixed_sizes"])
        self.assertEqual((payload["width"], payload["height"]), (8, 6))
        self.assertEqual(payload["subfolder"], "")
        self.assertEqual(payload["type"], "temp")
        self.assertIsNone(payload["fallback"])
        self.assertRegex(payload["run_id"], r"^[0-9a-f]{12}$")
        self.assertEqual(len(payload["images"]), 1)
        ref = payload["images"][0]
        self.assertEqual(ref["index"], 0)
        self.assertEqual((ref["width"], ref["height"]), (8, 6))
        self.assertEqual(payload["filename"], ref["filename"])
        self.assertRegex(
            ref["filename"], rf"^adaptive_compare_{payload['run_id']}_a_0001\.png$"
        )
        for key in ("downscaled", "source_width", "source_height"):
            self.assertNotIn(key, payload)
        mode, size, array = _read_png(os.path.join(self.temp_dir, ref["filename"]))
        self.assertEqual(mode, "RGB")
        self.assertEqual(size, (8, 6))
        self.assertTrue(np.array_equal(array, _expected_uint8(frame[0])))
        self.assertEqual(array[0, 0].tolist(), [0, 127, 255])

    def test_multi_frame_batch_writes_png_sequence_without_mp4(self):
        batch = np.zeros((3, 4, 5, 3), dtype=np.float32)
        batch[1] = 0.5
        batch[2] = 1.0
        payload = mp.build_image_sequence([batch], "a", 24, temp_dir=self.temp_dir)
        self.assertEqual(payload["kind"], "image")
        self.assertEqual(payload["format"], "png_sequence")
        self.assertEqual(payload["frame_count"], 3)
        self.assertEqual(payload["total"], 3)
        self.assertEqual(payload["duration"], round(3 / 24, 6))
        self.assertFalse(payload["truncated"])
        self.assertEqual(len(payload["images"]), 3)
        run_id = payload["run_id"]
        self.assertEqual(
            [ref["filename"] for ref in payload["images"]],
            [f"adaptive_compare_{run_id}_a_{n:04d}.png" for n in (1, 2, 3)],
        )
        self.assertEqual([ref["index"] for ref in payload["images"]], [0, 1, 2])
        self.assertEqual(self._names(), [ref["filename"] for ref in payload["images"]])
        self.assertFalse(any(name.endswith(".mp4") for name in self._names()))
        for ref, expected in zip(payload["images"], batch):
            mode, size, array = _read_png(os.path.join(self.temp_dir, ref["filename"]))
            self.assertEqual(mode, "RGB")
            self.assertEqual(size, (5, 4))
            self.assertTrue(np.array_equal(array, _expected_uint8(expected)))

    def test_uint8_input_uses_existing_float_conversion_rule(self):
        # 2.8.0 沿用现有 frame_to_uint8() 规则：先按 float 解释、×255 后 clip 到
        # [0, 1] 再转 uint8（不按输入 dtype 做直通分支），结果与 _expected_uint8 一致。
        uint8_batch = np.zeros((2, 2, 2, 3), dtype=np.uint8)
        uint8_batch[0] = [0, 1, 255]
        uint8_batch[1] = [0, 0, 0]
        payload = mp.build_image_sequence([uint8_batch], "a", 24, temp_dir=self.temp_dir)
        _, _, first = _read_png(os.path.join(self.temp_dir, payload["images"][0]["filename"]))
        _, _, second = _read_png(os.path.join(self.temp_dir, payload["images"][1]["filename"]))
        self.assertEqual(first[0, 0].tolist(), [0, 255, 255])
        self.assertEqual(first[1, 1].tolist(), [0, 255, 255])
        self.assertEqual(second[0, 0].tolist(), [0, 0, 0])
        self.assertTrue(np.array_equal(first, _expected_uint8(uint8_batch[0])))

    def test_original_resolution_not_downscaled(self):
        # 长边超过旧上限 2048 的帧不再缩小：逐帧按自身原始尺寸写出。
        wide = np.full((1, 1440, 2560, 3), 0.4, dtype=np.float32)
        tall = np.full((1, 2600, 1440, 3), 0.6, dtype=np.float32)
        payload = mp.build_image_sequence([wide, tall], "a", 24, temp_dir=self.temp_dir)
        self.assertEqual(payload["kind"], "image")
        self.assertTrue(payload["mixed_sizes"])
        self.assertEqual((payload["width"], payload["height"]), (2560, 1440))
        dims = [(ref["width"], ref["height"]) for ref in payload["images"]]
        self.assertEqual(dims, [(2560, 1440), (1440, 2600)])
        for ref, expected_size in zip(payload["images"], dims):
            mode, size, _ = _read_png(os.path.join(self.temp_dir, ref["filename"]))
            self.assertEqual(mode, "RGB")
            self.assertEqual(size, expected_size)

    def test_spec_named_large_sizes_roundtrip(self):
        # 规格 §10.1 P0 点名的 3584×4681 与 4096×4096：写出后读回尺寸不变、无 2048 上限。
        cases = (
            ("a", (1, 4681, 3584, 3), "RGB"),
            ("b", (1, 4096, 4096, 4), "RGBA"),
        )
        for side, shape, mode in cases:
            with self.subTest(shape=shape):
                frame = np.full(shape, 0.4, dtype=np.float32)
                payload = mp.build_image_sequence([frame], side, 24, temp_dir=self.temp_dir)
                self.assertEqual(payload["kind"], "image")
                ref = payload["images"][0]
                expected_size = (shape[2], shape[1])
                self.assertEqual((ref["width"], ref["height"]), expected_size)
                self.assertEqual((payload["width"], payload["height"]), expected_size)
                saved_mode, size, array = _read_png(
                    os.path.join(self.temp_dir, ref["filename"])
                )
                self.assertEqual(saved_mode, mode)
                self.assertEqual(size, expected_size)
                # RGBA 保留原像素与 Alpha（不做黑底合成）。
                self.assertEqual(int(array[0, 0, 0]), 102)
                if mode == "RGBA":
                    self.assertEqual(int(array[0, 0, 3]), 102)
                del frame, array

    def test_channel_modes_and_pixels_preserved(self):
        cases = (
            ("a", 1, "L"),
            ("b", 2, "LA"),
            ("a", 3, "RGB"),
            ("b", 4, "RGBA"),
        )
        for side, channels, mode in cases:
            with self.subTest(channels=channels):
                if channels == 1:
                    frame = np.zeros((1, 2, 3, 1), dtype=np.float32)
                    frame[0, 0, 0, 0] = 0.5
                    frame[0, 1, 2, 0] = 1.0
                elif channels == 2:
                    frame = np.zeros((1, 2, 3, 2), dtype=np.float32)
                    frame[0, 0, 0] = [0.5, 0.0]
                    frame[0, 1, 1] = [1.0, 0.5]
                elif channels == 3:
                    frame = np.zeros((1, 2, 3, 3), dtype=np.float32)
                    frame[0, 0, 0] = [0.1, 0.2, 0.3]
                else:
                    # 全透明像素仍保留 RGB（不做黑底合成）；半透明保留 Alpha。
                    frame = np.zeros((1, 2, 3, 4), dtype=np.float32)
                    frame[0, 0, 0] = [0.2, 0.4, 0.6, 0.0]
                    frame[0, 1, 1] = [1.0, 0.0, 0.5, 0.5]
                payload = mp.build_image_sequence([frame], side, 24, temp_dir=self.temp_dir)
                self.assertEqual(payload["kind"], "image")
                saved_mode, size, array = _read_png(
                    os.path.join(self.temp_dir, payload["images"][0]["filename"])
                )
                self.assertEqual(saved_mode, mode)
                self.assertEqual(size, (3, 2))
                expected = _expected_uint8(frame[0])
                self.assertEqual(array.shape, expected.shape)
                self.assertTrue(np.array_equal(array, expected))
                if channels == 4:
                    self.assertEqual(array[0, 0].tolist(), [51, 102, 153, 0])
                    self.assertEqual(array[1, 1].tolist(), [255, 0, 127, 127])
                if channels == 3:
                    self.assertEqual(array[0, 0].tolist(), [25, 51, 76])
                if channels == 2:
                    self.assertEqual(array[0, 0].tolist(), [127, 0])
                    self.assertEqual(array[1, 1].tolist(), [255, 127])

    def test_unsupported_channel_count_returns_side_error_and_no_files(self):
        for bad_channels in (0, 5, 6):
            with self.subTest(channels=bad_channels):
                frame = np.zeros((2, 4, 4, bad_channels), dtype=np.float32)
                payload = mp.build_image_sequence(
                    [frame], "a", 24, run_id="0123456789ab", temp_dir=self.temp_dir
                )
                self.assertEqual(payload["kind"], "error")
                self.assertEqual(payload["code"], "preview_frame_invalid")
                self.assertIn("预览帧无效：", payload["message"])
                self.assertIn("通道数", payload["message"])
                self.assertEqual(payload["start"], 0)
                self.assertEqual(payload["total"], 0)
                self.assertEqual(payload["frame_count"], 0)
                self.assertIs(payload["truncated"], True)
                self.assertEqual(payload["run_id"], "0123456789ab")
                for key in ("images", "filename", "format"):
                    self.assertNotIn(key, payload)
                self.assertEqual(self._names(), [])

    def test_rank_and_non_numeric_frame_errors(self):
        rank2 = mp.build_image_sequence(
            [np.zeros((4, 5), dtype=np.float32)], "a", 24, temp_dir=self.temp_dir
        )
        self.assertEqual(rank2["kind"], "error")
        self.assertEqual(rank2["code"], "preview_frame_invalid")
        self.assertIn("预览帧无效：", rank2["message"])
        strings = mp.build_image_sequence(
            [np.full((2, 4, 4, 3), "abc")], "b", 24, temp_dir=self.temp_dir
        )
        self.assertEqual(strings["code"], "preview_frame_invalid")
        self.assertEqual(self._names(), [])

    def test_mixed_sizes_saved_independently_without_canvas(self):
        large = np.full((1, 1024, 2048, 3), 0.5, dtype=np.float32)
        small = np.full((1, 1024, 1024, 3), 0.25, dtype=np.float32)
        payload = mp.build_image_sequence([large, small], "a", 24, temp_dir=self.temp_dir)
        self.assertTrue(payload["mixed_sizes"])
        self.assertEqual((payload["width"], payload["height"]), (2048, 1024))
        self.assertEqual(
            [(ref["width"], ref["height"]) for ref in payload["images"]],
            [(2048, 1024), (1024, 1024)],
        )
        _, size_first, first = _read_png(
            os.path.join(self.temp_dir, payload["images"][0]["filename"])
        )
        _, size_second, second = _read_png(
            os.path.join(self.temp_dir, payload["images"][1]["filename"])
        )
        self.assertEqual(size_first, (2048, 1024))
        self.assertEqual(size_second, (1024, 1024))
        self.assertEqual(int(first[0, 0, 0]), 127)
        self.assertEqual(int(second[0, 0, 0]), 63)

    def test_window_start_clamp_and_limits(self):
        levels = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)
        batch = np.zeros((6, 4, 6, 3), dtype=np.float32)
        for index, level in enumerate(levels):
            batch[index] = level
        # 起点偏移：start 只应用一次，首帧内容对应全局第 3 帧。
        offset = mp.build_image_sequence(
            [batch], "a", 24, start=2, temp_dir=self.temp_dir
        )
        self.assertEqual((offset["start"], offset["frame_count"], offset["total"]), (2, 4, 6))
        self.assertTrue(offset["truncated"])
        self.assertEqual(offset["duration"], round(4 / 24, 6))
        self.assertEqual(
            [ref["filename"][-8:] for ref in offset["images"]],
            ["0001.png", "0002.png", "0003.png", "0004.png"],
        )
        _, _, first = _read_png(os.path.join(self.temp_dir, offset["images"][0]["filename"]))
        self.assertEqual(int(first[0, 0, 0]), 102)  # 0.4 * 255 = 102

        # 起点越界夹到最后一帧（1 帧）。
        clamped = mp.build_image_sequence(
            [batch], "a", 24, start=99, temp_dir=self.temp_dir
        )
        self.assertEqual((clamped["start"], clamped["frame_count"], clamped["total"]), (5, 1, 6))
        self.assertTrue(clamped["truncated"])

        # 末尾剩余不足：从倒数第 2 帧起只有 2 帧。
        tail = mp.build_image_sequence(
            [batch], "a", 24, start=4, temp_dir=self.temp_dir
        )
        self.assertEqual((tail["start"], tail["frame_count"], tail["total"]), (4, 2, 6))

        # 帧数上限（MAX_PREVIEW_FRAMES）。
        with unittest.mock.patch.object(mp, "MAX_PREVIEW_FRAMES", 4):
            capped = mp.build_image_sequence(
                [np.zeros((10, 2, 2, 3), dtype=np.float32)], "a", 24, temp_dir=self.temp_dir
            )
            self.assertEqual((capped["frame_count"], capped["total"]), (4, 10))
            self.assertTrue(capped["truncated"])
            self.assertEqual(capped["duration"], round(4 / 24, 6))

        # 时长上限 floor(30 * fps)：fps=5 → 150 帧。
        many = np.zeros((200, 2, 2, 3), dtype=np.float32)
        timed = mp.build_image_sequence([many], "b", 5, temp_dir=self.temp_dir)
        self.assertEqual((timed["frame_count"], timed["total"]), (150, 200))
        self.assertTrue(timed["truncated"])
        self.assertEqual(timed["fps"], 5)
        self.assertEqual(timed["duration"], round(150 / 5, 6))

        # 300 帧上限（不因 PNG 成本降上限）。
        huge = np.zeros((305, 2, 2, 3), dtype=np.float32)
        maxed = mp.build_image_sequence([huge], "a", 24, temp_dir=self.temp_dir)
        self.assertEqual((maxed["frame_count"], maxed["total"]), (300, 305))
        self.assertTrue(maxed["truncated"])
        self.assertEqual(len(maxed["images"]), 300)
        # offset 4 + clamp 1 + tail 2 + cap 4 + timed 150 + max 300
        self.assertEqual(len(self._names()), 4 + 1 + 2 + 4 + 150 + 300)

    def test_empty_and_invalid_start(self):
        self.assertEqual(
            mp.build_image_sequence([], "a", 24, temp_dir=self.temp_dir), {"kind": "empty"}
        )
        self.assertEqual(
            mp.build_image_sequence(
                [np.zeros((0, 4, 4, 3), dtype=np.float32)], "a", 24, temp_dir=self.temp_dir
            ),
            {"kind": "empty"},
        )
        for bad in (-1, 1.5, True, "x"):
            with self.assertRaisesRegex(ValueError, "start"):
                mp.build_image_sequence(
                    [np.zeros((1, 4, 4, 3), dtype=np.float32)],
                    "a",
                    24,
                    start=bad,
                    temp_dir=self.temp_dir,
                )

    def test_no_encoder_dependency(self):
        batch = np.zeros((3, 2, 2, 3), dtype=np.float32)
        with unittest.mock.patch.object(
            mp, "probe_encoder", side_effect=AssertionError("IMAGE 序列不应探测编码器")
        ), unittest.mock.patch.object(
            mp, "encode_rgb24_sequence", side_effect=AssertionError("IMAGE 序列不应启动编码器")
        ):
            payload = mp.build_image_sequence([batch], "a", 24, temp_dir=self.temp_dir)
        self.assertEqual(payload["kind"], "image")
        self.assertEqual(payload["frame_count"], 3)
        self.assertIsNone(payload["fallback"])
        self.assertEqual(len(self._names()), 3)

    def test_progress_reports_each_frame_and_ignores_callback_errors(self):
        batch = np.zeros((3, 2, 2, 3), dtype=np.float32)
        calls = []
        payload = mp.build_image_sequence(
            [batch], "a", 24, temp_dir=self.temp_dir,
            progress=lambda done, total: calls.append((done, total)),
        )
        self.assertEqual(payload["frame_count"], 3)
        self.assertEqual(calls, [(1, 3), (2, 3), (3, 3)])

        def broken(done, total):
            raise RuntimeError("progress boom")

        payload2 = mp.build_image_sequence(
            [batch], "a", 24, temp_dir=self.temp_dir, progress=broken
        )
        self.assertEqual(payload2["kind"], "image")
        self.assertEqual(payload2["frame_count"], 3)

    def test_run_id_naming_and_distinct_executions(self):
        batch = np.zeros((2, 2, 2, 3), dtype=np.float32)
        payload_a = mp.build_image_sequence(
            [batch], "a", 24, run_id="0123456789ab", temp_dir=self.temp_dir
        )
        payload_b = mp.build_image_sequence(
            [batch], "b", 24, run_id="0123456789ab", temp_dir=self.temp_dir
        )
        self.assertEqual(payload_a["run_id"], "0123456789ab")
        self.assertEqual(payload_b["run_id"], "0123456789ab")
        self.assertEqual(
            [ref["filename"] for ref in payload_a["images"]],
            [
                "adaptive_compare_0123456789ab_a_0001.png",
                "adaptive_compare_0123456789ab_a_0002.png",
            ],
        )
        self.assertEqual(
            [ref["filename"] for ref in payload_b["images"]],
            [
                "adaptive_compare_0123456789ab_b_0001.png",
                "adaptive_compare_0123456789ab_b_0002.png",
            ],
        )
        first_a = set(self._names())
        second_a = mp.build_image_sequence([batch], "a", 24, temp_dir=self.temp_dir)
        second_b = mp.build_image_sequence([batch], "b", 24, temp_dir=self.temp_dir)
        self.assertNotEqual(second_a["run_id"], second_b["run_id"])
        self.assertEqual(set(self._names()), first_a | {
            ref["filename"] for ref in second_a["images"] + second_b["images"]
        })
        self.assertEqual(len(self._names()), 8)  # 两次执行的 A / B 文件互不覆盖
        with self.assertRaisesRegex(ValueError, "run_id"):
            mp.build_image_sequence([batch], "a", 24, run_id="XYZ", temp_dir=self.temp_dir)
        with self.assertRaisesRegex(ValueError, "side"):
            mp.build_image_sequence([batch], "c", 24, temp_dir=self.temp_dir)

    def test_write_failure_rolls_back_group_and_returns_write_error(self):
        batch = np.zeros((3, 4, 4, 3), dtype=np.float32)
        # 同 run 的 B 侧与旧执行文件不应受 A 侧回滚影响。
        other_side = mp.build_image_sequence(
            [batch], "b", 24, run_id="aaaaaaaaaaaa", temp_dir=self.temp_dir
        )
        old_run = mp.build_image_sequence(
            [batch], "a", 24, run_id="bbbbbbbbbbbb", temp_dir=self.temp_dir
        )
        before = set(self._names())
        original = mp._save_sequence_frame

        def flaky(array, path, filename, index):
            ref = original(array, path, filename, index)
            if index == 1:
                raise OSError("disk full")
            return ref

        with unittest.mock.patch.object(mp, "_save_sequence_frame", side_effect=flaky):
            payload = mp.build_image_sequence(
                [batch], "a", 24, run_id="cccccccccccc", temp_dir=self.temp_dir
            )
        self.assertEqual(payload["kind"], "error")
        self.assertEqual(payload["code"], "preview_write_failed")
        self.assertIn("PNG 写入失败：disk full", payload["message"])
        self.assertEqual(payload["start"], 0)
        self.assertEqual(payload["total"], 3)
        self.assertEqual(payload["frame_count"], 0)
        self.assertIs(payload["truncated"], True)
        self.assertEqual(payload["run_id"], "cccccccccccc")
        self.assertEqual(set(self._names()), before)
        self.assertFalse(any("cccccccccccc" in name for name in self._names()))
        self.assertTrue(all(
            os.path.isfile(os.path.join(self.temp_dir, ref["filename"]))
            for ref in other_side["images"] + old_run["images"]
        ))

    def test_temp_dir_creation_failure_returns_write_error(self):
        blocker = os.path.join(self.temp_dir, "not_a_dir")
        with open(blocker, "wb") as handle:
            handle.write(b"x")
        payload = mp.build_image_sequence(
            [np.zeros((2, 2, 2, 3), dtype=np.float32)],
            "a",
            24,
            run_id="dddddddddddd",
            temp_dir=os.path.join(blocker, "nested"),
        )
        self.assertEqual(payload["code"], "preview_write_failed")
        self.assertIn("PNG 写入失败：", payload["message"])
        self.assertEqual((payload["start"], payload["total"]), (0, 2))
        self.assertEqual(payload["run_id"], "dddddddddddd")

    def test_iteration_failure_maps_to_error_code(self):
        batch = np.zeros((2, 4, 4, 3), dtype=np.float32)

        def broken_iter(tensors, limit, start=0):
            yield batch[0]
            raise RuntimeError("boom")

        with unittest.mock.patch.object(mp, "iter_preview_frames", side_effect=broken_iter):
            payload = mp.build_image_sequence([batch], "a", 24, temp_dir=self.temp_dir)
        self.assertEqual(payload["kind"], "error")
        self.assertEqual(payload["code"], "preview_failed")
        self.assertIn("RuntimeError", payload["message"])
        self.assertIn("boom", payload["message"])
        self.assertEqual((payload["start"], payload["total"]), (0, 2))
        self.assertEqual(self._names(), [])  # 已写出的首帧被回滚

        def frame_error_iter(tensors, limit, start=0):
            yield batch[0]
            raise mp.PreviewFrameError("第二帧非法")

        with unittest.mock.patch.object(
            mp, "iter_preview_frames", side_effect=frame_error_iter
        ):
            payload2 = mp.build_image_sequence([batch], "b", 24, temp_dir=self.temp_dir)
        self.assertEqual(payload2["code"], "preview_frame_invalid")
        self.assertIn("预览帧无效：", payload2["message"])
        self.assertIn("第二帧非法", payload2["message"])
        self.assertEqual(self._names(), [])

    def test_legacy_file_naming_not_produced(self):
        batch = np.zeros((2, 2, 2, 3), dtype=np.float32)
        payload = mp.build_image_sequence(
            [batch], "a", 24, run_id="eeeeeeeeeeee", temp_dir=self.temp_dir
        )
        names = self._names()
        self.assertEqual(names, [ref["filename"] for ref in payload["images"]])
        for name in names:
            self.assertRegex(
                name, r"^adaptive_compare_[0-9a-f]{12}_[ab]_[0-9]{4,}\.png$"
            )


@unittest.skipIf(np is None, "需要 numpy / Pillow（ComfyUI 自带依赖）")
class TestCleanupExpiredSequences(unittest.TestCase):
    NOW = 1_800_000_000.0
    RUN = "abcdef012345"
    OTHER = "1234567890ab"
    KEEP = "fedcba987654"

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="adaptive_cleanup_test_")
        mp.reset_sequence_cleanup_throttle()
        self.old = self.NOW - mp.SEQUENCE_TTL_SECONDS - 100
        self.fresh = self.NOW - 10

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _touch(self, name, mtime=None, directory=None):
        base = directory or self.temp_dir
        path = os.path.join(base, name)
        with open(path, "wb") as handle:
            handle.write(b"x")
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def _names(self, directory=None):
        return set(os.listdir(directory or self.temp_dir))

    def test_deletes_only_expired_plugin_files(self):
        deletable = [
            f"adaptive_compare_{self.RUN}_a_0001.png",
            f"adaptive_compare_{self.RUN}_b_10000.png",
            f"adaptive_compare_a_{self.RUN}.mp4",
            f"adaptive_compare_b_{self.RUN}.mp4",
            f"adaptive_compare_a_{self.RUN}.png",
            f"adaptive_compare_b_02_{self.RUN}.png",
            f"adaptive_compare_a_100_{self.RUN}.png",
            f"adaptive_compare_b_299_{self.RUN}.png",
        ]
        kept_matching = [
            # 未过期：同样匹配命名（新 / 旧）但 mtime 新。
            f"adaptive_compare_{self.RUN}_a_0100.png",
            f"adaptive_compare_a_01_{self.OTHER}.png",
        ]
        non_matching = [
            "notes.txt",
            f"adaptive_compare_a_2_{self.RUN}.png",  # 1 位序号不匹配
            f"adaptive_compare_{self.RUN[:8]}_a_0001.png",
            f"adaptive_compare_{self.RUN}_c_0001.png",
            f"adaptive_compare_{self.RUN}_a_000.png",  # 3 位帧号不匹配新命名
            f"adaptive_compare_{self.RUN}_a_0001.jpg",
            f"adaptive_compare_{self.RUN}_a_0001.png.bak",
            f"x_adaptive_compare_{self.RUN}_a_0001.png",
            f"adaptive_compare_{self.RUN}_a_0001.mp4",
            f"adaptive_compare_{self.RUN}_ab_0001.png",
        ]
        for name in deletable + non_matching:
            self._touch(name, self.old)
        for name in kept_matching:
            self._touch(name, self.fresh)
        # 新命名 + 旧命名的 keep_run_id 保护由单独用例覆盖。
        removed = mp.cleanup_expired_sequences(self.temp_dir, now=self.NOW)
        self.assertEqual(removed, len(deletable))
        self.assertEqual(self._names(), set(kept_matching + non_matching))

    def test_keep_run_id_protects_current_run(self):
        kept = [
            f"adaptive_compare_{self.KEEP}_a_0001.png",
            f"adaptive_compare_{self.KEEP}_b_0002.png",
            f"adaptive_compare_a_{self.KEEP}.png",
            f"adaptive_compare_b_{self.KEEP}.mp4",
        ]
        removed_names = [f"adaptive_compare_{self.OTHER}_a_0001.png"]
        for name in kept + removed_names:
            self._touch(name, self.old)
        removed = mp.cleanup_expired_sequences(
            self.temp_dir, now=self.NOW, keep_run_id=self.KEEP
        )
        self.assertEqual(removed, 1)
        self.assertEqual(self._names(), set(kept))

    def test_ttl_is_strict_mtime_threshold(self):
        cutoff = self.NOW - mp.SEQUENCE_TTL_SECONDS
        exact = f"adaptive_compare_{self.RUN}_a_0001.png"
        just_old = f"adaptive_compare_{self.RUN}_a_0002.png"
        self._touch(exact, cutoff)
        self._touch(just_old, cutoff - 1)
        removed = mp.cleanup_expired_sequences(self.temp_dir, now=self.NOW)
        self.assertEqual(removed, 1)
        self.assertEqual(self._names(), {exact})

    def test_directories_and_symlinks_never_deleted_or_followed(self):
        dir_name = f"adaptive_compare_{self.RUN}_a_0001.png"
        os.mkdir(os.path.join(self.temp_dir, dir_name))
        os.utime(os.path.join(self.temp_dir, dir_name), (self.old, self.old))

        outer = tempfile.mkdtemp(prefix="adaptive_cleanup_outer_")
        self.addCleanup(shutil.rmtree, outer, True)
        target = self._touch("secret.png", self.old, directory=outer)
        link_name = f"adaptive_compare_{self.RUN}_a_0002.png"
        link_path = os.path.join(self.temp_dir, link_name)
        try:
            os.symlink(target, link_path)
        except (OSError, NotImplementedError):
            self.skipTest("当前环境无法创建符号链接")

        removed = mp.cleanup_expired_sequences(self.temp_dir, now=self.NOW)
        self.assertEqual(removed, 0)
        self.assertEqual(self._names(), {dir_name, link_name})
        self.assertTrue(os.path.isfile(target))  # 链接目标未被删除

    def test_directory_boundary_rejects_missing_file_symlink_and_empty(self):
        outer = tempfile.mkdtemp(prefix="adaptive_cleanup_outer_")
        self.addCleanup(shutil.rmtree, outer, True)
        protected = self._touch(
            f"adaptive_compare_{self.RUN}_a_0001.png", self.old, directory=outer
        )
        # 不存在路径：不创建目录、不回退扫描上层。
        missing = os.path.join(outer, "missing_child")
        self.assertEqual(mp.cleanup_expired_sequences(missing, now=self.NOW), 0)
        self.assertFalse(os.path.exists(missing))
        self.assertTrue(os.path.isfile(protected))
        # 普通文件路径。
        self.assertEqual(mp.cleanup_expired_sequences(protected, now=self.NOW), 0)
        self.assertTrue(os.path.isfile(protected))
        # 符号链接目录：拒绝，且不跟随到目标目录。
        link_dir = os.path.join(self.temp_dir, "link_to_outer")
        try:
            os.symlink(outer, link_dir, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("当前环境无法创建目录符号链接")
        mp.reset_sequence_cleanup_throttle()
        self.assertEqual(mp.cleanup_expired_sequences(link_dir, now=self.NOW), 0)
        self.assertTrue(os.path.isfile(protected))
        # None / 空串。
        self.assertEqual(mp.cleanup_expired_sequences(None, now=self.NOW), 0)
        self.assertEqual(mp.cleanup_expired_sequences("", now=self.NOW), 0)

    def test_throttle_per_process_and_reset(self):
        self._touch(f"adaptive_compare_{self.RUN}_a_0001.png", self.old)
        self.assertEqual(mp.cleanup_expired_sequences(self.temp_dir, now=self.NOW), 1)
        self._touch(f"adaptive_compare_{self.RUN}_a_0002.png", self.old)
        # 节流窗口内不再扫描。
        self.assertEqual(mp.cleanup_expired_sequences(self.temp_dir, now=self.NOW + 10), 0)
        self.assertIn(
            f"adaptive_compare_{self.RUN}_a_0002.png", self._names()
        )
        # 超过间隔后重新扫描。
        later = self.NOW + mp.SEQUENCE_CLEANUP_INTERVAL_SECONDS + 1
        self.assertEqual(mp.cleanup_expired_sequences(self.temp_dir, now=later), 1)
        self._touch(f"adaptive_compare_{self.RUN}_a_0003.png", self.old)
        self.assertEqual(mp.cleanup_expired_sequences(self.temp_dir, now=later + 1), 0)
        # 重置后立即允许扫描。
        mp.reset_sequence_cleanup_throttle()
        self.assertEqual(mp.cleanup_expired_sequences(self.temp_dir, now=later + 2), 1)
        self.assertEqual(self._names(), set())

    def test_throttle_per_temp_dir_and_scandir_failure(self):
        other = tempfile.mkdtemp(prefix="atc_cleanup_other_")
        try:
            mp.reset_sequence_cleanup_throttle()
            self._touch(f"adaptive_compare_{self.RUN}_a_0001.png", self.old)
            self.assertEqual(mp.cleanup_expired_sequences(self.temp_dir, now=self.NOW), 1)
            other_file = os.path.join(other, f"adaptive_compare_{self.RUN}_b_0001.png")
            with open(other_file, "wb") as handle:
                handle.write(b"x")
            os.utime(other_file, (self.old, self.old))
            # 第一个目录已进入节流窗口，但另一目录按自身节流独立扫描。
            self.assertEqual(mp.cleanup_expired_sequences(other, now=self.NOW), 1)
            self.assertFalse(os.path.exists(other_file))
        finally:
            shutil.rmtree(other, ignore_errors=True)

    def test_delete_failure_logs_warning_and_continues(self):
        first = self._touch(f"adaptive_compare_{self.RUN}_a_0001.png", self.old)
        second = self._touch(f"adaptive_compare_{self.RUN}_a_0002.png", self.old)
        real_remove = os.remove

        def flaky_remove(path, *args, **kwargs):
            if os.path.basename(path) == os.path.basename(first):
                raise PermissionError("locked")
            return real_remove(path, *args, **kwargs)

        with unittest.mock.patch.object(mp.os, "remove", side_effect=flaky_remove), \
                self.assertLogs(mp.logger, level="WARNING") as logs:
            removed = mp.cleanup_expired_sequences(self.temp_dir, now=self.NOW)
        self.assertEqual(removed, 1)
        self.assertEqual(self._names(), {os.path.basename(first)})
        self.assertTrue(any("locked" in line or os.path.basename(first) in line for line in logs.output))

    def test_never_raises_on_internal_error(self):
        with unittest.mock.patch.object(
            mp.os, "scandir", side_effect=OSError("scan boom")
        ), self.assertLogs(mp.logger, level="WARNING"):
            self.assertEqual(
                mp.cleanup_expired_sequences(self.temp_dir, now=self.NOW), 0
            )
        # scandir 失败不得写入节流时间戳，下一次调用仍应正常扫描。
        self._touch(f"adaptive_compare_{self.RUN}_a_0001.png", self.old)
        self.assertEqual(
            mp.cleanup_expired_sequences(self.temp_dir, now=self.NOW + 1), 1
        )


@unittest.skipIf(np is None, "需要 numpy / Pillow（ComfyUI 自带依赖）")
class TestEnforceSequenceCapacity(unittest.TestCase):
    NOW = 1_800_000_000.0
    G1 = "aaaaaaaaaaa1"
    G2 = "bbbbbbbbbbb2"
    G3 = "ccccccccccc3"
    G4 = "ddddddddddd4"
    KEEP = "eeeeeeeeeee5"

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="adaptive_capacity_test_")
        mp.reset_sequence_cleanup_throttle()
        self._saved_env = {
            name: os.environ.pop(name, None)
            for name in (mp.SEQUENCE_MAX_BYTES_ENV, mp.SEQUENCE_MAX_GROUPS_ENV)
        }
        self.old = self.NOW - 3600
        self.recent = self.NOW - 10

    def tearDown(self):
        for name, value in self._saved_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _touch(self, name, size=10, mtime=None, directory=None):
        base = directory or self.temp_dir
        path = os.path.join(base, name)
        with open(path, "wb") as handle:
            handle.write(b"x" * size)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def _names(self, directory=None):
        return set(os.listdir(directory or self.temp_dir))

    def _seq_names(self, run_id, sides=("a",), frames=1):
        return [
            f"adaptive_compare_{run_id}_{side}_{frame:04d}.png"
            for side in sides
            for frame in range(1, frames + 1)
        ]

    def test_evicts_oldest_group_by_total_bytes_whole_group(self):
        g1_files = (
            self._seq_names(self.G1, sides=("a", "b"), frames=2)
            + [f"adaptive_compare_a_{self.G1}.mp4", f"adaptive_compare_b_02_{self.G1}.png"]
        )
        g2_files = self._seq_names(self.G2)
        g3_files = self._seq_names(self.G3)
        for name in g1_files:
            self._touch(name, size=100, mtime=self.old - 300)
        for name in g2_files:
            self._touch(name, size=100, mtime=self.old - 200)
        for name in g3_files:
            self._touch(name, size=100, mtime=self.old - 100)
        self._touch("notes.txt", size=999, mtime=self.old - 500)

        with self.assertLogs(mp.logger, level="INFO") as logs:
            stats = mp.enforce_sequence_capacity(
                self.temp_dir, now=self.NOW, max_total_bytes=600,
                max_run_groups=0, min_group_age_seconds=60,
            )
        self.assertEqual(stats["removed_groups"], 1)
        self.assertEqual(stats["removed_files"], len(g1_files))
        self.assertEqual(stats["freed_bytes"], 100 * len(g1_files))
        # G1 整组 6 个文件（两侧 4 帧 + 同 run MP4 + 遗留 PNG）一次删完。
        self.assertEqual(stats["remaining_bytes"], 200)
        self.assertEqual(stats["remaining_groups"], 2)
        self.assertEqual(self._names(), set(g2_files + g3_files + ["notes.txt"]))
        self.assertTrue(any("removed 1 groups" in line for line in logs.output))

        mp.reset_sequence_cleanup_throttle()
        stats2 = mp.enforce_sequence_capacity(
            self.temp_dir, now=self.NOW, max_total_bytes=600,
            max_run_groups=0, min_group_age_seconds=60,
        )
        self.assertEqual(stats2["removed_groups"], 0)
        self.assertEqual(stats2["remaining_bytes"], 200)
        self.assertEqual(stats2["remaining_groups"], 2)

    def test_evicts_by_group_count_keeping_newest(self):
        groups = (self.G1, self.G2, self.G3, self.G4)
        for index, run_id in enumerate(groups):
            self._touch(
                f"adaptive_compare_{run_id}_a_0001.png", size=50,
                mtime=self.old - 100 + index,
            )
        stats = mp.enforce_sequence_capacity(
            self.temp_dir, now=self.NOW, max_total_bytes=0,
            max_run_groups=2, min_group_age_seconds=60,
        )
        self.assertEqual(stats["removed_groups"], 2)
        self.assertEqual(stats["removed_files"], 2)
        self.assertEqual(stats["remaining_groups"], 2)
        self.assertEqual(stats["remaining_bytes"], 100)
        self.assertEqual(
            self._names(),
            {
                f"adaptive_compare_{self.G3}_a_0001.png",
                f"adaptive_compare_{self.G4}_a_0001.png",
            },
        )

    def test_group_count_one_keeps_newest_and_zero_disables(self):
        for index, run_id in enumerate((self.G1, self.G2, self.G3)):
            self._touch(
                f"adaptive_compare_{run_id}_a_0001.png", size=20,
                mtime=self.old - 100 + index,
            )
        stats = mp.enforce_sequence_capacity(
            self.temp_dir, now=self.NOW, max_total_bytes=0,
            max_run_groups=1, min_group_age_seconds=60,
        )
        self.assertEqual(stats["removed_groups"], 2)
        self.assertEqual(stats["remaining_groups"], 1)
        self.assertEqual(
            self._names(), {f"adaptive_compare_{self.G3}_a_0001.png"}
        )
        mp.reset_sequence_cleanup_throttle()
        stats_disabled = mp.enforce_sequence_capacity(
            self.temp_dir, now=self.NOW, max_total_bytes=0,
            max_run_groups=0, min_group_age_seconds=60,
        )
        self.assertEqual(
            stats_disabled,
            {
                "removed_groups": 0, "removed_files": 0, "freed_bytes": 0,
                "remaining_bytes": 0, "remaining_groups": 0,
            },
        )
        self.assertEqual(
            self._names(), {f"adaptive_compare_{self.G3}_a_0001.png"}
        )

    def test_keep_run_id_protects_group_and_removes_next_oldest(self):
        for index, run_id in enumerate((self.KEEP, self.G1, self.G2, self.G3)):
            self._touch(
                f"adaptive_compare_{run_id}_a_0001.png", size=10,
                mtime=self.old - 100 + index,
            )
        stats = mp.enforce_sequence_capacity(
            self.temp_dir, now=self.NOW, max_total_bytes=0,
            max_run_groups=2, min_group_age_seconds=60,
            keep_run_id=self.KEEP,
        )
        # 受保护的 KEEP 保留；按最旧优先依次删 G1、G2 直到满足组数上限 2。
        self.assertEqual(stats["removed_groups"], 2)
        self.assertEqual(stats["remaining_groups"], 2)
        self.assertEqual(
            self._names(),
            {
                f"adaptive_compare_{run_id}_a_0001.png"
                for run_id in (self.KEEP, self.G3)
            },
        )

    def test_min_group_age_protects_fresh_groups(self):
        # G1 比 G2 旧但最新 mtime 距 now 仅 10s（<60s）→ 受保护；删 G2。
        self._touch(
            f"adaptive_compare_{self.G1}_a_0001.png", size=10, mtime=self.old - 100
        )
        self._touch(
            f"adaptive_compare_{self.G1}_a_0002.png", size=10, mtime=self.recent
        )
        self._touch(
            f"adaptive_compare_{self.G2}_a_0001.png", size=10, mtime=self.old - 200
        )
        self._touch(
            f"adaptive_compare_{self.G3}_a_0001.png", size=10, mtime=self.old - 50
        )
        stats = mp.enforce_sequence_capacity(
            self.temp_dir, now=self.NOW, max_total_bytes=0,
            max_run_groups=2, min_group_age_seconds=60,
        )
        self.assertEqual(stats["removed_groups"], 1)
        self.assertEqual(stats["removed_files"], 1)
        self.assertEqual(stats["remaining_groups"], 2)
        self.assertNotIn(
            f"adaptive_compare_{self.G2}_a_0001.png", self._names()
        )
        self.assertIn(
            f"adaptive_compare_{self.G1}_a_0002.png", self._names()
        )

    def test_soft_cap_keeps_newest_group_and_warns(self):
        # 单组本身超限：最新组不删，只 warning。
        self._touch(
            f"adaptive_compare_{self.G1}_a_0001.png", size=1000,
            mtime=self.old - 10,
        )
        with self.assertLogs(mp.logger, level="WARNING") as logs:
            stats = mp.enforce_sequence_capacity(
                self.temp_dir, now=self.NOW, max_total_bytes=10,
                max_run_groups=0, min_group_age_seconds=60,
            )
        self.assertEqual(stats["removed_groups"], 0)
        self.assertEqual(stats["removed_files"], 0)
        self.assertEqual(stats["remaining_bytes"], 1000)
        self.assertEqual(stats["remaining_groups"], 1)
        self.assertEqual(
            self._names(), {f"adaptive_compare_{self.G1}_a_0001.png"}
        )
        self.assertTrue(any("still exceeded" in line for line in logs.output))

        # 删除全部可删旧组后仍超限：最新组保留并停机 warning。
        self._touch(
            f"adaptive_compare_{self.G2}_a_0001.png", size=100,
            mtime=self.old - 100,
        )
        self._touch(
            f"adaptive_compare_{self.G3}_a_0001.png", size=100,
            mtime=self.old - 50,
        )
        mp.reset_sequence_cleanup_throttle()
        with self.assertLogs(mp.logger, level="INFO") as logs2:
            stats2 = mp.enforce_sequence_capacity(
                self.temp_dir, now=self.NOW, max_total_bytes=50,
                max_run_groups=0, min_group_age_seconds=60,
            )
        self.assertEqual(stats2["removed_groups"], 2)
        self.assertEqual(stats2["remaining_groups"], 1)
        self.assertEqual(stats2["remaining_bytes"], 1000)
        self.assertEqual(
            self._names(), {f"adaptive_compare_{self.G1}_a_0001.png"}
        )
        self.assertTrue(any("still exceeded" in line for line in logs2.output))

    def test_non_candidates_dirs_and_symlinks_ignored(self):
        target_dir = os.path.join(self.temp_dir, f"adaptive_compare_{self.G1}_a_0001.png")
        os.mkdir(target_dir)
        os.utime(target_dir, (self.old, self.old))
        self._touch("adaptive_compare_notrun.png", size=999, mtime=self.old)
        self._touch(f"adaptive_compare_{self.G1}_c_0001.png", size=999, mtime=self.old)
        self._touch(f"adaptive_compare_{self.G1}_a_001.png", size=999, mtime=self.old)
        self._touch(f"x_adaptive_compare_{self.G1}_a_0001.png", size=999, mtime=self.old)
        self._touch(f"adaptive_compare_{self.G1}_b_0001.png", size=20, mtime=self.old - 5)
        self._touch(f"adaptive_compare_{self.G2}_a_0001.png", size=20, mtime=self.old - 4)

        outer = tempfile.mkdtemp(prefix="adaptive_capacity_outer_")
        self.addCleanup(shutil.rmtree, outer, True)
        secret = self._touch("secret.bin", size=777, mtime=self.old, directory=outer)
        link_name = f"adaptive_compare_{self.G3}_a_0001.png"
        link_path = os.path.join(self.temp_dir, link_name)
        try:
            os.symlink(secret, link_path)
        except (OSError, NotImplementedError):
            link_path = None

        stats = mp.enforce_sequence_capacity(
            self.temp_dir, now=self.NOW, max_total_bytes=0,
            max_run_groups=1, min_group_age_seconds=60,
        )
        self.assertEqual(stats["removed_groups"], 1)
        self.assertEqual(stats["removed_files"], 1)
        self.assertEqual(stats["remaining_groups"], 1)
        self.assertEqual(stats["remaining_bytes"], 20)
        self.assertTrue(os.path.isdir(target_dir))
        self.assertTrue(os.path.isfile(secret))
        for name in (
            "adaptive_compare_notrun.png",
            f"adaptive_compare_{self.G1}_c_0001.png",
            f"adaptive_compare_{self.G1}_a_001.png",
            f"x_adaptive_compare_{self.G1}_a_0001.png",
        ):
            self.assertIn(name, self._names())
        self.assertNotIn(f"adaptive_compare_{self.G1}_b_0001.png", self._names())
        self.assertIn(f"adaptive_compare_{self.G2}_a_0001.png", self._names())
        if link_path is not None:
            self.assertTrue(os.path.lexists(link_path))

    def test_delete_failure_warns_and_continues(self):
        g1_a = f"adaptive_compare_{self.G1}_a_0001.png"
        g1_b = f"adaptive_compare_{self.G1}_b_0001.png"
        g2 = f"adaptive_compare_{self.G2}_a_0001.png"
        g3 = f"adaptive_compare_{self.G3}_a_0001.png"
        first_path = self._touch(g1_a, size=30, mtime=self.old - 300)
        self._touch(g1_b, size=30, mtime=self.old - 300)
        self._touch(g2, size=30, mtime=self.old - 200)
        self._touch(g3, size=30, mtime=self.old - 100)
        real_remove = os.remove

        def flaky_remove(path, *args, **kwargs):
            if os.path.basename(path) == g1_a:
                raise PermissionError("locked")
            return real_remove(path, *args, **kwargs)

        with unittest.mock.patch.object(mp.os, "remove", side_effect=flaky_remove), \
                self.assertLogs(mp.logger, level="INFO") as logs:
            stats = mp.enforce_sequence_capacity(
                self.temp_dir, now=self.NOW, max_total_bytes=0,
                max_run_groups=1, min_group_age_seconds=60,
            )
        # G1 部分失败：删掉 g1_b；G2 整组删除；G3 最新保留。
        self.assertEqual(stats["removed_files"], 2)
        self.assertEqual(stats["removed_groups"], 2)
        self.assertEqual(stats["freed_bytes"], 60)
        self.assertEqual(stats["remaining_bytes"], 60)
        self.assertEqual(stats["remaining_groups"], 2)
        self.assertEqual(self._names(), {g1_a, g3})
        self.assertTrue(os.path.isfile(first_path))
        self.assertTrue(any("locked" in line for line in logs.output))
        self.assertTrue(any("still exceeded" in line for line in logs.output))

    def test_throttle_window_reset_and_scandir_failure(self):
        g1 = f"adaptive_compare_{self.G1}_a_0001.png"
        g2 = f"adaptive_compare_{self.G2}_a_0001.png"
        self._touch(g1, size=10, mtime=self.old - 200)
        self._touch(g2, size=10, mtime=self.old - 100)
        stats = mp.enforce_sequence_capacity(
            self.temp_dir, now=self.NOW, max_total_bytes=0,
            max_run_groups=1, min_group_age_seconds=60,
        )
        self.assertEqual(stats["removed_groups"], 1)
        self.assertEqual(self._names(), {g2})

        # 节流窗口内新增旧文件也不扫描（返回全 0 统计，不删除）。
        g3 = f"adaptive_compare_{self.G3}_a_0001.png"
        self._touch(g3, size=10, mtime=self.old - 50)
        throttled = mp.enforce_sequence_capacity(
            self.temp_dir, now=self.NOW + 10, max_total_bytes=0,
            max_run_groups=1, min_group_age_seconds=60,
        )
        self.assertEqual(
            throttled,
            {
                "removed_groups": 0, "removed_files": 0, "freed_bytes": 0,
                "remaining_bytes": 0, "remaining_groups": 0,
            },
        )
        self.assertEqual(self._names(), {g2, g3})
        # TTL 清理节流与容量节流相互独立：同目录同 now 仍可执行 TTL 清理。
        expired = f"adaptive_compare_{self.G4}_b_0001.png"
        self._touch(
            expired, size=5,
            mtime=self.NOW - mp.SEQUENCE_TTL_SECONDS - 100,
        )
        self.assertEqual(
            mp.cleanup_expired_sequences(self.temp_dir, now=self.NOW + 10), 1
        )
        self.assertNotIn(expired, self._names())

        later = self.NOW + mp.SEQUENCE_CAPACITY_INTERVAL_SECONDS + 1
        stats2 = mp.enforce_sequence_capacity(
            self.temp_dir, now=later, max_total_bytes=0,
            max_run_groups=1, min_group_age_seconds=60,
        )
        self.assertEqual(stats2["removed_groups"], 1)
        self.assertEqual(self._names(), {g3})

        # 重置后立即允许扫描；scandir 失败不写节流时间，后续调用仍能扫描。
        g4 = f"adaptive_compare_{self.KEEP}_a_0001.png"
        self._touch(g4, size=10, mtime=self.old - 900)
        mp.reset_sequence_cleanup_throttle()
        with unittest.mock.patch.object(
            mp.os, "scandir", side_effect=OSError("scan boom")
        ), self.assertLogs(mp.logger, level="WARNING"):
            failed = mp.enforce_sequence_capacity(
                self.temp_dir, now=later + 1, max_total_bytes=0,
                max_run_groups=1, min_group_age_seconds=60,
            )
        self.assertEqual(failed["removed_files"], 0)
        self.assertEqual(self._names(), {g3, g4})
        stats3 = mp.enforce_sequence_capacity(
            self.temp_dir, now=later + 2, max_total_bytes=0,
            max_run_groups=1, min_group_age_seconds=60,
        )
        self.assertEqual(stats3["removed_groups"], 1)
        self.assertEqual(self._names(), {g3})

    def test_env_override_and_invalid_fallback(self):
        g1 = f"adaptive_compare_{self.G1}_a_0001.png"
        g2 = f"adaptive_compare_{self.G2}_a_0001.png"
        self._touch(g1, size=10, mtime=self.old - 200)
        self._touch(g2, size=10, mtime=self.old - 100)
        os.environ[mp.SEQUENCE_MAX_GROUPS_ENV] = "1"
        os.environ[mp.SEQUENCE_MAX_BYTES_ENV] = "0"
        stats = mp.enforce_sequence_capacity(
            self.temp_dir, now=self.NOW, min_group_age_seconds=60,
        )
        self.assertEqual(stats["removed_groups"], 1)
        self.assertEqual(self._names(), {g2})

        # 显式参数优先于环境变量。
        mp.reset_sequence_cleanup_throttle()
        os.environ[mp.SEQUENCE_MAX_GROUPS_ENV] = "5"
        stats2 = mp.enforce_sequence_capacity(
            self.temp_dir, now=self.NOW + 1, max_total_bytes=0,
            max_run_groups=1, min_group_age_seconds=60,
        )
        self.assertEqual(stats2["removed_files"], 0)
        self.assertEqual(self._names(), {g2})

        # 非法值 warning 一次并回落常量。
        g3 = f"adaptive_compare_{self.G3}_a_0001.png"
        self._touch(g3, size=10, mtime=self.old - 300)
        mp.reset_sequence_cleanup_throttle()
        os.environ[mp.SEQUENCE_MAX_GROUPS_ENV] = "not-a-number"
        os.environ[mp.SEQUENCE_MAX_BYTES_ENV] = "-5"
        with unittest.mock.patch.object(mp, "SEQUENCE_MAX_RUN_GROUPS", 1), \
                unittest.mock.patch.object(mp, "SEQUENCE_MAX_TOTAL_BYTES", 0), \
                self.assertLogs(mp.logger, level="WARNING") as logs:
            stats3 = mp.enforce_sequence_capacity(
                self.temp_dir, now=self.NOW + 2, min_group_age_seconds=60,
            )
        self.assertEqual(stats3["removed_groups"], 1)
        self.assertEqual(self._names(), {g2})
        self.assertEqual(
            sum("is invalid" in line for line in logs.output), 2
        )
        # 同一非法值再次调用不重复 warning。
        mp.reset_sequence_cleanup_throttle()
        self._touch(g3, size=10, mtime=self.old - 300)
        with unittest.mock.patch.object(mp, "SEQUENCE_MAX_RUN_GROUPS", 1), \
                unittest.mock.patch.object(mp, "SEQUENCE_MAX_TOTAL_BYTES", 0):
            stats4 = mp.enforce_sequence_capacity(
                self.temp_dir, now=self.NOW + 3, min_group_age_seconds=60,
            )
        self.assertEqual(stats4["removed_groups"], 1)

    def test_guard_paths_never_raise(self):
        g1 = self._touch(
            f"adaptive_compare_{self.G1}_a_0001.png", size=10, mtime=self.old
        )
        zero = {
            "removed_groups": 0, "removed_files": 0, "freed_bytes": 0,
            "remaining_bytes": 0, "remaining_groups": 0,
        }
        self.assertEqual(mp.enforce_sequence_capacity(None, now=self.NOW), zero)
        self.assertEqual(mp.enforce_sequence_capacity("", now=self.NOW), zero)
        missing = os.path.join(self.temp_dir, "missing_child")
        self.assertEqual(mp.enforce_sequence_capacity(missing, now=self.NOW), zero)
        self.assertFalse(os.path.exists(missing))
        self.assertEqual(mp.enforce_sequence_capacity(g1, now=self.NOW), zero)
        self.assertEqual(
            mp.enforce_sequence_capacity(self.temp_dir, now="bad"), zero
        )
        outer = tempfile.mkdtemp(prefix="adaptive_capacity_outer_")
        self.addCleanup(shutil.rmtree, outer, True)
        link_dir = os.path.join(self.temp_dir, "link_to_outer")
        try:
            os.symlink(outer, link_dir, target_is_directory=True)
        except (OSError, NotImplementedError):
            link_dir = None  # 无符号链接权限的平台跳过该断言，其余守护路径仍要覆盖
        if link_dir is not None:
            self.assertEqual(
                mp.enforce_sequence_capacity(link_dir, now=self.NOW), zero
            )
        self.assertTrue(os.path.isfile(g1))
        # 内部异常不抛出且不污染节流。注入点选模块内辅助函数：不能替换
        # os.path.normcase —— logging.findCaller() 内部也调用它，异常处理里的
        # logger.warning 会再次抛错逸出（Linux / 有符号链接权限的环境会暴露）。
        mp.reset_sequence_cleanup_throttle()
        g2 = self._touch(
            f"adaptive_compare_{self.G2}_a_0001.png", size=10,
            mtime=self.old + 100,
        )
        with unittest.mock.patch.object(
            mp, "_capacity_limit", side_effect=RuntimeError("boom")
        ), self.assertLogs(mp.logger, level="WARNING") as logs:
            self.assertEqual(
                mp.enforce_sequence_capacity(
                    self.temp_dir, now=self.NOW, max_total_bytes=0,
                    max_run_groups=1, min_group_age_seconds=60,
                ),
                zero,
            )
        self.assertTrue(
            any("capacity cleanup failed" in line for line in logs.output)
        )
        # 节流未被污染：同一 now 立即再次调用仍会扫描并淘汰较旧组 G1，保留最新的 G2。
        recovered = mp.enforce_sequence_capacity(
            self.temp_dir, now=self.NOW, max_total_bytes=0,
            max_run_groups=1, min_group_age_seconds=60,
        )
        self.assertEqual(recovered["removed_groups"], 1)
        self.assertEqual(recovered["remaining_groups"], 1)
        remaining = self._names()
        self.assertNotIn(os.path.basename(g1), remaining)
        self.assertIn(os.path.basename(g2), remaining)

    def test_png_writers_use_compress_level_constant(self):
        calls = []

        class _CaptureImage:
            def save(self, path, format=None, compress_level=None):
                calls.append((format, compress_level))
                with open(path, "wb") as handle:
                    handle.write(b"fake-png")

        array = np.zeros((4, 6, 3), dtype=np.uint8)
        with unittest.mock.patch.object(mp, "SEQUENCE_PNG_COMPRESS_LEVEL", 3), \
                unittest.mock.patch.object(
                    mp.Image, "fromarray", return_value=_CaptureImage()
                ):
            ref = mp._save_sequence_frame(
                array, os.path.join(self.temp_dir, "frame.png"), "frame.png", 1
            )
            legacy = mp._save_png(array, self.temp_dir, "a", "tok")
        self.assertEqual(calls, [("PNG", 3), ("PNG", 3)])
        self.assertEqual(ref["filename"], "frame.png")
        self.assertEqual((ref["width"], ref["height"], ref["index"]), (6, 4, 1))
        self.assertEqual(legacy["filename"], "adaptive_compare_a_tok.png")
        self.assertEqual(mp.SEQUENCE_PNG_COMPRESS_LEVEL, 4)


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

        created = []

        def container_wrapper(real):
            def on_close(stats):
                raise RuntimeError("close boom")

            wrapper = _RecordingContainer(real, on_close=on_close)
            created.append(wrapper)
            return wrapper

        with _patch_av_open(container_wrapper):
            with self.assertRaises(mp.EncodeError) as ctx:
                mp.encode_rgb24_sequence(iter(self._frames(2)), output, 12, 6, 4)
        # P3-14：close 前已摘除句柄，失败清理路径不得对同一容器重复 close。
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].stats["close_calls"], 1)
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


class TestTempDirBoundary(unittest.TestCase):
    """2.9.2 R1-1：_validate_temp_dir 统一入口与回滚目录符号链接边界。"""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="atc_tempdir_guard_")
        mp.reset_sequence_cleanup_throttle()
        self.other_files = []

    def tearDown(self):
        mp.reset_sequence_cleanup_throttle()
        shutil.rmtree(self.temp_dir, ignore_errors=True)
        for path in self.other_files:
            shutil.rmtree(path, ignore_errors=True)

    def _touch(self, path, content=b"x"):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(content)
        return path

    def test_validate_temp_dir_semantics(self):
        sub = os.path.join(self.temp_dir, "sub")
        os.mkdir(sub)
        expected = os.path.abspath(self.temp_dir)
        # str 与 PathLike 均可，返回 abspath 规范化路径。
        self.assertEqual(mp._validate_temp_dir(self.temp_dir), expected)
        self.assertEqual(mp._validate_temp_dir(pathlib.Path(self.temp_dir)), expected)
        self.assertEqual(
            mp._validate_temp_dir(os.path.join(sub, "..")), expected
        )
        # 各类失败返回 None 且不抛出。
        regular_file = self._touch(os.path.join(self.temp_dir, "file.txt"))
        missing = os.path.join(self.temp_dir, "missing")
        for bad in (
            None,
            "",
            b"/tmp",
            missing,
            regular_file,
            obj_bad_path_like := __import__("pathlib").PurePath("x"),
        ):
            with self.subTest(bad=repr(bad)):
                if bad == obj_bad_path_like:
                    # 相对路径不存在也返回 None（不创建、不回退）。
                    self.assertIsNone(mp._validate_temp_dir(bad))
                else:
                    self.assertIsNone(mp._validate_temp_dir(bad))
        with unittest.mock.patch.object(
            mp.os, "lstat", side_effect=PermissionError("denied")
        ):
            self.assertIsNone(mp._validate_temp_dir(self.temp_dir))

    def test_cleanup_group_rejects_symlink_temp_dir(self):
        outer = tempfile.mkdtemp(prefix="atc_rollback_outer_")
        self.other_files.append(outer)
        target = self._touch(
            os.path.join(outer, "adaptive_compare_abcdef012345_a_0001.png"),
            b"secret",
        )
        link_dir = os.path.join(self.temp_dir, "link_to_outer")
        try:
            os.symlink(outer, link_dir, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("当前环境无法创建目录符号链接")
        with self.assertLogs(mp.logger, level="WARNING") as logs:
            mp._cleanup_sequence_group(link_dir, "abcdef012345", "a")
        self.assertTrue(os.path.isfile(target))
        self.assertTrue(any("rejected" in line for line in logs.output))

    def test_cleanup_group_invalid_paths_warn_and_keep_files(self):
        run_id = "abcdef012345"
        target = self._touch(
            os.path.join(self.temp_dir, f"adaptive_compare_{run_id}_a_0001.png")
        )
        regular_file = self._touch(os.path.join(self.temp_dir, "plain.bin"))
        for bad in (None, "", os.path.join(self.temp_dir, "missing"), regular_file):
            with self.subTest(bad=repr(bad)):
                with self.assertLogs(mp.logger, level="WARNING") as logs:
                    mp._cleanup_sequence_group(bad, run_id, "a")
                self.assertTrue(any("rejected" in line for line in logs.output))
        self.assertTrue(os.path.isfile(target))


class TestSequenceProtection(unittest.TestCase):
    """2.9.2 R1-2：active / recent 保护、TTL 不看 recent、精确 keep 与共享组。"""

    NOW = 1_800_000_000.0
    G1 = "aaaaaaaaaaa1"
    G2 = "aaaaaaaaaaa2"
    G3 = "ccccccccccc3"
    G4 = "ddddddddddd4"
    G5 = "eeeeeeeeeee5"

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="atc_protection_test_")
        mp.reset_sequence_cleanup_throttle()
        self.old = self.NOW - 3600

    def tearDown(self):
        mp.reset_sequence_cleanup_throttle()
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _touch(self, name, mtime, size=10):
        path = os.path.join(self.temp_dir, name)
        with open(path, "wb") as handle:
            handle.write(b"x" * size)
        os.utime(path, (mtime, mtime))
        return path

    def _names(self):
        return set(os.listdir(self.temp_dir))

    def _capacity(self, now=None, max_groups=1, **kwargs):
        return mp.enforce_sequence_capacity(
            self.temp_dir,
            now=self.NOW if now is None else now,
            max_total_bytes=0,
            max_run_groups=max_groups,
            min_group_age_seconds=0,
            **kwargs,
        )

    def test_active_protects_from_ttl_and_capacity_until_exit(self):
        a = f"adaptive_compare_{self.G1}_a_0001.png"
        b = f"adaptive_compare_{self.G2}_a_0001.png"
        self._touch(a, self.NOW - mp.SEQUENCE_TTL_SECONDS - 100)
        self._touch(b, self.NOW - mp.SEQUENCE_TTL_SECONDS - 50)
        with mp.protect_sequence_run(self.G1):
            # TTL 跳过 active run，只删另一过期组。
            self.assertEqual(mp.cleanup_expired_sequences(self.temp_dir, now=self.NOW), 1)
            self.assertEqual(self._names(), {a})
        mp.reset_sequence_cleanup_throttle()
        self.assertEqual(mp.cleanup_expired_sequences(self.temp_dir, now=self.NOW), 1)
        self.assertEqual(self._names(), set())

        # 容量治理：active 组跳过，其他旧组照常淘汰。
        self._touch(a, self.old - 300)
        self._touch(b, self.old - 200)
        c = f"adaptive_compare_{self.G3}_a_0001.png"
        self._touch(c, self.old - 100)  # 最新组
        with mp.protect_sequence_run(self.G1):
            stats = self._capacity()
            self.assertEqual(stats["removed_groups"], 1)
            self.assertEqual(self._names(), {a, c})
        mp.reset_sequence_cleanup_throttle()
        stats2 = self._capacity()
        self.assertEqual(stats2["removed_groups"], 1)
        self.assertEqual(self._names(), {c})

    def test_nested_count_and_exception_path_release(self):
        a = f"adaptive_compare_{self.G1}_a_0001.png"
        b = f"adaptive_compare_{self.G2}_a_0001.png"
        c = f"adaptive_compare_{self.G3}_a_0001.png"
        self._touch(a, self.old - 300)
        self._touch(b, self.old - 200)
        self._touch(c, self.old - 100)
        with self.assertRaises(RuntimeError):
            with mp.protect_sequence_run(self.G1):
                with mp.protect_sequence_run(self.G1):
                    pass
                # 内层退出后仍在保护中：不删除 G1，删除 G2。
                stats = self._capacity()
                self.assertEqual(stats["removed_groups"], 1)
                self.assertEqual(self._names(), {a, c})
                raise RuntimeError("boom")
        # 异常路径也释放计数。
        mp.reset_sequence_cleanup_throttle()
        stats2 = self._capacity()
        self.assertEqual(stats2["removed_groups"], 1)
        self.assertEqual(self._names(), {c})

    def test_invalid_group_ids_are_transparent(self):
        for bad in (None, "", "123", "ABCDEF012345", 123, "g" * 12):
            with self.subTest(bad=repr(bad)):
                with mp.protect_sequence_run(bad):
                    active, recent = mp._sequence_protection_snapshot(
                        self.NOW, include_recent=True
                    )
                    self.assertEqual(active, frozenset())
                    self.assertEqual(recent, frozenset())
                mp.note_issued_sequence_group(bad, now=self.NOW)
                _, recent2 = mp._sequence_protection_snapshot(
                    self.NOW, include_recent=True
                )
                self.assertEqual(recent2, frozenset())

    def test_recent_keeps_four_moves_to_end_and_evicts_oldest(self):
        names = {}
        for index, run_id in enumerate(
            (self.G1, self.G2, self.G3, self.G4, self.G5)
        ):
            name = f"adaptive_compare_{run_id}_a_0001.png"
            names[run_id] = name
            self._touch(name, self.old - 500 + index * 10)
        # 依次登记 G1..G4，再刷新 G1（应移到队尾），再登记 G5 淘汰 G2。
        for run_id in (self.G1, self.G2, self.G3, self.G4):
            mp.note_issued_sequence_group(run_id, now=self.NOW - 20)
        mp.note_issued_sequence_group(self.G1, now=self.NOW - 10)
        mp.note_issued_sequence_group(self.G5, now=self.NOW - 10)
        stats = self._capacity()
        self.assertEqual(stats["removed_groups"], 1)
        self.assertNotIn(names[self.G2], self._names())
        for run_id in (self.G1, self.G3, self.G4, self.G5):
            self.assertIn(names[run_id], self._names())

    def test_ttl_ignores_recent_identity(self):
        run_id = self.G1
        name = f"adaptive_compare_{run_id}_a_0001.png"
        self._touch(name, self.NOW - mp.SEQUENCE_TTL_SECONDS - 100)
        mp.note_issued_sequence_group(run_id, now=self.NOW - 10)
        _, recent = mp._sequence_protection_snapshot(self.NOW, include_recent=True)
        self.assertIn(run_id, recent)
        self.assertEqual(mp.cleanup_expired_sequences(self.temp_dir, now=self.NOW), 1)
        self.assertFalse(os.path.exists(os.path.join(self.temp_dir, name)))

    def test_recent_window_boundary_and_clock_rollback(self):
        b = f"adaptive_compare_{self.G2}_a_0001.png"
        c = f"adaptive_compare_{self.G3}_a_0001.png"
        self._touch(b, self.old - 200)
        self._touch(c, self.old - 100)
        # 边界：age == 600 仍在保护窗口内。
        mp.note_issued_sequence_group(self.G2, now=self.NOW - 600)
        self.assertEqual(self._capacity()["removed_groups"], 0)
        self.assertEqual(self._names(), {b, c})
        # 超过窗口 1 秒后不再保护，并清理过期登记（先重置节流以立即扫描）。
        mp.reset_sequence_cleanup_throttle()
        stats = self._capacity(now=self.NOW + 1)
        self.assertEqual(stats["removed_groups"], 1)
        self.assertEqual(self._names(), {c})

        # 时钟回拨（发出时间晚于当前 now）视为不受保护。
        os.remove(os.path.join(self.temp_dir, c))
        d = f"adaptive_compare_{self.G4}_a_0001.png"
        e = f"adaptive_compare_{self.G5}_a_0001.png"
        self._touch(d, self.old - 200)
        self._touch(e, self.old - 100)
        mp.note_issued_sequence_group(self.G4, now=self.NOW + 50)
        mp.reset_sequence_cleanup_throttle()
        stats2 = self._capacity()
        self.assertEqual(stats2["removed_groups"], 1)
        self.assertNotIn(d, self._names())
        self.assertIn(e, self._names())

    def test_reset_clears_recent_registrations(self):
        b = f"adaptive_compare_{self.G2}_a_0001.png"
        c = f"adaptive_compare_{self.G3}_a_0001.png"
        self._touch(b, self.old - 200)
        self._touch(c, self.old - 100)
        mp.note_issued_sequence_group(self.G2, now=self.NOW - 10)
        self.assertEqual(self._capacity()["removed_groups"], 0)
        mp.reset_sequence_cleanup_throttle()
        stats = self._capacity()
        self.assertEqual(stats["removed_groups"], 1)
        self.assertNotIn(b, self._names())

    def test_keep_run_id_matches_exact_group_not_prefix(self):
        keep = self.G1
        other = self.G2  # 与 keep 前 11 位相同，仅末位不同
        newest = self.G3
        self._touch(f"adaptive_compare_{keep}_a_0001.png", self.old - 300)
        self._touch(f"adaptive_compare_{other}_a_0001.png", self.old - 200)
        self._touch(f"adaptive_compare_{newest}_a_0001.png", self.old - 100)
        stats = self._capacity(keep_run_id=keep)
        self.assertEqual(stats["removed_groups"], 1)
        self.assertEqual(
            self._names(),
            {
                f"adaptive_compare_{keep}_a_0001.png",
                f"adaptive_compare_{newest}_a_0001.png",
            },
        )

    def test_video_shared_group_counts_once_and_keep_protects_both_sides(self):
        run_id = self.G1
        shared = [
            f"adaptive_compare_a_{run_id}.mp4",
            f"adaptive_compare_b_{run_id}.mp4",
            f"adaptive_compare_a_01_{run_id}.png",
            f"adaptive_compare_b_01_{run_id}.png",
        ]
        for name in shared:
            self._touch(name, self.old - 300)
        self._touch(f"adaptive_compare_{self.G2}_a_0001.png", self.old - 100)
        kept = self._capacity(keep_run_id=run_id)
        self.assertEqual(kept["removed_groups"], 0)
        self.assertEqual(kept["remaining_groups"], 2)
        self.assertTrue(set(shared).issubset(self._names()))
        mp.reset_sequence_cleanup_throttle()
        removed = self._capacity()
        self.assertEqual(removed["removed_groups"], 1)
        self.assertEqual(removed["removed_files"], 4)
        self.assertEqual(
            self._names(), {f"adaptive_compare_{self.G2}_a_0001.png"}
        )

    def test_multithread_capacity_respects_active_protection(self):
        a = f"adaptive_compare_{self.G1}_a_0001.png"
        b = f"adaptive_compare_{self.G2}_a_0001.png"
        self._touch(a, self.old - 200)
        self._touch(b, self.old - 100)
        entered = threading.Event()
        release = threading.Event()
        errors = []

        def holder():
            try:
                with mp.protect_sequence_run(self.G1):
                    entered.set()
                    release.wait(5.0)
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        thread = threading.Thread(target=holder, daemon=True)
        thread.start()
        try:
            self.assertTrue(entered.wait(5.0))
            stats = self._capacity()
            self.assertEqual(stats["removed_groups"], 0)
            self.assertEqual(self._names(), {a, b})
        finally:
            release.set()
            thread.join(5.0)
        self.assertEqual(errors, [])
        mp.reset_sequence_cleanup_throttle()
        stats2 = self._capacity()
        self.assertEqual(stats2["removed_groups"], 1)
        self.assertEqual(self._names(), {b})


class TestFrameConversionHardening(unittest.TestCase):
    """2.9.2 R1-4：Tensor 转换异常归入 PreviewFrameError；零尺寸帧在 shape 阶段拒绝。"""

    class _StageFailTensor:
        shape = (4, 4, 3)

        def __init__(self, stage):
            self.stage = stage

        def detach(self):
            if self.stage == "detach":
                raise RuntimeError("detach boom")
            return self

        def cpu(self):
            if self.stage == "cpu":
                raise RuntimeError("cpu boom")
            return self

        def float(self):
            if self.stage == "float":
                raise RuntimeError("float boom")
            return self

        def numpy(self):
            if self.stage == "numpy":
                raise RuntimeError("numpy boom")
            return np.zeros((4, 4, 3), dtype=np.float32)

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="atc_frame_hardening_")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_frame_to_uint8_wraps_all_tensor_conversion_stages(self):
        for stage in ("detach", "cpu", "float", "numpy"):
            with self.subTest(stage=stage):
                with self.assertRaisesRegex(mp.PreviewFrameError, "无法读取帧数据"):
                    mp.frame_to_uint8(self._StageFailTensor(stage))

    def test_build_image_sequence_maps_pseudo_tensor_to_frame_invalid(self):
        fake = self._StageFailTensor("cpu")
        payload = mp.build_image_sequence(
            [fake], "a", 24, temp_dir=self.temp_dir, run_id="abcdef012345"
        )
        self.assertEqual(payload["kind"], "error")
        self.assertEqual(payload["code"], "preview_frame_invalid")
        self.assertIn("无法读取帧数据", payload["message"])
        self.assertEqual(os.listdir(self.temp_dir), [])

    def test_inspect_container_rejects_zero_sizes_and_keeps_empty_batch(self):
        for shape in ((1, 0, 8, 3), (1, 8, 0, 3), (0, 8, 3), (8, 0, 3)):
            with self.subTest(shape=shape):
                with self.assertRaisesRegex(mp.PreviewFrameError, "尺寸必须为正"):
                    mp._inspect_container(np.zeros(shape, dtype=np.float32))
        image, count, ndim, width, height = mp._inspect_container(
            np.zeros((0, 8, 8, 3), dtype=np.float32)
        )
        self.assertEqual((count, ndim, width, height), (0, 4, 8, 8))

    def test_build_image_sequence_zero_size_frame_maps_frame_invalid(self):
        payload = mp.build_image_sequence(
            [np.zeros((1, 0, 8, 3), dtype=np.float32)],
            "a",
            24,
            temp_dir=self.temp_dir,
            run_id="abcdef012345",
        )
        self.assertEqual(payload["code"], "preview_frame_invalid")
        self.assertIn("尺寸必须为正", payload["message"])
        self.assertEqual(os.listdir(self.temp_dir), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
