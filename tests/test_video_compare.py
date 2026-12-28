"""第一阶段：AdaptiveTileVideoCompare 后端与 VIDEO 预览辅助的单元测试。

覆盖：节点接口/注册、容器解包、VIDEO 透传身份、分数源帧率、preview_start 夹取、
as_trimmed 多帧/少帧/不可用、解码失败/编码降级、像素预算收紧与资源超限、
Alpha 黑底合成、编码进度、元数据失败不影响透传。

运行：python tests/test_video_compare.py
"""

import atexit
import importlib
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
from fractions import Fraction

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

try:
    import numpy as np
    from PIL import Image
except ModuleNotFoundError:  # pragma: no cover
    np = None
    Image = None


_MISSING = object()


def _load_modules():
    temp_dir = tempfile.mkdtemp(prefix="adaptive_video_compare_test_")
    folder_stub = types.ModuleType("folder_paths")
    folder_stub.get_temp_directory = lambda: temp_dir
    names = (
        "folder_paths",
        "media_preview",
        "compare_viewer",
        "video_preview",
        "video_compare_viewer",
    )
    saved = {name: sys.modules.get(name, _MISSING) for name in names}
    sys.modules["folder_paths"] = folder_stub
    for name in names[1:]:
        sys.modules.pop(name, None)
    importlib.invalidate_caches()
    try:
        mp = importlib.import_module("media_preview")
        cv = importlib.import_module("compare_viewer")
        vp = importlib.import_module("video_preview")
        vcv = importlib.import_module("video_compare_viewer")
    finally:
        for name, previous in saved.items():
            if previous is _MISSING:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous
    return vcv, vp, mp, cv, temp_dir


try:
    vcv, vp, mp, cv, TEMP_DIR = _load_modules()
except Exception as _load_error:  # pragma: no cover
    vcv = vp = mp = cv = None
    TEMP_DIR = None
    LOAD_ERROR = _load_error
else:
    LOAD_ERROR = None
    atexit.register(lambda: shutil.rmtree(TEMP_DIR, ignore_errors=True))

if vcv is not None and np is not None:
    ENCODER_OK, ENCODER_REASON = mp.probe_encoder()
else:
    ENCODER_OK, ENCODER_REASON = False, "需要 numpy / Pillow / 新模块可加载"


def _make_frames(count, width=16, height=16, levels=None):
    frames = np.zeros((count, height, width, 3), dtype=np.float32)
    if levels is None:
        levels = [i / max(1, count - 1) for i in range(count)]
    for index, value in enumerate(levels[:count]):
        frames[index, :, :, :] = float(value)
    return frames


class _FakeTrimmed:
    def __init__(self, owner, indices):
        self.owner = owner
        self.indices = indices

    def get_components(self):
        self.owner.get_components_calls += 1
        if self.owner.decode_error:
            raise RuntimeError(self.owner.decode_error)
        images = self.owner.frames[self.indices]
        alpha = None
        if self.owner.alpha is not None:
            alpha = self.owner.alpha[self.indices]
        return types.SimpleNamespace(images=images, alpha=alpha)


class FakeVideo:
    """鸭子类型 VIDEO 对象：模拟 ComfyUI VideoInput 的元数据与裁剪解码。"""

    def __init__(
        self,
        frames,
        fps=12,
        *,
        alpha=None,
        frame_count=None,
        dims=None,
        metadata_error=None,
        trim_mode="normal",
        trim_return_none=False,
        trim_raise=None,
        decode_error=None,
        has_as_trimmed=True,
    ):
        self.frames = np.array(frames, dtype=np.float32, copy=True)
        self.fps = fps if isinstance(fps, Fraction) else Fraction(fps)
        self.alpha = (
            None if alpha is None
            else np.array(alpha, dtype=np.float32, copy=True)
        )
        self.frame_count_override = frame_count
        self.dims = dims
        self.metadata_error = metadata_error
        self.trim_mode = trim_mode
        self.trim_return_none = trim_return_none
        self.trim_raise = trim_raise
        self.decode_error = decode_error
        self.as_trimmed_calls = []
        self.get_components_calls = 0
        self.direct_get_components_calls = 0
        if not has_as_trimmed:
            self.as_trimmed = None

    def get_components(self):
        # 原始 VIDEO 对象上的 get_components() 绝不能被预览路径直接调用（避免整段解码）。
        self.direct_get_components_calls += 1
        raise AssertionError("preview must not call get_components() on the source VIDEO")

    @property
    def width(self):
        return int(self.frames.shape[2])

    @property
    def height(self):
        return int(self.frames.shape[1])

    def get_frame_count(self):
        if self.metadata_error:
            raise RuntimeError(self.metadata_error)
        if self.frame_count_override is not None:
            return self.frame_count_override
        return int(self.frames.shape[0])

    def get_frame_rate(self):
        if self.metadata_error:
            raise RuntimeError(self.metadata_error)
        return self.fps

    def get_dimensions(self):
        if self.metadata_error:
            raise RuntimeError(self.metadata_error)
        return self.dims if self.dims is not None else (self.width, self.height)

    def as_trimmed(self, start_time, duration, strict_duration=True):
        self.as_trimmed_calls.append((start_time, duration, strict_duration))
        if self.trim_raise:
            raise RuntimeError(self.trim_raise)
        if self.trim_return_none:
            return None
        rate = float(self.fps)
        count = int(self.frames.shape[0])
        eps = 1e-9
        indices = [
            index for index in range(count)
            if start_time - eps <= index / rate < start_time + duration - eps
        ]
        if self.trim_mode == "drop":
            indices = indices[:-1]
        elif self.trim_mode == "drop_two":
            indices = indices[:-2]
        elif self.trim_mode == "empty":
            indices = []
        elif self.trim_mode == "leading_extra":
            # 模拟不遵守起点边界、额外带回前一帧的裁剪实现。
            if indices and indices[0] > 0:
                indices = [indices[0] - 1] + indices
        return _FakeTrimmed(self, indices)


@unittest.skipIf(vcv is None, f"需要 numpy / Pillow（{LOAD_ERROR}）")
class TestVideoCompareBackend(unittest.TestCase):

    def setUp(self):
        self.node = vcv.AdaptiveTileVideoCompare()

    def _payload(self, result):
        return result["ui"][vcv.UI_KEY][0]

    def _assert_decode(self, side, expected_frames=None, expected_fps=None):
        import av

        path = os.path.join(TEMP_DIR, side["filename"])
        with av.open(path) as container:
            stream = container.streams.video[0]
            frames = [frame.to_ndarray(format="rgb24") for frame in container.decode(stream)]
            if expected_frames is not None:
                self.assertEqual(len(frames), expected_frames)
            if expected_fps is not None:
                self.assertAlmostEqual(float(stream.average_rate), float(expected_fps), places=5)
            return stream, frames

    # ---- 节点接口与注册 ----

    def test_node_definition_and_registration(self):
        cls = vcv.AdaptiveTileVideoCompare
        self.assertEqual(cls.RETURN_TYPES, ("VIDEO", "VIDEO"))
        self.assertEqual(cls.RETURN_NAMES, ("video_a", "video_b"))
        self.assertEqual(cls.FUNCTION, "compare")
        self.assertTrue(cls.OUTPUT_NODE)
        self.assertTrue(cls.INPUT_IS_LIST)
        self.assertEqual(cls.OUTPUT_IS_LIST, (True, True))
        self.assertEqual(cls.CATEGORY, "Adaptive Tile")

        spec = cls.INPUT_TYPES()
        optional = spec["optional"]
        self.assertNotIn("fps", optional)
        self.assertEqual(optional["video_a"][0], "VIDEO")
        self.assertEqual(optional["video_b"][0], "VIDEO")
        self.assertEqual(optional["preview_start"][0], "INT")
        self.assertEqual(spec["hidden"], {"unique_id": "UNIQUE_ID"})
        tooltip = optional["preview_start"][1]["tooltip"]
        self.assertIn("相对时间", tooltip)
        self.assertIn("绝对时间", tooltip)
        self.assertIn("源视频帧序号", tooltip)
        self.assertEqual(cls.INPUT_TYPES(), cls.INPUT_TYPES())  # 无共享可变状态

        with open(os.path.join(ROOT, "__init__.py"), encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn(
            "from .video_compare_viewer import AdaptiveTileVideoCompare", source
        )
        self.assertIn(
            '"AdaptiveTileVideoCompare": AdaptiveTileVideoCompare', source
        )
        self.assertIn(
            '"AdaptiveTileVideoCompare": "视频对比查看 (Video Compare)"', source
        )
        self.assertIn('"AdaptiveTileCompare": AdaptiveTileCompare', source)
        self.assertTrue(os.path.isfile(os.path.join(ROOT, "video_compare_viewer.py")))
        self.assertTrue(os.path.isfile(os.path.join(ROOT, "video_preview.py")))

    def test_preview_start_unwraps_and_rejects_multi_values(self):
        with self.assertRaisesRegex(ValueError, "preview_start"):
            self.node.compare(preview_start=[1, 2])

    # ---- 容器与透传 ----

    def test_empty_inputs_return_empty_payload_and_wrapped_none_outputs(self):
        result = self.node.compare()
        self.assertEqual(result["result"], ([None], [None]))
        payload = self._payload(result)
        self.assertEqual(payload["version"], mp.MEDIA_PAYLOAD_VERSION)
        self.assertEqual(payload["a"], {"kind": "empty"})
        self.assertEqual(payload["b"], {"kind": "empty"})

        # [] 视为空输入；未连接侧仍返回 [None]。
        result = self.node.compare(video_a=[], video_b=None)
        self.assertEqual(result["result"], ([None], [None]))
        self.assertEqual(self._payload(result)["a"], {"kind": "empty"})

    def test_rejects_multi_video_none_and_non_video_inputs(self):
        video = FakeVideo(_make_frames(2))
        with self.assertRaisesRegex(ValueError, "只支持单个 VIDEO"):
            self.node.compare(video_a=[video, FakeVideo(_make_frames(2))])
        with self.assertRaisesRegex(ValueError, "空 VIDEO"):
            self.node.compare(video_a=[None])
        with self.assertRaisesRegex(ValueError, "只支持单个 VIDEO"):
            self.node.compare(video_a=[video, np.zeros((2, 2, 3), dtype=np.float32)])
        with self.assertRaisesRegex(ValueError, "只接受 VIDEO"):
            self.node.compare(video_b=np.zeros((2, 2, 3), dtype=np.float32))
        self.assertEqual(video.as_trimmed_calls, [])
        self.assertEqual(video.get_components_calls, 0)
        self.assertEqual(video.direct_get_components_calls, 0)

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_two_sides_passthrough_identity_and_source_fps(self):
        frames_a = _make_frames(4, 16, 16, [0.0, 0.25, 0.5, 1.0])
        frames_b = _make_frames(6, 12, 8)
        video_a = FakeVideo(frames_a, 12)
        video_b = FakeVideo(frames_b, Fraction(24000, 1001))
        original_a = video_a.frames.copy()
        original_b = video_b.frames.copy()

        result = self.node.compare(video_a=[video_a], video_b=video_b)
        self.assertIsInstance(result["result"][0], list)
        self.assertEqual(len(result["result"][0]), 1)
        self.assertIs(result["result"][0][0], video_a)
        self.assertEqual(len(result["result"][1]), 1)
        self.assertIs(result["result"][1][0], video_b)
        np.testing.assert_array_equal(video_a.frames, original_a)
        np.testing.assert_array_equal(video_b.frames, original_b)

        payload = self._payload(result)
        side_a, side_b = payload["a"], payload["b"]
        self.assertEqual(side_a["kind"], "video")
        self.assertEqual(side_a["total"], 4)
        self.assertEqual(side_a["frame_count"], 4)
        self.assertEqual(side_a["expected_frame_count"], 4)
        self.assertEqual(side_a["start"], 0)
        self.assertFalse(side_a["truncated"])
        self.assertEqual(side_a["fps"], 12.0)
        self.assertEqual(side_a["source_fps"], {"numerator": 12, "denominator": 1})
        self.assertAlmostEqual(side_a["duration"], 4 / 12, places=6)

        self.assertEqual(side_b["kind"], "video")
        self.assertEqual(side_b["total"], 6)
        self.assertEqual(side_b["frame_count"], 6)
        self.assertEqual(side_b["expected_frame_count"], 6)
        self.assertEqual(side_b["fps"], float(Fraction(24000, 1001)))
        self.assertEqual(side_b["source_fps"], {"numerator": 24000, "denominator": 1001})
        self.assertAlmostEqual(
            side_b["duration"], round(float(Fraction(6) / Fraction(24000, 1001)), 6), places=6
        )
        self._assert_decode(side_a, expected_frames=4, expected_fps=12)
        self._assert_decode(
            side_b, expected_frames=6, expected_fps=float(Fraction(24000, 1001))
        )
        # 两侧独立调用 as_trimmed，均要求非严格时长；原始对象未被整段解码。
        self.assertTrue(all(call[2] is False for call in video_a.as_trimmed_calls))
        self.assertTrue(all(call[2] is False for call in video_b.as_trimmed_calls))

    # ---- preview_start / 窗口规划 ----

    def test_preview_start_clamps_to_last_frame_single_png(self):
        video = FakeVideo(_make_frames(3, 8, 6, [0.0, 0.5, 1.0]), 12)
        result = self.node.compare(video_a=[video], preview_start=[99])
        self.assertIs(result["result"][0][0], video)
        self.assertEqual(result["result"][1], [None])
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "image")
        self.assertEqual(side["start"], 2)
        self.assertEqual(side["total"], 3)
        self.assertEqual(side["frame_count"], 1)
        self.assertTrue(side["truncated"])
        self.assertEqual(side["fps"], 12.0)
        self.assertEqual(side["source_fps"], {"numerator": 12, "denominator": 1})
        path = os.path.join(TEMP_DIR, side["filename"])
        with Image.open(path) as saved:
            self.assertEqual(saved.size, (8, 6))
            self.assertEqual(saved.getpixel((0, 0))[0], 255)
        # 起点取精确帧边界（不提前 1/4 帧），终点延后 1/4 帧；在源视频末尾处截断。
        start_time, duration, strict = video.as_trimmed_calls[0]
        self.assertAlmostEqual(start_time, 2 / 12, places=6)
        self.assertAlmostEqual(start_time + duration, 3 / 12, places=6)
        self.assertIs(strict, False)

    def test_single_frame_video_uses_png(self):
        video = FakeVideo(_make_frames(1, 8, 6, [0.5]), Fraction(24000, 1001))
        result = self.node.compare(video_b=[video])
        side = self._payload(result)["b"]
        self.assertEqual(side["kind"], "image")
        self.assertEqual(side["start"], 0)
        self.assertEqual(side["total"], 1)
        self.assertEqual(side["frame_count"], 1)
        self.assertFalse(side["truncated"])
        self.assertEqual(side["fps"], float(Fraction(24000, 1001)))
        self.assertEqual(side["source_fps"], {"numerator": 24000, "denominator": 1001})

    def test_plan_preview_window_limits_budget_and_decode_range(self):
        # 低源帧率按 30 秒换算窗口；内存预算为单侧独立的理论字节上限。
        plan = vp.plan_preview_window(100, 5, 1, 16, 16)
        self.assertEqual(plan["offset"], 0)
        self.assertEqual(plan["frame_limit"], 150)
        self.assertEqual(plan["expected"], 100)
        self.assertFalse(plan["memory_limited"])
        self.assertFalse(plan["truncated"])
        self.assertEqual(plan["bytes_per_frame"], 16 * 16 * 3 * 4)

        plan = vp.plan_preview_window(100, 60, 1, 16, 16)
        self.assertEqual(plan["frame_limit"], 300)
        self.assertEqual(plan["expected"], 100)

        plan = vp.plan_preview_window(100, 12, 1, 16, 16, memory_budget_bytes=6144)
        self.assertEqual(plan["bytes_per_frame"], 3072)
        self.assertEqual(plan["expected"], 2)
        self.assertTrue(plan["memory_limited"])
        self.assertTrue(plan["truncated"])
        self.assertEqual(plan["memory_budget_bytes"], 6144)

        plan = vp.plan_preview_window(10, 12, 999, 16, 16)
        self.assertEqual(plan["offset"], 9)
        self.assertEqual(plan["expected"], 1)
        self.assertTrue(plan["truncated"])

        with self.assertRaises(vp.VideoPreviewError) as ctx:
            vp.plan_preview_window(10, 12, 1, 16, 16, memory_budget_bytes=100)
        self.assertEqual(ctx.exception.code, "preview_resource_limit")
        self.assertEqual(ctx.exception.details["expected_frame_count"], 0)
        self.assertEqual(ctx.exception.details["frame_count"], 0)
        self.assertEqual(ctx.exception.details["bytes_per_frame"], 3072)
        self.assertEqual(ctx.exception.details["budget_bytes"], 100)
        self.assertTrue(ctx.exception.details["truncated"])

        with unittest.mock.patch.object(mp, "MAX_PREVIEW_FRAMES", 3):
            plan = vp.plan_preview_window(10, 12, 2, 16, 16)
        self.assertEqual(plan["offset"], 1)
        self.assertEqual(plan["expected"], 3)
        self.assertAlmostEqual(float(plan["decode_start_time"]), 1 / 12, places=6)
        end_time = float(plan["decode_start_time"] + plan["decode_duration"])
        self.assertAlmostEqual(end_time, (1 + 3 + 0.25) / 12, places=6)
        self.assertTrue(plan["truncated"])
        self.assertFalse(plan["end_clamped"])
        # 768 MiB 按整数公式计算（不依赖浮点）：预算帧数 = 预算 // (W×H×3×4)。
        for width, height, expected_frames in ((1280, 720, 72), (1920, 1080, 32), (3840, 2160, 8)):
            with self.subTest(size=f"{width}x{height}"):
                plan = vp.plan_preview_window(1000, 30, 1, width, height)
                bytes_per_frame = width * height * 3 * 4
                self.assertEqual(plan["bytes_per_frame"], bytes_per_frame)
                self.assertEqual(
                    plan["expected"],
                    vp.VIDEO_DECODE_MEMORY_BUDGET_BYTES // bytes_per_frame,
                )
                self.assertTrue(plan["memory_limited"])
        plan = vp.plan_preview_window(10, 12, 3, 16, 16)
        self.assertEqual(plan["offset"], 2)
        self.assertTrue(plan["end_clamped"])

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_preview_start_window_offsets_frames_and_keeps_extra_frames_trimmed(self):
        frames = _make_frames(6, 16, 16, [0.0, 0.2, 0.4, 0.8, 1.0, 1.0])
        video = FakeVideo(frames, 12, trim_mode="extra")
        with unittest.mock.patch.object(mp, "MAX_PREVIEW_FRAMES", 2):
            result = self.node.compare(video_a=[video], preview_start=[2])
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "video")
        self.assertEqual(side["start"], 1)
        self.assertEqual(side["total"], 6)
        self.assertEqual(side["frame_count"], 2)
        self.assertTrue(side["truncated"])
        self.assertEqual(side["expected_frame_count"], 2)
        self.assertEqual(side["decoded_frame_count"], 3)
        self.assertEqual(side["trimmed_tail_frames"], 1)
        self.assertEqual(side["shortfall_frames"], 0)
        self.assertAlmostEqual(side["duration"], 2 / 12, places=6)
        # 起点取精确帧边界（不提前 1/4 帧）、终点延后 1/4 帧；as_trimmed 多带回
        # 尾部一帧（源帧 3），解码后裁回预期窗口（源帧 1、2），且首帧不是源帧 0。
        start_time, duration, strict = video.as_trimmed_calls[0]
        self.assertAlmostEqual(start_time, 1 / 12, places=6)
        self.assertAlmostEqual(start_time + duration, (1 + 2 + 0.25) / 12, places=6)
        self.assertIs(strict, False)
        _, decoded = self._assert_decode(side, expected_frames=2, expected_fps=12)
        self.assertGreater(decoded[0][0, 0, 0], 20)  # 不是源帧 0（~0.0）
        self.assertLess(decoded[0][0, 0, 0], 70)     # ~0.2 * 255
        self.assertLess(decoded[1][0, 0, 0], 130)    # ~0.4 * 255
        self.assertGreater(decoded[1][0, 0, 0], 70)

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_fewer_decoded_frames_update_payload_without_padding(self):
        video = FakeVideo(_make_frames(5, 16, 16), 12, trim_mode="drop")
        result = self.node.compare(video_a=[video])
        self.assertIs(result["result"][0][0], video)
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "video")
        self.assertEqual(side["start"], 0)
        self.assertEqual(side["total"], 5)
        self.assertEqual(side["frame_count"], 4)
        self.assertEqual(side["expected_frame_count"], 5)
        self.assertEqual(side["decoded_frame_count"], 4)
        self.assertEqual(side["trimmed_tail_frames"], 0)
        self.assertEqual(side["shortfall_frames"], 1)
        self.assertEqual(side["shortfall_reason"], "end_of_stream")
        self.assertAlmostEqual(side["duration"], 4 / 12, places=6)
        self.assertTrue(side["truncated"])
        self._assert_decode(side, expected_frames=4, expected_fps=12)
        self.assertEqual(len(video.as_trimmed_calls), 1)

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_window_checks_and_shortfall_diagnostics(self):
        # 1) 窗口恰好结束于视频最后一帧：期望帧全部返回，不产生尾部多余帧。
        with unittest.mock.patch.object(mp, "MAX_PREVIEW_FRAMES", 3):
            video = FakeVideo(_make_frames(5, 8, 8), 12)
            result = self.node.compare(video_a=[video], preview_start=[3])
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "video")
        self.assertEqual(side["start"], 2)
        self.assertEqual(side["total"], 5)
        self.assertEqual(side["frame_count"], 3)
        self.assertEqual(side["expected_frame_count"], 3)
        self.assertEqual(side["decoded_frame_count"], 3)
        self.assertEqual(side["trimmed_tail_frames"], 0)
        self.assertEqual(side["shortfall_frames"], 0)
        self.assertTrue(side["truncated"])
        start_time, duration, strict = video.as_trimmed_calls[0]
        self.assertAlmostEqual(start_time, 2 / 12, places=6)
        self.assertAlmostEqual(start_time + duration, 5 / 12, places=6)
        self.assertIs(strict, False)

        # 2) 窗口未到末尾却少帧：归类 decode_shortfall，仍按实际帧数生成 payload。
        with unittest.mock.patch.object(mp, "MAX_PREVIEW_FRAMES", 2):
            video = FakeVideo(_make_frames(6, 8, 8), 12, trim_mode="drop_two")
            result = self.node.compare(video_a=[video])
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "image")  # 实际只剩 1 帧：按单帧 PNG 预览
        self.assertEqual(side["frame_count"], 1)
        self.assertEqual(side["expected_frame_count"], 2)
        self.assertEqual(side["decoded_frame_count"], 1)
        self.assertEqual(side["shortfall_frames"], 1)
        self.assertEqual(side["shortfall_reason"], "decode_shortfall")
        self.assertTrue(side["truncated"])
        self.assertTrue(side["filename"].endswith(".png"))
        with Image.open(os.path.join(TEMP_DIR, side["filename"])) as saved:
            self.assertEqual(saved.size, (8, 8))

    def test_empty_decoded_frames_reports_decode_failed(self):
        video = FakeVideo(_make_frames(3, 8, 8), 12, trim_mode="empty")
        result = self.node.compare(video_a=[video])
        self.assertIs(result["result"][0][0], video)
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "error")
        self.assertEqual(side["code"], "decode_failed")
        self.assertIn("空帧", side["message"])
        self.assertEqual(side["expected_frame_count"], 3)
        self.assertEqual(side["decoded_frame_count"], 0)
        self.assertEqual(side["frame_count"], 0)
        self.assertTrue(side["truncated"])
        self.assertEqual(video.get_components_calls, 1)

    def test_leading_extra_frames_report_position_uncertain_instead_of_mis_trimming(self):
        # 精确起点正常情况下不会多带前置帧；若裁剪实现额外带回前一帧且超出终点
        # 容差，无法判断多出的帧应从头还是尾裁掉，必须报错而不是猜测。
        video = FakeVideo(_make_frames(6, 8, 8), 12, trim_mode="leading_extra")
        with unittest.mock.patch.object(mp, "MAX_PREVIEW_FRAMES", 2):
            result = self.node.compare(video_a=[video], preview_start=[2])
        self.assertIs(result["result"][0][0], video)
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "error")
        self.assertEqual(side["code"], "frame_position_uncertain")
        self.assertIn("无法确认首帧", side["message"])
        self.assertEqual(side["expected_frame_count"], 2)
        self.assertEqual(side["decoded_frame_count"], 4)
        self.assertEqual(side["frame_count"], 0)
        self.assertTrue(side["truncated"])
        self.assertEqual(video.get_components_calls, 1)

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_one_side_preview_failure_does_not_block_other_side(self):
        bad_a = FakeVideo(_make_frames(3, 8, 8), 12, metadata_error="A metadata broken")
        good_b = FakeVideo(_make_frames(3, 8, 8), 12)
        result = self.node.compare(video_a=[bad_a], video_b=[good_b])
        payload = self._payload(result)
        self.assertEqual(payload["a"]["kind"], "error")
        self.assertEqual(payload["a"]["code"], "metadata_failed")
        self.assertEqual(payload["b"]["kind"], "video")
        self.assertEqual(payload["b"]["frame_count"], 3)
        self.assertIs(result["result"][0][0], bad_a)
        self.assertIs(result["result"][1][0], good_b)

        good_a = FakeVideo(_make_frames(3, 8, 8), 12)
        bad_b = FakeVideo(_make_frames(3, 8, 8), 12, decode_error="B decode broken")
        result = self.node.compare(video_a=[good_a], video_b=[bad_b])
        payload = self._payload(result)
        self.assertEqual(payload["a"]["kind"], "video")
        self.assertEqual(payload["a"]["frame_count"], 3)
        self.assertEqual(payload["b"]["kind"], "error")
        self.assertEqual(payload["b"]["code"], "decode_failed")
        self.assertIs(result["result"][0][0], good_a)
        self.assertIs(result["result"][1][0], bad_b)

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_memory_budget_tightens_each_side_independently(self):
        video_a = FakeVideo(_make_frames(6, 16, 16), 12)
        video_b = FakeVideo(_make_frames(6, 8, 8), 12)
        # 3072 字节/帧（A）与 768 字节/帧（B）：同一预算下 A 只能 2 帧，B 全部 6 帧。
        with unittest.mock.patch.object(vp, "VIDEO_DECODE_MEMORY_BUDGET_BYTES", 6144):
            result = self.node.compare(video_a=[video_a], video_b=[video_b])
        payload = self._payload(result)
        side_a, side_b = payload["a"], payload["b"]
        self.assertEqual(side_a["kind"], "video")
        self.assertEqual(side_a["frame_count"], 2)
        self.assertEqual(side_a["total"], 6)
        self.assertEqual(side_a["start"], 0)
        self.assertTrue(side_a["truncated"])
        self.assertAlmostEqual(side_a["duration"], 2 / 12, places=6)
        self.assertEqual(side_b["kind"], "video")
        self.assertEqual(side_b["frame_count"], 6)
        self.assertFalse(side_b["truncated"])
        self._assert_decode(side_a, expected_frames=2, expected_fps=12)
        self._assert_decode(side_b, expected_frames=6, expected_fps=12)

    def test_single_frame_over_budget_reports_resource_limit_without_decoding(self):
        video = FakeVideo(_make_frames(4, 16, 16), 12)
        with unittest.mock.patch.object(vp, "VIDEO_DECODE_MEMORY_BUDGET_BYTES", 100):
            result = self.node.compare(video_a=[video])
        self.assertIs(result["result"][0][0], video)
        self.assertEqual(result["result"][1], [None])
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "error")
        self.assertEqual(side["code"], "preview_resource_limit")
        self.assertEqual(side["start"], 0)
        self.assertEqual(side["total"], 4)
        self.assertEqual(side["expected_frame_count"], 0)
        self.assertEqual(side["frame_count"], 0)
        self.assertTrue(side["truncated"])
        self.assertEqual(side["bytes_per_frame"], 3072)
        self.assertEqual(side["budget_bytes"], 100)
        self.assertIn("未进行解码", side["message"])
        self.assertEqual(video.as_trimmed_calls, [])
        self.assertEqual(video.get_components_calls, 0)
        self.assertEqual(video.direct_get_components_calls, 0)

    # ---- 裁剪 / 解码 / 编码失败 ----

    def test_missing_as_trimmed_reports_error_and_never_decodes_whole_video(self):
        video = FakeVideo(_make_frames(3), 12, has_as_trimmed=False)
        result = self.node.compare(video_a=[video])
        self.assertIs(result["result"][0][0], video)
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "error")
        self.assertEqual(side["code"], "trim_unavailable")
        self.assertIn("as_trimmed", side["message"])
        self.assertEqual(side["start"], 0)
        self.assertEqual(side["total"], 3)
        self.assertEqual(side["expected_frame_count"], 3)
        self.assertEqual(side["frame_count"], 0)
        self.assertTrue(side["truncated"])
        self.assertEqual(video.get_components_calls, 0)

    def test_as_trimmed_returning_none_reports_error_without_decode(self):
        video = FakeVideo(_make_frames(3), 12, trim_return_none=True)
        result = self.node.compare(video_b=[video])
        self.assertIs(result["result"][1][0], video)
        side = self._payload(result)["b"]
        self.assertEqual(side["kind"], "error")
        self.assertEqual(side["code"], "trim_unavailable")
        self.assertEqual(side["expected_frame_count"], 3)
        self.assertEqual(side["frame_count"], 0)
        self.assertEqual(video.get_components_calls, 0)

    def test_as_trimmed_exception_reports_trim_failed(self):
        video = FakeVideo(_make_frames(3), 12, trim_raise="trim exploded")
        result = self.node.compare(video_a=[video])
        self.assertIs(result["result"][0][0], video)
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "error")
        self.assertEqual(side["code"], "trim_failed")
        self.assertIn("trim exploded", side["message"])
        self.assertEqual(side["frame_count"], 0)
        self.assertTrue(side["truncated"])
        self.assertEqual(video.get_components_calls, 0)

    def test_as_trimmed_positional_only_fallback_and_odd_dimensions(self):
        class PositionalTrimVideo(FakeVideo):
            def as_trimmed(self, start_time, duration):
                return super().as_trimmed(start_time, duration, strict_duration=False)

        video = PositionalTrimVideo(_make_frames(3, 7, 5, [0.0, 0.5, 1.0]), 12)
        video.audio = object()
        with unittest.mock.patch.object(
            mp, "encode_sequence", side_effect=mp.EncoderUnavailable("skip encode")
        ):
            result = self.node.compare(video_a=[video])
        self.assertIs(result["result"][0][0], video)
        self.assertIs(result["result"][0][0].audio, video.audio)
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "image")
        self.assertEqual(side["fallback"]["code"], "encoder_missing")
        path = os.path.join(TEMP_DIR, side["filename"])
        with Image.open(path) as saved:
            self.assertEqual(saved.size, (7, 5))
        self.assertEqual(len(video.as_trimmed_calls), 1)
        self.assertIs(video.as_trimmed_calls[0][2], False)

    def test_decode_failure_does_not_affect_passthrough(self):
        video = FakeVideo(_make_frames(3), 12, decode_error="broken stream")
        result = self.node.compare(video_a=[video])
        self.assertIs(result["result"][0][0], video)
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "error")
        self.assertEqual(side["code"], "decode_failed")
        self.assertIn("broken stream", side["message"])
        self.assertEqual(side["frame_count"], 0)
        self.assertTrue(side["truncated"])
        self.assertEqual(video.get_components_calls, 1)

    def test_metadata_failure_does_not_affect_passthrough(self):
        video = FakeVideo(_make_frames(3), 12, metadata_error="bad metadata")
        result = self.node.compare(video_a=[video])
        self.assertIs(result["result"][0][0], video)
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "error")
        self.assertEqual(side["code"], "metadata_failed")
        self.assertIn("bad metadata", side["message"])
        self.assertEqual(video.as_trimmed_calls, [])
        self.assertEqual(video.get_components_calls, 0)

    def test_encoder_unavailable_falls_back_to_first_frame_with_video_metadata(self):
        video = FakeVideo(_make_frames(3, 8, 6, [0.0, 0.5, 1.0]), 12)
        with unittest.mock.patch.object(
            vp.media_preview,
            "encode_sequence",
            side_effect=mp.EncoderUnavailable("no encoder"),
        ):
            result = self.node.compare(video_a=[video])
        self.assertIs(result["result"][0][0], video)
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "image")
        self.assertEqual(side["fallback"]["code"], "encoder_missing")
        self.assertEqual(side["start"], 0)
        self.assertEqual(side["total"], 3)
        self.assertEqual(side["frame_count"], 1)
        self.assertEqual(side["expected_frame_count"], 3)
        self.assertEqual(side["decoded_frame_count"], 3)
        self.assertTrue(side["truncated"])
        self.assertEqual(side["fps"], 12.0)
        self.assertEqual(side["source_fps"], {"numerator": 12, "denominator": 1})
        # 降级后 payload 的 kind 必须表示实际预览媒体（PNG），不能沿用 video。
        self.assertEqual(side["kind"], "image")
        self.assertTrue(side["filename"].endswith(".png"))
        self.assertEqual(side["images"][0]["filename"], side["filename"])
        path = os.path.join(TEMP_DIR, side["filename"])
        with Image.open(path) as saved:
            self.assertEqual(saved.size, (8, 6))
            self.assertEqual(saved.getpixel((0, 0))[0], 0)

    def test_encoder_error_falls_back_with_encode_failed_and_video_metadata(self):
        video = FakeVideo(_make_frames(3, 8, 6, [0.0, 0.5, 1.0]), 12)
        with unittest.mock.patch.object(
            vp.media_preview,
            "encode_sequence",
            side_effect=mp.EncodeError("boom"),
        ):
            result = self.node.compare(video_b=[video])
        self.assertIs(result["result"][1][0], video)
        side = self._payload(result)["b"]
        self.assertEqual(side["kind"], "image")
        self.assertEqual(side["fallback"]["code"], "encode_failed")
        self.assertEqual(side["frame_count"], 1)
        self.assertEqual(side["expected_frame_count"], 3)
        self.assertEqual(side["decoded_frame_count"], 3)
        self.assertTrue(side["truncated"])
        self.assertEqual(side["source_fps"], {"numerator": 12, "denominator": 1})
        self.assertEqual(side["kind"], "image")
        self.assertTrue(side["filename"].endswith(".png"))

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_source_fps_and_compatible_fps_stay_consistent(self):
        for rate in (Fraction(24000, 1001), Fraction(30000, 1001), Fraction(12, 1), Fraction(60, 1)):
            with self.subTest(rate=str(rate)):
                video = FakeVideo(_make_frames(4, 8, 8), rate)
                result = self.node.compare(video_a=[video])
                side = self._payload(result)["a"]
                source = side["source_fps"]
                exact = Fraction(source["numerator"], source["denominator"])
                self.assertEqual(exact, rate)
                self.assertAlmostEqual(float(exact), side["fps"], places=12)
                self.assertAlmostEqual(
                    side["duration"],
                    round(float(Fraction(side["frame_count"]) / exact), 6),
                    places=6,
                )

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_odd_dimensions_multi_frame_preview_keeps_visible_size(self):
        import av

        video = FakeVideo(_make_frames(2, 7, 5, [0.0, 1.0]), 12)
        result = self.node.compare(video_a=[video])
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "video")
        self.assertEqual((side["width"], side["height"]), (7, 5))
        self.assertEqual((side["source_width"], side["source_height"]), (7, 5))
        self.assertEqual(side["frame_count"], 2)
        path = os.path.join(TEMP_DIR, side["filename"])
        with av.open(path) as container:
            stream = container.streams.video[0]
            frames = list(container.decode(stream))
            self.assertEqual((stream.width, stream.height), (8, 6))
            self.assertEqual(len(frames), 2)

    # ---- Alpha / 进度 ----

    def test_alpha_video_preview_composites_on_black(self):
        white = _make_frames(1, 8, 8, [1.0])
        video_a = FakeVideo(
            white, 12, alpha=np.zeros((1, 8, 8, 1), dtype=np.float32)
        )
        video_b = FakeVideo(
            white, 12, alpha=np.ones((1, 8, 8, 1), dtype=np.float32)
        )
        result = self.node.compare(video_a=[video_a], video_b=[video_b])
        payload = self._payload(result)
        for side, expected in (("a", 0), ("b", 255)):
            data = payload[side]
            self.assertEqual(data["kind"], "image")
            path = os.path.join(TEMP_DIR, data["filename"])
            with Image.open(path) as saved:
                pixel = saved.convert("RGB").getpixel((0, 0))
                self.assertEqual(pixel, (expected, expected, expected))

    def test_alpha_compositing_is_lazy_per_frame(self):
        class CountingImages:
            def __init__(self, array):
                self.array = array
                self.shape = array.shape
                self.calls = []

            def __getitem__(self, index):
                self.calls.append(("rgb", index))
                return self.array[index]

        class CountingAlpha:
            def __init__(self, array):
                self.array = array
                self.shape = array.shape
                self.calls = []

            def __getitem__(self, index):
                self.calls.append(("alpha", index))
                return self.array[index]

        rgb = np.full((3, 8, 8, 3), 1.0, dtype=np.float32)
        alpha = np.zeros((3, 8, 8, 1), dtype=np.float32)
        images = CountingImages(rgb)
        alpha_seq = CountingAlpha(alpha)
        frames = vp._AlphaCompositedFrames(images, alpha_seq)
        # 构造包装器不读取、也不预分配整窗口合成数组。
        self.assertEqual(images.calls, [])
        self.assertEqual(alpha_seq.calls, [])
        self.assertEqual(tuple(frames.shape), (3, 8, 8, 3))
        self.assertEqual(len(frames), 3)
        frame = frames[1]
        self.assertEqual(images.calls, [("rgb", 1)])
        self.assertEqual(alpha_seq.calls, [("alpha", 1)])
        np.testing.assert_array_equal(frame, np.zeros((8, 8, 3), dtype=np.float32))

        # 解码入口对带 Alpha 的窗口返回逐帧包装器，而不是预先生成整段副本。
        video = FakeVideo(
            _make_frames(3, 8, 8, [1.0, 1.0, 1.0]),
            12,
            alpha=np.ones((3, 8, 8, 1), dtype=np.float32),
        )
        plan = vp.plan_preview_window(3, 12, 1, 8, 8)
        decoded = vp.decode_preview_window(video, plan)
        self.assertIsInstance(decoded["frames"], vp._AlphaCompositedFrames)
        np.testing.assert_array_equal(
            decoded["frames"][0], np.ones((8, 8, 3), dtype=np.float32)
        )

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_encoding_progress_reported_per_side(self):
        messages = []

        class FakeServer:
            instance = None

        server_instance = types.SimpleNamespace(
            send_progress_text=lambda text, node_id: messages.append((text, node_id))
        )
        server_module = types.ModuleType("server")
        server_module.PromptServer = type(
            "PromptServer", (), {"instance": server_instance}
        )
        video = FakeVideo(_make_frames(3, 8, 8), 12)
        with unittest.mock.patch.dict(sys.modules, {"server": server_module}):
            self.node.compare(video_a=[video], unique_id=["42"])
        self.assertEqual(messages[0], ("编码 A 侧：1/3 帧", "42"))
        self.assertEqual(messages[-1], ("编码 A 侧：3/3 帧", "42"))
        self.assertTrue(all(node_id == "42" for _, node_id in messages))


@unittest.skipUnless(vcv is not None, f"需要 numpy / Pillow（{LOAD_ERROR}）")
class TestMediaPreviewVideoAdditions(unittest.TestCase):
    """media_preview.py 为 VIDEO 新增的分数帧率与通用窗口 payload 构建。"""

    def test_coerce_positive_fps(self):
        self.assertEqual(mp.coerce_positive_fps(Fraction(24000, 1001)), Fraction(24000, 1001))
        self.assertEqual(mp.coerce_positive_fps(24), Fraction(24, 1))
        self.assertEqual(
            mp.coerce_positive_fps(23.976023976023978), Fraction(24000, 1001)
        )
        self.assertEqual(mp.coerce_positive_fps("30000/1001"), Fraction(30000, 1001))
        self.assertEqual(mp.coerce_positive_fps(Fraction(120, 1)), Fraction(120, 1))
        for bad in (0, -1, 0.0, float("nan"), float("inf"), True, "abc", None):
            with self.assertRaises(ValueError):
                mp.coerce_positive_fps(bad)

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_build_window_media_with_fractional_fps_and_explicit_window(self):
        frames = _make_frames(4, 8, 6)
        payload = mp.build_window_media(
            frames,
            "a",
            Fraction(24000, 1001),
            total=10,
            start=3,
            temp_dir=TEMP_DIR,
        )
        self.assertEqual(payload["kind"], "video")
        self.assertEqual(payload["fps"], float(Fraction(24000, 1001)))
        self.assertEqual(payload["source_fps"], {"numerator": 24000, "denominator": 1001})
        self.assertEqual(payload["frame_count"], 4)
        self.assertEqual(payload["start"], 3)
        self.assertEqual(payload["total"], 10)
        self.assertTrue(payload["truncated"])
        self.assertAlmostEqual(
            payload["duration"],
            round(float(Fraction(4) / Fraction(24000, 1001)), 6),
            places=6,
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
