"""compare_viewer.py 的回归测试。

优先使用真实 numpy / Pillow 验证临时 PNG 与批量截断；缺少这些依赖时跳过。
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

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


_MISSING = object()


def _load_module():
    temp_dir = tempfile.mkdtemp(prefix="adaptive_compare_test_")
    folder_stub = types.ModuleType("folder_paths")
    folder_stub.get_temp_directory = lambda: temp_dir
    previous = sys.modules.get("folder_paths", _MISSING)
    sys.modules["folder_paths"] = folder_stub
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
        self.assertEqual(set(inputs["optional"]), {"image_a", "image_b"})

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_empty_inputs_return_empty_payload_and_wrapped_none_outputs(self):
        result = self.node.compare()
        self.assertEqual(result["result"], ([None], [None]))
        payload = self._payload(result)
        self.assertEqual(payload["a"], {"images": [], "total": 0, "shown": 0})
        self.assertEqual(payload["b"], {"images": [], "total": 0, "shown": 0})

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_side_a_frames_saved_with_metadata_and_values(self):
        image = np.zeros((3, 6, 8, 3), dtype=np.float32)
        image[1] = 0.5
        image[2] = 1.0
        result = self.node.compare(image_a=image)
        self.assertIsInstance(result["result"][0], list)
        self.assertEqual(len(result["result"][0]), 1)
        self.assertIs(result["result"][0][0], image)
        self.assertEqual(result["result"][1], [None])

        side = self._payload(result)["a"]
        self.assertEqual(side["total"], 3)
        self.assertEqual(side["shown"], 3)
        self.assertEqual(len(side["images"]), 3)

        filenames = set()
        for index, item in enumerate(side["images"]):
            self.assertEqual(item["type"], "temp")
            self.assertEqual(item["subfolder"], "")
            self.assertEqual((item["width"], item["height"]), (8, 6))
            self.assertEqual(item["index"], index)
            self.assertTrue(item["filename"].endswith(".png"))
            self.assertNotIn(item["filename"], filenames)
            filenames.add(item["filename"])
            path = os.path.join(TEMP_DIR, item["filename"])
            self.assertTrue(os.path.isfile(path))
            with Image.open(path) as saved:
                self.assertEqual(saved.format, "PNG")
                self.assertEqual(saved.size, (8, 6))
                self.assertEqual(saved.mode, "RGB")
                self.assertEqual(saved.getpixel((0, 0))[0], [0, 127, 255][index])

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_batch_is_truncated_to_max_previews(self):
        image = np.zeros((cv.MAX_BATCH_PREVIEWS + 4, 4, 5, 3), dtype=np.float32)
        result = self.node.compare(image_b=image)
        side = self._payload(result)["b"]
        self.assertEqual(side["total"], cv.MAX_BATCH_PREVIEWS + 4)
        self.assertEqual(side["shown"], cv.MAX_BATCH_PREVIEWS)
        self.assertEqual(len(side["images"]), cv.MAX_BATCH_PREVIEWS)
        self.assertEqual(side["images"][-1]["index"], cv.MAX_BATCH_PREVIEWS - 1)

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_single_frame_variants(self):
        gray = np.ones((4, 7, 1), dtype=np.float32)
        rgba = np.ones((1, 3, 2, 4), dtype=np.float32)
        result = self.node.compare(image_a=gray, image_b=rgba)
        payload = self._payload(result)

        a_ref = payload["a"]["images"][0]
        self.assertEqual((a_ref["width"], a_ref["height"]), (7, 4))
        with Image.open(os.path.join(TEMP_DIR, a_ref["filename"])) as saved:
            self.assertEqual(saved.mode, "L")
            self.assertEqual(saved.getpixel((0, 0)), 255)

        b_ref = payload["b"]["images"][0]
        self.assertEqual((b_ref["width"], b_ref["height"]), (2, 3))
        with Image.open(os.path.join(TEMP_DIR, b_ref["filename"])) as saved:
            self.assertEqual(saved.mode, "RGBA")
            self.assertEqual(len(saved.getpixel((0, 0))), 4)

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_invalid_values_are_clipped_and_nan_removed(self):
        frame = np.array([[[math.nan, -1.0, 2.0]]], dtype=np.float32)
        array = cv._frame_to_uint8(frame)
        self.assertEqual(array.tolist(), [[[0, 0, 255]]])

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_list_input_flattens_items_and_counts_total_frames(self):
        frames = [
            np.zeros((1, 4, 8, 3), dtype=np.float32),
            np.full((1, 6, 5, 3), 0.5, dtype=np.float32),
            np.full((2, 3, 2, 3), 1.0, dtype=np.float32),
        ]
        result = self.node.compare(image_a=frames)
        side = self._payload(result)["a"]
        self.assertEqual(side["total"], 4)
        self.assertEqual(side["shown"], 4)
        self.assertEqual(len(side["images"]), 4)
        self.assertEqual(
            [(item["width"], item["height"]) for item in side["images"]],
            [(8, 4), (5, 6), (2, 3), (2, 3)],
        )
        self.assertEqual([item["index"] for item in side["images"]], [0, 1, 2, 3])

        first_pixels = []
        for item in side["images"]:
            with Image.open(os.path.join(TEMP_DIR, item["filename"])) as saved:
                first_pixels.append(saved.getpixel((0, 0))[0])
        self.assertEqual(first_pixels, [0, 127, 255, 255])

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

        self.assertEqual(batch_side["total"], list_side["total"])
        self.assertEqual(batch_side["shown"], list_side["shown"])
        self.assertEqual(
            [(item["width"], item["height"]) for item in batch_side["images"]],
            [(item["width"], item["height"]) for item in list_side["images"]],
        )
        for batch_item, list_item in zip(batch_side["images"], list_side["images"]):
            with Image.open(os.path.join(TEMP_DIR, batch_item["filename"])) as a:
                batch_pixel = a.getpixel((0, 0))
            with Image.open(os.path.join(TEMP_DIR, list_item["filename"])) as b:
                list_pixel = b.getpixel((0, 0))
            self.assertEqual(batch_pixel, list_pixel)

        self.assertEqual(len(batch_result["result"][0]), 1)
        self.assertIs(batch_result["result"][0][0], batch)
        self.assertEqual(len(list_result["result"][0]), 3)
        for output_item, input_item in zip(list_result["result"][0], items):
            self.assertIs(output_item, input_item)

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_list_preview_cap_and_mixed_frame_sizes(self):
        items = [
            np.full((1, 3 + index, 4 + index, 3), index / 12.0, dtype=np.float32)
            for index in range(cv.MAX_BATCH_PREVIEWS + 2)
        ]
        result = self.node.compare(image_a=items)
        side = self._payload(result)["a"]
        self.assertEqual(side["total"], cv.MAX_BATCH_PREVIEWS + 2)
        self.assertEqual(side["shown"], cv.MAX_BATCH_PREVIEWS)
        self.assertEqual(len(side["images"]), cv.MAX_BATCH_PREVIEWS)
        self.assertEqual((side["images"][0]["width"], side["images"][0]["height"]), (4, 3))
        self.assertEqual(
            (side["images"][-1]["width"], side["images"][-1]["height"]),
            (4 + cv.MAX_BATCH_PREVIEWS - 1, 3 + cv.MAX_BATCH_PREVIEWS - 1),
        )
        self.assertEqual(side["images"][-1]["index"], cv.MAX_BATCH_PREVIEWS - 1)
        self.assertEqual(len(result["result"][0]), len(items))
        for output_item, input_item in zip(result["result"][0], items):
            self.assertIs(output_item, input_item)

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_nested_list_and_none_items_are_skipped_for_preview(self):
        frame_a = np.full((2, 3, 3), 0.2, dtype=np.float32)
        frame_b = np.full((1, 4, 4, 3), 0.6, dtype=np.float32)
        result = self.node.compare(image_a=[[frame_a, None], [frame_b]])
        side = self._payload(result)["a"]
        self.assertEqual(side["total"], 2)
        self.assertEqual(side["shown"], 2)
        self.assertEqual(
            [(item["width"], item["height"]) for item in side["images"]],
            [(3, 2), (4, 4)],
        )

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_empty_list_and_invalid_list_item(self):
        result = self.node.compare(image_a=[])
        self.assertEqual(result["result"], ([], [None]))
        self.assertEqual(self._payload(result)["a"], {"images": [], "total": 0, "shown": 0})

        result_none = self.node.compare(image_a=[None])
        self.assertEqual(result_none["result"], ([None], [None]))
        self.assertEqual(
            self._payload(result_none)["a"], {"images": [], "total": 0, "shown": 0}
        )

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
        self.assertEqual(self._payload(result)["a"], {"images": [], "total": 0, "shown": 0})
        self.assertEqual(len(result["result"][0]), 1)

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
