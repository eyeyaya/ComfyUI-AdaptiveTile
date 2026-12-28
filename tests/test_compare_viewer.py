"""compare_viewer.py 的回归测试（payload v2：PNG 单帧 / MP4 序列 / 降级）。

优先使用真实 numpy / Pillow / PyAV 验证；缺少 PyAV / libx264 时相关视频用例跳过。
运行：python tests/test_compare_viewer.py
"""
import importlib.util
import math
import os
import re
import shutil
import sys
import tempfile
import types
import unittest
import unittest.mock
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


_MISSING = object()


def _load_module():
    temp_dir = tempfile.mkdtemp(prefix="adaptive_compare_test_")
    folder_stub = types.ModuleType("folder_paths")
    folder_stub.get_temp_directory = lambda: temp_dir
    previous = sys.modules.get("folder_paths", _MISSING)
    previous_media = sys.modules.get("media_preview", _MISSING)
    sys.modules["folder_paths"] = folder_stub
    sys.modules.pop("media_preview", None)
    try:
        path = os.path.join(ROOT, "compare_viewer.py")
        spec = importlib.util.spec_from_file_location("compare_viewer_under_test", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        if previous is _MISSING:
            sys.modules.pop("folder_paths", None)
        else:
            sys.modules["folder_paths"] = previous
        if previous_media is _MISSING:
            sys.modules.pop("media_preview", None)
        else:
            sys.modules["media_preview"] = previous_media
    return module, temp_dir


try:
    cv, TEMP_DIR = _load_module()
except ModuleNotFoundError:
    cv, TEMP_DIR = None, None

if TEMP_DIR:
    import atexit
    atexit.register(lambda: shutil.rmtree(TEMP_DIR, ignore_errors=True))

try:
    import numpy as np
    from PIL import Image
except ModuleNotFoundError:
    np = None
    Image = None

if cv is not None and np is not None:
    ENCODER_OK, ENCODER_REASON = cv.media_preview.probe_encoder()
else:
    ENCODER_OK, ENCODER_REASON = False, "需要 numpy / Pillow"


def _decode_mp4(path):
    import av

    with av.open(path) as container:
        stream = container.streams.video[0]
        frames = [f.to_ndarray(format="rgb24") for f in container.decode(stream)]
        return stream, frames


@unittest.skipIf(cv is None, "需要 numpy / Pillow（ComfyUI 自带依赖）")
class TestCompareViewer(unittest.TestCase):

    def setUp(self):
        self.node = cv.AdaptiveTileCompare()

    def _payload(self, result):
        return result["ui"][cv.UI_KEY][0]

    def test_node_definition_and_passthrough_outputs(self):
        cls = cv.AdaptiveTileCompare
        self.assertEqual(cls.RETURN_TYPES, ("IMAGE", "IMAGE"))
        self.assertEqual(cls.RETURN_NAMES, ("image_a", "image_b"))
        self.assertTrue(cls.OUTPUT_NODE)
        self.assertTrue(cls.INPUT_IS_LIST)
        self.assertEqual(tuple(cls.OUTPUT_IS_LIST), (True, True))
        self.assertEqual(cls.FUNCTION, "compare")
        inputs = cls.INPUT_TYPES()
        self.assertEqual(inputs["required"], {})
        self.assertEqual(inputs["optional"]["image_a"][0], "IMAGE")
        self.assertEqual(inputs["optional"]["image_b"][0], "IMAGE")
        self.assertEqual(set(inputs["optional"]), {"image_a", "image_b", "fps", "preview_start"})
        fps_type, fps_options = inputs["optional"]["fps"]
        self.assertEqual(fps_type, "INT")
        self.assertEqual(fps_options["default"], 24)
        self.assertEqual((fps_options["min"], fps_options["max"]), (1, 60))
        start_type, start_options = inputs["optional"]["preview_start"]
        self.assertEqual(start_type, "INT")
        self.assertEqual(start_options["default"], 1)
        self.assertEqual((start_options["min"], start_options["max"]), (1, 1000000))
        self.assertEqual(start_options["step"], 1)
        # hidden 仅用于读取节点 ID 上报编码进度文本，不影响可选输入集合。
        self.assertEqual(inputs["hidden"], {"unique_id": "UNIQUE_ID"})

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_progress_reporter_formats_side_text_and_handles_missing_server(self):
        self.assertIsNone(cv._build_progress_reporter(None))
        messages = []

        class FakeServer:
            def send_progress_text(self, text, node_id):
                messages.append((text, node_id))

        fake = types.ModuleType("server")
        fake.PromptServer = types.SimpleNamespace(instance=FakeServer())
        with unittest.mock.patch.dict(sys.modules, {"server": fake}):
            reporter = cv._build_progress_reporter(["node_7"])
            self.assertTrue(callable(reporter))
            with unittest.mock.patch.object(cv, "PROGRESS_UPDATE_INTERVAL_SECONDS", 0):
                reporter("a", 1, 3)
                reporter("a", 2, 3)
                reporter("a", 3, 3)
                reporter("b", 1, 2)
        self.assertEqual(messages, [
            ("编码 A 侧：1/3 帧", "node_7"),
            ("编码 A 侧：2/3 帧", "node_7"),
            ("编码 A 侧：3/3 帧", "node_7"),
            ("编码 B 侧：1/2 帧", "node_7"),
        ])

        # 运行环境没有 PromptServer / send_progress_text 时返回 None，不抛错。
        empty = types.ModuleType("server")
        empty.PromptServer = types.SimpleNamespace(instance=None)
        with unittest.mock.patch.dict(sys.modules, {"server": empty}):
            self.assertIsNone(cv._build_progress_reporter(["node_7"]))

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_compare_reports_video_encoding_progress_with_unique_id(self):
        messages = []

        class FakeServer:
            def send_progress_text(self, text, node_id):
                messages.append((text, node_id))

        fake = types.ModuleType("server")
        fake.PromptServer = types.SimpleNamespace(instance=FakeServer())
        batch = np.zeros((3, 4, 6, 3), dtype=np.float32)
        batch[1] = 0.5
        batch[2] = 1.0
        with unittest.mock.patch.dict(sys.modules, {"server": fake}):
            result = self.node.compare(image_a=batch, unique_id=["42"])
        self.assertEqual(self._payload(result)["a"]["kind"], "video")
        self.assertEqual(messages[0], ("编码 A 侧：1/3 帧", "42"))
        self.assertEqual(messages[-1], ("编码 A 侧：3/3 帧", "42"))

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_empty_inputs_return_empty_payload_and_wrapped_none_outputs(self):
        result = self.node.compare()
        self.assertEqual(result["result"], ([None], [None]))
        payload = self._payload(result)
        self.assertEqual(payload["version"], 2)
        self.assertEqual(payload["a"], {"kind": "empty"})
        self.assertEqual(payload["b"], {"kind": "empty"})

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_single_frame_uses_png_preview(self):
        image = np.zeros((1, 6, 8, 3), dtype=np.float32)
        image[0] = 0.5
        result = self.node.compare(image_a=image)
        self.assertIsInstance(result["result"][0], list)
        self.assertEqual(len(result["result"][0]), 1)
        self.assertIs(result["result"][0][0], image)
        self.assertEqual(result["result"][1], [None])

        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "image")
        self.assertEqual(side["total"], 1)
        self.assertEqual((side["width"], side["height"]), (8, 6))
        self.assertEqual(side["type"], "temp")
        self.assertEqual(side["subfolder"], "")
        self.assertEqual(len(side["images"]), 1)
        self.assertTrue(side["filename"].endswith(".png"))
        self.assertNotIn("fallback", side)
        path = os.path.join(TEMP_DIR, side["filename"])
        self.assertTrue(os.path.isfile(path))
        with Image.open(path) as saved:
            self.assertEqual(saved.format, "PNG")
            self.assertEqual(saved.size, (8, 6))
            self.assertEqual(saved.getpixel((0, 0))[0], 127)

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_multi_frame_batch_encodes_video_and_passes_through(self):
        image = np.zeros((3, 6, 8, 3), dtype=np.float32)
        image[1] = 0.5
        image[2] = 1.0
        result = self.node.compare(image_a=image)
        self.assertEqual(len(result["result"][0]), 1)
        self.assertIs(result["result"][0][0], image)
        self.assertEqual(result["result"][1], [None])

        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "video")
        self.assertEqual(side["total"], 3)
        self.assertEqual(side["frame_count"], 3)
        self.assertEqual(side["fps"], 24)
        self.assertAlmostEqual(side["duration"], 3 / 24, places=6)
        self.assertFalse(side["truncated"])
        self.assertFalse(side["mixed_sizes"])
        self.assertEqual((side["width"], side["height"]), (8, 6))
        self.assertTrue(side["filename"].endswith(".mp4"))
        path = os.path.join(TEMP_DIR, side["filename"])
        self.assertTrue(os.path.isfile(path))
        stream, frames = _decode_mp4(path)
        self.assertEqual(len(frames), 3)
        self.assertEqual(stream.codec_context.pix_fmt, "yuv420p")
        self.assertEqual((stream.width, stream.height), (8, 6))

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_batch_is_truncated_by_frame_limit(self):
        with unittest.mock.patch.object(cv.media_preview, "MAX_PREVIEW_FRAMES", 6):
            image = np.zeros((10, 4, 5, 3), dtype=np.float32)
            result = self.node.compare(image_b=image)
        side = self._payload(result)["b"]
        self.assertEqual(side["kind"], "video")
        self.assertEqual(side["total"], 10)
        self.assertEqual(side["frame_count"], 6)
        self.assertTrue(side["truncated"])

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_single_frame_variants(self):
        gray = np.ones((4, 7, 1), dtype=np.float32)
        rgba = np.ones((1, 3, 2, 4), dtype=np.float32)
        result = self.node.compare(image_a=gray, image_b=rgba)
        payload = self._payload(result)

        side_a = payload["a"]
        self.assertEqual(side_a["kind"], "image")
        self.assertEqual((side_a["width"], side_a["height"]), (7, 4))
        with Image.open(os.path.join(TEMP_DIR, side_a["filename"])) as saved:
            self.assertEqual(saved.mode, "L")
            self.assertEqual(saved.getpixel((0, 0)), 255)

        side_b = payload["b"]
        self.assertEqual(side_b["kind"], "image")
        self.assertEqual((side_b["width"], side_b["height"]), (2, 3))
        with Image.open(os.path.join(TEMP_DIR, side_b["filename"])) as saved:
            self.assertEqual(saved.mode, "RGBA")
            self.assertEqual(len(saved.getpixel((0, 0))), 4)

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_invalid_values_are_clipped_and_nan_removed(self):
        frame = np.array([[[math.nan, -1.0, 2.0]]], dtype=np.float32)
        array = cv._frame_to_uint8(frame)
        self.assertEqual(array.tolist(), [[[0, 0, 255]]])

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_list_input_flattens_items_and_uses_max_canvas(self):
        frames = [
            np.zeros((1, 4, 8, 3), dtype=np.float32),
            np.full((1, 6, 5, 3), 0.5, dtype=np.float32),
            np.full((2, 3, 2, 3), 1.0, dtype=np.float32),
        ]
        result = self.node.compare(image_a=frames)
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "video")
        self.assertEqual(side["total"], 4)
        self.assertEqual(side["frame_count"], 4)
        self.assertEqual((side["width"], side["height"]), (8, 6))
        self.assertTrue(side["mixed_sizes"])
        _, decoded = _decode_mp4(os.path.join(TEMP_DIR, side["filename"]))
        self.assertEqual(len(decoded), 4)

        self.assertIsInstance(result["result"][0], list)
        self.assertEqual(len(result["result"][0]), 3)
        for output_item, input_item in zip(result["result"][0], frames):
            self.assertIs(output_item, input_item)
        self.assertEqual(result["result"][1], [None])

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_batch_and_list_inputs_produce_equivalent_previews(self):
        batch = np.zeros((3, 5, 6, 3), dtype=np.float32)
        batch[1] = 0.5
        batch[2] = 1.0
        items = [batch[0:1], batch[1:2], batch[2:3]]

        batch_result = self.node.compare(image_a=batch)
        list_result = self.node.compare(image_a=items)
        batch_side = self._payload(batch_result)["a"]
        list_side = self._payload(list_result)["a"]

        for key in ("kind", "total", "frame_count", "fps", "duration", "width", "height",
                    "truncated", "mixed_sizes"):
            self.assertEqual(batch_side[key], list_side[key], key)

        _, batch_frames = _decode_mp4(os.path.join(TEMP_DIR, batch_side["filename"]))
        _, list_frames = _decode_mp4(os.path.join(TEMP_DIR, list_side["filename"]))
        self.assertEqual(len(batch_frames), len(list_frames))
        for a, b in zip(batch_frames, list_frames):
            self.assertLessEqual(int(np.abs(a.astype(np.int16) - b.astype(np.int16)).max()), 2)

        self.assertEqual(len(batch_result["result"][0]), 1)
        self.assertIs(batch_result["result"][0][0], batch)
        self.assertEqual(len(list_result["result"][0]), 3)
        for output_item, input_item in zip(list_result["result"][0], items):
            self.assertIs(output_item, input_item)

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_list_preview_cap_and_mixed_frame_sizes(self):
        items = [
            np.full((1, 3 + index, 4 + index, 3), index / 12.0, dtype=np.float32)
            for index in range(12)
        ]
        with unittest.mock.patch.object(cv.media_preview, "MAX_PREVIEW_FRAMES", 4):
            result = self.node.compare(image_a=items)
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "video")
        self.assertEqual(side["total"], 12)
        self.assertEqual(side["frame_count"], 4)
        self.assertTrue(side["truncated"])
        self.assertTrue(side["mixed_sizes"])
        # 前 4 帧尺寸为 4x3, 5x4, 6x5, 7x6 -> 画布 7x6
        self.assertEqual((side["width"], side["height"]), (7, 6))
        self.assertEqual(len(result["result"][0]), len(items))
        for output_item, input_item in zip(result["result"][0], items):
            self.assertIs(output_item, input_item)

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_nested_list_and_none_items_are_skipped_for_preview(self):
        frame_a = np.full((2, 3, 3), 0.2, dtype=np.float32)
        frame_b = np.full((1, 4, 4, 3), 0.6, dtype=np.float32)
        result = self.node.compare(image_a=[[frame_a, None], [frame_b]])
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "video")
        self.assertEqual(side["total"], 2)
        self.assertEqual(side["frame_count"], 2)
        self.assertEqual((side["width"], side["height"]), (4, 4))
        self.assertTrue(side["mixed_sizes"])

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_empty_list_and_invalid_list_item(self):
        result = self.node.compare(image_a=[])
        self.assertEqual(result["result"], ([], [None]))
        self.assertEqual(self._payload(result)["a"], {"kind": "empty"})

        result_none = self.node.compare(image_a=[None])
        self.assertEqual(result_none["result"], ([None], [None]))
        self.assertEqual(self._payload(result_none)["a"], {"kind": "empty"})

        with self.assertRaisesRegex(ValueError, "IMAGE 输入必须是"):
            self.node.compare(image_a=[np.zeros((4, 5), dtype=np.float32)])
        with self.assertRaisesRegex(ValueError, "IMAGE 输入必须是"):
            self.node.compare(image_a=[np.zeros((1, 1, 2, 2, 2, 3), dtype=np.float32)])

    def test_normalize_image_input_handles_comfyui_and_direct_forms(self):
        if np is None:
            self.skipTest("需要 numpy / Pillow")
        frame = np.zeros((4, 4, 3), dtype=np.float32)
        self.assertEqual(cv._normalize_image_input(None), [])
        self.assertEqual(cv._normalize_image_input([]), [])
        self.assertEqual(cv._normalize_image_input([None, []]), [])

        direct = cv._normalize_image_input(frame)
        self.assertEqual(len(direct), 1)
        self.assertIs(direct[0], frame)

        normalized = cv._normalize_image_input([frame, [None, frame], [frame, [None]]])
        self.assertEqual(len(normalized), 3)
        for item in normalized:
            self.assertIs(item, frame)

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_zero_frame_batch_returns_empty_side(self):
        result = self.node.compare(image_a=np.zeros((0, 4, 4, 3), dtype=np.float32))
        self.assertEqual(self._payload(result)["a"], {"kind": "empty"})
        self.assertEqual(len(result["result"][0]), 1)

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_fps_widget_is_unwrapped_and_applied_to_preview(self):
        batch = np.full((2, 4, 4, 3), 0.5, dtype=np.float32)
        result = self.node.compare(image_a=batch, fps=[12])
        side = self._payload(result)["a"]
        self.assertEqual(side["fps"], 12)
        self.assertAlmostEqual(side["duration"], 2 / 12, places=6)

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_invalid_fps_rejected(self):
        frame = np.zeros((1, 4, 4, 3), dtype=np.float32)
        for bad in ([0], [61], ["x"], [24, 30]):
            with self.assertRaises(ValueError):
                self.node.compare(image_a=frame, fps=bad)

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_preview_start_offsets_preview_window(self):
        levels = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)
        batch = np.zeros((6, 4, 6, 3), dtype=np.float32)
        for index, level in enumerate(levels):
            batch[index] = level
        # 默认起点为 1（0 起偏移 0）。
        default_side = self._payload(self.node.compare(image_a=batch))["a"]
        self.assertEqual((default_side["start"], default_side["frame_count"]), (0, 6))
        self.assertFalse(default_side["truncated"])

        result = self.node.compare(image_a=batch, preview_start=[3])
        self.assertIs(result["result"][0][0], batch)
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "video")
        self.assertEqual((side["start"], side["frame_count"], side["total"]), (2, 4, 6))
        self.assertTrue(side["truncated"])
        self.assertAlmostEqual(side["duration"], 4 / 24, places=6)
        _, decoded = _decode_mp4(os.path.join(TEMP_DIR, side["filename"]))
        self.assertEqual(len(decoded), 4)
        for frame, level in zip(decoded, levels[2:]):
            expected = int(round(level * 255))
            self.assertLessEqual(abs(int(frame[2, 3, 0]) - expected), 10)

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_preview_start_beyond_end_clamps_to_last_frame(self):
        batch = np.zeros((4, 4, 6, 3), dtype=np.float32)
        batch[3] = 1.0
        result = self.node.compare(image_a=batch, preview_start=[99])
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "image")
        self.assertEqual((side["start"], side["total"]), (3, 4))
        self.assertNotIn("fallback", side)
        with Image.open(os.path.join(TEMP_DIR, side["filename"])) as saved:
            self.assertGreaterEqual(saved.getpixel((0, 0))[0], 250)
        self.assertIs(result["result"][0][0], batch)

        # 单帧输入始终按第 1 帧预览。
        single = np.full((1, 4, 6, 3), 0.5, dtype=np.float32)
        single_side = self._payload(self.node.compare(image_a=single, preview_start=[5]))["a"]
        self.assertEqual((single_side["kind"], single_side["start"], single_side["total"]), ("image", 0, 1))

        # 起点落在倒数第 2 帧：窗口剩 2 帧，仍为视频预览。
        if ENCODER_OK:
            last_two = self._payload(self.node.compare(image_a=batch, preview_start=[3]))["a"]
            self.assertEqual((last_two["kind"], last_two["start"], last_two["frame_count"], last_two["total"]),
                             ("video", 2, 2, 4))
            self.assertTrue(last_two["truncated"])
        # 起点落在最后一帧：窗口仅 1 帧，按 PNG 输出并保留全局总数。
        last_one = self._payload(self.node.compare(image_a=batch, preview_start=[4]))["a"]
        self.assertEqual((last_one["kind"], last_one["start"], last_one["total"]), ("image", 3, 4))

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_invalid_preview_start_rejected(self):
        frame = np.zeros((1, 4, 4, 3), dtype=np.float32)
        for bad in ([0], [-1], [1.5], [True], ["x"], [1, 2]):
            with self.assertRaises(ValueError):
                self.node.compare(image_a=frame, preview_start=bad)

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_fallback_png_uses_preview_start_frame(self):
        batch = np.zeros((4, 4, 5, 3), dtype=np.float32)
        batch[1] = 0.5
        batch[2] = 1.0
        batch[3] = 1.0
        with unittest.mock.patch.object(
            cv.media_preview, "probe_encoder", return_value=(False, "missing")
        ):
            result = self.node.compare(image_a=batch, preview_start=[3])
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "image")
        self.assertEqual((side["start"], side["total"]), (2, 4))
        self.assertEqual(side["fallback"]["code"], "encoder_missing")
        with Image.open(os.path.join(TEMP_DIR, side["filename"])) as saved:
            self.assertGreaterEqual(saved.getpixel((0, 0))[0], 250)
        self.assertIs(result["result"][0][0], batch)

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_encoder_missing_falls_back_to_first_frame_png(self):
        batch = np.zeros((3, 4, 5, 3), dtype=np.float32)
        batch[0] = 0.5
        with unittest.mock.patch.object(
            cv.media_preview, "probe_encoder", return_value=(False, "missing")
        ):
            result = self.node.compare(image_a=batch)
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "image")
        self.assertEqual(side["total"], 3)
        self.assertEqual(side["fallback"]["code"], "encoder_missing")
        self.assertEqual(len(side["images"]), 1)
        self.assertTrue(side["filename"].endswith(".png"))
        path = os.path.join(TEMP_DIR, side["filename"])
        self.assertTrue(os.path.isfile(path))
        with Image.open(path) as saved:
            self.assertEqual(saved.getpixel((0, 0))[0], 127)
        # 透传输出不受影响
        self.assertIs(result["result"][0][0], batch)

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_encode_failure_falls_back_and_keeps_passthrough(self):
        batch = np.zeros((2, 4, 5, 3), dtype=np.float32)
        with unittest.mock.patch.object(
            cv.media_preview, "probe_encoder", return_value=(True, None)
        ), unittest.mock.patch.object(
            cv.media_preview, "encode_sequence", side_effect=cv.media_preview.EncodeError("boom")
        ):
            result = self.node.compare(image_a=batch)
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "image")
        self.assertEqual(side["total"], 2)
        self.assertEqual(side["fallback"]["code"], "encode_failed")
        self.assertIs(result["result"][0][0], batch)

    def test_registration_and_web_directory(self):
        with open(os.path.join(ROOT, "__init__.py"), encoding="utf-8") as f:
            source = f.read()
        self.assertIn('"AdaptiveTileCompare": AdaptiveTileCompare', source)
        self.assertIn('"AdaptiveTileCompare": "图像对比查看 (Image Compare)"', source)
        self.assertIn('WEB_DIRECTORY = "./web"', source)
        self.assertTrue(os.path.isfile(os.path.join(ROOT, "web", "compare_viewer.js")))


class TestCompareViewerFrontendContract(unittest.TestCase):
    """前端预览生命周期契约（不依赖浏览器）。"""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(ROOT, "web", "compare_viewer.js"), encoding="utf-8") as handle:
            cls.source = handle.read()

    def test_preview_payload_is_not_persisted_to_properties(self):
        self.assertNotIn("persistPayload", self.source)
        self.assertNotIn("node.properties[PAYLOAD_KEY] =", self.source)
        self.assertIn("delete node.properties[PAYLOAD_KEY]", self.source)

    def test_stage_has_no_rounded_frame_and_no_error_panel(self):
        self.assertNotIn("atc-error", self.source)
        stage = re.search(r"\.atc-stage\s*\{([^}]*)\}", self.source)
        self.assertIsNotNone(stage)
        self.assertNotIn("border-radius", stage.group(1))

    def test_connection_cleanup_and_run_failure_hint_contract(self):
        self.assertIn("refreshConnections", self.source)
        self.assertIn("clearSide", self.source)
        self.assertIn('api.addEventListener("execution_error"', self.source)
        self.assertIn('api.addEventListener("execution_start"', self.source)
        self.assertIn("已接线，运行工作流后显示预览。", self.source)
        self.assertIn("上次运行未生成预览，请检查上游节点（如 Load Image）。", self.source)
        self.assertIn("预览已失效，请重新运行工作流。", self.source)

    def test_payload_v2_media_layer_and_playback_contract(self):
        # payload v2：按侧 kind 区分 empty / image / video / error，并向后兼容 v1 images。
        for token in (
            'kind: "video"',
            'kind: "image"',
            'rawKind === "error"',
            "Array.isArray(side.images)",
            "source_width",
            "downscaled",
            "mixed_sizes",
            "frame_count",
        ):
            self.assertIn(token, self.source)
        # 媒体层：每侧复用一个 <video>，静音、不自动播放；占位/错误状态互不覆盖。
        for token in (
            'document.createElement("video")',
            "video.muted = true",
            "video.hidden = true",
            "videos.a",
            "videos.b",
            "placeVideo",
            "mediaError",
            "atc-playback",
            "atc-notice",
        ):
            self.assertIn(token, self.source)
        # 播放器：A 为主时钟、按时间同步、较短侧停在末帧、超时为 mediaError。
        for token in (
            "masterTime",
            "syncVideos",
            "seekAll",
            "stepFrame",
            "updatePlaybackUI",
            "handleVideoError",
            "PLAYBACK_SPEEDS",
            "requestAnimationFrame",
            "durationMismatch",
            "videoUnavailable",
            "视频预览无法解码或播放",
            "视频预览已缩小",
            "canvas.toBlob",
        ):
            self.assertIn(token, self.source)
        # 不再使用整块错误遮罩；舞台无圆角。
        self.assertNotIn("atc-error", self.source)

    def test_ux_followups_contract(self):
        # fps / preview_start 原生参数行隐藏，改由工具栏紧凑控件编辑并写回 widget 值。
        for token in (
            "findNativeWidget",
            "options.hidden = true",
            "widget.hidden = true",
            "hideNativeWidget",
            'hideNativeWidget("fps")',
            'hideNativeWidget("preview_start")',
            "hideNativeParamWidgets",
            "atc-fps-input",
            "applyFpsValue",
            "syncFpsControl",
            "atc-start",
            "readStartValue",
            "applyStartValue",
            "syncStartControl",
            "state.startControl.hidden",
        ):
            self.assertIn(token, self.source)
        # 循环播放默认开启；点击预览区（非拖动）切换播放 / 暂停。
        self.assertIn("loop: true", self.source)
        for token in (
            "togglePlayback",
            "STAGE_CLICK_SLOP",
            "isStageControlTarget",
            "stageClickCandidate",
        ):
            self.assertIn(token, self.source)
        # 播放条帧号固定最小宽度避免跳动；视频角标不再显示帧率。
        self.assertIn("min-width: 7.5ch", self.source)
        self.assertIn("font-size: 12px", self.source)
        self.assertNotIn("sideData.fps} fps", self.source)

    def test_p0_playback_ui_upgrade_contract(self):
        # 单张预览隐藏 fps 控件。
        self.assertIn("state.fpsControl.hidden = !showBar", self.source)
        # 视频角标显示帧数（截断显示 K（共 N））。
        for token in ("framesMeta", "framesMetaTruncated", "strings.framesMeta"):
            self.assertIn(token, self.source)
        # 时间轴按帧吸附 + 悬停目标帧；不再显示时间码与刻度线。
        for token in (
            'timeline.step = "1"',
            "seekToFrame",
            "updateHoverTip",
            "atc-pb-tip",
            "frameHover",
        ):
            self.assertIn(token, self.source)
        for token in (
            "atc-pb-time",
            "formatTime",
            "atc-pb-ticks",
            "atc-pb-tick",
            "renderTimelineTicks",
            "timelineTickStep",
            "TIMELINE_MAX_TICKS",
            "container-type: inline-size",
            "@container atc-playback",
        ):
            self.assertNotIn(token, self.source)
        # 帧号可点击输入跳转，回车确认、Esc 取消，宽度固定不跳动。
        for token in (
            "beginFrameEdit",
            "finishFrameEdit",
            "atc-pb-frame-btn",
            "atc-pb-frame-input",
            "frameJumpTitle",
            "frameInput.title",
        ):
            self.assertIn(token, self.source)
        # 键盘快捷键：空格播放/暂停，方向键逐帧，Shift 10 帧，Home/End 首末帧；
        # 滑动对比模式方向键仍归分割线。
        for token in (
            "handlePlaybackKey",
            "Shift+←/→",
            "Spacebar",
            "currentPlaybackFrame() - (event.shiftKey ? 10 : 1)",
            "playbackFrameCount",
            "targetFrame = barFrameCount(sides) - 1",
            "stepFrame",
            'playbackBar.addEventListener("keydown"',
        ):
            self.assertIn(token, self.source)
        # 速度档扩展为 0.25× / 0.5× / 1× / 2× / 4×。
        self.assertIn("PLAYBACK_SPEEDS = [0.25, 0.5, 1, 2, 4]", self.source)
        self.assertIn("0.25× / 0.5× / 1× / 2× / 4×", self.source)
        # 提示条单行摘要，多条折叠并可点击 / 键盘展开。
        for token in (
            "noticeMore",
            "noticeExpanded",
            "renderNoticeText",
            "is-expandable",
            "is-expanded",
            "toggleNotice",
            "aria-expanded",
        ):
            self.assertIn(token, self.source)

    def test_playback_frames_seek_mid_frame(self):
        # Chromium 对精确帧边界的 seek 可能停在上一帧：逐帧 / 跳转 / 拖动统一使用帧中点。
        for token in (
            "frameSeekTime = (frameIndex, fps) => (",
            "+ 0.5) / fps",
            "const time = frameSeekTime(frame, fps);",
            "frameSeekTime(target, sideFps(side))",
            "frameSeekTime(targetFrame, fps)",
            "frameSeekTime(frameCount - 1, fps)",
        ):
            self.assertIn(token, self.source)
        # 不再残留精确帧边界定位。
        self.assertNotIn("const time = target / fps;", self.source)
        self.assertNotIn("const time = frame / fps;", self.source)

    def test_link_toggle_and_side_pagers_contract(self):
        # 联动按钮恢复为纯图标，视频与 PNG 序列均按“单侧帧数 > 1”显示。
        self.assertNotIn("linkLabel", self.source)
        self.assertNotIn("linkOn", self.source)
        for token in (
            "sidePreviewFrameCount",
            "sideData.kind === \"video\") return Math.max(0, Number(sideData.frame_count)",
            "sideLocalFrame",
            "sidePagerInfo",
            "updatePagers",
            "stepSide",
            "state.linkButton.hidden = !canLink",
            "state.linkButton.setAttribute(\"aria-pressed\"",
            "strings.linkTitleOn",
            "strings.linkTitleOff",
        ):
            self.assertIn(token, self.source)
        # 视频角标翻页按全局帧号显示，且独立模式不做强制同步、只定位单侧视频。
        for token in (
            "current: start + local + 1",
            "if (!state.linked && canLinkFrames()) return;",
            "if (state.playback.playing) pauseAll({ quiet: true });",
            "seekSideFrame(side, sideLocalFrame(side) + delta);",
            "updatePagers();",
        ):
            self.assertIn(token, self.source)
        # preview_start 控件仅在预览窗口被截断或起点非 1 时出现。
        self.assertIn("previewWindowTrimmed", self.source)
        self.assertIn("state.startControl.hidden = !(previewWindowTrimmed || readStartValue() !== 1)", self.source)

    def test_independent_playback_scope_contract(self):
        # 方案 A：独立态播放条（逐帧 / 时间轴 / 帧号 / 快捷键）只作用于主时钟侧（A 优先），
        # 角标翻页器各自操作本侧，联动时两侧同步切换。
        for token in (
            "const independentPlayback = () => !state.linked && canLinkFrames();",
            "const sideFrameCount = (side) => {",
            "const barMaster = (sides = videoSides()) => preferredMasterSide(sides);",
            "const barFrameCount = (sides = videoSides()) => {",
            "if (independentPlayback()) return sideFrameCount(barMaster(sides));",
            "const seekBarFrame = (frameIndex) => {",
            "const seekSideFrame = (side, frameIndex) => {",
            "const time = frameSeekTime(target, sideFps(side));",
            "seekSideTime(side, time);",
            "seekSideFrame(side, sideLocalFrame(side) + delta);",
        ):
            self.assertIn(token, self.source)
        # 播放条全部入口统一走 bar 作用范围，独立态只 seek 主时钟侧；联动态仍 seekAll。
        for token in (
            "if (independentPlayback()) {\n      seekSideTime(master, time);\n    } else {\n      seekAll(time);\n    }",
            "const video = state.videos[preferredMasterSide(sides)];",
            "const duration = independentPlayback() ? sideDuration(master) : playbackDuration();",
            "const count = independentPlayback() ? sideFrameCount(primary) : playbackFrameCount(active);",
            "if (!independentPlayback()) {",
        ):
            self.assertIn(token, self.source)
        # 播放条帧号 / 悬停 / 输入 / 时间轴 / Home-End 全部按 barFrameCount（独立态为主侧帧数）。
        for token in (
            "targetFrame = barFrameCount(sides) - 1",
            "Math.max(0, barFrameCount(sides) - 1)",
            "const { time } = seekBarFrame(frame);",
            "const frameCount = barFrameCount(sides);",
        ):
            self.assertIn(token, self.source)
        self.assertNotIn('targetFrame = playbackFrameCount(sides) - 1', self.source)
        # 独立态播放：已到末帧的一侧从 0 重播，其余保持各自位置继续；masterTime 不切到 B。
        for token in (
            "if (independent) {",
            "if (video.ended || (sideEnd > 0 && sideStart >= sideEnd - 0.001)) seekSideTime(side, 0);",
        ):
            self.assertIn(token, self.source)
        # 独立态文案：联动开关与时间轴提示不再声称“同步两侧”。
        self.assertIn("linkTitleOff: (side) => (", self.source)
        self.assertIn("strings.linkTitleOff(videoSides().length ? barMaster() : null)", self.source)
        self.assertIn("拖动定位当前帧（按帧吸附；联动时同步两侧）", self.source)


    def test_start_jump_side_badge_and_progress_contract(self):
        # 1) 帧号输入超出当前预览窗口：实时提示，Enter 切换起点并重新运行（失焦不自动改）。
        for token in (
            "frameOutOfWindow",
            "startApplying",
            "startApplyFailed",
            "parseFrameInputTarget",
            "outOfWindowTarget",
            "atc-pb-hint",
            "showFrameHint",
            "state.frameInput.addEventListener(\"input\"",
            "finishFrameEdit(true, true)",
            "finishFrameEdit(true, false)",
            "applyStartValue(target);",
            "queueWorkflow",
            "app.queuePrompt(0, 1)",
            "strings.frameOutOfWindow(target.target, target.first, target.last)",
        ):
            self.assertIn(token, self.source)
        # 2) 独立态播放条侧别徽标：仅两侧都是视频且联动关闭时显示，点击切换主控侧并持久化。
        for token in (
            "atc-pb-side",
            "controlSideButton",
            "controlSideTitle",
            "preferredMasterSide",
            "state.controlSideButton.hidden = !canSwitchMaster",
            "const canSwitchMaster = independentPlayback() && sides.length > 1;",
            "state.playback.masterSide = next;",
            "masterSide: state.playback.masterSide",
            "state.playback.masterSide = (saved.masterSide === \"a\" || saved.masterSide === \"b\")",
        ):
            self.assertIn(token, self.source)
        # 3) 编码进度：节点读取 hidden unique_id 并通过 PromptServer 上报文本。
        self.assertIn("\"hidden\": {\"unique_id\": \"UNIQUE_ID\"}", Path(ROOT, "compare_viewer.py").read_text(encoding="utf-8"))
        self.assertIn("send_progress_text", Path(ROOT, "compare_viewer.py").read_text(encoding="utf-8"))
        self.assertIn("progress=_report_progress if callable(progress) else None",
                      Path(ROOT, "media_preview.py").read_text(encoding="utf-8"))

    def test_p1_preview_range_contract(self):
        # payload 解析 0 起 start 偏移（旧 payload 缺省为 0），全局总数不小于窗口。
        for token in (
            "Number(side.start) || 0",
            "Math.max(start + frameCount",
            "Math.max(start + images.length",
            "start: 0",
        ):
            self.assertIn(token, self.source)
        # 播放帧号 / 悬停 / 输入跳转均按全局序号：start + 本地帧索引 + 1，分母为全局总数。
        for token in (
            "playbackFrameMeta",
            "meta.start + frame + 1",
            "meta.start + frameCount",
            "target - meta.start - 1",
            "String(meta.start + frame + 1)",
            "strings.frameHover(meta.start + frame + 1, meta.total)",
            "strings.frameJumpLabel(globalFrame, meta.total)",
            "frameJumpRangeTitle",
            "framesMetaRange",
            "previewRangeTitle",
            "truncatedRange",
            "videoUnavailable(sideData.total, sideData.start || 0)",
        ):
            self.assertIn(token, self.source)
        # 下载文件名使用全局帧号（视频与多帧 PNG 均不回到本地序号）。
        self.assertIn("startOffset + frameIndex + 1", self.source)
        self.assertIn("startOffset + index + 1", self.source)
        # 起点为 0 且未截断时仍保持旧的“当前帧/预览总帧数”与标题格式。
        self.assertIn("const fullRange = meta.start === 0 && frameCount >= meta.total", self.source)
        self.assertIn("? strings.frameJumpTitle(meta.total)", self.source)

    def test_side_labels_use_a_b_and_keep_download_filenames(self):
        # 界面统一显示 A / B（角标、提示、下载按钮、socket 标签）；下载文件名与 API 名保持不变。
        for token in (
            "download: (side) => `下载 ${side.toUpperCase()}`,",
            "downloadTitle: (side) => `下载 ${side.toUpperCase()} 当前帧（PNG）`,",
            "empty: \"连接 A 和 B 后运行工作流即可对比；只连接一侧也可以单独查看。\",",
            "只控制 ${side.toUpperCase()} 侧",
            "downloadVideoTitle: (side) => `下载 ${side.toUpperCase()} 当前预览帧（PNG，来自视频预览）`,",
            "${side.toUpperCase()} 侧视频预览已缩小：",
            "${side.toUpperCase()} 侧含不同尺寸帧，已按黑底居中",
            "truncated: (side, count, total) => `${side.toUpperCase()} 侧仅预览前 ${count}/${total} 帧`,",
            "createEl(\"span\", \"atc-caption-name\", side.toUpperCase())",
            "setImage(state.overlayImgA, imgRefA, \"A\");",
            "setImage(state.splitImgB, imgRefB, \"B\");",
            "applySocketLabels(this, config);",
            '[config.inputNames.a]: "A",',
            '[config.inputNames.b]: "B",',
            "download: (side) => `Download ${side.toUpperCase()}`,",
            "empty: \"Connect A and B, then run the workflow to compare. One side can also be viewed alone.\",",
        ):
            self.assertIn(token, self.source)
        for token in (
            "\"image-a\"",
            "\"image-b\"",
            "`image-${side}`",
            "image-${side} 当前帧",
            "image-${side} 仅预览",
            "image-${side} 视频预览",
            "image-${side} 含不同尺寸",
            "image-${side}：",
        ):
            self.assertNotIn(token, self.source)
        # 下载文件名仍以 image-a / image-b 为前缀，保持既有命名约定。
        self.assertIn("`image-${side}_frame_${String(startOffset + frameIndex + 1).padStart(4, \"0\")}.png`", self.source)
        self.assertIn("`image-${side}_${String(startOffset + index + 1).padStart(2, \"0\")}.png`", self.source)
        self.assertIn(": `image-${side}.png`;", self.source)
        # Python 侧 tooltip / 描述改用 A / B，RETURN_NAMES 与 API 输入名仍是 image_a / image_b。
        python_source = Path(ROOT, "compare_viewer.py").read_text(encoding="utf-8")
        self.assertIn("节点内角标显示为 A", python_source)
        self.assertIn("节点内角标显示为 B", python_source)
        self.assertNotIn("显示为 image-a", python_source)
        self.assertNotIn("显示为 image-b", python_source)
        self.assertEqual(cv.AdaptiveTileCompare.RETURN_NAMES, ("image_a", "image_b"))


class TestVideoCompareFrontendContract(unittest.TestCase):
    """VIDEO 对比节点前端共享化契约：共用查看器/播放器，时间语义与 IMAGE 独立。"""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(ROOT, "web", "compare_viewer.js"), encoding="utf-8") as handle:
            cls.source = handle.read()

    def test_shared_viewer_config_table(self):
        for token in (
            "const COMPARE_NODE_CONFIGS = {",
            "AdaptiveTileCompare: {",
            "AdaptiveTileVideoCompare: {",
            'uiKey: "adaptive_compare",',
            'uiKey: "adaptive_video_compare",',
            'payloadKey: "adaptive_video_compare_payload_v1",',
            'stateKey: "adaptive_video_compare_state_v1",',
            'viewerKey: "__adaptiveVideoCompare",',
            'viewerKey: "__adaptiveCompare",',
            'inputNames: { a: "video_a", b: "video_b" },',
            "hasFpsWidget: false,",
            'timelineMode: "master",',
            "function createCompareViewer(node, config = COMPARE_NODE_CONFIGS.AdaptiveTileCompare) {",
            "const PAYLOAD_KEY = config.payloadKey;",
            "const STATE_KEY = config.stateKey;",
            'const followsMasterTimeline = config.timelineMode === "master";',
            "function stringsFor(lang, config) {",
            'name: "AdaptiveTile.CompareViewers",',
            "const config = COMPARE_NODE_CONFIGS[nodeData?.name];",
            "message?.[config.uiKey]",
            "this[viewerKey]?.refreshConnections?.();",
            "node.addDOMWidget(config.domWidgetName, config.domWidgetType, root, {",
        ):
            self.assertIn(token, self.source)
        # 共享同一份查看器实现与注册入口，不复制播放器。
        self.assertEqual(self.source.count("function createCompareViewer("), 1)
        self.assertEqual(self.source.count("app.registerExtension({"), 1)

    def test_video_timeline_follows_master_side(self):
        # 联动态 A 为主控 / 独立态 masterSide；时间轴与播放时长不取两侧最大帧数/最大时长。
        for token in (
            "if (followsMasterTimeline) return sideDuration(barMaster(sides));",
            "if (followsMasterTimeline) return sideFrameCount(barMaster(sides));",
            "if (followsMasterTimeline) {\n      const video = state.videos[preferredMasterSide(sides)];",
            "if (!followsMasterTimeline) {",
            "const endedAll = duration > 0 && (followsMasterTimeline",
            "parts.push(followsMasterTimeline ? strings.durationMismatchMaster : strings.durationMismatch);",
            'durationMismatchMaster: "两侧时长不一致，时间轴以主控侧为准",',
            'durationMismatch: "两侧时长不一致，时间轴以较长一侧为准",',
        ):
            self.assertIn(token, self.source)

    def test_video_fps_control_and_error_payload_contract(self):
        for token in (
            "if (!config.hasFpsWidget) state.fpsControl.hidden = true;",
            'message: typeof side.message === "string" ? side.message : "",',
            "strings.sideErrorShort",
            "strings.sideError(sideData.message)",
            'const sideFailed = sideData.kind === "error";',
            'runFailed: "上次运行未生成预览，请检查上游节点（如 Load Video）。",',
            'if (sideData.kind === "error") {',
            "else if (state.payload.a.kind === \"error\" || state.payload.b.kind === \"error\") {",
        ):
            self.assertIn(token, self.source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
