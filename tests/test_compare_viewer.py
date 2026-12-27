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
        self.assertEqual(set(inputs["optional"]), {"image_a", "image_b", "fps"})
        fps_type, fps_options = inputs["optional"]["fps"]
        self.assertEqual(fps_type, "INT")
        self.assertEqual(fps_options["default"], 24)
        self.assertEqual((fps_options["min"], fps_options["max"]), (1, 60))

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
        # fps 原生参数行隐藏，改由工具栏紧凑控件编辑并写回 widget 值。
        for token in (
            "findFpsWidget",
            "options.hidden = true",
            "widget.hidden = true",
            "hideNativeFpsWidget",
            "atc-fps-input",
            "applyFpsValue",
            "syncFpsControl",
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
        # 播放条标签固定宽度避免跳动；视频角标不再显示帧率。
        self.assertIn("min-width: 15ch", self.source)
        self.assertIn("min-width: 7.5ch", self.source)
        self.assertNotIn("sideData.fps} fps", self.source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
