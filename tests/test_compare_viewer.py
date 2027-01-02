"""compare_viewer.py 的回归测试（payload v3：IMAGE 原始分辨率 PNG 帧序列 / VIDEO 兼容）。

优先使用真实 numpy / Pillow 验证；缺少 numpy / Pillow 时跳过。
运行：python tests/test_compare_viewer.py
"""
import importlib.util
import math
import os
import re
import shutil
import sys
import tempfile
import time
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


def _expected_uint8(frame):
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


@unittest.skipIf(cv is None, "需要 numpy / Pillow（ComfyUI 自带依赖）")
class TestCompareViewer(unittest.TestCase):

    def setUp(self):
        self.node = cv.AdaptiveTileCompare()
        cv.media_preview.reset_sequence_cleanup_throttle()
        # 隔离 TTL 清理用例：清掉 TEMP_DIR 中历史 adaptive_compare_* 普通文件。
        for name in os.listdir(TEMP_DIR):
            if name.startswith("adaptive_compare_"):
                path = os.path.join(TEMP_DIR, name)
                if os.path.isfile(path):
                    os.remove(path)

    def _payload(self, result):
        return result["ui"][cv.UI_KEY][0]

    def _assert_error_side(self, side, code, start=None, total=None, run_id=None):
        self.assertEqual(side["kind"], "error")
        self.assertEqual(side["code"], code)
        self.assertIsInstance(side["message"], str)
        self.assertTrue(side["message"])
        self.assertEqual(side["frame_count"], 0)
        self.assertIs(side["truncated"], True)
        if start is not None:
            self.assertEqual(side["start"], start)
        if total is not None:
            self.assertEqual(side["total"], total)
        if run_id is not None:
            self.assertEqual(side["run_id"], run_id)
        for key in ("images", "filename", "format"):
            self.assertNotIn(key, side)

    def _run_files(self, run_id):
        return sorted(
            name for name in os.listdir(TEMP_DIR)
            if name.startswith(f"adaptive_compare_{run_id}_")
        )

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
        # hidden 仅用于读取节点 ID 上报预览进度文本，不影响可选输入集合。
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
            ("生成 A 侧预览：1/3 帧", "node_7"),
            ("生成 A 侧预览：2/3 帧", "node_7"),
            ("生成 A 侧预览：3/3 帧", "node_7"),
            ("生成 B 侧预览：1/2 帧", "node_7"),
        ])

        # 运行环境没有 PromptServer / send_progress_text 时返回 None，不抛错。
        empty = types.ModuleType("server")
        empty.PromptServer = types.SimpleNamespace(instance=None)
        with unittest.mock.patch.dict(sys.modules, {"server": empty}):
            self.assertIsNone(cv._build_progress_reporter(["node_7"]))

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_compare_reports_preview_progress_with_unique_id(self):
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
        self.assertEqual(self._payload(result)["a"]["kind"], "image")
        self.assertEqual(messages[0], ("生成 A 侧预览：1/3 帧", "42"))
        self.assertEqual(messages[-1], ("生成 A 侧预览：3/3 帧", "42"))

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_empty_inputs_return_empty_payload_and_wrapped_none_outputs(self):
        result = self.node.compare()
        self.assertEqual(result["result"], ([None], [None]))
        payload = self._payload(result)
        self.assertEqual(payload["version"], 3)
        self.assertRegex(payload["run_id"], r"^[0-9a-f]{12}$")
        self.assertEqual(payload["a"], {"kind": "empty"})
        self.assertEqual(payload["b"], {"kind": "empty"})

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_single_frame_uses_png_sequence_payload(self):
        image = np.zeros((1, 6, 8, 3), dtype=np.float32)
        image[0] = 0.5
        result = self.node.compare(image_a=image)
        self.assertIsInstance(result["result"][0], list)
        self.assertEqual(len(result["result"][0]), 1)
        self.assertIs(result["result"][0][0], image)
        self.assertEqual(result["result"][1], [None])

        payload = self._payload(result)
        self.assertEqual(payload["version"], 3)
        side = payload["a"]
        self.assertEqual(side["kind"], "image")
        self.assertEqual(side["format"], "png_sequence")
        self.assertEqual(side["total"], 1)
        self.assertEqual(side["frame_count"], 1)
        self.assertEqual(side["fps"], 24)
        self.assertEqual(side["start"], 0)
        self.assertEqual(side["duration"], round(1 / 24, 6))
        self.assertFalse(side["truncated"])
        self.assertFalse(side["mixed_sizes"])
        self.assertIsNone(side["fallback"])
        self.assertEqual((side["width"], side["height"]), (8, 6))
        self.assertEqual(side["type"], "temp")
        self.assertEqual(side["subfolder"], "")
        self.assertEqual(side["run_id"], payload["run_id"])
        for key in ("downscaled", "source_width", "source_height"):
            self.assertNotIn(key, side)
        self.assertEqual(len(side["images"]), 1)
        ref = side["images"][0]
        self.assertEqual(ref["index"], 0)
        self.assertEqual(side["filename"], ref["filename"])
        self.assertRegex(
            ref["filename"], rf"^adaptive_compare_{payload['run_id']}_a_0001\.png$"
        )
        path = os.path.join(TEMP_DIR, ref["filename"])
        mode, size, array = _read_png(path)
        self.assertEqual(mode, "RGB")
        self.assertEqual(size, (8, 6))
        self.assertEqual(array[0, 0].tolist(), [127, 127, 127])

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_multi_frame_batch_generates_png_sequence_and_passes_through(self):
        image = np.zeros((3, 6, 8, 3), dtype=np.float32)
        image[1] = 0.5
        image[2] = 1.0
        result = self.node.compare(image_a=image)
        self.assertEqual(len(result["result"][0]), 1)
        self.assertIs(result["result"][0][0], image)
        self.assertEqual(result["result"][1], [None])

        payload = self._payload(result)
        self.assertEqual(payload["version"], 3)
        run_id = payload["run_id"]
        side = payload["a"]
        self.assertEqual(side["kind"], "image")
        self.assertEqual(side["format"], "png_sequence")
        self.assertEqual(side["total"], 3)
        self.assertEqual(side["frame_count"], 3)
        self.assertEqual(side["fps"], 24)
        self.assertEqual(side["duration"], round(3 / 24, 6))
        self.assertFalse(side["truncated"])
        self.assertFalse(side["mixed_sizes"])
        self.assertIsNone(side["fallback"])
        self.assertEqual((side["width"], side["height"]), (8, 6))
        self.assertEqual(
            [ref["filename"] for ref in side["images"]],
            [f"adaptive_compare_{run_id}_a_{n:04d}.png" for n in (1, 2, 3)],
        )
        self.assertEqual(
            [ref["index"] for ref in side["images"]], [0, 1, 2]
        )
        self.assertEqual(self._run_files(run_id), [ref["filename"] for ref in side["images"]])
        self.assertFalse(any(name.endswith(".mp4") for name in os.listdir(TEMP_DIR)))
        for ref, expected in zip(side["images"], image):
            mode, size, array = _read_png(os.path.join(TEMP_DIR, ref["filename"]))
            self.assertEqual(mode, "RGB")
            self.assertEqual(size, (8, 6))
            self.assertTrue(np.array_equal(array, _expected_uint8(expected)))

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_batch_is_truncated_by_frame_limit(self):
        with unittest.mock.patch.object(cv.media_preview, "MAX_PREVIEW_FRAMES", 6):
            image = np.zeros((10, 4, 5, 3), dtype=np.float32)
            result = self.node.compare(image_b=image)
        side = self._payload(result)["b"]
        self.assertEqual(side["kind"], "image")
        self.assertEqual(side["total"], 10)
        self.assertEqual(side["frame_count"], 6)
        self.assertEqual(len(side["images"]), 6)
        self.assertTrue(side["truncated"])
        self.assertEqual(side["duration"], round(6 / 24, 6))

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_single_frame_variants(self):
        gray = np.ones((4, 7, 1), dtype=np.float32)
        rgba = np.ones((1, 3, 2, 4), dtype=np.float32)
        result = self.node.compare(image_a=gray, image_b=rgba)
        payload = self._payload(result)

        side_a = payload["a"]
        self.assertEqual(side_a["kind"], "image")
        self.assertEqual(side_a["format"], "png_sequence")
        self.assertEqual((side_a["width"], side_a["height"]), (7, 4))
        mode, size, array = _read_png(os.path.join(TEMP_DIR, side_a["filename"]))
        self.assertEqual(mode, "L")
        self.assertEqual(size, (7, 4))
        self.assertEqual(int(array[0, 0]), 255)

        side_b = payload["b"]
        self.assertEqual(side_b["kind"], "image")
        self.assertEqual(side_b["format"], "png_sequence")
        self.assertEqual((side_b["width"], side_b["height"]), (2, 3))
        mode, size, array = _read_png(os.path.join(TEMP_DIR, side_b["filename"]))
        self.assertEqual(mode, "RGBA")
        self.assertEqual(size, (2, 3))
        self.assertEqual(array[0, 0].tolist(), [255, 255, 255, 255])

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_invalid_values_are_clipped_and_nan_removed(self):
        frame = np.array([[[math.nan, -1.0, 2.0]]], dtype=np.float32)
        array = cv._frame_to_uint8(frame)
        self.assertEqual(array.tolist(), [[[0, 0, 255]]])

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_list_input_flattens_items_and_keeps_each_frame_size(self):
        frames = [
            np.zeros((1, 4, 8, 3), dtype=np.float32),
            np.full((1, 6, 5, 3), 0.5, dtype=np.float32),
            np.full((2, 3, 2, 3), 1.0, dtype=np.float32),
        ]
        result = self.node.compare(image_a=frames)
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "image")
        self.assertEqual(side["format"], "png_sequence")
        self.assertEqual(side["total"], 4)
        self.assertEqual(side["frame_count"], 4)
        self.assertEqual((side["width"], side["height"]), (8, 4))
        self.assertTrue(side["mixed_sizes"])
        self.assertEqual(
            [(ref["width"], ref["height"]) for ref in side["images"]],
            [(8, 4), (5, 6), (2, 3), (2, 3)],
        )
        for ref, expected_size in zip(
            side["images"], [(8, 4), (5, 6), (2, 3), (2, 3)]
        ):
            _, size, _ = _read_png(os.path.join(TEMP_DIR, ref["filename"]))
            self.assertEqual(size, expected_size)

        self.assertIsInstance(result["result"][0], list)
        self.assertEqual(len(result["result"][0]), 3)
        for output_item, input_item in zip(result["result"][0], frames):
            self.assertIs(output_item, input_item)
        self.assertEqual(result["result"][1], [None])

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_batch_and_list_inputs_produce_equivalent_previews(self):
        batch = np.zeros((3, 5, 6, 3), dtype=np.float32)
        batch[1] = 0.5
        batch[2] = 1.0
        items = [batch[0:1], batch[1:2], batch[2:3]]

        batch_result = self.node.compare(image_a=batch)
        list_result = self.node.compare(image_a=items)
        batch_side = self._payload(batch_result)["a"]
        list_side = self._payload(list_result)["a"]

        for key in ("kind", "format", "total", "frame_count", "fps", "duration",
                    "width", "height", "truncated", "mixed_sizes"):
            self.assertEqual(batch_side[key], list_side[key], key)

        self.assertEqual(
            [(ref["width"], ref["height"]) for ref in batch_side["images"]],
            [(ref["width"], ref["height"]) for ref in list_side["images"]],
        )
        for ref_a, ref_b in zip(batch_side["images"], list_side["images"]):
            _, _, arr_a = _read_png(os.path.join(TEMP_DIR, ref_a["filename"]))
            _, _, arr_b = _read_png(os.path.join(TEMP_DIR, ref_b["filename"]))
            self.assertTrue(np.array_equal(arr_a, arr_b))

        self.assertEqual(len(batch_result["result"][0]), 1)
        self.assertIs(batch_result["result"][0][0], batch)
        self.assertEqual(len(list_result["result"][0]), 3)
        for output_item, input_item in zip(list_result["result"][0], items):
            self.assertIs(output_item, input_item)

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_list_preview_cap_and_mixed_frame_sizes(self):
        items = [
            np.full((1, 3 + index, 4 + index, 3), index / 12.0, dtype=np.float32)
            for index in range(12)
        ]
        with unittest.mock.patch.object(cv.media_preview, "MAX_PREVIEW_FRAMES", 4):
            result = self.node.compare(image_a=items)
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "image")
        self.assertEqual(side["total"], 12)
        self.assertEqual(side["frame_count"], 4)
        self.assertTrue(side["truncated"])
        self.assertTrue(side["mixed_sizes"])
        # 首帧 4x3，逐帧各自独立尺寸（不再统一到最大画布）。
        self.assertEqual((side["width"], side["height"]), (4, 3))
        self.assertEqual(
            [(ref["width"], ref["height"]) for ref in side["images"]],
            [(4, 3), (5, 4), (6, 5), (7, 6)],
        )
        self.assertEqual(len(result["result"][0]), len(items))
        for output_item, input_item in zip(result["result"][0], items):
            self.assertIs(output_item, input_item)

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_nested_list_and_none_items_are_skipped_for_preview(self):
        frame_a = np.full((2, 3, 3), 0.2, dtype=np.float32)
        frame_b = np.full((1, 4, 4, 3), 0.6, dtype=np.float32)
        result = self.node.compare(image_a=[[frame_a, None], [frame_b]])
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "image")
        self.assertEqual(side["total"], 2)
        self.assertEqual(side["frame_count"], 2)
        self.assertEqual((side["width"], side["height"]), (3, 2))
        self.assertTrue(side["mixed_sizes"])
        self.assertEqual(
            [(ref["width"], ref["height"]) for ref in side["images"]],
            [(3, 2), (4, 4)],
        )

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_empty_list_and_zero_frame_batch_return_empty_side(self):
        result = self.node.compare(image_a=[])
        self.assertEqual(result["result"], ([], [None]))
        self.assertEqual(self._payload(result)["a"], {"kind": "empty"})

        result_none = self.node.compare(image_a=[None])
        self.assertEqual(result_none["result"], ([None], [None]))
        self.assertEqual(self._payload(result_none)["a"], {"kind": "empty"})

        result_zero = self.node.compare(image_a=np.zeros((0, 4, 4, 3), dtype=np.float32))
        self.assertEqual(self._payload(result_zero)["a"], {"kind": "empty"})
        self.assertEqual(len(result_zero["result"][0]), 1)

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_invalid_list_frame_returns_side_error_not_raise(self):
        # 容器合法（list）但其中一帧秩非法 → B 类单侧 preview_frame_invalid。
        bad_item = np.zeros((4, 5), dtype=np.float32)
        result = self.node.compare(image_a=[bad_item])
        payload = self._payload(result)
        self._assert_error_side(
            payload["a"], "preview_frame_invalid", start=0, total=0,
            run_id=payload["run_id"],
        )
        self.assertIn("预览帧无效：", payload["a"]["message"])
        self.assertEqual(result["result"][1], [None])
        self.assertEqual(len(result["result"][0]), 1)
        self.assertIs(result["result"][0][0], bad_item)

        # 6D 容器在 list 中同样按帧级错误处理，不抛异常。
        bad_rank6 = np.zeros((1, 1, 2, 2, 2, 3), dtype=np.float32)
        result6 = self.node.compare(image_b=[bad_rank6])
        payload6 = self._payload(result6)
        self._assert_error_side(
            payload6["b"], "preview_frame_invalid", start=0, total=0,
            run_id=payload6["run_id"],
        )
        self.assertIs(result6["result"][1][0], bad_rank6)

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_invalid_top_level_container_raises_value_error(self):
        # A 类节点级契约错误：顶层不是 list / tuple 且不是 ndim ∈ {3, 4} 的 IMAGE。
        for bad in (
            "abc",
            123,
            {"a": 1},
            np.zeros((4, 5), dtype=np.float32),
            np.zeros((1, 1, 2, 2, 2, 3), dtype=np.float32),
            object(),
        ):
            with self.subTest(bad=type(bad).__name__):
                with self.assertRaisesRegex(ValueError, "IMAGE 输入必须是"):
                    self.node.compare(image_a=bad)
                with self.assertRaisesRegex(ValueError, "IMAGE 输入必须是"):
                    self.node.compare(image_b=bad)
        # 顶层校验失败时不会产生 payload（异常终止），也不会误伤另一侧合法输入。
        frame = np.zeros((1, 4, 4, 3), dtype=np.float32)
        with self.assertRaises(ValueError):
            self.node.compare(image_a=frame, image_b="oops")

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
    def test_fps_widget_is_unwrapped_and_applied_to_preview(self):
        batch = np.full((2, 4, 4, 3), 0.5, dtype=np.float32)
        result = self.node.compare(image_a=batch, fps=[12])
        side = self._payload(result)["a"]
        self.assertEqual(side["fps"], 12)
        self.assertEqual(side["duration"], round(2 / 12, 6))

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_invalid_fps_rejected(self):
        frame = np.zeros((1, 4, 4, 3), dtype=np.float32)
        for bad in ([0], [61], ["x"], [24, 30]):
            with self.assertRaises(ValueError):
                self.node.compare(image_a=frame, fps=bad)

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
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
        self.assertEqual(side["kind"], "image")
        self.assertEqual(side["format"], "png_sequence")
        self.assertEqual((side["start"], side["frame_count"], side["total"]), (2, 4, 6))
        self.assertTrue(side["truncated"])
        self.assertEqual(side["duration"], round(4 / 24, 6))
        self.assertEqual(
            [ref["filename"][-8:] for ref in side["images"]],
            ["0001.png", "0002.png", "0003.png", "0004.png"],
        )
        for ref, level in zip(side["images"], levels[2:]):
            _, _, array = _read_png(os.path.join(TEMP_DIR, ref["filename"]))
            expected = int(np.clip(level * 255.0, 0, 255))
            self.assertEqual(array[2, 3].tolist(), [expected] * 3)

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_preview_start_beyond_end_clamps_to_last_frame(self):
        batch = np.zeros((4, 4, 6, 3), dtype=np.float32)
        batch[3] = 1.0
        result = self.node.compare(image_a=batch, preview_start=[99])
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "image")
        self.assertEqual((side["start"], side["total"], side["frame_count"]), (3, 4, 1))
        self.assertEqual(len(side["images"]), 1)
        self.assertIsNone(side["fallback"])
        _, _, array = _read_png(os.path.join(TEMP_DIR, side["filename"]))
        self.assertEqual(int(array[0, 0, 0]), 255)
        self.assertIs(result["result"][0][0], batch)

        # 单帧输入始终按第 1 帧预览。
        single = np.full((1, 4, 6, 3), 0.5, dtype=np.float32)
        single_side = self._payload(self.node.compare(image_a=single, preview_start=[5]))["a"]
        self.assertEqual(
            (single_side["kind"], single_side["start"], single_side["total"]), ("image", 0, 1)
        )

        # 起点落在倒数第 2 帧：窗口剩 2 帧，仍为 PNG 序列。
        last_two = self._payload(self.node.compare(image_a=batch, preview_start=[3]))["a"]
        self.assertEqual(
            (last_two["kind"], last_two["start"], last_two["frame_count"], last_two["total"]),
            ("image", 2, 2, 4),
        )
        self.assertTrue(last_two["truncated"])
        # 起点落在最后一帧：窗口仅 1 帧，仍为 PNG 序列并保留全局总数。
        last_one = self._payload(self.node.compare(image_a=batch, preview_start=[4]))["a"]
        self.assertEqual(
            (last_one["kind"], last_one["start"], last_one["frame_count"], last_one["total"]),
            ("image", 3, 1, 4),
        )

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_invalid_preview_start_rejected(self):
        frame = np.zeros((1, 4, 4, 3), dtype=np.float32)
        for bad in ([0], [-1], [1.5], [True], ["x"], [1, 2]):
            with self.assertRaises(ValueError):
                self.node.compare(image_a=frame, preview_start=bad)

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_image_preview_does_not_depend_on_encoder(self):
        batch = np.zeros((3, 4, 5, 3), dtype=np.float32)
        batch[0] = 0.5
        with unittest.mock.patch.object(
            cv.media_preview, "probe_encoder", return_value=(False, "missing")
        ), unittest.mock.patch.object(
            cv.media_preview, "encode_rgb24_sequence",
            side_effect=AssertionError("IMAGE 预览不应启动编码器"),
        ):
            result = self.node.compare(image_a=batch)
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "image")
        self.assertEqual(side["frame_count"], 3)
        self.assertEqual(len(side["images"]), 3)
        self.assertIsNone(side["fallback"])
        self.assertIs(result["result"][0][0], batch)

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_payload_v3_envelope_shared_run_id_and_distinct_executions(self):
        batch = np.zeros((2, 3, 4, 3), dtype=np.float32)
        frame = np.zeros((1, 3, 4, 3), dtype=np.float32)
        result = self.node.compare(image_a=batch, image_b=frame)
        payload = self._payload(result)
        run_id = payload["run_id"]
        self.assertEqual(payload["version"], 3)
        self.assertRegex(run_id, r"^[0-9a-f]{12}$")
        self.assertEqual(payload["a"]["run_id"], run_id)
        self.assertEqual(payload["b"]["run_id"], run_id)
        self.assertEqual(
            self._run_files(run_id),
            [
                f"adaptive_compare_{run_id}_a_0001.png",
                f"adaptive_compare_{run_id}_a_0002.png",
                f"adaptive_compare_{run_id}_b_0001.png",
            ],
        )
        first_files = set(self._run_files(run_id))
        second = self._payload(self.node.compare(image_a=batch, image_b=frame))
        self.assertNotEqual(second["run_id"], run_id)
        self.assertEqual(second["version"], 3)
        self.assertTrue(first_files.issubset(set(os.listdir(TEMP_DIR))))
        for ref in payload["a"]["images"] + payload["b"]["images"]:
            self.assertTrue(os.path.isfile(os.path.join(TEMP_DIR, ref["filename"])))

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_isolation_matrix_both_sides_normal(self):
        result = self.node.compare(
            image_a=np.full((2, 4, 4, 3), 0.5, dtype=np.float32),
            image_b=np.full((2, 4, 4, 3), 0.25, dtype=np.float32),
        )
        payload = self._payload(result)
        self.assertEqual(payload["a"]["kind"], "image")
        self.assertEqual(payload["b"]["kind"], "image")
        self.assertEqual(payload["a"]["frame_count"], 2)
        self.assertEqual(payload["b"]["frame_count"], 2)

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_isolation_matrix_a_frame_error_b_normal(self):
        bad = np.zeros((2, 4, 4, 5), dtype=np.float32)
        good = np.full((2, 4, 4, 3), 0.5, dtype=np.float32)
        result = self.node.compare(image_a=bad, image_b=good)
        payload = self._payload(result)
        run_id = payload["run_id"]
        self._assert_error_side(
            payload["a"], "preview_frame_invalid", start=0, total=0, run_id=run_id
        )
        self.assertEqual(payload["b"]["kind"], "image")
        self.assertEqual(payload["b"]["frame_count"], 2)
        self.assertIs(result["result"][0][0], bad)
        self.assertIs(result["result"][1][0], good)
        self.assertEqual(
            self._run_files(run_id), [ref["filename"] for ref in payload["b"]["images"]]
        )
        self.assertTrue(all("_a_" not in name for name in self._run_files(run_id)))

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_isolation_matrix_a_normal_b_write_failure(self):
        good = np.full((2, 4, 4, 3), 0.5, dtype=np.float32)
        original = cv.media_preview._save_sequence_frame

        def flaky(array, path, filename, index):
            if "_b_" in filename:
                raise OSError("disk full")
            return original(array, path, filename, index)

        with unittest.mock.patch.object(
            cv.media_preview, "_save_sequence_frame", side_effect=flaky
        ):
            result = self.node.compare(image_a=good, image_b=good)
        payload = self._payload(result)
        run_id = payload["run_id"]
        self.assertEqual(payload["a"]["kind"], "image")
        self.assertEqual(payload["a"]["frame_count"], 2)
        self._assert_error_side(
            payload["b"], "preview_write_failed", start=0, total=2, run_id=run_id
        )
        self.assertIn("PNG 写入失败：disk full", payload["b"]["message"])
        self.assertIs(result["result"][0][0], good)
        self.assertIs(result["result"][1][0], good)
        self.assertEqual(
            self._run_files(run_id), [ref["filename"] for ref in payload["a"]["images"]]
        )

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_isolation_matrix_a_frame_error_b_write_failure(self):
        bad = np.zeros((2, 4, 4, 0), dtype=np.float32)
        good = np.full((2, 4, 4, 3), 0.5, dtype=np.float32)

        def flaky(array, path, filename, index):
            raise OSError("no space")

        with unittest.mock.patch.object(
            cv.media_preview, "_save_sequence_frame", side_effect=flaky
        ):
            result = self.node.compare(image_a=bad, image_b=good)
        payload = self._payload(result)
        run_id = payload["run_id"]
        self._assert_error_side(
            payload["a"], "preview_frame_invalid", start=0, total=0, run_id=run_id
        )
        self._assert_error_side(
            payload["b"], "preview_write_failed", start=0, total=2, run_id=run_id
        )
        self.assertNotEqual(payload["a"]["code"], payload["b"]["code"])
        self.assertIs(result["result"][0][0], bad)
        self.assertIs(result["result"][1][0], good)
        self.assertEqual(self._run_files(run_id), [])

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_isolation_matrix_empty_and_error_or_normal(self):
        good = np.full((2, 4, 4, 3), 0.5, dtype=np.float32)
        result = self.node.compare(image_a=None, image_b=good)
        payload = self._payload(result)
        self.assertEqual(payload["a"], {"kind": "empty"})
        self.assertEqual(payload["b"]["kind"], "image")
        self.assertEqual(result["result"], ([None], [good]))

        bad = np.zeros((2, 4, 4, 5), dtype=np.float32)
        result2 = self.node.compare(image_a=bad, image_b=None)
        payload2 = self._payload(result2)
        self._assert_error_side(
            payload2["a"], "preview_frame_invalid", start=0, total=0,
            run_id=payload2["run_id"],
        )
        self.assertEqual(payload2["b"], {"kind": "empty"})
        self.assertIs(result2["result"][0][0], bad)
        self.assertEqual(result2["result"][1], [None])

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_cleanup_called_with_temp_dir_and_keep_run_id(self):
        frame = np.zeros((1, 4, 4, 3), dtype=np.float32)
        with unittest.mock.patch.object(
            cv.media_preview, "cleanup_expired_sequences", return_value=0
        ) as cleanup:
            result = self.node.compare(image_a=frame)
        payload = self._payload(result)
        self.assertEqual(payload["a"]["kind"], "image")
        cleanup.assert_called_once_with(TEMP_DIR, keep_run_id=payload["run_id"])

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_cleanup_exception_does_not_affect_result(self):
        frame = np.zeros((1, 4, 4, 3), dtype=np.float32)
        with unittest.mock.patch.object(
            cv.media_preview,
            "cleanup_expired_sequences",
            side_effect=RuntimeError("cleanup boom"),
        ):
            result = self.node.compare(image_a=frame)
        payload = self._payload(result)
        self.assertEqual(payload["a"]["kind"], "image")
        self.assertEqual(payload["a"]["frame_count"], 1)
        self.assertIs(result["result"][0][0], frame)

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_capacity_enforced_with_temp_dir_and_keep_run_id(self):
        frame = np.zeros((1, 4, 4, 3), dtype=np.float32)
        with unittest.mock.patch.object(
            cv.media_preview, "enforce_sequence_capacity",
            return_value={"removed_groups": 0},
        ) as enforce:
            result = self.node.compare(image_a=frame)
        payload = self._payload(result)
        self.assertEqual(payload["a"]["kind"], "image")
        enforce.assert_called_once_with(TEMP_DIR, keep_run_id=payload["run_id"])

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_capacity_exception_does_not_affect_result(self):
        frame = np.zeros((1, 4, 4, 3), dtype=np.float32)
        with unittest.mock.patch.object(
            cv.media_preview,
            "enforce_sequence_capacity",
            side_effect=RuntimeError("capacity boom"),
        ), self.assertLogs(cv.logger, level="WARNING") as logs:
            result = self.node.compare(image_a=frame)
        payload = self._payload(result)
        self.assertEqual(payload["a"]["kind"], "image")
        self.assertEqual(payload["a"]["frame_count"], 1)
        self.assertTrue(any("capacity boom" in line for line in logs.output))

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_expired_sequence_files_cleaned_on_execution(self):
        doomed = f"adaptive_compare_{'deadbeef0001'}_a_0001.png"
        doomed_path = os.path.join(TEMP_DIR, doomed)
        with open(doomed_path, "wb") as handle:
            handle.write(b"x")
        old = time.time() - cv.media_preview.SEQUENCE_TTL_SECONDS - 50
        os.utime(doomed_path, (old, old))
        fresh = f"adaptive_compare_{'deadbeef0002'}_a_0001.png"
        fresh_path = os.path.join(TEMP_DIR, fresh)
        with open(fresh_path, "wb") as handle:
            handle.write(b"x")

        frame = np.zeros((1, 4, 4, 3), dtype=np.float32)
        result = self.node.compare(image_a=frame)
        payload = self._payload(result)
        self.assertFalse(os.path.exists(doomed_path))
        self.assertTrue(os.path.exists(fresh_path))
        for ref in payload["a"]["images"]:
            self.assertTrue(os.path.isfile(os.path.join(TEMP_DIR, ref["filename"])))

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
        with open(os.path.join(ROOT, "web", "compare_logic.js"), encoding="utf-8") as handle:
            cls.logic_source = handle.read()

    def _slice(self, start_token, end_token):
        start = self.source.index(start_token)
        end = self.source.index(end_token, start)
        return self.source[start:end]

    def _logic_slice(self, start_token, end_token):
        start = self.logic_source.index(start_token)
        end = self.logic_source.index(end_token, start)
        return self.logic_source[start:end]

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

    def test_payload_v3_media_layer_and_playback_contract(self):
        # payload v3：按侧 kind 区分 empty / image（PNG 序列 / 旧单图）/ video / error，并兼容 v1 images。
        for token in (
            'kind: "video"',
            'kind: "image"',
            'rawKind === "error"',
            "Array.isArray(side.images)",
            "source_width",
            "downscaled",
            "mixed_sizes",
            "frame_count",
            'format === "png_sequence"',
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
        # 播放器：VIDEO 仍以 <video> 为主时钟并按时间同步；PNG 序列由序列时钟驱动。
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
            "videoUnavailable: (total, start = 0) => (",
            "canvas.toBlob",
            "sequenceClockTime",
            "tickSequence",
        ):
            self.assertIn(token, self.source)
        # 旧 IMAGE 视频预览文案已移除（仅 VIDEO 侧保留降级 / 错误文案）。
        for token in (
            "视频预览已缩小",
            "已按黑底居中",
            "mixedSizes",
            "downscaledTitle",
        ):
            self.assertNotIn(token, self.source)
        # 不再使用整块错误遮罩；舞台无圆角。
        self.assertNotIn("atc-error", self.source)

    # ---- 2.8.0 规格 §10.2（1–6、8）新增前端契约 ----

    def test_normalize_side_v3_fields_contract(self):
        # §10.2-1：新 payload 补齐 frame_count / fps / duration / truncated / mixed_sizes / format。
        for token in (
            "function normalizeSide(side) {",
            "function emptySide() {",
            'if (!side || typeof side !== "object") return emptySide();',
            "const explicitCount = Number(side.frame_count);",
            "const frameCount = Number.isFinite(explicitCount) && explicitCount > 0",
            "const fps = Number.isFinite(fpsRaw) && fpsRaw > 0 ? fpsRaw : 24;",
            "const start = Math.max(0, Math.floor(Number(side.start) || 0));",
            "const truncated = Boolean(side.truncated) || start > 0 || total > start + frameCount;",
            "duration: frameCount / fps,",
            "mixed_sizes: Boolean(side.mixed_sizes),",
            'const format = typeof side.format === "string" ? side.format : "";',
            "format,",
            "ref: images[0],",
            "width: images[0].width,",
            "height: images[0].height,",
            "shown: images.length,",
        ):
            self.assertIn(token, self.source)
        # 旧 v2 兼容：单图 payload 无 images 时由平铺 filename 构造单帧；无 format 保持空串（legacy）。
        legacy_image = self._slice(
            "const list = Array.isArray(side.images) ? side.images : [];",
            "const format = typeof side.format",
        )
        self.assertIn('if (!images.length && typeof side.filename === "string" && side.filename) {', legacy_image)
        self.assertIn("images.push({", legacy_image)
        self.assertIn("if (!images.length) return emptySide();", legacy_image)
        # video payload 兼容：保留 source_width / downscaled，缺省 duration 由 frame_count / fps 回退。
        video_block = self._slice('if (rawKind === "video") {', 'if (rawKind !== "image") return emptySide();')
        for token in (
            "source_width: Math.max(width, Number(side.source_width) || width),",
            "downscaled: Boolean(side.downscaled),",
            "frame_count: frameCount,",
            "fps,",
            "duration,",
            "truncated: Boolean(side.truncated) || start > 0 || total > start + frameCount,",
            "mixed_sizes: Boolean(side.mixed_sizes),",
        ):
            self.assertIn(token, video_block)
        # error payload：code / message / start / total / run_id，truncated 固定 true。
        error_block = self._slice('if (rawKind === "error") {', 'if (rawKind === "video") {')
        for token in (
            'kind: "error",',
            'code: typeof side.code === "string" ? side.code : "error",',
            'message: typeof side.message === "string" ? side.message : "",',
            "start,",
            "total: Math.max(start, Math.floor(Number(side.total) || 0)),",
            "truncated: true,",
            'run_id: typeof side.run_id === "string" ? side.run_id : "",',
        ):
            self.assertIn(token, error_block)
        # 空 payload / 未知 kind 回退 emptySide；fallback 仅透传对象。
        self.assertIn('if (rawKind !== "image") return emptySide();', self.source)
        self.assertIn("const fallback = side.fallback && typeof side.fallback === \"object\"", self.source)
        self.assertIn('code: String(side.fallback.code || "encode_failed"),', self.source)
        self.assertIn("if (!images.length) return emptySide();", self.source)

    def test_media_adapter_priority_contract(self):
        # §10.2-2：四级适配器判别优先级：video → image_sequence → legacy_image → empty/error。
        resolve = self._slice(
            "function resolveSideMedia(payload) {",
            "function sideErrorText(strings, sideData) {",
        )
        for token in (
            'if (!payload || typeof payload !== "object") return "empty";',
            'if (payload.kind === "video") return payload.ref ? "video" : "empty";',
            'if (payload.kind === "error") return "error";',
            'if (payload.kind === "image") {',
            'if (!payload.images.length) return "empty";',
            'return payload.format === "png_sequence" ? "image_sequence" : "legacy_image";',
            'return "empty";',
        ):
            self.assertIn(token, resolve)
        # video 判别先于 format；缺 ref 的 video 归一化为 empty；error 独立于 image。
        self.assertLess(
            resolve.index('if (payload.kind === "video") return payload.ref ? "video" : "empty";'),
            resolve.index('return payload.format === "png_sequence" ? "image_sequence" : "legacy_image";'),
        )
        self.assertLess(
            resolve.index('if (payload.kind === "error") return "error";'),
            resolve.index('if (payload.kind === "image") {'),
        )
        adapter = self._slice("function createSideAdapter(side, payload) {", "const nowMs = () => (")
        for token in (
            "const media = resolveSideMedia(payload);",
            'const isSequence = media === "image_sequence";',
            'const isVideo = media === "video";',
            'const isImage = isSequence || media === "legacy_image";',
            'if (isImage) return "image";',
            'if (isVideo) return "video";',
            'return media === "error" ? "error" : "empty";',
            "isSequence: () => isSequence,",
            "isVideo: () => isVideo,",
            "isImage,",
            "if (isVideo) return payload.ref || null;",
            "if (!isImage) return null;",
            "seekToIndex,",
            "isPlayable,",
            "refFor,",
        ):
            self.assertIn(token, adapter)
        # VIDEO 编码降级（kind=image + fallback，无 format）：落 legacy 单图，单帧 isPlayable() === false。
        playable_block = self._slice("const isPlayable = () => {", "return {\n      side,")
        for token in (
            "if (!(isVideo || isSequence)) return false;",
            "if (state.stale[side] || state.mediaError[side]) return false;",
            "if (!(frameCount() > 1)) return false;",
            "if (isVideo) return Boolean(payload.ref);",
            "return true;",
        ):
            self.assertIn(token, playable_block)
        # 不进入序列时钟（仅 isSequence 且可播放才参与）。
        self.assertIn(
            "const usesSequenceClock = () => playableSides().some((side) => adapterFor(side).isSequence());",
            self.source,
        )

    def test_single_frame_sequence_adapter_contract(self):
        # §10.2-3：单帧序列 frameCount()===1 → isPlayable()===false、不显示播放条，但 refFor(0) 可访问。
        self.assertIn(
            'const playableSides = () => ["a", "b"].filter((side) => adapterFor(side).isPlayable());',
            self.source,
        )
        ref_for = self._slice("const refFor = (index) => {", "const seekToIndex = (index) => {")
        for token in (
            "if (isVideo) return payload.ref || null;",
            "if (!isImage) return null;",
            "if (!payload.images.length) return null;",
            "const target = clamp(Math.round(Number(index) || 0), 0, payload.images.length - 1);",
            "return payload.images[target] || null;",
        ):
            self.assertIn(token, ref_for)
        playable = self._slice("const isPlayable = () => {", "return {\n      side,")
        for token in (
            "if (!(isVideo || isSequence)) return false;",
            "if (!(frameCount() > 1)) return false;",
            "return true;",
        ):
            self.assertIn(token, playable)
        # 单帧 PNG 仍是 kind image（不被归一化为 empty）：normalizeSide 仅在 images 为空时返回 emptySide。
        normalize = self._slice("function normalizeSide(side) {", "function normalizePayload(raw) {")
        self.assertIn("if (!images.length) return emptySide();", normalize)
        self.assertIn("const explicitCount = Number(side.frame_count);", normalize)
        self.assertNotIn("frameCount > 1) return emptySide()", normalize)
        self.assertNotIn("frameCount === 1) return emptySide()", normalize)

    def test_sequence_clock_and_playback_contract(self):
        # §10.2-4：sequencePlayback 配置、播放条条件、rAF + performance.now()、整数帧边界。
        for token in (
            "sequencePlayback: true,",
            "sequencePlayback: false,",
            'const playableSides = () => ["a", "b"].filter((side) => adapterFor(side).isPlayable());',
            "const usesSequenceClock = () => playableSides().some((side) => adapterFor(side).isSequence());",
            "const nowMs = () => (",
            'typeof performance !== "undefined" && performance.now ? performance.now() : Date.now()',
            "requestAnimationFrame(tick)",
            "return p.anchorTime + elapsed * p.speed;",
        ):
            self.assertIn(token, self.source)
        # 断言不再依赖弃用的 videoSides()。
        self.assertNotIn("function videoSides(", self.source)
        self.assertNotIn("const videoSides =", self.source)
        # 帧索引：min(floor(t*fps + 1e-6), count-1)，不读取 duration；公式已抽到 compare_logic.js。
        self.assertIn('import "./compare_logic.js";', self.source)
        self.assertIn("const ATCCompareLogic = globalThis.ATCCompareLogic;", self.source)
        frame_index = self._slice(
            "const sequenceFrameIndex = (t, fps, count) =>",
            "const sequenceClockTime = () => {",
        )
        self.assertIn("ATCCompareLogic.sequenceFrameIndex(t, fps, count)", frame_index)
        self.assertNotIn("duration", frame_index)
        logic_frame_index = self._logic_slice(
            "function sequenceFrameIndex(time, fps, count) {",
            "function loopWrapTime(time, fps, maxFrames) {",
        )
        for token in (
            "if (!(count > 0)) return 0;",
            "return Math.min(Math.max(0, Math.floor(time * fps + 1e-6)), count - 1);",
        ):
            self.assertIn(token, logic_frame_index)
        self.assertNotIn("duration", logic_frame_index)
        logic_wrap = self._logic_slice(
            "function loopWrapTime(time, fps, maxFrames) {",
            "function sequenceEvictionKeys(entries, protectedKeys, limit) {",
        )
        for token in (
            "const loopSeconds = maxFrames / fps;",
            "return ((time % loopSeconds) + loopSeconds) % loopSeconds;",
        ):
            self.assertIn(token, logic_wrap)
        # tickSequence：performance.now() 锚点推进 + 整数帧边界判定，不读取 duration / duration()。
        tick_seq = self._slice("const tickSequence = (sides) => {", "const tick = () => {")
        for token in (
            "const now = nowMs();",
            "const elapsed = Math.max(0, now - state.playback.anchorWall) / 1000;",
            "const t = state.playback.anchorTime + elapsed * state.playback.speed;",
            "let raw = ATCCompareLogic.sequenceFrameIndex(t, fps, maxFrames + 1);",
            "if (raw >= maxFrames) {",
            "if (state.playback.loop) {",
            "const wrapped = ATCCompareLogic.loopWrapTime(t, fps, maxFrames);",
            "state.playback.anchorTime = wrapped;",
            "state.playback.anchorWall = now;",
            "state.playback.clockTime = wrapped;",
            "raw = ATCCompareLogic.sequenceFrameIndex(wrapped, fps, maxFrames);",
            "const lastFrame = maxFrames - 1;",
            "state.playback.playing = false;",
            "applySequenceTimelineFrame(lastFrame);",
            "renderChrome();",
            "const frame = clamp(raw, 0, maxFrames - 1);",
            "applySequenceTimelineFrame(frame);",
        ):
            self.assertIn(token, tick_seq)
        for token in ("sideDuration", "payload.duration", ".duration()", "playbackDuration"):
            self.assertNotIn(token, tick_seq)
        # 播放条显示时长在序列分支用 maxFrames / fps，仅作展示，不作为帧边界依据。
        self.assertIn(
            "const frames = independentPlayback() ? barFrameCount(sides) : playbackFrameCount(sides);",
            self.source,
        )
        self.assertIn("return frames / timelineFps();", self.source)
        # 联动短侧停末帧：min(raw, frameCount - 1)；独立态只驱动主控侧。
        timeline_frame = self._slice(
            "const applySequenceTimelineFrame = (frame) => {",
            "const currentPlaybackFrame = () => {",
        )
        for token in (
            "const independent = independentPlayback();",
            "const master = barMaster(sides);",
            "if (independent && side !== master) continue;",
            "setSequenceFrameIndex(side, Math.min(Math.max(0, Math.round(frame)), count - 1));",
        ):
            self.assertIn(token, timeline_frame)
        # 独立态暂停时主控侧索引优先；序列时钟统一走 sequenceClockTime()。
        master_time = self._slice("const masterTime = () => {", "const frameSeekTime = ")
        for token in (
            "if (usesSequenceClock()) {",
            "if (independentPlayback() && !state.playback.playing) {",
            "if (adapter.isSequence()) return adapter.currentIndex() / sideFps(master);",
            "return sequenceClockTime();",
        ):
            self.assertIn(token, master_time)
        # visibilitychange 重新锚定（anchorWall 重置，不把后台时间计入进度）。
        visibility = self._slice(
            "const handleVisibilityChange = () => {",
            'document.addEventListener("visibilitychange", handleVisibilityChange);',
        )
        for token in (
            "if (!usesSequenceClock()) return;",
            "if (document.hidden) {",
            "stopTicking();",
            "state.playback.hiddenResume = true;",
            "state.playback.hiddenResume = false;",
            "state.playback.anchorWall = nowMs();",
            "if (state.playback.playing) startTicking();",
        ):
            self.assertIn(token, visibility)
        self.assertIn('document.addEventListener("visibilitychange", handleVisibilityChange);', self.source)
        self.assertIn('document.removeEventListener("visibilitychange", handleVisibilityChange);', self.source)

    def test_sequence_loader_scheduling_contract(self):
        # §10.2-5：加载器状态、取消、校验、缓存跨代复用、预取与淘汰。
        for token in (
            "const SEQUENCE_CACHE_LIMIT = 4;",
            "const SEQUENCE_PREFETCH_LIMIT = 2;",
        ):
            self.assertIn(token, self.source)
        loader = self._slice(
            "const createSequenceLoader = (side) => ({",
            'state.loaders.a = createSequenceLoader("a");',
        )
        for token in (
            "targetIndex: -1,",
            "targetGeneration: 0,",
            "nextRequestId: 0,",
            "foreground: null,",
            "prefetch: new Map(),",
            "cache: new Map(),",
            "displayedIndex: -1,",
            "displayedImage: null,",
        ):
            self.assertIn(token, loader)
        # 不存在单一 loader.requestId 字段。
        self.assertNotIn("    requestId:", loader)
        self.assertNotIn("loader.requestId", self.source)
        release = self._slice("const releaseImage = (img) => {", "const cancelForegroundRequest = (loader) => {")
        for token in ("img.onload = null;", "img.onerror = null;", 'img.src = "";'):
            self.assertIn(token, release)
        cancel_fg = self._slice(
            "const cancelForegroundRequest = (loader) => {",
            "const cancelPrefetchRequest = (loader, request) => {",
        )
        for token in (
            "const request = loader.foreground;",
            "if (!request) return;",
            "loader.foreground = null;",
            "releaseImage(request.img);",
        ):
            self.assertIn(token, cancel_fg)
        cancel_prefetch = self._slice(
            "const cancelPrefetchRequest = (loader, request) => {",
            "const cancelAllPrefetches = (loader) => {",
        )
        for token in ("loader.prefetch.delete(request.requestId);", "releaseImage(request.img);"):
            self.assertIn(token, cancel_prefetch)
        cancel_all = self._slice(
            "const cancelAllPrefetches = (loader) => {",
            "const cacheGetReady = (loader, index) => {",
        )
        for token in (
            "for (const request of Array.from(loader.prefetch.values())) {",
            "cancelPrefetchRequest(loader, request);",
            "loader.prefetch.clear();",
        ):
            self.assertIn(token, cancel_all)
        # 缓存项不保存 / 不比较 targetGeneration；只接受 ready 且带 img 的项。
        cache_get = self._slice(
            "const cacheGetReady = (loader, index) => {",
            "const evictSequenceCache = (loader) => {",
        )
        for token in (
            "const entry = loader.cache.get(index);",
            'if (!entry || entry.state !== "ready" || !entry.img) return null;',
            "return entry;",
        ):
            self.assertIn(token, cache_get)
        self.assertNotIn("targetGeneration", cache_get)
        evict = self._slice(
            "const evictSequenceCache = (loader) => {",
            'const cacheSetEntry = (side, index, img, entryState = "ready") => {',
        )
        for token in (
            "if (loader.cache.size <= SEQUENCE_CACHE_LIMIT) return;",
            "const entries = Array.from(loader.cache.keys(), (index) => ({",
            "key: index,",
            "lastUsed: -Math.abs(index - loader.targetIndex),",
            "const victims = ATCCompareLogic.sequenceEvictionKeys(",
            "[loader.targetIndex, loader.displayedIndex],",
            "SEQUENCE_CACHE_LIMIT,",
            "for (const victim of victims) {",
            "const entry = loader.cache.get(victim);",
            "if (!entry) continue;",
            "loader.cache.delete(victim);",
            "if (entry?.img && entry.img !== loader.displayedImage) {",
            "releaseImage(entry.img);",
        ):
            self.assertIn(token, evict)
        self.assertNotIn("targetGeneration", evict)
        cache_set = self._slice(
            'const cacheSetEntry = (side, index, img, entryState = "ready") => {',
            "const clearSequenceLoader = (side) => {",
        )
        for token in (
            "if (!loader || !adapter.isSequence()) return;",
            "if (index < 0 || index >= adapter.frameCount()) return;",
            "loader.cache.set(index, { img, state: entryState });",
            "evictSequenceCache(loader);",
        ):
            self.assertIn(token, cache_set)
        self.assertNotIn("targetGeneration", cache_set)
        # 前台请求：目标变化递增 generation、取消旧前台与全部预取；命中缓存直接显示并清加载态。
        request = self._slice(
            "const requestSequenceFrame = (side, index) => {",
            "// 从时间换算窗口内帧索引",
        )
        for token in (
            "const changed = loader.targetIndex !== target;",
            "loader.targetIndex = target;",
            "loader.targetGeneration += 1;",
            "cancelForegroundRequest(loader);",
            "cancelAllPrefetches(loader);",
            "const cached = cacheGetReady(loader, target);",
            "const requestId = ++loader.nextRequestId;",
            "const img = new Image();",
            'img.decoding = "async";',
            "loader.foreground = request;",
            "setSideLoading(side, true);",
            "if (!current || state.payload[side] !== payloadToken) return;",
            "if (request.generation !== current.targetGeneration) return;",
            "if (!current.foreground || request.requestId !== current.foreground.requestId) return;",
            "if (request.index !== current.targetIndex) return;",
            "current.foreground = null;",
            'cacheSetEntry(side, request.index, img, "ready");',
            "commitDisplay(side, request.index, img);",
            "handleSequenceFrameError(side);",
            "img.src = mediaUrl(adapter.refFor(target));",
        ):
            self.assertIn(token, request)
        # 前台三项校验在 onload / onerror 各出现一次；payload 失效校验在回调开头。
        self.assertEqual(request.count("if (request.generation !== current.targetGeneration) return;"), 2)
        self.assertEqual(
            request.count("if (!current.foreground || request.requestId !== current.foreground.requestId) return;"),
            2,
        )
        self.assertEqual(request.count("if (request.index !== current.targetIndex) return;"), 2)
        self.assertGreaterEqual(
            request.count("if (!current || state.payload[side] !== payloadToken) return;"),
            2,
        )
        # 缓存命中路径：先取消旧前台、直接提交显示、清加载态，不再发起新前台 Image。
        cache_hit = self._slice(
            "const cached = cacheGetReady(loader, target);",
            "if (loader.displayedIndex === target && !loader.foreground) {",
        )
        for token in (
            "if (cached) {",
            "cancelForegroundRequest(loader);",
            "commitDisplay(side, target, cached.img);",
            "setSideLoading(side, false);",
            "renderChrome();",
            "schedulePrefetch(side);",
            "return;",
        ):
            self.assertIn(token, cache_hit)
        self.assertNotIn("new Image()", cache_hit)
        # 预取：Map 键 requestId、最多 2 个；仅 generation + prefetch.get(requestId) 两项校验；
        # 成功只入缓存，失败仅移除在途请求（不占缓存槽位），均不触 DOM / dataset.src / 加载态。
        prefetch = self._slice(
            "const startPrefetchRequest = (side, index) => {",
            "const schedulePrefetch = (side) => {",
        )
        for token in (
            "const requestId = ++loader.nextRequestId;",
            "const request = { generation: loader.targetGeneration, requestId, index, img };",
            "const payloadToken = state.payload[side];",
            "loader.prefetch.set(requestId, request);",
            "if (request.generation !== current.targetGeneration) return;",
            "if (current.prefetch.get(request.requestId) !== request) return;",
            "current.prefetch.delete(request.requestId);",
            'cacheSetEntry(side, request.index, img, "ready");',
            "img.src = mediaUrl(adapter.refFor(index));",
        ):
            self.assertIn(token, prefetch)
        self.assertNotIn('cacheSetEntry(side, request.index, null, "failed");', prefetch)
        self.assertEqual(prefetch.count("current.prefetch.delete(request.requestId);"), 2)
        self.assertEqual(prefetch.count("if (current.prefetch.get(request.requestId) !== request) return;"), 2)
        self.assertEqual(prefetch.count("if (request.generation !== current.targetGeneration) return;"), 2)
        for token in ("commitDisplay", "active.dataset.src", "image.dataset.src", "setSideLoading", "renderChrome", "foreground"):
            self.assertNotIn(token, prefetch)
        desired = self._slice(
            "const desiredPrefetchIndexes = (side, target) => {",
            "const startPrefetchRequest = (side, index) => {",
        )
        for token in (
            "if (!adapter || !adapter.isPlayable()) return [];",
            "const offsets = state.playback.playing ? [target + 1, target + 2] : [target - 1, target + 1];",
            "if (index === target) continue;",
        ):
            self.assertIn(token, desired)
        schedule = self._slice(
            "const schedulePrefetch = (side) => {",
            "const refreshSequencePrefetch = () => {",
        )
        for token in (
            "if (!adapter || !adapter.isSequence()) return;",
            "if (state.stale[side] || state.mediaError[side]) {",
            "cancelAllPrefetches(loader);",
            "if (!adapter.isPlayable() || loader.targetIndex < 0) {",
            "if (!desired.includes(request.index)) cancelPrefetchRequest(loader, request);",
            "if (loader.prefetch.size >= SEQUENCE_PREFETCH_LIMIT) break;",
            "if (loader.foreground && loader.foreground.index === index) continue;",
            "if (loader.cache.has(index)) continue;",
            "startPrefetchRequest(side, index);",
        ):
            self.assertIn(token, schedule)
        self.assertIn("if (adapter.isSequence()) schedulePrefetch(side);", self.source)
        # 清理边界：clearSequenceLoader 释放全部在途 / 缓存并递增 generation；payload 替换 / stale / dispose 均清缓存。
        clear_loader = self._slice(
            "const clearSequenceLoader = (side) => {",
            "const setSideLoading = (side, loading) => {",
        )
        for token in (
            "cancelForegroundRequest(loader);",
            "cancelAllPrefetches(loader);",
            "loader.cache.clear();",
            "loader.displayedIndex = -1;",
            "loader.displayedImage = null;",
            "loader.targetIndex = -1;",
            "loader.targetGeneration += 1;",
            "state.loading[side] = false;",
        ):
            self.assertIn(token, clear_loader)
        clear_side = self._slice(
            "const clearSide = (side, {",
            "if (state.playback.playing && !playableSides().length)",
        )
        for token in ("clearSequenceLoader(side);", "setSideLoading(side, false);"):
            self.assertIn(token, clear_side)
        set_payload = self._slice(
            "const setPayload = (raw, { resetIndex = false } = {}) => {",
            "const splitFromPointer = ",
        )
        for token in (
            "const startChanged = [\"a\", \"b\"].some(",
            "if (resetIndex || startChanged) {",
            'const sequencePayload = ["a", "b"].some((side) => (',
            "if (videoReplaced || sequencePayload) {",
            'for (const side of ["a", "b"]) clearSequenceLoader(side);',
            "state.playback.clockTime = 0;",
            "state.playback.anchorTime = 0;",
            "state.playback.anchorWall = 0;",
            "state.payload = nextPayload;",
            "rebuildAdapters();",
            "if (sequencePayload) {",
            "const time = index / timelineFps();",
            "state.playback.clockTime = time;",
            "state.playback.anchorTime = time;",
            "state.loading = { a: false, b: false };",
            'requestSequenceFrame("a", state.indexA);',
            'requestSequenceFrame("b", state.indexB);',
        ):
            self.assertIn(token, set_payload)
        self.assertLess(
            set_payload.index("rebuildAdapters();"),
            set_payload.index("const time = index / timelineFps();"),
        )
        restore = self._slice("const restoreFromProperties = () => {", "Object.assign(state, {")
        for token in (
            "state.playback.clockTime = 0;",
            "state.playback.anchorTime = 0;",
            "state.playback.anchorWall = 0;",
            "state.playback.hiddenResume = false;",
            "clearSequenceLoader(side);",
            "rebuildAdapters();",
        ):
            self.assertIn(token, restore)
        dispose = self._slice(
            "dispose: () => {",
            "  // 载入工作流时恢复上次运行留下的预览元数据与显示状态。",
        )
        for token in (
            'document.removeEventListener("visibilitychange", handleVisibilityChange);',
            "state.playback.hiddenResume = false;",
            "clearSequenceLoader(side);",
        ):
            self.assertIn(token, dispose)
        # 加载态 DOM / 文案：caption 内 .atc-loading，文案 strings.loading，aria-busy。
        for token in (
            'loading = createEl("span", "atc-loading")',
            "loading.hidden = true;",
            'loading.setAttribute("aria-live", "polite")',
            "return { el, meta, loading, batch, prev, count, next };",
            'loading: "加载中…",',
            'loading: "Loading…",',
        ):
            self.assertIn(token, self.source)
        loading_fn = self._slice(
            "const setSideLoading = (side, loading) => {",
            "// 只有通过前台三项校验或缓存命中时才更新 DOM；预取不调用本函数。",
        )
        for token in (
            "state.loading[side] = Boolean(loading);",
            'badge.textContent = state.loading[side] ? getStrings().loading : "";',
            "badge.hidden = !state.loading[side];",
            'state.captions[side].el.classList.toggle("is-loading", state.loading[side]);',
            'state.captions[side].el.setAttribute("aria-busy", state.loading[side] ? "true" : "false");',
        ):
            self.assertIn(token, loading_fn)
        # 显示提交：只在通过校验 / 缓存命中时写入 DOM；复用 applySequenceDisplay 的显隐判定，
        # 不覆盖非活动 <img> 的 hidden 状态。
        commit = self._slice(
            "const commitDisplay = (side, index, img) => {",
            "const handleSequenceFrameError = (side) => {",
        )
        for token in (
            "loader.displayedIndex = index;",
            "loader.displayedImage = img || null;",
            'const canCompare = Boolean(currentRef("a") && currentRef("b"));',
            'const isSplitMode = state.mode === "side_by_side" || state.mode === "top_bottom";',
            "applySequenceDisplay(side, !canCompare || !isSplitMode);",
            "setSideLoading(side, false);",
        ):
            self.assertIn(token, commit)
        self.assertNotIn("image.hidden = false;", commit)
        display = self._slice(
            "const applySequenceDisplay = (side, overlayMode) => {",
            "const resetSideDownload = (side) => {",
        )
        for token in (
            "inactive.hidden = true;",
            "const img = loader?.displayedImage;",
            "active.hidden = true;",
            'active.removeAttribute("src");',
        ):
            self.assertIn(token, display)

    def test_sequence_download_contract(self):
        # §10.2-6：IMAGE 直接 fetch 原始 PNG（无 Canvas / toBlob）；VIDEO 仍 Canvas 导出。
        download = self._slice(
            "const downloadCurrentFrame = async (side) => {",
            'for (const side of ["a", "b"]) {\n    const button = state.downloadButtons[side].button;',
        )
        for token in (
            'if (sideData.kind === "video") {',
            'const response = await fetch(mediaUrl(ref), { cache: "no-store" });',
            "if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);",
            "blob = await response.blob();",
            "const multiple = frameCount > 1 || sideData.total > 1;",
            '? `image-${side}_${String(startOffset + index + 1).padStart(2, "0")}.png`',
            ": `image-${side}.png`;",
            "canvas.toBlob",
            '`image-${side}_frame_${String(startOffset + frameIndex + 1).padStart(4, "0")}.png`',
        ):
            self.assertIn(token, download)
        image_branch = self._slice(
            "      } else {\n        // IMAGE（PNG 序列 / legacy 单图）",
            "const url = URL.createObjectURL(blob);",
        )
        for token in ("fetch(mediaUrl(ref)", "response.blob()", "image-${side}", "image-${side}.png"):
            self.assertIn(token, image_branch)
        for token in ("canvas", "getContext", "drawImage", "toBlob"):
            self.assertNotIn(token, image_branch)
        # 下载提示按 kind 区分：IMAGE 为原始分辨率 PNG，VIDEO 为视频预览帧。
        for token in (
            "downloadTitle: (side) => `下载 ${side.toUpperCase()} 当前帧（PNG，原始分辨率）`,",
            "downloadTitle: (side) => `Download the current ${side.toUpperCase()} frame as PNG (original resolution)`,",
            "downloadVideoTitle: (side) => `下载 ${side.toUpperCase()} 当前预览帧（PNG，来自视频预览）`,",
            "downloadVideoTitle: (side) => `Download the current ${side.toUpperCase()} preview frame as PNG (from the video preview)`,",
            "downloadFromSequenceFile: true,",
            "downloadFromSequenceFile: false,",
            "? strings.downloadVideoTitle(side)",
            ": strings.downloadTitle(side)));",
        ):
            self.assertIn(token, self.source)

    def test_sequence_copy_and_error_mapping_contract(self):
        # §10.2-8：清理契约——IMAGE 多帧不再出现旧视频文案；fpsTitle 更新；三类错误码映射；加载态文案。
        for token in (
            "视频预览已缩小",
            "已按黑底居中",
            "mixedSizes",
            "downscaledTitle",
        ):
            self.assertNotIn(token, self.source)
        # 「视频预览不可用」仅保留在 VIDEO 编码降级（kind=image + fallback）提示分支，不用于 PNG 序列。
        notice = self._slice(
            "const updateNotice = () => {",
            "const playbackMaster = (sides = playableSides()) =>",
        )
        self.assertIn('if (sideData.kind === "image" && sideData.fallback) {', notice)
        self.assertEqual(notice.count("strings.videoUnavailable("), 1)
        fallback_branch = self._slice(
            "      // VIDEO 编码降级产生的单帧 PNG（kind=image + fallback）：保留 VIDEO 降级提示。",
            '      if (sideData.kind === "image" && sideData.format === "png_sequence") {',
        )
        self.assertIn("strings.videoUnavailable(sideData.total, sideData.start || 0)", fallback_branch)
        # fpsTitle 更新为「多帧预览」措辞。
        for token in (
            'fpsTitle: "多帧预览帧率（1–60），仅影响多帧预览的播放速度；修改后需重新运行工作流",',
            'fpsTitle: "Playback fps for multi-frame preview (1–60); only affects preview playback speed; re-run after changing",',
        ):
            self.assertIn(token, self.source)
        # 三类错误码映射到各自文案。
        for token in (
            'sideErrorWriteFailed: (message) => (message ? `预览 PNG 写入失败：${message}` : "预览 PNG 写入失败"),',
            'sideErrorFrameInvalid: (message) => (message ? `预览帧无效：${message}` : "预览帧无效"),',
            'sideErrorPreviewFailed: (message) => (message ? `预览生成失败：${message}` : "预览生成失败"),',
            'sideErrorWriteFailed: (message) => (message ? `Failed to write preview PNG: ${message}` : "Failed to write preview PNG"),',
            'sideErrorFrameInvalid: (message) => (message ? `Invalid preview frame: ${message}` : "Invalid preview frame"),',
            'sideErrorPreviewFailed: (message) => (message ? `Preview generation failed: ${message}` : "Preview generation failed"),',
        ):
            self.assertIn(token, self.source)
        mapping = self._slice("function sideErrorText(strings, sideData) {", "function mediaUrl(ref) {")
        for token in (
            'if (sideData.code === "preview_write_failed") return strings.sideErrorWriteFailed(sideData.message);',
            'if (sideData.code === "preview_frame_invalid") return strings.sideErrorFrameInvalid(sideData.message);',
            'if (sideData.code === "preview_failed") return strings.sideErrorPreviewFailed(sideData.message);',
            "return strings.sideError(sideData.message);",
        ):
            self.assertIn(token, mapping)
        # 新文案：加载态、混合帧尺寸标题、加载中提示（中英文）。
        for token in (
            'loading: "加载中…",',
            'loading: "Loading…",',
            'mixedTitle: "帧尺寸不一致",',
            'mixedTitle: "Mixed frame sizes",',
            'stale: "预览已失效，请重新运行工作流。",',
            'stale: "Preview expired. Please run the workflow again.",',
        ):
            self.assertIn(token, self.source)
        # 进度文案（阶段 1 后端口径）为「生成 A 侧预览：x/y 帧」。
        python_source = Path(ROOT, "compare_viewer.py").read_text(encoding="utf-8")
        self.assertIn('text = f"生成 {label} 侧预览：{done}/{total} 帧"', python_source)

    def test_pixel_scale_contract(self):
        # §10.2-7：1:1 源像素模式（仅 AdaptiveTileCompare 启用；VIDEO 保持 fit）。
        self.assertEqual(self.source.count("pixelScale: true,"), 1)
        self.assertEqual(self.source.count("pixelScale: false,"), 1)
        for token in (
            "const PIXEL_ZOOM_MIN = 0.25;",
            "const MAX_ZOOM = 16;",
            "const isPixelScale = () => Boolean(config.pixelScale) && state.scaleMode === \"pixel\";",
            "const canPanView = (view = currentView()) => {",
            "const recenterPixelViewOnFrameChange = () => {",
        ):
            self.assertIn(token, self.source)
        # 状态与持久化：旧工作流缺省 fit；scaleMode 写入 node.properties[STATE_KEY]。
        for token in (
            'scaleMode: config.pixelScale && savedState.scaleMode === "pixel" ? "pixel" : "fit",',
            "scaleMode: state.scaleMode,",
            'state.scaleMode = config.pixelScale && saved.scaleMode === "pixel" ? "pixel" : "fit";',
        ):
            self.assertIn(token, self.source)
        persist = self._slice("const persistState = () => {", "// 单侧可切换的帧数")
        self.assertIn("scaleMode: state.scaleMode,", persist)
        # 工具栏「适应 / 1:1」按钮与双语字符串（含标题 / aria-label）。
        for token in (
            "const scaleControl = createEl(\"div\", \"atc-scale\");",
            "scaleControl.hidden = !config.pixelScale;",
            "button.dataset.scaleMode = mode;",
            "setScaleMode(mode);",
            "toolbar.append(modes, scaleControl, linkButton, fpsControl, startControl, resetButton);",
            "const setScaleMode = (mode) => {",
            "if (!config.pixelScale) return;",
            "state.scaleControl.hidden = !config.pixelScale;",
            "button.setAttribute(\"aria-pressed\", active ? \"true\" : \"false\");",
            "button.title = strings.scaleModeHint;",
            'scaleModeFit: "适应",',
            'scaleModePixel: "1:1",',
            'scaleModeHint: "切换显示方式：适应视口 / 1:1 源像素（两侧使用同一源像素倍率）",',
            'scaleModeFit: "Fit",',
            'scaleModePixel: "1:1",',
            'scaleModeHint: "Toggle display: fit to viewport / 1:1 source pixels (same source-pixel scale on both sides)",',
        ):
            self.assertIn(token, self.source)
        # 切换时重置 zoom = 1、pan = 0，保持帧与对比模式不变。
        toggle = self._slice("const setScaleMode = (mode) => {", "  // 逐帧切换（角标翻页 / legacy 多图）")
        for token in (
            "state.scaleMode = mode;",
            "const view = currentView();",
            "view.zoom = 1;",
            "view.panX = 0;",
            "view.panY = 0;",
            "persistState();",
            "renderChrome();",
            "renderImages();",
        ):
            self.assertIn(token, toggle)
        self.assertNotIn("resetCurrentView", toggle)
        # fit 模式保留 object-fit: contain 与既有 applyView 变换（translate3d + scale）。
        fit_css = self._slice("    .atc-img {", "    /* 1:1 源像素模式")
        for token in ("width: 100%;", "height: 100%;", "object-fit: contain;"):
            self.assertIn(token, fit_css)
        apply_view = self._slice("const applyView = () => {", "// Alt+滚轮：以鼠标位置为锚点缩放图像显示窗口")
        for token in (
            "const pixel = isPixelScale();",
            'state.stage.classList.toggle("is-pixel-scale", pixel);',
            "`translate3d(${view.panX}px, ${view.panY}px, 0) scale(${view.zoom})`",
            "element.style.transform = transform;",
        ):
            self.assertIn(token, apply_view)
        # pixel 模式：共享 zoom / pan，元素 CSS 尺寸 = 源尺寸 × zoom（s_A = s_B = zoom，CSS px / 源像素）。
        for token in (
            "`translate(-50%, -50%) translate3d(${view.panX}px, ${view.panY}px, 0)`",
            "element.style.width = `${ref.width * view.zoom}px`;",
            "element.style.height = `${ref.height * view.zoom}px`;",
            'element.style.width = "";',
            'element.style.height = "";',
        ):
            self.assertIn(token, apply_view)
        self.assertNotIn("devicePixelRatio", self.source)
        pixel_css = self._slice(".atc-stage.is-pixel-scale .atc-img {", "    .atc-video {")
        for token in (
            "inset: auto;",
            "left: 50%;",
            "top: 50%;",
            "max-width: none;",
            "max-height: none;",
            "object-fit: fill;",
        ):
            self.assertIn(token, pixel_css)
        # 1:1 以 CSS 像素计，设备像素倍率 = zoom × DPR（契约 / 文档口径，不参与尺寸计算）。
        self.assertIn("CSS px / 源像素", self.source)
        self.assertIn("zoom × DPR", self.source)
        # 倍率与 pan 约束：extent = max_i(dim_i * zoom)，V 取各 pane 最小宽高，range = max(0, (extent - V) / 2)。
        metrics = self._slice("const pixelViewMetrics = () => {", "const clampView = () => {")
        for token in (
            "const { sides } = getViewGeometry(null);",
            "const scale = clientScale();",
            "minW = Math.min(minW, rect.width / scale);",
            "minH = Math.min(minH, rect.height / scale);",
            "return ATCCompareLogic.pixelViewMetrics(",
            "sides[0]?.ref || null,",
            "sides[1]?.ref || null,",
            "zoom,",
            "minW,",
            "minH,",
        ):
            self.assertIn(token, metrics)
        logic_metrics = self._logic_slice(
            "function pixelViewMetrics(dimsA, dimsB, zoom, viewportW, viewportH) {",
            "function clampPan(pan, extent, viewport) {",
        )
        for token in (
            "extentX = Math.max(extentX, dim.width * zoom);",
            "extentY = Math.max(extentY, dim.height * zoom);",
            "rangeX: Math.max(0, (extentX - vw) / 2),",
            "rangeY: Math.max(0, (extentY - vh) / 2),",
        ):
            self.assertIn(token, logic_metrics)
        clamp_fn = self._slice("const clampView = () => {", "// 1:1 模式下可拖动平移的条件")
        for token in (
            "if (isPixelScale()) {",
            "view.zoom = clamp(view.zoom, PIXEL_ZOOM_MIN, MAX_ZOOM);",
            "const metrics = pixelViewMetrics();",
            "view.panX = ATCCompareLogic.clampPan(view.panX, metrics.extentX, metrics.vw);",
            "view.panY = ATCCompareLogic.clampPan(view.panY, metrics.extentY, metrics.vh);",
            "const fit = Math.min(rect.width / ref.width, rect.height / ref.height);",
        ):
            self.assertIn(token, clamp_fn)
        # 缩放范围 [PIXEL_ZOOM_MIN, MAX_ZOOM]（fit 为 [1, MAX_ZOOM]）；锚点换算保证指针下源位置不漂移。
        zoom_fn = self._slice("const zoomAt = (event) => {", "// 1:1 模式下切到尺寸不同的帧")
        for token in (
            "const minZoom = isPixelScale() ? PIXEL_ZOOM_MIN : 1;",
            "const nextZoom = clamp(oldZoom * Math.exp(-delta * ZOOM_WHEEL_FACTOR), minZoom, MAX_ZOOM);",
            "const ratio = nextZoom / oldZoom;",
            "view.panX = centerX * (1 - ratio) + view.panX * ratio;",
            "view.panY = centerY * (1 - ratio) + view.panY * ratio;",
        ):
            self.assertIn(token, zoom_fn)
        # 画布缩放（祖先 transform: scale(k)）下屏幕像素与本地 CSS 像素换算：
        # 锚点 / 拖拽位移除以舞台缩放系数，1:1 视口与 range 换算到 CSS 像素（无缩放环境 k=1）。
        for token in (
            "const clientScale = () => {",
            "const scale = rect.width / width;",
            "return Number.isFinite(scale) && scale > 0.05 ? scale : 1;",
            "const centerX = (event.clientX - anchorRect.left - anchorRect.width / 2) / scale;",
            "const centerY = (event.clientY - anchorRect.top - anchorRect.height / 2) / scale;",
            "view.panX = state.panStart.panX + (event.clientX - state.panStart.x) / scale;",
            "view.panY = state.panStart.panY + (event.clientY - state.panStart.y) / scale;",
            "const rangeX = Math.max(0, (width - rect.width) / 2) / scale;",
            "const rangeY = Math.max(0, (height - rect.height) / 2) / scale;",
        ):
            self.assertIn(token, self.source)
        self.assertIn("const scale = clientScale();", zoom_fn)
        self.assertIn("const scale = clientScale();", clamp_fn)
        self.assertIn("const scale = clientScale();", metrics)
        # 平移：1:1 按当前显示尺寸是否超出视口判定可拖动；fit 仍为放大后拖动。
        pan_fn = self._slice("const canPanView = (view = currentView()) => {", "const applyView = () => {")
        for token in (
            "if (isPixelScale()) {",
            "return rangeX > 0.01 || rangeY > 0.01;",
            "return view.zoom > 1.0001;",
        ):
            self.assertIn(token, pan_fn)
        self.assertIn("if (canPanView(view)) {", self.source)
        # 复位按钮在 pixel 模式可识别 zoom < 1 的改动。
        self.assertIn(
            "if (Math.abs(view.zoom - 1) > 0.0001 || Math.abs(view.panX) > 0.01 || Math.abs(view.panY) > 0.01) return true;",
            self.source,
        )
        # 混合尺寸帧切帧：保持 zoom、重新居中并按新尺寸约束 pan（序列 / legacy / 通用索引路径）。
        recenter = self._slice("const recenterPixelViewOnFrameChange = () => {", "const resetCurrentView = () => {")
        for token in (
            "if (!isPixelScale()) return;",
            "const view = currentView();",
            "view.panX = 0;",
            "view.panY = 0;",
            "clampView();",
            "applyView();",
        ):
            self.assertIn(token, recenter)
        self.assertGreaterEqual(self.source.count("if (sizeChanged) recenterPixelViewOnFrameChange();"), 3)
        self.assertGreaterEqual(
            self.source.count("(previousRef.width !== nextRef.width || previousRef.height !== nextRef.height)"),
            2,
        )
        # renderChrome 在 1:1 模式下同步当前帧元素尺寸；分屏各侧中心由 CSS left/top 50% + 共享 pan 决定。
        render_chrome = self._slice("const renderChrome = () => {", "const renderImages = () => {")
        self.assertIn("applyView();", render_chrome)
        # 视频节点不启用 1:1：配置表与按钮隐藏逻辑已覆盖；旧单图 / 序列均走同一 <img> 映射。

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
            "const sidePreviewFrameCount = (side) => adapterFor(side).frameCount();",
            "if (adapter.isVideo() || adapter.isSequence()) {",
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
        # 视频 / PNG 序列角标翻页按全局帧号显示，且独立模式不做强制同步、只定位单侧。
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
            "const barMaster = (sides = playableSides()) => preferredMasterSide(sides);",
            "const barFrameCount = (sides = playableSides()) => {",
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
        self.assertIn("strings.linkTitleOff(playableSides().length ? barMaster() : null)", self.source)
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
        # 2.8.0（阶段 1 迁移）：IMAGE 预览进度由 build_image_sequence 逐帧回调
        # progress(done, limit)，compare_viewer 以 run_id=run_id 接入该路径。
        media_source = Path(ROOT, "media_preview.py").read_text(encoding="utf-8")
        self.assertIn("def build_image_sequence(", media_source)
        self.assertIn("progress(done, limit)", media_source)
        self.assertIn("run_id=run_id", Path(ROOT, "compare_viewer.py").read_text(encoding="utf-8"))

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
            "downloadTitle: (side) => `下载 ${side.toUpperCase()} 当前帧（PNG，原始分辨率）`,",
            "empty: \"连接 A 和 B 后运行工作流即可对比；只连接一侧也可以单独查看。\",",
            "只控制 ${side.toUpperCase()} 侧",
            "downloadVideoTitle: (side) => `下载 ${side.toUpperCase()} 当前预览帧（PNG，来自视频预览）`,",
            "truncated: (side, count, total) => `${side.toUpperCase()} 侧仅预览前 ${count}/${total} 帧`,",
            "createEl(\"span\", \"atc-caption-name\", side.toUpperCase())",
            "applySequenceDisplay(side, overlayMode);",
            "placeSideImage(\"a\", refA, state.overlayImgA, state.splitImgA);",
            "placeSideImage(\"b\", refB, state.overlayImgB, state.splitImgB);",
            "setImage(overlayEl, imageRef, side.toUpperCase());",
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


    def test_node_lifecycle_timer_cleanup_contract(self):
        """快速创建/删除与 onConfigure 竞态：定时器句柄可取消，删除后不再挂载全局监听器。"""
        lifecycle = self._slice(
            "const created = nodeType.prototype.onNodeCreated;",
            "const connectionsChanged = nodeType.prototype.onConnectionsChange;",
        )
        for token in (
            "this.__atcRemoved = false;",
            "if (this.__atcCreateTimer) clearTimeout(this.__atcCreateTimer);",
            "this.__atcCreateTimer = window.setTimeout(() => {",
            "if (this.__atcRemoved) return;",
            "if (this.__atcConfigureTimer) clearTimeout(this.__atcConfigureTimer);",
            "this.__atcConfigureTimer = window.setTimeout(() => {",
            "viewer?.restoreFromProperties?.();",
        ):
            self.assertIn(token, lifecycle)
        executed = self._slice(
            "const executed = nodeType.prototype.onExecuted;",
            "const removed = nodeType.prototype.onRemoved;",
        )
        for token in (
            "if (this.__atcRemoved) return result;",
            "if (this.__atcConfigureTimer) {",
            "clearTimeout(this.__atcConfigureTimer);",
            "this.__atcConfigureTimer = 0;",
        ):
            self.assertIn(token, executed)
        removed = self._slice(
            "const removed = nodeType.prototype.onRemoved;",
            "});\n",
        )
        for token in (
            "this.__atcRemoved = true;",
            "if (this.__atcCreateTimer) {",
            "clearTimeout(this.__atcCreateTimer);",
            "if (this.__atcConfigureTimer) {",
            "clearTimeout(this.__atcConfigureTimer);",
            "STATES.delete(viewer);",
            "viewer.dispose?.();",
        ):
            self.assertIn(token, removed)

    def test_batch_b_logic_module_and_resize_contract(self):
        # 2.9.0 B8：UMD 纯逻辑模块导出与浏览器侧委托（Node 行为测试 tests/test_compare_logic.js）。
        for token in (
            'if (typeof module === "object" && module.exports) module.exports = api;',
            "root.ATCCompareLogic = api;",
            "function sequenceFrameIndex(time, fps, count) {",
            "function loopWrapTime(time, fps, maxFrames) {",
            "function sequenceEvictionKeys(entries, protectedKeys, limit) {",
            "function pixelViewMetrics(dimsA, dimsB, zoom, viewportW, viewportH) {",
            "function clampPan(pan, extent, viewport) {",
        ):
            self.assertIn(token, self.logic_source)
        # 2.9.0 B7：finishScrub 在 loop=false 且拖到末帧时保持暂停在末帧。
        scrub = self._slice("const finishScrub = () => {", "// 解析帧号输入")
        for token in (
            "const frameCount = Math.max(1, barFrameCount(sides));",
            "const atEnd = frame >= frameCount - 1;",
            "if (resume && !(atEnd && !state.playback.loop)) {",
            "playAll();",
            "state.playback.playing = false;",
            "updatePlaybackUI(time);",
        ):
            self.assertIn(token, scrub)
        # ResizeObserver：feature 判定、rAF 合并、clampView -> renderImages、dispose 断开与取消。
        for token in (
            'if (typeof ResizeObserver === "function") {',
            "resizeObserver = new ResizeObserver(handleStageResize);",
            "resizeObserver.observe(state.stage);",
            "if (viewerDisposed || resizeRaf) return;",
            "resizeRaf = requestAnimationFrame(() => {",
            "resizeRaf = 0;",
            "if (viewerDisposed) return;",
            "clampView();",
            "renderImages();",
            "resizeObserver.disconnect();",
            "cancelAnimationFrame(resizeRaf);",
        ):
            self.assertIn(token, self.source)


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


@unittest.skipIf(cv is None, "需要 numpy / Pillow（ComfyUI 自带依赖）")
class TestCompareViewerErrorBoundaries(unittest.TestCase):
    """2.9.2 R1-3 / R1-4：单侧错误隔离、输入校验优先级与保护交接顺序。"""

    def setUp(self):
        self.node = cv.AdaptiveTileCompare()
        cv.media_preview.reset_sequence_cleanup_throttle()
        for name in os.listdir(TEMP_DIR):
            if name.startswith("adaptive_compare_"):
                path = os.path.join(TEMP_DIR, name)
                if os.path.isfile(path):
                    os.remove(path)

    def tearDown(self):
        cv.media_preview.reset_sequence_cleanup_throttle()

    def _payload(self, result):
        return result["ui"][cv.UI_KEY][0]

    def _frame(self):
        return np.full((4, 4, 3), 0.5, dtype=np.float32)

    def _nested(self, depth, leaf):
        """构造最内层容器深度为 depth 的嵌套（根深度 0，共 depth+1 层容器）。"""
        value = leaf
        for _ in range(depth + 1):
            value = [value]
        return value

    def test_cycle_and_depth_errors_are_side_isolated(self):
        frame = self._frame()

        self_ref = []
        self_ref.append(self_ref)
        indirect_a = []
        indirect_b = [indirect_a]
        indirect_a.append(indirect_b)
        tuple_list = []
        tuple_list.append((tuple_list,))

        for bad in (self_ref, indirect_a, tuple_list):
            with self.subTest(kind=type(bad).__name__):
                result = self.node.compare(image_a=bad, image_b=frame)
                payload = self._payload(result)
                side = payload["a"]
                self.assertEqual(side["kind"], "error")
                self.assertEqual(side["code"], "preview_failed")
                self.assertIn("循环引用", side["message"])
                self.assertEqual(side["run_id"], payload["run_id"])
                self.assertEqual(payload["b"]["kind"], "image")
                self.assertEqual(payload["b"]["frame_count"], 1)
                self.assertIs(result["result"][1][0], frame)
                self.assertEqual(len(result["result"][0]), len(bad))

        # DAG 复用同一子容器（非循环）应正常展平为两帧。
        shared = [frame]
        dag = [shared, shared]
        result_dag = self.node.compare(image_a=dag)
        payload_dag = self._payload(result_dag)
        self.assertEqual(payload_dag["a"]["kind"], "image")
        self.assertEqual(payload_dag["a"]["frame_count"], 2)
        self.assertEqual(len(result_dag["result"][0]), 2)
        self.assertIs(result_dag["result"][0][0], shared)

        # 深度边界：63 / 64 允许，65 拒绝（根 0，每进入一层容器 +1）。
        for depth in (63, 64):
            with self.subTest(depth=depth):
                result = self.node.compare(image_a=self._nested(depth, frame))
                side = self._payload(result)["a"]
                self.assertEqual(side["kind"], "image")
                self.assertEqual(side["frame_count"], 1)
        result_deep = self.node.compare(
            image_a=self._nested(65, frame), image_b=frame
        )
        payload_deep = self._payload(result_deep)
        self.assertEqual(payload_deep["a"]["code"], "preview_failed")
        self.assertIn("过深", payload_deep["a"]["message"])
        self.assertEqual(payload_deep["b"]["kind"], "image")

        # list / tuple 混合嵌套采用同一深度口径。
        mixed = frame
        for index in range(66):
            mixed = [mixed] if index % 2 == 0 else (mixed,)
        result_mixed = self.node.compare(image_a=mixed)
        self.assertEqual(self._payload(result_mixed)["a"]["code"], "preview_failed")

    def test_recursion_error_and_other_value_errors_are_classified(self):
        frame = self._frame()

        class RecursiveList(list):
            """首次迭代（规范化）抛 RecursionError；透传浅拷贝可正常迭代。"""

            def __init__(self, items):
                super().__init__(items)
                self.fired = False

            def __iter__(self):
                if not self.fired:
                    self.fired = True
                    raise RecursionError("simulated recursion")
                return super().__iter__()

        result = self.node.compare(image_a=RecursiveList([frame]), image_b=frame)
        payload = self._payload(result)
        self.assertEqual(payload["a"]["code"], "preview_failed")
        self.assertIn("过深", payload["a"]["message"])
        self.assertEqual(payload["b"]["kind"], "image")

        class WeirdValueErrorList(list):
            def __init__(self, items):
                super().__init__(items)
                self.fired = False

            def __iter__(self):
                if not self.fired:
                    self.fired = True
                    raise ValueError("weird boom")
                return super().__iter__()

        with self.assertLogs(cv.logger, level="WARNING") as logs:
            result2 = self.node.compare(
                image_a=WeirdValueErrorList([frame]), image_b=frame
            )
        payload2 = self._payload(result2)
        self.assertEqual(payload2["a"]["code"], "preview_failed")
        self.assertIn("预览输入解析失败", payload2["a"]["message"])
        self.assertIn("weird boom", payload2["a"]["message"])
        self.assertNotIn("循环引用", payload2["a"]["message"])
        self.assertNotIn("过深", payload2["a"]["message"])
        self.assertTrue(any("weird boom" in line for line in logs.output))
        self.assertEqual(payload2["b"]["kind"], "image")

    def test_temp_dir_failure_only_affects_non_empty_side(self):
        frame = self._frame()
        with unittest.mock.patch.object(
            cv.folder_paths, "get_temp_directory",
            side_effect=RuntimeError("secret /private/path boom"),
        ), unittest.mock.patch.object(
            cv.media_preview, "build_image_sequence"
        ) as build_mock, unittest.mock.patch.object(
            cv.media_preview, "cleanup_expired_sequences"
        ) as cleanup, unittest.mock.patch.object(
            cv.media_preview, "enforce_sequence_capacity"
        ) as enforce, self.assertLogs(cv.logger, level="WARNING") as logs:
            result = self.node.compare(image_a=frame, image_b=None)
        payload = self._payload(result)
        side = payload["a"]
        self.assertEqual(side["kind"], "error")
        self.assertEqual(side["code"], "preview_write_failed")
        self.assertEqual(side["run_id"], payload["run_id"])
        self.assertRegex(payload["run_id"], r"^[0-9a-f]{12}$")
        self.assertNotIn("secret", side["message"])
        self.assertNotIn("/private/path", side["message"])
        self.assertEqual(payload["b"], {"kind": "empty"})
        self.assertIs(result["result"][0][0], frame)
        self.assertEqual(result["result"][1], [None])
        build_mock.assert_not_called()
        cleanup.assert_not_called()
        enforce.assert_not_called()
        self.assertTrue(any("secret" in line for line in logs.output))

    def test_a_class_validation_precedes_temp_dir_access(self):
        with unittest.mock.patch.object(
            cv.folder_paths, "get_temp_directory",
            side_effect=AssertionError("must not be called"),
        ) as get_temp:
            with self.assertRaisesRegex(ValueError, "IMAGE 输入必须是"):
                self.node.compare(image_a="not-image", image_b=None)
            with self.assertRaisesRegex(ValueError, "IMAGE 输入必须是"):
                self.node.compare(image_a=None, image_b="not-image")
        get_temp.assert_not_called()

    def test_top_level_dtype_validation_and_list_frame_classification(self):
        for dtype in (object, str, complex):
            with self.subTest(dtype=str(dtype)):
                with self.assertRaisesRegex(ValueError, "IMAGE 输入必须是"):
                    self.node.compare(image_a=np.zeros((1, 4, 4, 3), dtype=dtype))
        for dtype in (np.float32, np.float64, np.uint8):
            with self.subTest(dtype=str(dtype)):
                frame = np.full((1, 4, 4, 3), 0.5, dtype=dtype)
                result = self.node.compare(image_a=frame)
                self.assertEqual(self._payload(result)["a"]["kind"], "image")
        # 列表内 object 帧不提前按 A 类拒绝，由帧级校验映射单侧 preview_frame_invalid。
        bad_frame = np.zeros((4, 4, 3), dtype=object)
        result = self.node.compare(image_a=[bad_frame], image_b=self._frame())
        payload = self._payload(result)
        self.assertEqual(payload["a"]["code"], "preview_frame_invalid")
        self.assertEqual(payload["b"]["kind"], "image")

    def test_pseudo_tensor_errors_map_to_frame_invalid(self):
        class PseudoTensor:
            shape = (4, 4, 3)

            def detach(self):
                return self

            def cpu(self):
                raise RuntimeError("cpu boom")

        result = self.node.compare(image_a=PseudoTensor())
        payload = self._payload(result)
        self.assertEqual(payload["a"]["code"], "preview_frame_invalid")
        self.assertIn("无法读取帧数据", payload["a"]["message"])
        self.assertEqual(payload["a"]["run_id"], payload["run_id"])

    def test_note_issued_happens_while_run_is_active(self):
        frame = self._frame()
        holder = {}
        real_note = cv.media_preview.note_issued_sequence_group

        def spy_note(group_id, *, now=None):
            real_note(group_id, now=now)
            active, recent = cv.media_preview._sequence_protection_snapshot(
                time.time(), include_recent=True
            )
            holder["group_id"] = group_id
            holder["active"] = active
            holder["recent"] = recent

        with unittest.mock.patch.object(
            cv.media_preview, "cleanup_expired_sequences", return_value=0
        ), unittest.mock.patch.object(
            cv.media_preview, "enforce_sequence_capacity",
            return_value={"removed_groups": 0},
        ), unittest.mock.patch.object(
            cv.media_preview, "note_issued_sequence_group", side_effect=spy_note
        ):
            result = self.node.compare(image_a=frame)
        payload = self._payload(result)
        self.assertEqual(payload["a"]["kind"], "image")
        self.assertEqual(holder["group_id"], payload["run_id"])
        self.assertIn(payload["run_id"], holder["active"])
        self.assertIn(payload["run_id"], holder["recent"])
        active_after, _ = cv.media_preview._sequence_protection_snapshot(
            time.time(), include_recent=True
        )
        self.assertNotIn(payload["run_id"], active_after)


if __name__ == "__main__":
    unittest.main(verbosity=2)
