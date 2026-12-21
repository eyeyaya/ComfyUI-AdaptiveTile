"""compare_viewer.py 的回归测试。

优先使用真实 numpy / Pillow 验证临时 PNG 与批量截断；缺少这些依赖时跳过。
运行：python tests/test_compare_viewer.py
"""
import importlib.util
import math
import os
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
        self.assertEqual(cls.FUNCTION, "compare")
        inputs = cls.INPUT_TYPES()
        self.assertEqual(inputs["required"], {})
        self.assertEqual(inputs["optional"]["image_a"][0], "IMAGE")
        self.assertEqual(inputs["optional"]["image_b"][0], "IMAGE")
        self.assertEqual(set(inputs["optional"]), {"image_a", "image_b"})

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_empty_inputs_return_empty_payload_and_none_outputs(self):
        result = self.node.compare()
        self.assertEqual(result["result"], (None, None))
        payload = self._payload(result)
        self.assertEqual(payload["a"], {"images": [], "total": 0, "shown": 0})
        self.assertEqual(payload["b"], {"images": [], "total": 0, "shown": 0})

    @unittest.skipIf(np is None, "需要 numpy / Pillow")
    def test_side_a_frames_saved_with_metadata_and_values(self):
        image = np.zeros((3, 6, 8, 3), dtype=np.float32)
        image[1] = 0.5
        image[2] = 1.0
        result = self.node.compare(image_a=image)
        self.assertIs(result["result"][0], image)
        self.assertIsNone(result["result"][1])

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

    def test_registration_and_web_directory(self):
        with open(os.path.join(ROOT, "__init__.py"), encoding="utf-8") as f:
            source = f.read()
        self.assertIn('"AdaptiveTileCompare": AdaptiveTileCompare', source)
        self.assertIn('"AdaptiveTileCompare": "图像对比查看 (Image Compare)"', source)
        self.assertIn('WEB_DIRECTORY = "./web"', source)
        self.assertTrue(os.path.isfile(os.path.join(ROOT, "web", "compare_viewer.js")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
