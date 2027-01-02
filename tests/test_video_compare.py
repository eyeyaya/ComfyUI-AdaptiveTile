"""AdaptiveTileVideoCompare 后端与 VIDEO 预览链路的单元测试（2.7.0 阶段 2.1–2.3）。

覆盖：节点接口/注册、容器解包、VIDEO 透传身份、分数源帧率、preview_start 夹取、
窗口偏移/少帧诊断、解码失败/编码降级、单帧资源超限、Alpha 黑底合成、编码进度、
元数据失败不影响透传；2.7.0 流式链路：Adapter 注册表、有效视频语义（trim/crop/
旋转/镜像/VFR/非零 PTS/Alpha/Components）、窗口规划、单帧合成、build_video_side_preview
新链路、A/B 资源清理顺序与旧整窗链路移除。

运行：python tests/test_video_compare.py
"""

import atexit
import gc
import importlib
import importlib.util
import io
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import textwrap
import time
import types
import unittest
import unittest.mock
import weakref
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


class FakeVideo:
    """测试 VIDEO 源（鸭子类型）：元数据与帧由注册的 FakeVideoAdapter 读取。

    保留 ``get_components`` 以通过 ``is_video_like`` 的 VIDEO 判定，但预览链路
    绝不应调用它（调用即抛 AssertionError，用于验证不整段解码）。
    """

    def __init__(
        self,
        frames,
        fps=12,
        *,
        alpha=None,
        total_frames=None,
        total_frames_exact=True,
        metadata_error=None,
        decode_error=None,
        decode_error_at=None,
        produce_count=None,
        display_width=None,
        display_height=None,
        trim_mode="normal",
        events=None,
        name="A",
    ):
        array = np.asarray(frames)
        if array.dtype == np.uint8:
            self.frames = np.ascontiguousarray(array)
        else:
            self.frames = np.rint(
                np.clip(array.astype(np.float32), 0.0, 1.0) * 255.0
            ).astype(np.uint8)
        self.fps = fps if isinstance(fps, Fraction) else Fraction(fps)
        if alpha is None:
            self.alpha = None
        else:
            alpha_array = np.asarray(alpha)
            if alpha_array.ndim == 4 and alpha_array.shape[-1] == 1:
                alpha_array = alpha_array[..., 0]
            if alpha_array.dtype != np.uint8:
                alpha_array = np.rint(
                    np.clip(alpha_array.astype(np.float32), 0.0, 1.0) * 255.0
                ).astype(np.uint8)
            self.alpha = np.ascontiguousarray(alpha_array)
        height, width = int(self.frames.shape[1]), int(self.frames.shape[2])
        if produce_count is None:
            if trim_mode == "drop":
                produce_count = max(0, int(self.frames.shape[0]) - 1)
            elif trim_mode == "drop_two":
                produce_count = max(0, int(self.frames.shape[0]) - 2)
            elif trim_mode == "empty":
                produce_count = 0
        self.total_frames = (
            int(total_frames) if total_frames is not None else int(self.frames.shape[0])
        )
        self.total_frames_exact = bool(total_frames_exact)
        self.metadata_error = metadata_error
        self.decode_error = decode_error
        self.decode_error_at = decode_error_at
        self.produce_count = produce_count
        self.display_width = int(display_width) if display_width is not None else width
        self.display_height = int(display_height) if display_height is not None else height
        self.events = events if events is not None else []
        self.name = name
        self.get_components_calls = 0

    def _event(self, *event):
        self.events.append((self.name,) + tuple(event))

    def get_components(self):
        self.get_components_calls += 1
        raise AssertionError("preview must not call get_components() on the source VIDEO")

    def get_frame_count(self):
        return self.total_frames

    def get_frame_rate(self):
        return self.fps

    def get_dimensions(self):
        return (self.display_width, self.display_height)

    def make_frame(self, index):
        alpha = None if self.alpha is None else np.ascontiguousarray(self.alpha[index])
        return vp.VideoFrame(
            image_rgb=np.ascontiguousarray(self.frames[index]),
            alpha=alpha,
            width=self.display_width,
            height=self.display_height,
            source_index=index,
            pts=index,
            time=float(index) / float(self.fps),
        )


class FakeVideoAdapter(vp.VideoFrameAdapter):
    """FakeVideo 的注册适配器；在共享 events 列表记录生命周期与关闭顺序。"""

    def __init__(self, video):
        self.video = video
        self.closed = False
        video._event("open")

    def metadata(self):
        video = self.video
        video._event("metadata")
        if video.metadata_error:
            raise vp.VideoPreviewError(
                "metadata_failed",
                video.metadata_error,
                details={"reason": "fake_metadata_failed"},
            )
        return vp.VideoMetadata(
            kind="test",
            width=video.display_width,
            height=video.display_height,
            decoded_width=video.display_width,
            decoded_height=video.display_height,
            frame_rate=video.fps,
            total_frames=video.total_frames,
            total_frames_exact=video.total_frames_exact,
            duration=float(Fraction(video.total_frames) / video.fps) if video.total_frames > 0 else 0.0,
            trim_start=0.0,
            trim_duration=0.0,
            crop_rect=None,
            rotation_quadrant=0,
            mirrored=False,
            has_alpha=video.alpha is not None,
            container_format=None,
            time_base=None,
        )

    def iter_frames(self, start_index, count):
        video = self.video
        video._event("iter", int(start_index), int(count))
        if video.produce_count is None:
            limit = len(video.frames)
        else:
            limit = min(int(video.produce_count), len(video.frames))

        def gen():
            produced = 0
            index = int(start_index)
            try:
                while produced < int(count) and index < limit:
                    if video.decode_error_at is not None and produced == int(video.decode_error_at):
                        video._event("decode_error", index)
                        raise vp.VideoPreviewError(
                            "decode_failed",
                            f"视频解码失败：第 {index + 1} 帧解码失败",
                        )
                    if video.decode_error:
                        video._event("decode_error", index)
                        raise vp.VideoPreviewError("decode_failed", f"视频解码失败：{video.decode_error}")
                    frame = video.make_frame(index)
                    video._event("produce", index)
                    yield frame
                    produced += 1
                    index += 1
            finally:
                video._event("iter_close")

        return gen()

    def close(self):
        if not self.closed:
            self.closed = True
            self.video._event("close")


@unittest.skipIf(vcv is None, f"需要 numpy / Pillow（{LOAD_ERROR}）")
class TestVideoCompareBackend(unittest.TestCase):

    def setUp(self):
        self._prev_adapter = vp.ADAPTER_REGISTRY.get(FakeVideo, _MISSING)
        vp.register_video_adapter(FakeVideo, FakeVideoAdapter)
        self.node = vcv.AdaptiveTileVideoCompare()

    def tearDown(self):
        if self._prev_adapter is _MISSING:
            vp.ADAPTER_REGISTRY.pop(FakeVideo, None)
        else:
            vp.ADAPTER_REGISTRY[FakeVideo] = self._prev_adapter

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
        self.assertIn("流式", cls.DESCRIPTION)
        self.assertIn("VideoFromList", cls.DESCRIPTION)
        self.assertIn("video_a", cls.DESCRIPTION)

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
        self.assertEqual(video.events, [])
        self.assertEqual(video.get_components_calls, 0)

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_two_sides_passthrough_identity_and_source_fps(self):
        frames_a = _make_frames(4, 16, 16, [0.0, 0.25, 0.5, 1.0])
        frames_b = _make_frames(6, 12, 8)
        video_a = FakeVideo(frames_a, 12, name="A")
        video_b = FakeVideo(frames_b, Fraction(24000, 1001), name="B")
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
        self.assertEqual(video_a.get_components_calls, 0)
        self.assertEqual(video_b.get_components_calls, 0)

        payload = self._payload(result)
        side_a, side_b = payload["a"], payload["b"]
        self.assertEqual(side_a["kind"], "video")
        self.assertEqual(side_a["total"], 4)
        self.assertEqual(side_a["frame_count"], 4)
        self.assertEqual(side_a["expected_frame_count"], 4)
        self.assertEqual(side_a["decoded_frame_count"], 4)
        self.assertEqual(side_a["start"], 0)
        self.assertFalse(side_a["truncated"])
        self.assertTrue(side_a["total_frames_exact"])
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
        # 两侧各打开/关闭一次适配器与迭代器，不调用源 VIDEO 的 get_components。
        for video in (video_a, video_b):
            self.assertEqual(sum(1 for e in video.events if e[1] == "open"), 1)
            self.assertEqual(sum(1 for e in video.events if e[1] == "close"), 1)
            self.assertEqual(sum(1 for e in video.events if e[1] == "iter_close"), 1)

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
        self.assertEqual(side["expected_frame_count"], 1)
        self.assertEqual(side["decoded_frame_count"], 1)
        self.assertEqual(side["shortfall_frames"], 0)
        self.assertNotIn("shortfall_reason", side)
        self.assertTrue(side["truncated"])
        self.assertEqual(side["fps"], 12.0)
        self.assertEqual(side["source_fps"], {"numerator": 12, "denominator": 1})
        self.assertIn(("A", "iter", 2, 1), video.events)
        path = os.path.join(TEMP_DIR, side["filename"])
        with Image.open(path) as saved:
            self.assertEqual(saved.size, (8, 6))
            self.assertEqual(saved.getpixel((0, 0))[0], 255)

    def test_single_frame_video_uses_png(self):
        video = FakeVideo(_make_frames(1, 8, 6, [0.5]), Fraction(24000, 1001))
        result = self.node.compare(video_b=[video])
        side = self._payload(result)["b"]
        self.assertEqual(side["kind"], "image")
        self.assertEqual(side["start"], 0)
        self.assertEqual(side["total"], 1)
        self.assertEqual(side["frame_count"], 1)
        self.assertEqual(side["decoded_frame_count"], 1)
        self.assertFalse(side["truncated"])
        self.assertEqual(side["fps"], float(Fraction(24000, 1001)))
        self.assertEqual(side["source_fps"], {"numerator": 24000, "denominator": 1001})

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_preview_start_window_offsets_frames(self):
        frames = _make_frames(6, 16, 16, [0.0, 0.2, 0.4, 0.8, 1.0, 1.0])
        video = FakeVideo(frames, 12)
        with unittest.mock.patch.object(mp, "MAX_PREVIEW_FRAMES", 2):
            result = self.node.compare(video_a=[video], preview_start=[2])
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "video")
        self.assertEqual(side["start"], 1)
        self.assertEqual(side["total"], 6)
        self.assertEqual(side["frame_count"], 2)
        self.assertTrue(side["truncated"])
        self.assertEqual(side["expected_frame_count"], 2)
        self.assertEqual(side["decoded_frame_count"], 2)
        self.assertEqual(side["trimmed_tail_frames"], 0)
        self.assertEqual(side["shortfall_frames"], 0)
        self.assertAlmostEqual(side["duration"], 2 / 12, places=6)
        self.assertIn(("A", "iter", 1, 2), video.events)
        _, decoded = self._assert_decode(side, expected_frames=2, expected_fps=12)
        self.assertGreater(decoded[0][0, 0, 0], 20)  # 不是源帧 0（~0）
        self.assertLess(decoded[0][0, 0, 0], 80)     # ~0.2 * 255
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
        self.assertEqual(sum(1 for e in video.events if e[1] == "iter"), 1)
        self.assertEqual(sum(1 for e in video.events if e[1] == "iter_close"), 1)

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_window_checks_and_shortfall_diagnostics(self):
        # 1) 窗口恰好结束于视频最后一帧：期望帧全部返回，无 shortfall。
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
        self.assertNotIn("shortfall_reason", side)
        self.assertTrue(side["truncated"])

        # 2) 窗口未到末尾却少帧：归类 decode_shortfall，按实际帧数生成 payload。
        with unittest.mock.patch.object(mp, "MAX_PREVIEW_FRAMES", 2):
            video = FakeVideo(_make_frames(6, 8, 8), 12, produce_count=1)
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
        self.assertEqual(side["start"], 0)
        self.assertEqual(side["total"], 3)
        self.assertEqual(side["expected_frame_count"], 3)
        self.assertEqual(side["decoded_frame_count"], 0)
        self.assertEqual(side["frame_count"], 0)
        self.assertEqual(side["trimmed_tail_frames"], 0)
        self.assertTrue(side["truncated"])
        self.assertEqual(video.get_components_calls, 0)
        self.assertIn(("A", "iter_close"), video.events)
        self.assertIn(("A", "close"), video.events)

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_one_side_preview_failure_does_not_block_other_side(self):
        bad_a = FakeVideo(_make_frames(3, 8, 8), 12, metadata_error="A metadata broken", name="A")
        good_b = FakeVideo(_make_frames(3, 8, 8), 12, name="B")
        result = self.node.compare(video_a=[bad_a], video_b=[good_b])
        payload = self._payload(result)
        self.assertEqual(payload["a"]["kind"], "error")
        self.assertEqual(payload["a"]["code"], "metadata_failed")
        self.assertEqual(payload["a"]["reason"], "fake_metadata_failed")
        self.assertIn("A metadata broken", payload["a"]["message"])
        self.assertEqual(payload["b"]["kind"], "video")
        self.assertEqual(payload["b"]["frame_count"], 3)
        self.assertEqual(payload["b"]["decoded_frame_count"], 3)
        self.assertIs(result["result"][0][0], bad_a)
        self.assertIs(result["result"][1][0], good_b)
        self.assertIn(("A", "close"), bad_a.events)
        self.assertNotIn(("A", "iter"), [e[:2] for e in bad_a.events])

        good_a = FakeVideo(_make_frames(3, 8, 8), 12, name="A")
        bad_b = FakeVideo(_make_frames(3, 8, 8), 12, decode_error="B decode broken", name="B")
        result = self.node.compare(video_a=[good_a], video_b=[bad_b])
        payload = self._payload(result)
        self.assertEqual(payload["a"]["kind"], "video")
        self.assertEqual(payload["a"]["frame_count"], 3)
        self.assertEqual(payload["b"]["kind"], "error")
        self.assertEqual(payload["b"]["code"], "decode_failed")
        self.assertIn("B decode broken", payload["b"]["message"])
        self.assertEqual(payload["b"]["decoded_frame_count"], 0)
        self.assertIs(result["result"][0][0], good_a)
        self.assertIs(result["result"][1][0], bad_b)
        self.assertIn(("B", "close"), bad_b.events)

    def test_preview_resource_limit_reports_details_without_decoding(self):
        video = FakeVideo(
            _make_frames(4, 16, 16), 12, display_width=8000, display_height=6000
        )
        result = self.node.compare(video_a=[video])
        self.assertIs(result["result"][0][0], video)
        self.assertEqual(result["result"][1], [None])
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "error")
        self.assertEqual(side["code"], "preview_resource_limit")
        self.assertEqual(side["start"], 0)
        self.assertEqual(side["total"], 4)
        self.assertEqual(side["expected_frame_count"], 0)
        self.assertEqual(side["decoded_frame_count"], 0)
        self.assertEqual(side["frame_count"], 0)
        self.assertEqual(side["trimmed_tail_frames"], 0)
        self.assertTrue(side["truncated"])
        self.assertEqual((side["width"], side["height"]), (8000, 6000))
        self.assertEqual((side["decoded_width"], side["decoded_height"]), (8000, 6000))
        self.assertEqual(side["estimated_frame_bytes"], 8000 * 6000 * 6)
        self.assertEqual(side["pixel_limit"], vp.MAX_FRAME_PIXELS)
        self.assertEqual(side["byte_limit"], vp.MAX_FRAME_WORKING_SET_BYTES)
        self.assertIn("未进行解码", side["message"])
        self.assertEqual(video.get_components_calls, 0)
        self.assertEqual([e[1] for e in video.events], ["open", "metadata", "close"])

    def test_decode_failure_does_not_affect_passthrough(self):
        video = FakeVideo(_make_frames(3), 12, decode_error="broken stream")
        result = self.node.compare(video_a=[video])
        self.assertIs(result["result"][0][0], video)
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "error")
        self.assertEqual(side["code"], "decode_failed")
        self.assertIn("broken stream", side["message"])
        self.assertEqual(side["frame_count"], 0)
        self.assertEqual(side["expected_frame_count"], 3)
        self.assertEqual(side["decoded_frame_count"], 0)
        self.assertTrue(side["truncated"])
        self.assertEqual(video.get_components_calls, 0)
        self.assertIn(("A", "iter_close"), video.events)
        self.assertIn(("A", "close"), video.events)

    def test_sequence_capacity_enforced_with_shared_run_id(self):
        video = FakeVideo(_make_frames(2, 8, 8), 12)
        with unittest.mock.patch.object(
            mp, "encode_rgb24_sequence", side_effect=mp.EncoderUnavailable("no encoder")
        ), unittest.mock.patch.object(
            mp, "cleanup_expired_sequences", return_value=0
        ) as cleanup, unittest.mock.patch.object(
            mp, "enforce_sequence_capacity",
            return_value={"removed_groups": 0},
        ) as enforce:
            result = self.node.compare(video_a=[video])
        self.assertIs(result["result"][0][0], video)
        self.assertNotIn("run_id", self._payload(result))
        run_id = cleanup.call_args.kwargs["keep_run_id"]
        self.assertRegex(run_id, r"^[0-9a-f]{12}$")
        cleanup.assert_called_once_with(TEMP_DIR, keep_run_id=run_id)
        enforce.assert_called_once_with(TEMP_DIR, keep_run_id=run_id)

    def test_shared_run_id_passed_to_both_sides_and_noted_while_active(self):
        video_a = FakeVideo(_make_frames(1, 8, 8), 12, name="A")
        video_b = FakeVideo(_make_frames(1, 8, 8), 12, name="B")
        seen = {}

        def fake_side_preview(video, side, preview_start, temp_dir=None,
                              progress=None, *, crf=None, run_id=None):
            seen[side] = run_id
            return {"kind": "empty"}

        snapshot_holder = {}
        real_note = mp.note_issued_sequence_group

        def spy_note(group_id, *, now=None):
            real_note(group_id, now=now)
            active, recent = mp._sequence_protection_snapshot(
                time.time(), include_recent=True
            )
            snapshot_holder["active"] = active
            snapshot_holder["recent"] = recent
            snapshot_holder["group_id"] = group_id

        with unittest.mock.patch.object(
            vcv.video_preview, "build_video_side_preview", side_effect=fake_side_preview
        ), unittest.mock.patch.object(
            mp, "cleanup_expired_sequences", return_value=0
        ), unittest.mock.patch.object(
            mp, "enforce_sequence_capacity", return_value={"removed_groups": 0}
        ), unittest.mock.patch.object(
            mp, "note_issued_sequence_group", side_effect=spy_note
        ):
            result = self.node.compare(video_a=[video_a], video_b=[video_b])
        self.assertNotIn("run_id", self._payload(result))
        self.assertRegex(seen["a"], r"^[0-9a-f]{12}$")
        self.assertEqual(seen["a"], seen["b"])
        # note 在 active 保护上下文内调用：此时快照仍包含该组 active，且已登记 recent。
        self.assertEqual(snapshot_holder["group_id"], seen["a"])
        self.assertIn(seen["a"], snapshot_holder["active"])
        self.assertIn(seen["a"], snapshot_holder["recent"])
        # 退出上下文后保护释放。
        active_after, _ = mp._sequence_protection_snapshot(
            time.time(), include_recent=True
        )
        self.assertNotIn(seen["a"], active_after)

    def test_sequence_capacity_exception_does_not_affect_result(self):
        video = FakeVideo(_make_frames(2, 8, 8), 12)
        with unittest.mock.patch.object(
            mp, "encode_rgb24_sequence", side_effect=mp.EncoderUnavailable("no encoder")
        ), unittest.mock.patch.object(
            mp, "enforce_sequence_capacity",
            side_effect=RuntimeError("capacity boom"),
        ), self.assertLogs(vcv.logger, level="WARNING") as logs:
            result = self.node.compare(video_a=[video])
        self.assertIs(result["result"][0][0], video)
        self.assertTrue(any("capacity boom" in line for line in logs.output))

    def test_metadata_failure_does_not_affect_passthrough(self):
        video = FakeVideo(_make_frames(3), 12, metadata_error="bad metadata")
        result = self.node.compare(video_a=[video])
        self.assertIs(result["result"][0][0], video)
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "error")
        self.assertEqual(side["code"], "metadata_failed")
        self.assertIn("bad metadata", side["message"])
        self.assertEqual(video.get_components_calls, 0)
        self.assertEqual([e[1] for e in video.events], ["open", "metadata", "close"])

    def test_encoder_unavailable_falls_back_to_first_frame_with_video_metadata(self):
        video = FakeVideo(_make_frames(3, 8, 6, [0.0, 0.5, 1.0]), 12)
        with unittest.mock.patch.object(
            mp,
            "encode_rgb24_sequence",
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
        # 降级时 decoded_frame_count 为实际已读取帧数（首帧 + 次帧），不改成 1，
        # 也不把编码失败误标为 end_of_stream。
        self.assertEqual(side["decoded_frame_count"], 2)
        self.assertEqual(side["shortfall_frames"], 1)
        self.assertNotIn("shortfall_reason", side)
        self.assertTrue(side["truncated"])
        self.assertEqual(side["fps"], 12.0)
        self.assertEqual(side["source_fps"], {"numerator": 12, "denominator": 1})
        self.assertTrue(side["filename"].endswith(".png"))
        self.assertEqual(side["images"][0]["filename"], side["filename"])
        path = os.path.join(TEMP_DIR, side["filename"])
        with Image.open(path) as saved:
            self.assertEqual(saved.size, (8, 6))
            self.assertEqual(saved.getpixel((0, 0))[0], 0)
        # 降级前已及时关闭帧迭代器与适配器。
        self.assertIn(("A", "iter_close"), video.events)
        self.assertIn(("A", "close"), video.events)
        self.assertEqual(sum(1 for e in video.events if e[1] == "produce"), 2)

    def test_encoder_error_falls_back_with_encode_failed_and_video_metadata(self):
        video = FakeVideo(_make_frames(3, 8, 6, [0.0, 0.5, 1.0]), 12, name="B")
        with unittest.mock.patch.object(
            mp, "encode_rgb24_sequence", side_effect=mp.EncodeError("boom")
        ):
            with self.assertLogs(vp.logger, level="WARNING") as captured:
                result = self.node.compare(video_b=[video])
        self.assertIs(result["result"][1][0], video)
        side = self._payload(result)["b"]
        self.assertEqual(side["kind"], "image")
        self.assertEqual(side["fallback"]["code"], "encode_failed")
        self.assertEqual(side["frame_count"], 1)
        self.assertEqual(side["expected_frame_count"], 3)
        self.assertEqual(side["decoded_frame_count"], 2)
        self.assertEqual(side["shortfall_frames"], 1)
        self.assertNotIn("shortfall_reason", side)
        self.assertTrue(side["total_frames_exact"])
        self.assertTrue(side["truncated"])
        self.assertEqual(side["source_fps"], {"numerator": 12, "denominator": 1})
        self.assertTrue(side["filename"].endswith(".png"))
        self.assertIn(("B", "close"), video.events)
        # 降级日志按「编码失败后降级」措辞，不误报为解码少帧。
        log_text = "\n".join(captured.output)
        self.assertIn("fell back to first-frame PNG", log_text)
        self.assertNotIn("decoded fewer frames than planned", log_text)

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

    def test_odd_dimensions_encoder_fallback_png_keeps_visible_size(self):
        video = FakeVideo(_make_frames(3, 7, 5, [0.0, 0.5, 1.0]), 12)
        video.audio = object()
        with unittest.mock.patch.object(
            mp,
            "encode_rgb24_sequence",
            side_effect=mp.EncoderUnavailable("skip encode"),
        ):
            result = self.node.compare(video_a=[video])
        self.assertIs(result["result"][0][0], video)
        self.assertIs(result["result"][0][0].audio, video.audio)
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "image")
        self.assertEqual(side["fallback"]["code"], "encoder_missing")
        self.assertEqual((side["width"], side["height"]), (7, 5))
        self.assertEqual((side["decoded_frame_count"], side["expected_frame_count"]), (2, 3))
        path = os.path.join(TEMP_DIR, side["filename"])
        with Image.open(path) as saved:
            self.assertEqual(saved.size, (7, 5))

    # ---- Alpha / 进度 ----

    def test_alpha_video_preview_composites_on_black(self):
        white = _make_frames(1, 8, 8, [1.0])
        video_a = FakeVideo(
            white, 12, alpha=np.zeros((1, 8, 8, 1), dtype=np.float32), name="A"
        )
        video_b = FakeVideo(
            white, 12, alpha=np.ones((1, 8, 8, 1), dtype=np.float32), name="B"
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

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_alpha_multi_frame_composites_on_black(self):
        frames = _make_frames(2, 8, 8, [1.0, 1.0])
        alpha = np.stack(
            [np.zeros((8, 8), dtype=np.float32), np.full((8, 8), 0.5, dtype=np.float32)],
            axis=0,
        )
        video = FakeVideo(frames, 12, alpha=alpha)
        result = self.node.compare(video_a=[video])
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "video")
        self.assertEqual(side["frame_count"], 2)
        _, decoded = self._assert_decode(side, expected_frames=2, expected_fps=12)
        self.assertLess(float(decoded[0].mean()), 12.0)
        self.assertGreater(float(decoded[1].mean()), 100.0)
        self.assertLess(float(decoded[1].mean()), 155.0)

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_encoding_progress_reported_per_side(self):
        messages = []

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
    def test_build_window_media_stream_with_fractional_fps_and_explicit_window(self):
        frames = [
            np.full((6, 8, 3), value, dtype=np.uint8)
            for value in (32, 96, 160, 224)
        ]
        payload = mp.build_window_media_stream(
            iter(frames),
            "a",
            Fraction(24000, 1001),
            total=10,
            total_frames_exact=True,
            start=3,
            width=8,
            height=6,
            expected_frame_count=4,
            temp_dir=TEMP_DIR,
        )
        self.assertEqual(payload["kind"], "video")
        self.assertEqual(payload["fps"], float(Fraction(24000, 1001)))
        self.assertEqual(payload["source_fps"], {"numerator": 24000, "denominator": 1001})
        self.assertEqual(payload["frame_count"], 4)
        self.assertEqual(payload["start"], 3)
        self.assertEqual(payload["total"], 10)
        self.assertTrue(payload["truncated"])
        self.assertTrue(payload["total_frames_exact"])
        self.assertAlmostEqual(
            payload["duration"],
            round(float(Fraction(4) / Fraction(24000, 1001)), 6),
            places=6,
        )
        self.assertTrue(os.path.exists(os.path.join(TEMP_DIR, payload["filename"])))

    def test_legacy_build_window_media_interface_removed(self):
        # 2.8.0 阶段 1：旧 IMAGE MP4 链路（build_window_media / encode_sequence 等）
        # 随原始分辨率 PNG 序列替换一并移除；VIDEO 只走 build_window_media_stream。
        for name in (
            "build_window_media",
            "build_side_media",
            "encode_sequence",
            "fit_preview_size",
            "_preview_sizes",
            "_canvas_frame",
            "_resize_rgb",
            "_to_rgb",
            "_composite_black",
            "_image_payload",
            "_fallback_image_payload",
            "_fallback_window_image_payload",
            "MAX_PREVIEW_EDGE",
        ):
            self.assertFalse(
                hasattr(mp, name),
                f"media_preview 不应再保留旧 IMAGE 链路符号 {name}",
            )


# ===========================================================================
# 2.7.0 阶段 2.1：Adapter / 窗口规划 / 单帧合成
# ===========================================================================

try:
    import av as _av
except Exception:  # pragma: no cover
    _av = None

try:
    from comfy_api.latest import InputImpl as _ComfyInputImpl
except Exception as _comfy_exc:  # pragma: no cover
    _ComfyInputImpl = None
    COMFY_IMPORT_ERROR = _comfy_exc
else:
    COMFY_IMPORT_ERROR = None


def _phase21_codec_ok(name):
    if _av is None:
        return False
    try:
        _av.codec.Codec(name, "w")
        return True
    except Exception:
        return False


_PHASE21_MISSING_CODECS = [name for name in ("libx264", "ffv1", "prores_ks") if not _phase21_codec_ok(name)]
MEDIA_OK = _av is not None and not _PHASE21_MISSING_CODECS and vp is not None and np is not None
MEDIA_SKIP_REASON = (
    f"需要 PyAV + numpy + libx264/ffv1/prores_ks 编码器（缺失：{_PHASE21_MISSING_CODECS or '无，LOAD_ERROR=见模块加载'}）"
)


def _phase21_frame(index, width, height):
    """带四角色块与帧序号的确定性测试图案（用于方向/裁剪的最终像素校验）。"""
    x = np.linspace(0, 255, width, dtype=np.float32)[None, :]
    y = np.linspace(0, 255, height, dtype=np.float32)[:, None]
    frame = np.empty((height, width, 3), dtype=np.uint8)
    frame[..., 0] = np.broadcast_to(x, (height, width)).astype(np.uint8)
    frame[..., 1] = np.broadcast_to(y, (height, width)).astype(np.uint8)
    frame[..., 2] = (
        (np.broadcast_to(x, (height, width)) + np.broadcast_to(y, (height, width)) * 0.5 + index * 19.0)
        % 256.0
    ).astype(np.uint8)
    marker = max(4, min(width, height) // 6)
    frame[0:marker, 0:marker] = (255, 0, 0)
    frame[0:marker, width - marker:width] = (0, 255, 0)
    frame[height - marker:height, 0:marker] = (0, 0, 255)
    frame[height - marker:height, width - marker:width] = (255, 255, 255)
    return np.ascontiguousarray(frame)


def _phase21_rgba_frame(index, width, height):
    frame = np.zeros((height, width, 4), dtype=np.uint8)
    frame[..., 0] = 100 + index * 5
    frame[..., 1] = 120
    frame[..., 2] = 60
    frame[..., 3] = 64 + index * 8
    frame[: height // 4, : width // 4, 3] = 255
    return np.ascontiguousarray(frame)


def _phase21_encode(path, frames, fps, *, codec="libx264", pix_fmt="yuv420p", fmt=None,
                    options=None, container_options=None, rgba=False):
    kwargs = {"mode": "w"}
    if fmt is not None:
        kwargs["format"] = fmt
    if container_options:
        kwargs["options"] = dict(container_options)
    container = _av.open(path, **kwargs)
    try:
        rate = fps if isinstance(fps, Fraction) else Fraction(fps)
        stream = container.add_stream(codec, rate=rate)
        height, width = int(frames[0].shape[0]), int(frames[0].shape[1])
        stream.width = width
        stream.height = height
        stream.pix_fmt = pix_fmt
        if options:
            stream.options = dict(options)
        for array in frames:
            frame = _av.VideoFrame.from_ndarray(array, format="rgba" if rgba else "rgb24")
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    finally:
        container.close()


def _phase21_make_vfr(path, count=30, width=64, height=48, fps=24):
    container = _av.open(path, "w", format="matroska")
    try:
        stream = container.add_stream("ffv1", rate=Fraction(fps))
        stream.width, stream.height, stream.pix_fmt = width, height, "bgr0"
        tick = 0
        for index in range(count):
            if index % 7 == 0:
                tick += 3
            elif index % 3 == 0:
                tick += 2
            else:
                tick += 1
            frame = _av.VideoFrame.from_ndarray(_phase21_frame(index, width, height), format="rgb24")
            frame.pts = tick
            frame.time_base = Fraction(1, fps)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    finally:
        container.close()


def _phase21_make_nonzero_pts(path, count=6, width=64, height=48, fps=24):
    container = _av.open(path, "w", format="matroska")
    try:
        stream = container.add_stream("ffv1", rate=Fraction(fps))
        stream.width, stream.height, stream.pix_fmt = width, height, "bgr0"
        for index in range(count):
            frame = _av.VideoFrame.from_ndarray(_phase21_frame(index, width, height), format="rgb24")
            frame.pts = fps + index  # 首帧 pts=fps → 1.0s（非零时间轴原点）
            frame.time_base = Fraction(1, fps)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    finally:
        container.close()


_TKHD_FIXED_ONE = 65536
_ORIENTATION_MATRICES = {
    # 名称 -> tkhd 显示矩阵（16.16 定点，字节序大端，[a b u; c d v; x y w] 展开）
    "identity": [_TKHD_FIXED_ONE, 0, 0, 0, _TKHD_FIXED_ONE, 0, 0, 0, 0x40000000],
    "quadrant1": [0, -_TKHD_FIXED_ONE, 0, _TKHD_FIXED_ONE, 0, 0, 0, 0, 0x40000000],
    "quadrant2": [-_TKHD_FIXED_ONE, 0, 0, 0, -_TKHD_FIXED_ONE, 0, 0, 0, 0x40000000],
    "quadrant3": [0, _TKHD_FIXED_ONE, 0, -_TKHD_FIXED_ONE, 0, 0, 0, 0, 0x40000000],
    "hflip": [-_TKHD_FIXED_ONE, 0, 0, 0, _TKHD_FIXED_ONE, 0, 0, 0, 0x40000000],
    "vflip": [_TKHD_FIXED_ONE, 0, 0, 0, -_TKHD_FIXED_ONE, 0, 0, 0, 0x40000000],
    "transpose": [0, _TKHD_FIXED_ONE, 0, _TKHD_FIXED_ONE, 0, 0, 0, 0, 0x40000000],
    "transverse": [0, -_TKHD_FIXED_ONE, 0, -_TKHD_FIXED_ONE, 0, 0, 0, 0, 0x40000000],
}
# 与实现一致的期望（vflip 先镜像 → np.rot90(k=quadrant)）；
# 名称 hflip/vflip 对应最终像素效果，EXIF orientation 2/4/5/7 由 mirrored + quadrant 组合覆盖。
_ORIENTATION_EXPECTED = {
    "identity": (0, False),
    "quadrant1": (1, False),
    "quadrant2": (2, False),
    "quadrant3": (3, False),
    "hflip": (2, True),
    "vflip": (0, True),
    "transpose": (3, True),
    "transverse": (1, True),
}


def _patch_tkhd_matrix(path, matrix9):
    with open(path, "rb") as handle:
        data = bytearray(handle.read())
    index = data.find(b"tkhd")
    if index <= 0:
        raise AssertionError("MP4 缺少 tkhd box")
    payload = index + 4
    if data[payload] != 0:
        raise AssertionError(f"仅支持 tkhd version 0，实际 {data[payload]}")
    offset = payload + 40  # version/flags(4)+times(16)+track/reserved/duration(12)+reserved(8)+layer/alt/vol/reserved(8)
    for k, value in enumerate(matrix9):
        struct.pack_into(">i", data, offset + 4 * k, value)
    with open(path, "wb") as handle:
        handle.write(data)


def _decode_raw_rgb(path):
    frames = []
    with _av.open(path) as container:
        stream = container.streams.video[0]
        for frame in container.decode(stream):
            frames.append(np.ascontiguousarray(frame.to_ndarray(format="rgb24")))
    return frames


def _decode_raw_rgba(path):
    frames = []
    with _av.open(path) as container:
        stream = container.streams.video[0]
        for frame in container.decode(stream):
            frames.append(np.ascontiguousarray(frame.to_ndarray(format="rgba")))
    return frames


def _phase21_expected_orientation(raw, quadrant, mirrored):
    image = raw
    if mirrored:
        image = image[::-1]
    if quadrant:
        image = np.rot90(image, k=quadrant)
    return np.ascontiguousarray(image)


def _phase21_stream_video(source, trim=(0.0, 0.0), crop=None):
    """最小 VideoFromFile 替身：仅暴露 Adapter 依赖的三个方法。"""
    obj = types.SimpleNamespace()
    obj.get_stream_source = lambda: source
    obj.get_active_trim_window = lambda: trim
    obj.get_active_crop_rect = lambda: crop
    return obj


def _phase21_metadata(**overrides):
    values = dict(
        kind="file",
        width=320,
        height=240,
        decoded_width=320,
        decoded_height=240,
        frame_rate=Fraction(24),
        total_frames=120,
        total_frames_exact=True,
        duration=5.0,
        trim_start=0.0,
        trim_duration=0.0,
        crop_rect=None,
        rotation_quadrant=0,
        mirrored=False,
        has_alpha=False,
        container_format="mov,mp4,m4a,3gp,3g2,mj2",
        time_base=Fraction(1, 12288),
    )
    values.update(overrides)
    return vp.VideoMetadata(**values)


def _phase21_video_frame(metadata, rgb=None, alpha=None):
    height, width = int(metadata.height), int(metadata.width)
    if rgb is None:
        rgb = np.zeros((height, width, 3), dtype=np.uint8)
    return vp.VideoFrame(
        image_rgb=rgb,
        alpha=alpha,
        width=width,
        height=height,
        source_index=0,
        pts=None,
        time=None,
    )


def _assert_vp_error(testcase, code, fn, *args, **kwargs):
    with testcase.assertRaises(vp.VideoPreviewError) as ctx:
        fn(*args, **kwargs)
    error = ctx.exception
    testcase.assertEqual(error.code, code, msg=f"code={error.code} message={error}")
    return error


class _Phase21UnregisteredVideo:
    pass


class _Phase21DummyVideo:
    pass


class _Phase21ListLikeVideo:
    pass


class _Phase21NotAdapter:
    pass


class _Phase21DummyAdapter(vp.VideoFrameAdapter):
    def __init__(self, video):
        self.video = video

    def metadata(self):
        raise NotImplementedError

    def iter_frames(self, start_index, count):
        return iter(())


class _Phase21RegisteredStreamVideo:
    def __init__(self, path):
        self._path = path

    def get_stream_source(self):
        return self._path

    def get_active_trim_window(self):
        return (0.0, 0.0)

    def get_active_crop_rect(self):
        return None


@unittest.skipUnless(vp is not None and np is not None, f"需要 numpy 与可加载模块：{LOAD_ERROR}")
class TestPhase21PlanAndHelpers(unittest.TestCase):
    """阶段 2.1：格式白名单 / 注册表 / 窗口规划（单帧资源预检阈值）/ 合成 / 几何不变量。"""

    def test_is_exact_frame_count_container_aliases(self):
        for value in ("mov", "MOV", " mov ", "mov,mp4,m4a,3gp,3g2,mj2", "isom,mov", " mp4 , mov "):
            self.assertTrue(vp.is_exact_frame_count_container(value), msg=repr(value))
        for value in ("matroska,webm", "avi", "mp4", "webm", "movement", "isom", "mp4,m4a", "", None):
            self.assertFalse(vp.is_exact_frame_count_container(value), msg=repr(value))

    def test_effective_window_fraction_ceil_tick_boundaries(self):
        # fraction_ceil：精确向上取整（替代 int() 向零截断）
        self.assertEqual(vp.fraction_ceil(Fraction(500)), 500)
        self.assertEqual(vp.fraction_ceil(Fraction(4995, 10)), 500)  # 499.5 → 500
        self.assertEqual(int(Fraction(4995, 10)), 499)                # 旧 int() 截断会选错帧
        self.assertEqual(vp.fraction_ceil(Fraction(499, 1)), 499)
        self.assertEqual(vp.fraction_ceil(Fraction(-3, 2)), -1)
        for num in range(-40, 80):
            for den in (1, 2, 3, 4, 10, 1001):
                value = Fraction(num, den)
                self.assertEqual(vp.fraction_ceil(value), math.ceil(value), msg=repr(value))

        # 统一有效窗口：trim 起点/终点与起点时间均为精确 Fraction
        start_t, end_t, start_at = vp._resolve_effective_window(0.25, 0.0, Fraction(24), 0)
        self.assertEqual(start_t, Fraction(1, 4))
        self.assertIsNone(end_t)
        self.assertEqual(start_at, Fraction(1, 4))
        start_t, end_t, start_at = vp._resolve_effective_window(0.25, 0.25, Fraction(24), 3)
        self.assertEqual(end_t, Fraction(1, 2))
        self.assertEqual(start_at, Fraction(1, 4) + Fraction(3, 24))
        self.assertIsNone(vp._resolve_effective_window(0.0, 0.0, Fraction(24), 0)[1])

        tb = Fraction(1, 1000)
        # ① 正好落在整数 tick：边界语义不变
        start_pts, end_pts = vp._resolve_pts_bounds(0.0, 0.25, Fraction(12), 2, Fraction(1, 12288))
        self.assertEqual(start_pts, 2048)  # 2/12 s = 1/6 s → 2048 tick 整数
        self.assertEqual(end_pts, 3072)    # 0.25 s → 3072 tick 整数
        self.assertEqual(vp._resolve_pts_bounds(0.0, 0.0, Fraction(24), 0, tb), (0, None))

        # ② 起点落在两个 tick 之间：499.5 → start_pts=500，不纳入 pts=499
        start_pts, end_pts = vp._resolve_pts_bounds(0.4995, 0.0, Fraction(24), 0, tb)
        self.assertEqual((start_pts, end_pts), (500, None))
        self.assertLess(499, start_pts)   # pts=499 × tb < start_time → 排除
        self.assertGreaterEqual(500, start_pts)

        # ③ 终点落在两个 tick 之间：end_pts=500，保留 pts=499、排除 pts>=500
        start_pts, end_pts = vp._resolve_pts_bounds(0.0, 0.4995, Fraction(24), 0, tb)
        self.assertEqual((start_pts, end_pts), (0, 500))
        self.assertTrue(499 >= start_pts and 499 < end_pts)   # 窗口内最后一帧保留
        self.assertFalse(500 < end_pts)                       # 终点为独占上界

        # 8000 组抽样（无 trim + 带 trim 各一组）：断言与独立 math.ceil(Fraction) 一致，
        # 且满足 start_pts - 1 < time/tb <= start_pts（不含早于起点的帧、不排除窗口内末帧）
        fps_values = (Fraction(24000, 1001), Fraction(30000, 1001), Fraction(60000, 1001),
                      Fraction(24), Fraction(12))
        time_bases = (Fraction(1, 90000), Fraction(1, 1000), Fraction(1, 12288), Fraction(1, 24000))
        checked = 0
        for fps in fps_values:
            for time_base in time_bases:
                for index in range(400):
                    for trim_start, trim_duration in ((0.0, 0.0), (0.123, 0.75)):
                        start_pts, end_pts = vp._resolve_pts_bounds(
                            trim_start, trim_duration, fps, index, time_base
                        )
                        start_time = vp._to_exact_seconds(trim_start) + Fraction(index) / fps
                        ratio = start_time / time_base
                        self.assertEqual(start_pts, math.ceil(ratio))
                        self.assertTrue(start_pts - 1 < ratio <= start_pts, msg=repr(ratio))
                        if trim_duration > 0:
                            trim_end = vp._to_exact_seconds(trim_start) + vp._to_exact_seconds(trim_duration)
                            end_ratio = trim_end / time_base
                            self.assertEqual(end_pts, math.ceil(end_ratio))
                            self.assertTrue(end_pts - 1 < end_ratio <= end_pts, msg=repr(end_ratio))
                        else:
                            self.assertIsNone(end_pts)
                        checked += 1
        self.assertEqual(checked, 16000)

    def test_registry_exact_type_and_streaming_unavailable(self):
        error = _assert_vp_error(
            self, "streaming_unavailable", vp.open_video_adapter, _Phase21UnregisteredVideo()
        )
        self.assertEqual(error.details.get("video_type"), "_Phase21UnregisteredVideo")
        self.assertIn("未注册", str(error))

        with self.assertRaises(TypeError):
            vp.register_video_adapter("not-a-type", _Phase21DummyAdapter)
        with self.assertRaises(TypeError):
            vp.register_video_adapter(_Phase21DummyVideo, object)
        with self.assertRaises(TypeError):
            vp.register_video_adapter(_Phase21DummyVideo, _Phase21NotAdapter)
        with self.assertRaises(TypeError):
            vp.register_video_adapter(_Phase21DummyVideo, int)

        try:
            vp.register_video_adapter(_Phase21DummyVideo, _Phase21DummyAdapter)
            adapter = vp.open_video_adapter(_Phase21DummyVideo())
            self.assertIsInstance(adapter, _Phase21DummyAdapter)
            self.assertIsInstance(adapter.video, _Phase21DummyVideo)
            self.assertIsNone(adapter.close())
            with adapter as entered:
                self.assertIs(entered, adapter)

            class _Derived(_Phase21DummyVideo):
                pass

            derived_error = _assert_vp_error(
                self, "streaming_unavailable", vp.open_video_adapter, _Derived()
            )
            self.assertEqual(derived_error.details.get("video_type"), "_Derived")

            vp.register_video_adapter(_Phase21ListLikeVideo, None)
            list_error = _assert_vp_error(
                self, "streaming_unavailable", vp.open_video_adapter, _Phase21ListLikeVideo()
            )
            self.assertEqual(list_error.details.get("video_type"), "_Phase21ListLikeVideo")
            self.assertIn("CreateVideo", str(list_error))
            self.assertIn('codec="none"', str(list_error))
        finally:
            for cls in (_Phase21DummyVideo, _Phase21ListLikeVideo):
                vp.ADAPTER_REGISTRY.pop(cls, None)

    def test_plan_index_conversion_and_frame_limit(self):
        metadata = _phase21_metadata(total_frames=300, frame_rate=Fraction(30), duration=10.0)
        plan = vp.plan_preview_window(metadata, 1)
        self.assertEqual(plan.start_index, 0)
        self.assertEqual(plan.frame_limit, 300)
        self.assertEqual(plan.expected_frame_count, 300)
        self.assertEqual(plan.available, 300)
        self.assertEqual(plan.preview_start, 1)
        self.assertEqual(plan.total, 300)
        self.assertTrue(plan.total_frames_exact)
        self.assertEqual(plan.fps, Fraction(30))
        self.assertTrue(plan.end_clamped)
        self.assertFalse(plan.truncated)

        metadata600 = _phase21_metadata(total_frames=600, frame_rate=Fraction(30), duration=20.0)
        plan = vp.plan_preview_window(metadata600, 1)
        self.assertEqual((plan.start_index, plan.expected_frame_count, plan.available), (0, 300, 600))
        self.assertTrue(plan.truncated)
        self.assertFalse(plan.end_clamped)

        plan = vp.plan_preview_window(metadata600, 300)
        self.assertEqual((plan.start_index, plan.expected_frame_count, plan.available), (299, 300, 301))
        self.assertTrue(plan.truncated)
        self.assertFalse(plan.end_clamped)

        plan = vp.plan_preview_window(metadata600, 301)
        self.assertEqual((plan.start_index, plan.expected_frame_count, plan.available), (300, 300, 300))
        self.assertTrue(plan.truncated)
        self.assertTrue(plan.end_clamped)

        plan = vp.plan_preview_window(metadata600, 999)
        self.assertEqual((plan.start_index, plan.expected_frame_count, plan.available), (599, 1, 1))
        self.assertTrue(plan.truncated)
        self.assertTrue(plan.end_clamped)

        # 秒数上限：floor(30 × 8) = 240
        low_fps = _phase21_metadata(total_frames=500, frame_rate=Fraction(8), duration=62.5)
        plan = vp.plan_preview_window(low_fps, 2)
        self.assertEqual(plan.frame_limit, 240)
        self.assertEqual((plan.start_index, plan.expected_frame_count, plan.available), (1, 240, 499))
        short = _phase21_metadata(total_frames=100, frame_rate=Fraction(8), duration=12.5)
        plan = vp.plan_preview_window(short, 1)
        self.assertEqual(plan.expected_frame_count, 100)
        self.assertTrue(plan.end_clamped)
        self.assertFalse(plan.truncated)

        # 分数帧率：floor(30 × 24000/1001) = 719 → 上限 300
        fractional = _phase21_metadata(
            total_frames=900, frame_rate=Fraction(24000, 1001), duration=900 * 1001 / 24000
        )
        plan = vp.plan_preview_window(fractional, 1)
        self.assertEqual(plan.frame_limit, 300)

    def test_plan_truncated_metadata_compat_vfr(self):
        # v6：VFR 样本步骤 2 估算 total=49（实际 30 帧）；兼容公式基于 metadata total
        metadata = _phase21_metadata(
            total_frames=49, frame_rate=Fraction(24), duration=49 / 24, total_frames_exact=False
        )
        plan = vp.plan_preview_window(metadata, 1)
        self.assertEqual((plan.start_index, plan.expected_frame_count), (0, 49))
        self.assertFalse(plan.truncated)  # 0 + 49 < 49 为假：计划窗口覆盖 metadata total
        self.assertTrue(plan.end_clamped)
        plan = vp.plan_preview_window(metadata, 5)
        self.assertEqual((plan.start_index, plan.expected_frame_count), (4, 45))
        self.assertTrue(plan.truncated)
        plan = vp.plan_preview_window(metadata, 30)
        self.assertEqual((plan.start_index, plan.expected_frame_count), (29, 20))
        self.assertTrue(plan.truncated)
        self.assertTrue(plan.end_clamped)

    def test_plan_invalid_inputs(self):
        metadata = _phase21_metadata()
        for bad in (0, -1, 1.5, True, "abc", float("nan"), float("inf")):
            error = _assert_vp_error(self, "invalid_preview_start", vp.plan_preview_window, metadata, bad)
            self.assertIn("preview_start", str(error).lower())
        # None 与整数字面量（"3"）沿用 validate_preview_start 语义
        self.assertEqual(vp.plan_preview_window(metadata, None).preview_start, 1)
        self.assertEqual(vp.plan_preview_window(metadata, "3").start_index, 2)
        with self.assertRaises(TypeError):
            vp.plan_preview_window(object(), 1)
        for overrides in (
            {"total_frames": 0},
            {"width": 0},
            {"height": -1},
            {"decoded_width": 0},
            {"decoded_height": 0},
        ):
            bad_metadata = _phase21_metadata(**overrides)
            _assert_vp_error(self, "invalid_video", vp.plan_preview_window, bad_metadata, 1)
        for bad_rate in (Fraction(0), Fraction(-24), 0, None, "abc"):
            bad_metadata = _phase21_metadata(frame_rate=bad_rate)
            error = _assert_vp_error(self, "metadata_failed", vp.plan_preview_window, bad_metadata, 1)
            self.assertEqual(error.details.get("reason"), "invalid_frame_rate")

    def test_plan_resource_limit_thresholds(self):
        # 4K 必须通过
        uhd = _phase21_metadata(
            width=3840, height=2160, decoded_width=3840, decoded_height=2160, total_frames=121
        )
        plan = vp.plan_preview_window(uhd, 1)
        self.assertEqual((plan.start_index, plan.expected_frame_count), (0, 121))
        uhd_alpha = _phase21_metadata(
            width=3840, height=2160, decoded_width=3840, decoded_height=2160,
            total_frames=121, has_alpha=True,
        )
        self.assertEqual(vp.plan_preview_window(uhd_alpha, 1).expected_frame_count, 121)

        # 8K 正好等于像素上限（无 alpha：33,177,600 像素 × 6 < 512 MiB）
        eight_k = _phase21_metadata(
            width=7680, height=4320, decoded_width=7680, decoded_height=4320, total_frames=24
        )
        self.assertEqual(vp.plan_preview_window(eight_k, 1).expected_frame_count, 24)

        # 超出像素上限（8192×4320 > 7680×4320）
        too_big = _phase21_metadata(
            width=8192, height=4320, decoded_width=8192, decoded_height=4320,
            total_frames=120, has_alpha=True,
        )
        error = _assert_vp_error(self, "preview_resource_limit", vp.plan_preview_window, too_big, 1)
        details = error.details
        self.assertEqual(details["start"], 0)
        self.assertEqual(details["total"], 120)
        self.assertEqual(details["expected_frame_count"], 0)
        self.assertEqual(details["decoded_frame_count"], 0)
        self.assertTrue(details["truncated"])
        self.assertEqual((details["width"], details["height"]), (8192, 4320))
        self.assertEqual((details["decoded_width"], details["decoded_height"]), (8192, 4320))
        self.assertEqual(details["estimated_frame_bytes"], 8192 * 4320 * 10)
        self.assertEqual(details["pixel_limit"], vp.MAX_FRAME_PIXELS)
        self.assertEqual(details["byte_limit"], vp.MAX_FRAME_WORKING_SET_BYTES)

        # 预检按 decoded_width × decoded_height（裁剪后的可见尺寸不豁免解码工作集）
        cropped = _phase21_metadata(
            width=20, height=16, decoded_width=3840, decoded_height=2160,
            crop_rect=(10, 10, 20, 16), total_frames=30,
        )
        with unittest.mock.patch.object(vp, "MAX_FRAME_PIXELS", 1000):
            error = _assert_vp_error(self, "preview_resource_limit", vp.plan_preview_window, cropped, 1)
            self.assertEqual(error.details["estimated_frame_bytes"], 3840 * 2160 * 6)
            self.assertEqual((error.details["width"], error.details["height"]), (20, 16))
            self.assertEqual((error.details["decoded_width"], error.details["decoded_height"]), (3840, 2160))
            # 小尺寸可见/解码都低于临时上限时通过
            small = _phase21_metadata(
                width=20, height=16, decoded_width=20, decoded_height=16, total_frames=30
            )
            self.assertEqual(vp.plan_preview_window(small, 1).expected_frame_count, 30)

        # 字节上限（alpha 系数 10 vs 非 alpha 6）
        with unittest.mock.patch.object(vp, "MAX_FRAME_WORKING_SET_BYTES", 300_000):
            no_alpha = _phase21_metadata(
                width=320, height=240, decoded_width=320, decoded_height=240, has_alpha=False
            )
            # 320×240×6=460,800 > 300,000
            error = _assert_vp_error(self, "preview_resource_limit", vp.plan_preview_window, no_alpha, 1)
            self.assertEqual(error.details["estimated_frame_bytes"], 320 * 240 * 6)
        with unittest.mock.patch.object(vp, "MAX_FRAME_WORKING_SET_BYTES", 500_000):
            no_alpha = _phase21_metadata(
                width=320, height=240, decoded_width=320, decoded_height=240, has_alpha=False
            )
            with_alpha = _phase21_metadata(
                width=320, height=240, decoded_width=320, decoded_height=240, has_alpha=True
            )
            self.assertEqual(vp.plan_preview_window(no_alpha, 1).expected_frame_count, 120)
            error = _assert_vp_error(self, "preview_resource_limit", vp.plan_preview_window, with_alpha, 1)
            self.assertEqual(error.details["estimated_frame_bytes"], 320 * 240 * 10)

    def test_composite_on_black_integer_formula(self):
        rng = np.random.default_rng(11)
        rgb = rng.integers(0, 256, size=(37, 53, 3), dtype=np.uint8)
        alpha = rng.integers(0, 256, size=(37, 53), dtype=np.uint8)
        result = vp.composite_on_black(rgb, alpha)
        expected = ((rgb.astype(np.uint16) * alpha[..., None].astype(np.uint16) + 127) // 255).astype(np.uint8)
        self.assertTrue(np.array_equal(result, expected))
        # 边界值
        edge_rgb = np.array(
            [[[255, 128, 1], [255, 0, 250], [9, 8, 7]],
             [[1, 2, 3], [4, 5, 6], [7, 8, 9]]],
            dtype=np.uint8,
        )
        self.assertTrue(np.array_equal(vp.composite_on_black(edge_rgb, np.zeros((2, 3), dtype=np.uint8)),
                                       np.zeros((2, 3, 3), dtype=np.uint8)))
        self.assertTrue(np.array_equal(vp.composite_on_black(edge_rgb, np.full((2, 3), 255, dtype=np.uint8)),
                                       edge_rgb))
        # 按行块计算（2,000,000 // 2048 = 976 行/块；1000 行跨越 2 块）
        big = rng.integers(0, 256, size=(1000, 2048, 3), dtype=np.uint8)
        big_alpha = rng.integers(0, 256, size=(1000, 2048), dtype=np.uint8)
        big_result = vp.composite_on_black(big, big_alpha)
        for y0 in range(0, 1000, 250):
            chunk = big[y0:y0 + 250]
            chunk_alpha = big_alpha[y0:y0 + 250]
            chunk_expected = (
                (chunk.astype(np.uint16) * chunk_alpha[..., None].astype(np.uint16) + 127) // 255
            ).astype(np.uint8)
            self.assertTrue(np.array_equal(big_result[y0:y0 + 250], chunk_expected))

        with self.assertRaises(ValueError):
            vp.composite_on_black(rgb.astype(np.float32), alpha)
        with self.assertRaises(ValueError):
            vp.composite_on_black(np.zeros((4, 4, 4), dtype=np.uint8), np.zeros((4, 4), dtype=np.uint8))
        with self.assertRaises(ValueError):
            vp.composite_on_black(np.zeros((4, 4, 3), dtype=np.uint8), np.zeros((4, 4), dtype=np.float32))
        with self.assertRaises(ValueError):
            vp.composite_on_black(np.zeros((4, 4, 3), dtype=np.uint8), np.zeros((4, 3), dtype=np.uint8))

    def test_validate_frame_geometry(self):
        metadata = _phase21_metadata(width=8, height=6, decoded_width=8, decoded_height=6)
        vp.validate_frame_geometry(_phase21_video_frame(metadata), metadata)
        with_alpha = _phase21_video_frame(metadata, alpha=np.zeros((6, 8), dtype=np.uint8))
        vp.validate_frame_geometry(with_alpha, metadata)
        bad_frames = (
            _phase21_video_frame(metadata, rgb=np.zeros((6, 8, 3), dtype=np.float32)),
            _phase21_video_frame(metadata, rgb=np.zeros((8, 6, 3), dtype=np.uint8)),
            _phase21_video_frame(metadata, rgb=np.zeros((6, 8, 4), dtype=np.uint8)),
            _phase21_video_frame(metadata, rgb=np.zeros((6, 8, 3), dtype=np.uint8)[:, ::-1]),
            _phase21_video_frame(metadata, alpha=np.zeros((6, 8), dtype=np.float32)),
            _phase21_video_frame(metadata, alpha=np.zeros((8, 6), dtype=np.uint8)),
            _phase21_video_frame(metadata, alpha=np.zeros((6, 8), dtype=np.uint8)[:, ::-1]),
            _phase21_video_frame(metadata, rgb=[[1, 2, 3]]),
        )
        for frame in bad_frames:
            error = _assert_vp_error(self, "decode_failed", vp.validate_frame_geometry, frame, metadata)
            self.assertIn("不一致", str(error))


class _SeekSpyCodecContext:
    """包装真实 CodecContext：统计 flush_buffers 调用次数，可注入异常。"""

    def __init__(self, inner, owner):
        self._inner = inner
        self._owner = owner

    def flush_buffers(self):
        self._owner.flush_calls += 1
        if self._owner.flush_error is not None:
            raise self._owner.flush_error
        flush = getattr(self._inner, "flush_buffers", None)
        if flush is not None:
            flush()


class _SeekSpyStream:
    def __init__(self, inner, owner):
        self._inner = inner
        self._owner = owner
        self.codec_context = (
            None
            if owner.hide_codec_context
            else _SeekSpyCodecContext(inner.codec_context, owner)
        )

    @property
    def time_base(self):
        return self._inner.time_base

    @property
    def thread_type(self):
        return getattr(self._inner, "thread_type", None)

    @thread_type.setter
    def thread_type(self, value):
        self._inner.thread_type = value


class _SeekSpyContainer:
    """包装真实 av 容器：统计 seek/flush/close，可注入 seek/flush/demux 异常。"""

    def __init__(
        self,
        inner,
        *,
        seek_error=None,
        flush_error=None,
        hide_codec_context=False,
        demux_error=None,
        on_seek_error=None,
    ):
        self._inner = inner
        self.seek_error = seek_error
        self.flush_error = flush_error
        self.hide_codec_context = hide_codec_context
        self.demux_error = demux_error
        self.on_seek_error = on_seek_error
        self.seek_calls = []
        self.flush_calls = 0
        self.close_calls = 0
        self.closed = False
        self.streams = types.SimpleNamespace(
            video=[_SeekSpyStream(inner.streams.video[0], self)]
        )

    def demux(self, stream):
        if self.demux_error is not None:
            raise self.demux_error
        return self._inner.demux(self._inner.streams.video[0])

    def seek(self, offset, stream=None, **kwargs):
        self.seek_calls.append(offset)
        if self.seek_error is not None:
            if self.on_seek_error is not None:
                self.on_seek_error()
            raise self.seek_error
        return self._inner.seek(offset, stream=self._inner.streams.video[0], **kwargs)

    def close(self):
        self.close_calls += 1
        if not self.closed:
            self.closed = True
            self._inner.close()


@unittest.skipUnless(MEDIA_OK, MEDIA_SKIP_REASON)
class TestPhase21StreamSourceAdapter(unittest.TestCase):
    """阶段 2.1：StreamSourceAdapter 真实解码（自生成合成样本，不依赖外部探测资料）。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="adaptive_phase21_media_")
        try:
            cls.base = os.path.join(cls.tmp, "base_64x48_12fps_8.mp4")
            _phase21_encode(
                cls.base,
                [_phase21_frame(i, 64, 48) for i in range(8)],
                12,
                options={"crf": "12", "preset": "veryfast", "g": "4"},
            )
            cls.base_raw = _decode_raw_rgb(cls.base)
            cls.orient = {}
            for name, matrix in _ORIENTATION_MATRICES.items():
                path = os.path.join(cls.tmp, f"orient_{name}.mp4")
                shutil.copyfile(cls.base, path)
                _patch_tkhd_matrix(path, matrix)
                cls.orient[name] = path

            cls.fractional = os.path.join(cls.tmp, "fractional_64x48_24000_1001.mp4")
            _phase21_encode(
                cls.fractional,
                [_phase21_frame(i, 64, 48) for i in range(8)],
                Fraction(24000, 1001),
                options={"crf": "14", "preset": "veryfast", "g": "4"},
            )

            cls.odd_mkv = os.path.join(cls.tmp, "odd_33x25_12fps_6.mkv")
            _phase21_encode(
                cls.odd_mkv,
                [_phase21_frame(i, 33, 25) for i in range(6)],
                12,
                codec="ffv1",
                pix_fmt="bgr0",
                fmt="matroska",
            )

            cls.alpha_mov = os.path.join(cls.tmp, "alpha_64x48_12fps_4.mov")
            _phase21_encode(
                cls.alpha_mov,
                [_phase21_rgba_frame(i, 64, 48) for i in range(4)],
                12,
                codec="prores_ks",
                pix_fmt="yuva444p10le",
                fmt="mov",
                options={"profile": "4444", "alpha_bits": "16"},
                rgba=True,
            )
            cls.alpha_raw = _decode_raw_rgba(cls.alpha_mov)

            cls.vfr = os.path.join(cls.tmp, "vfr_64x48_30.mkv")
            _phase21_make_vfr(cls.vfr)

            cls.nonzero = os.path.join(cls.tmp, "nonzero_pts_64x48_6.mkv")
            _phase21_make_nonzero_pts(cls.nonzero)

            cls.raw_h264 = os.path.join(cls.tmp, "raw_64x48_12.h264")
            _phase21_encode(
                cls.raw_h264,
                [_phase21_frame(i, 64, 48) for i in range(12)],
                12,
                codec="libx264",
                pix_fmt="yuv420p",
                fmt="h264",
                options={"crf": "14", "preset": "veryfast", "g": "4"},
            )

            # 无 pts 流（v6 r2 规格样本：48 帧、声明平均帧率 25 fps、无时长/帧数元数据）
            cls.raw_h264_25 = os.path.join(cls.tmp, "raw_64x48_25fps_48.h264")
            _phase21_encode(
                cls.raw_h264_25,
                [_phase21_frame(i, 64, 48) for i in range(48)],
                25,
                codec="libx264",
                pix_fmt="yuv420p",
                fmt="h264",
                options={"crf": "14", "preset": "veryfast", "g": "4"},
            )

            cls.fmp4 = os.path.join(cls.tmp, "frag_64x48_12fps_10.mp4")
            _phase21_encode(
                cls.fmp4,
                [_phase21_frame(i, 64, 48) for i in range(10)],
                12,
                fmt="mp4",
                container_options={"movflags": "frag_keyframe+empty_moov+default_base_moof"},
                options={"crf": "14", "preset": "veryfast", "g": "4"},
            )
        except Exception:
            shutil.rmtree(cls.tmp, ignore_errors=True)
            raise

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _adapter(self, source, trim=(0.0, 0.0), crop=None):
        return vp.StreamSourceAdapter(_phase21_stream_video(source, trim, crop))

    def _metadata(self, source, trim=(0.0, 0.0), crop=None, expect_warning=None):
        adapter = self._adapter(source, trim, crop)
        if expect_warning is not None:
            with self.assertLogs(vp.logger, level="WARNING") as logs:
                metadata = adapter.metadata()
            joined = "\n".join(logs.output)
            self.assertIn("streaming frame count fallback", joined)
            self.assertIn(expect_warning, joined)
            self.assertIn("elapsed=", joined)
            return adapter, metadata
        return adapter, adapter.metadata()

    def test_cfr_metadata_and_frames(self):
        adapter = self._adapter(self.base)
        metadata = adapter.metadata()
        self.assertIs(adapter.metadata(), metadata)
        self.assertIsNone(adapter.close())
        self.assertEqual(metadata.kind, "file")
        self.assertEqual((metadata.width, metadata.height), (64, 48))
        self.assertEqual((metadata.decoded_width, metadata.decoded_height), (64, 48))
        self.assertEqual(metadata.frame_rate, Fraction(12))
        self.assertEqual(metadata.total_frames, 8)
        self.assertTrue(metadata.total_frames_exact)
        self.assertEqual(metadata.container_format, "mov,mp4,m4a,3gp,3g2,mj2")
        self.assertIsNotNone(metadata.time_base)
        self.assertGreater(metadata.time_base, 0)
        self.assertAlmostEqual(metadata.duration, 8 / 12, delta=0.002)
        self.assertEqual((metadata.trim_start, metadata.trim_duration), (0.0, 0.0))
        self.assertIsNone(metadata.crop_rect)
        self.assertEqual((metadata.rotation_quadrant, metadata.mirrored), (0, False))
        self.assertFalse(metadata.has_alpha)

        frames = list(adapter.iter_frames(0, 8))
        self.assertEqual(len(frames), 8)
        for index, frame in enumerate(frames):
            vp.validate_frame_geometry(frame, metadata)
            self.assertEqual(frame.source_index, index)
            self.assertEqual((frame.width, frame.height), (64, 48))
            self.assertEqual(frame.image_rgb.shape, (48, 64, 3))
            self.assertEqual(frame.image_rgb.dtype, np.uint8)
            self.assertTrue(frame.image_rgb.flags["C_CONTIGUOUS"])
            self.assertIsNone(frame.alpha)
            self.assertIsNotNone(frame.pts)
            self.assertAlmostEqual(frame.time, index / 12.0, places=6)
            self.assertTrue(np.array_equal(frame.image_rgb, self.base_raw[index]))
        self.assertLess(frames[0].pts, frames[-1].pts)
        self.assertAlmostEqual(frames[0].time, 0.0, places=9)

        # 窗口与 EOF：不补帧、不重复帧
        window = list(adapter.iter_frames(5, 10))
        self.assertEqual([f.source_index for f in window], [5, 6, 7])
        for offset, frame in enumerate(window):
            self.assertTrue(np.array_equal(frame.image_rgb, self.base_raw[5 + offset]))
        self.assertEqual(list(adapter.iter_frames(8, 5)), [])
        self.assertEqual(list(adapter.iter_frames(9, 5)), [])
        self.assertEqual(list(adapter.iter_frames(0, 0)), [])
        self.assertEqual(list(adapter.iter_frames(2, 0)), [])

    def test_iter_frames_argument_validation(self):
        adapter = self._adapter(self.base)
        adapter.metadata()
        for args in ((-1, 2), (0, -1), (1.5, 2), (0, 2.5), (True, 2), (0, False), ("0", 2), (0, None)):
            with self.assertRaises(ValueError, msg=repr(args)):
                adapter.iter_frames(*args)

    def test_orientation_variants_pixel_content(self):
        for name, (quadrant, mirrored) in _ORIENTATION_EXPECTED.items():
            with self.subTest(variant=name):
                adapter = self._adapter(self.orient[name])
                metadata = adapter.metadata()
                odd = quadrant in (1, 3)
                expected_width, expected_height = (48, 64) if odd else (64, 48)
                self.assertEqual((metadata.width, metadata.height), (expected_width, expected_height))
                self.assertEqual(
                    (metadata.decoded_width, metadata.decoded_height), (expected_width, expected_height)
                )
                self.assertEqual(metadata.rotation_quadrant, quadrant)
                self.assertEqual(metadata.mirrored, mirrored)
                frames = list(adapter.iter_frames(0, 3))
                self.assertEqual(len(frames), 3)
                for index, frame in enumerate(frames):
                    vp.validate_frame_geometry(frame, metadata)
                    expected = _phase21_expected_orientation(self.base_raw[index], quadrant, mirrored)
                    self.assertEqual(frame.image_rgb.shape, (expected_height, expected_width, 3))
                    self.assertTrue(np.array_equal(frame.image_rgb, expected))
                    # 四角色块断言（采角落色块内部像素；yuv420 有损编码允许小幅偏差）
                    marker = max(4, min(64, 48) // 6)
                    probe = marker // 2
                    corners = (
                        frame.image_rgb[probe, probe],
                        frame.image_rgb[probe, expected_width - 1 - probe],
                        frame.image_rgb[expected_height - 1 - probe, probe],
                        frame.image_rgb[expected_height - 1 - probe, expected_width - 1 - probe],
                    )
                    labels = set()
                    for pixel in corners:
                        red, green, blue = (int(v) for v in pixel)
                        if red > 180 and green < 90 and blue < 90:
                            labels.add("red")
                        elif green > 180 and red < 90 and blue < 90:
                            labels.add("green")
                        elif blue > 180 and red < 90 and green < 90:
                            labels.add("blue")
                        elif red > 180 and green > 180 and blue > 180:
                            labels.add("white")
                        else:
                            labels.add(f"other({red},{green},{blue})")
                    self.assertEqual(labels, {"red", "green", "blue", "white"})

    def test_rotation_with_crop_pixel_content(self):
        adapter = self._adapter(self.orient["quadrant3"], crop=(4, 6, 20, 16))
        metadata = adapter.metadata()
        self.assertEqual((metadata.decoded_width, metadata.decoded_height), (48, 64))
        self.assertEqual(metadata.crop_rect, (4, 6, 20, 16))
        self.assertEqual((metadata.width, metadata.height), (20, 16))
        self.assertEqual((metadata.rotation_quadrant, metadata.mirrored), (3, False))
        frame = next(adapter.iter_frames(0, 2))
        expected = np.ascontiguousarray(
            _phase21_expected_orientation(self.base_raw[0], 3, False)[6:22, 4:24]
        )
        self.assertEqual(frame.image_rgb.shape, (16, 20, 3))
        self.assertTrue(np.array_equal(frame.image_rgb, expected))
        vp.validate_frame_geometry(frame, metadata)

    def test_crop_clamp_and_invalid_crop(self):
        adapter = self._adapter(self.base, crop=(60, 40, 20, 20))
        metadata = adapter.metadata()
        self.assertEqual(metadata.crop_rect, (60, 40, 4, 8))
        self.assertEqual((metadata.width, metadata.height), (4, 8))
        frame = next(adapter.iter_frames(0, 1))
        self.assertEqual(frame.image_rgb.shape, (8, 4, 3))
        self.assertTrue(np.array_equal(frame.image_rgb, self.base_raw[0][40:48, 60:64]))

        for bad_crop in ((0, 0, 0, 4), (0, 0, 4, 0), (0, 0, -2, 4), (70, 0, 1, 1)):
            with self.subTest(crop=bad_crop):
                bad_adapter = self._adapter(self.base, crop=bad_crop)
                _assert_vp_error(self, "invalid_video", bad_adapter.metadata)

    def test_fractional_fps(self):
        adapter = self._adapter(self.fractional)
        metadata = adapter.metadata()
        self.assertEqual(metadata.frame_rate, Fraction(24000, 1001))
        self.assertEqual(metadata.total_frames, 8)
        self.assertTrue(metadata.total_frames_exact)
        self.assertAlmostEqual(metadata.duration, 8 * 1001 / 24000, places=4)
        frames = list(adapter.iter_frames(0, 3))
        self.assertEqual(len(frames), 3)
        self.assertAlmostEqual(frames[1].time, 1001 / 24000, places=6)
        self.assertAlmostEqual(frames[2].time, 2 * 1001 / 24000, places=6)

    def test_odd_dimensions_mkv_multi_count(self):
        # v6：MKV 有容器时长 → 步骤 2 估算（total=6、exact=False），不进入流式计数回退
        with unittest.mock.patch.object(vp.logger, "warning") as warn:
            adapter, metadata = self._metadata(self.odd_mkv)
        self.assertFalse(warn.called, msg="MKV 步骤 2 估算不应触发流式计数回退 warning")
        self.assertEqual((metadata.width, metadata.height), (33, 25))
        self.assertEqual(metadata.container_format, "matroska,webm")
        self.assertEqual(metadata.total_frames, 6)
        self.assertFalse(metadata.total_frames_exact)
        self.assertEqual(metadata.frame_rate, Fraction(12))
        plan = vp.plan_preview_window(metadata, 1)
        self.assertEqual((plan.start_index, plan.expected_frame_count), (0, 6))
        self.assertFalse(plan.truncated)
        frames = list(adapter.iter_frames(plan.start_index, plan.expected_frame_count))
        self.assertEqual(len(frames), 6)
        for index, frame in enumerate(frames):
            vp.validate_frame_geometry(frame, metadata)
            self.assertEqual(frame.image_rgb.shape, (25, 33, 3))
            self.assertEqual(frame.source_index, index)

    def test_trim_window_and_frame_times(self):
        adapter, metadata = self._metadata(self.base, trim=(0.25, 0.25))
        self.assertEqual(metadata.trim_start, 0.25)
        self.assertEqual(metadata.trim_duration, 0.25)
        self.assertAlmostEqual(metadata.duration, 0.25, places=4)
        self.assertEqual(metadata.total_frames, 3)
        self.assertFalse(metadata.total_frames_exact)
        plan = vp.plan_preview_window(metadata, 1)
        self.assertEqual((plan.start_index, plan.expected_frame_count), (0, 3))
        frames = list(adapter.iter_frames(plan.start_index, plan.expected_frame_count))
        self.assertEqual(len(frames), 3)
        self.assertEqual([f.source_index for f in frames], [0, 1, 2])
        for offset, frame in enumerate(frames):
            self.assertTrue(np.array_equal(frame.image_rgb, self.base_raw[3 + offset]))
            self.assertAlmostEqual(frame.time, offset / 12.0, places=6)
        self.assertAlmostEqual(frames[0].time, 0.0, places=9)

        # 仅起点 trim（duration=0 表示到末尾）
        adapter2, metadata2 = self._metadata(self.base, trim=(0.25, 0.0))
        self.assertEqual(metadata2.trim_start, 0.25)
        self.assertEqual(metadata2.trim_duration, 0.0)
        self.assertEqual(metadata2.total_frames, 5)
        self.assertFalse(metadata2.total_frames_exact)
        plan2 = vp.plan_preview_window(metadata2, 1)
        self.assertEqual(plan2.expected_frame_count, 5)
        frames2 = list(adapter2.iter_frames(plan2.start_index, plan2.expected_frame_count))
        self.assertEqual(len(frames2), 5)
        for offset, frame in enumerate(frames2):
            self.assertTrue(np.array_equal(frame.image_rgb, self.base_raw[3 + offset]))
            self.assertAlmostEqual(frame.time, offset / 12.0, places=6)

    def test_vfr_index_conversion_and_regression(self):
        # v6：MKV 走步骤 2 估算（container.duration 2.042 s × average_rate 24 → 49），不包计数
        with unittest.mock.patch.object(vp.logger, "warning") as warn:
            adapter, metadata = self._metadata(self.vfr)
        self.assertFalse(warn.called, msg="VFR 步骤 2 估算不应触发流式计数回退 warning")
        self.assertEqual(metadata.container_format, "matroska,webm")
        self.assertEqual(metadata.frame_rate, Fraction(24))
        self.assertEqual(metadata.total_frames, 49)
        self.assertFalse(metadata.total_frames_exact)
        self.assertEqual(metadata.time_base, Fraction(1, 1000))
        self.assertAlmostEqual(metadata.duration, 2.042, places=6)

        # preview_start=1：start_index=0，expected=49，实际解码到 EOF 得 30 帧（shortfall 19）
        plan = vp.plan_preview_window(metadata, 1)
        self.assertEqual((plan.start_index, plan.expected_frame_count), (0, 49))
        self.assertFalse(plan.truncated)  # 0 + 49 < 49 为假
        self.assertTrue(plan.end_clamped)
        frames = list(adapter.iter_frames(plan.start_index, plan.expected_frame_count))
        self.assertEqual(len(frames), 30)
        self.assertEqual(plan.expected_frame_count - len(frames), 19)
        # payload 兼容语义：按实际 frame_count 计算 0 + 30 < 49 → True（不代表存在未预览帧）
        self.assertTrue(0 + len(frames) < metadata.total_frames)
        self.assertEqual((frames[0].pts, frames[0].time), (125, 0.125))
        self.assertAlmostEqual(frames[-1].time, 2.0, places=6)
        self.assertEqual([f.source_index for f in frames[:3]], [0, 1, 2])
        for frame in frames:
            vp.validate_frame_geometry(frame, metadata)

        # v6 r2：start_pts 向上取整（4/24 → ceil(166.67)=167；14/24 → ceil(583.33)=584；
        # 29/24 → ceil(1208.33)=1209），因此首帧为 167/625/1292，实际产出 29/22/12 帧
        cases = (
            (5, 4, 45, 29, 167, 0.167),
            (15, 14, 35, 22, 625, 0.625),
            (30, 29, 20, 12, 1292, 1.292),
        )
        for preview_start, start_index, expected, produced, first_pts, first_time in cases:
            with self.subTest(preview_start=preview_start):
                plan = vp.plan_preview_window(metadata, preview_start)
                self.assertEqual(plan.start_index, start_index)
                self.assertEqual(plan.expected_frame_count, expected)
                self.assertTrue(plan.truncated)
                frames = list(adapter.iter_frames(plan.start_index, plan.expected_frame_count))
                self.assertEqual(len(frames), produced)
                self.assertEqual(frames[0].source_index, start_index)
                self.assertEqual(frames[0].pts, first_pts)
                self.assertAlmostEqual(frames[0].time, first_time, places=6)

    def test_vfr_trim_window_uses_same_effective_window(self):
        # v6：trim 终点同时约束计数与帧产出（VFR 样本 tb=1/1000，首 pts=125）
        with unittest.mock.patch.object(vp.logger, "warning") as warn:
            adapter, metadata = self._metadata(self.vfr, trim=(0.0, 1.0))
        self.assertFalse(warn.called)
        self.assertAlmostEqual(metadata.duration, 1.0, places=6)
        self.assertEqual(metadata.total_frames, 24)  # round(1.0 × 24) 估算，非包计数
        self.assertFalse(metadata.total_frames_exact)
        plan = vp.plan_preview_window(metadata, 1)
        self.assertEqual((plan.start_index, plan.expected_frame_count), (0, 24))
        frames = list(adapter.iter_frames(plan.start_index, plan.expected_frame_count))
        self.assertEqual(len(frames), 14)
        self.assertEqual((frames[0].pts, frames[0].time), (125, 0.125))
        self.assertEqual((frames[-1].pts, frames[-1].time), (917, 0.917))
        self.assertTrue(all(frame.pts < 1000 for frame in frames))
        for frame in frames:
            vp.validate_frame_geometry(frame, metadata)

        with unittest.mock.patch.object(vp.logger, "warning") as warn2:
            adapter2, metadata2 = self._metadata(self.vfr, trim=(0.25, 0.25))
        self.assertFalse(warn2.called)
        self.assertAlmostEqual(metadata2.duration, 0.25, places=6)
        self.assertEqual(metadata2.total_frames, 6)
        self.assertFalse(metadata2.total_frames_exact)
        frames2 = list(adapter2.iter_frames(0, 6))
        self.assertEqual([frame.pts for frame in frames2], [292, 333, 375, 458])
        # VideoFrame.time = pts × time_base − trim_start（REV-4）：0.292..0.458 − 0.25
        for offset, frame in enumerate(frames2):
            self.assertEqual(frame.source_index, offset)
            self.assertAlmostEqual(
                frame.time, [292, 333, 375, 458][offset] / 1000.0 - 0.25, places=6
            )

    def test_nonzero_pts_time_basis(self):
        # R22（v6 裁定）：time 为源时间轴时间戳 − trim 起点，不保证未 trim 首帧为 0
        with unittest.mock.patch.object(vp.logger, "warning") as warn:
            adapter, metadata = self._metadata(self.nonzero)
        self.assertFalse(warn.called, msg="非零 pts MKV 走步骤 2 估算，不应进入计数回退")
        self.assertEqual(metadata.trim_start, 0.0)
        self.assertEqual(metadata.time_base, Fraction(1, 1000))
        self.assertFalse(metadata.total_frames_exact)
        self.assertEqual(metadata.total_frames, 30)  # container.duration 1.25 s × 24 估算
        frames = list(adapter.iter_frames(0, 3))
        self.assertEqual(len(frames), 3)
        # 实测：首帧 pts=1000（= 1.0 s，对应容器 start_time=1.0），时间轴原点非零
        self.assertEqual(frames[0].pts, 1000)
        self.assertEqual(frames[0].time, 1.0)
        times = [frame.time for frame in frames]
        self.assertEqual(times, sorted(times))
        for frame in frames:
            self.assertAlmostEqual(frame.time, float(Fraction(frame.pts, 1000)), places=9)
        self.assertAlmostEqual(frames[1].time, 1.042, places=6)

        # trim_start 与 pts 使用同一时间基准：time = pts×time_base − trim_start，不出现负偏移
        with unittest.mock.patch.object(vp.logger, "warning") as warn_trim:
            trimmed, metadata_trimmed = self._metadata(self.nonzero, trim=(0.5, 0.0))
        self.assertFalse(warn_trim.called)
        self.assertEqual(metadata_trimmed.trim_start, 0.5)
        self.assertEqual(metadata_trimmed.total_frames, 18)  # (1.25 − 0.5) × 24 估算
        trim_frames = list(trimmed.iter_frames(0, 2))
        self.assertEqual(len(trim_frames), 2)
        first = trim_frames[0]
        self.assertEqual(first.pts, 1000)
        self.assertAlmostEqual(first.time, 1.0 - 0.5, places=9)
        self.assertAlmostEqual(first.time, 0.5, places=9)
        for frame in trim_frames:
            self.assertAlmostEqual(frame.time, float(Fraction(frame.pts, 1000)) - 0.5, places=9)

    def test_alpha_mov_frames_and_composite(self):
        adapter = self._adapter(self.alpha_mov)
        metadata = adapter.metadata()
        self.assertEqual(metadata.container_format, "mov,mp4,m4a,3gp,3g2,mj2")
        self.assertTrue(metadata.has_alpha)
        self.assertEqual(metadata.total_frames, 4)
        self.assertTrue(metadata.total_frames_exact)
        self.assertEqual(metadata.frame_rate, Fraction(12))
        frames = list(adapter.iter_frames(0, 4))
        self.assertEqual(len(frames), 4)
        for index, frame in enumerate(frames):
            vp.validate_frame_geometry(frame, metadata)
            self.assertIsNotNone(frame.alpha)
            self.assertEqual(frame.alpha.shape, (48, 64))
            self.assertEqual(frame.alpha.dtype, np.uint8)
            self.assertTrue(frame.alpha.flags["C_CONTIGUOUS"])
            raw = self.alpha_raw[index]
            self.assertTrue(np.array_equal(frame.image_rgb, raw[..., :3]))
            self.assertTrue(np.array_equal(frame.alpha, raw[..., 3]))
            composited = vp.composite_on_black(frame.image_rgb, frame.alpha)
            expected = (
                (frame.image_rgb.astype(np.uint16) * frame.alpha[..., None].astype(np.uint16) + 127) // 255
            ).astype(np.uint8)
            self.assertEqual(composited.shape, (48, 64, 3))
            self.assertTrue(np.array_equal(composited, expected))

    def test_fmp4_uses_duration_estimate(self):
        adapter = self._adapter(self.fmp4)
        metadata = adapter.metadata()
        # 实测 PyAV/FFmpeg 分片 MP4：stream.frames=0，仅 stream.duration → 时长估算，不可标精确
        self.assertEqual(metadata.total_frames, 10)
        self.assertFalse(metadata.total_frames_exact)
        frames = list(adapter.iter_frames(0, 20))
        self.assertEqual(len(frames), 10)
        for frame in frames:
            vp.validate_frame_geometry(frame, metadata)

    def test_stream_count_fallback_paths_and_failures(self):
        # 无时长容器（raw H.264）：逐帧解码计数，正常 EOF → exact=True，记录 warning 与耗时
        adapter, metadata = self._metadata(self.raw_h264, expect_warning="mode=frames")
        self.assertEqual(metadata.total_frames, 12)
        self.assertTrue(metadata.total_frames_exact)
        self.assertEqual(metadata.container_format, "h264")
        frames = list(adapter.iter_frames(0, 20))
        self.assertEqual(len(frames), 12)
        for frame in frames:
            vp.validate_frame_geometry(frame, metadata)
        # metadata 已缓存：不再重新计数
        with unittest.mock.patch.object(vp, "_iter_source_raw_frames", side_effect=AssertionError("不应重新计数")):
            self.assertIs(adapter.metadata(), metadata)

        # 逐帧计数路径异常 → metadata_failed / stream_count_failed，无部分计数
        with unittest.mock.patch.object(vp, "_iter_source_raw_frames", side_effect=RuntimeError("count boom")):
            error = _assert_vp_error(self, "metadata_failed", self._adapter(self.raw_h264).metadata)
        self.assertEqual(error.details.get("reason"), "stream_count_failed")
        self.assertIn("流式帧计数失败", str(error))
        self.assertIn("count boom", str(error))

        # 计数中途异常（已解出部分帧也不返回部分计数）
        def _failing_frames(*args, **kwargs):
            yield (object(), None)
            yield (object(), None)
            raise RuntimeError("mid-stream boom")

        with unittest.mock.patch.object(vp, "_iter_source_raw_frames", side_effect=_failing_frames):
            error = _assert_vp_error(self, "metadata_failed", self._adapter(self.raw_h264).metadata)
        self.assertEqual(error.details.get("reason"), "stream_count_failed")
        self.assertIn("mid-stream boom", str(error))

        # 计数为 0 → invalid_video
        with unittest.mock.patch.object(vp, "_iter_source_raw_frames", side_effect=lambda *a, **k: iter(())):
            error = _assert_vp_error(self, "invalid_video", self._adapter(self.raw_h264).metadata)
        self.assertIn("没有有效帧", str(error))

        # v6 REV-3：包计数兼容分支已彻底删除，不再存在包计数路径
        self.assertFalse(hasattr(vp.StreamSourceAdapter, "_count_packets_compat"))

    def test_raw_h264_no_pts_synthetic_timeline_and_trim(self):
        # raw H.264（无 pts、source_duration None）：整段合成时间轴 t_k = k / frame_rate
        adapter, metadata = self._metadata(self.raw_h264_25, expect_warning="mode=frames")
        self.assertEqual(metadata.container_format, "h264")
        self.assertEqual(metadata.frame_rate, Fraction(25))
        self.assertEqual(metadata.total_frames, 48)
        self.assertTrue(metadata.total_frames_exact)
        self.assertAlmostEqual(metadata.duration, 48 / 25, places=6)

        frames = list(adapter.iter_frames(0, 60))
        self.assertEqual(len(frames), 48)
        for index, frame in enumerate(frames):
            vp.validate_frame_geometry(frame, metadata)
            self.assertEqual(frame.source_index, index)
            self.assertIsNone(frame.pts)
            self.assertIsNone(frame.time)
        # preview_start 偏移在合成时间轴上同样生效（k >= start_index）
        offset = list(adapter.iter_frames(10, 5))
        self.assertEqual([frame.source_index for frame in offset], [10, 11, 12, 13, 14])

        # trim=(0, 1.0)：metadata.duration 来自 trim_duration，但 source_duration is None，
        # 不进入步骤 2 估算，仍走步骤 3 合成时间轴计数 → total=25（k=0..24）、exact=True
        trimmed, metadata_trim = self._metadata(
            self.raw_h264_25, trim=(0.0, 1.0), expect_warning="mode=frames"
        )
        self.assertAlmostEqual(metadata_trim.duration, 1.0, places=6)
        self.assertEqual(metadata_trim.total_frames, 25)
        self.assertTrue(metadata_trim.total_frames_exact)  # 非 round(1.0 × 25) 估算
        plan = vp.plan_preview_window(metadata_trim, 1)
        self.assertEqual((plan.start_index, plan.expected_frame_count), (0, 25))
        trimmed_frames = list(trimmed.iter_frames(0, 30))  # 请求超过 trim 窗口：在 t=1.0 停止
        self.assertEqual(len(trimmed_frames), 25)
        for frame in trimmed_frames:
            self.assertIsNone(frame.pts)
            self.assertIsNone(frame.time)
            vp.validate_frame_geometry(frame, metadata_trim)

        # trim=(0.5, 0.5)：只产出 t ∈ [0.5, 1.0) 的帧（k=13..24，共 12 帧）
        half, metadata_half = self._metadata(
            self.raw_h264_25, trim=(0.5, 0.5), expect_warning="mode=frames"
        )
        self.assertAlmostEqual(metadata_half.duration, 0.5, places=6)
        self.assertEqual(metadata_half.total_frames, 12)
        self.assertTrue(metadata_half.total_frames_exact)
        half_frames = list(half.iter_frames(0, 30))
        self.assertEqual(len(half_frames), 12)
        for frame in half_frames:
            self.assertIsNone(frame.pts)
            self.assertIsNone(frame.time)

    def test_missing_pts_mid_stream_raises_without_axis_switch(self):
        import av as av_module

        class _FakePacket:
            def __init__(self, frames):
                self._frames = frames

            def decode(self):
                return list(self._frames)

        class _FakeStream:
            time_base = Fraction(1, 1000)
            thread_type = None

        class _FakeContainer:
            """桩接解码帧序列的假容器：batches 为 [(frame_index, pts | None), ...] 列表。"""

            def __init__(self, frame_batches):
                self.streams = types.SimpleNamespace(video=[_FakeStream()])
                batches = []
                for batch in frame_batches:
                    batch_frames = []
                    for index, pts in batch:
                        frame = av_module.VideoFrame.from_ndarray(
                            _phase21_frame(index, 64, 48), format="rgb24"
                        )
                        frame.pts = None if pts is None else int(pts)
                        batch_frames.append(frame)
                    batches.append(batch_frames)
                self._batches = batches
                self.closed = False

            def demux(self, stream):
                for frames in self._batches:
                    yield _FakePacket(frames)

            def close(self):
                self.closed = True

        metadata = _phase21_metadata(
            width=64,
            height=48,
            decoded_width=64,
            decoded_height=48,
            total_frames=10,
            total_frames_exact=False,
            frame_rate=Fraction(24),
            trim_start=0.0,
            trim_duration=0.0,
        )
        source = self.base

        # ① 首帧有 pts、第 3 帧 pts=None：iter_frames 抛 decode_failed / missing_pts_mid_stream，
        # 不产出该帧及后续帧，不回退 k / fps
        fake = _FakeContainer([[(0, 0)], [(1, 42)], [(2, None)], [(3, 125)]])
        adapter = self._adapter(source)
        adapter._metadata = metadata
        with unittest.mock.patch("av.open", return_value=fake):
            generator = adapter.iter_frames(0, 5)
            first = next(generator)
            second = next(generator)
            self.assertEqual((first.source_index, first.pts), (0, 0))
            self.assertEqual((second.source_index, second.pts), (1, 42))
            error = _assert_vp_error(self, "decode_failed", next, generator)
            self.assertEqual(error.details.get("reason"), "missing_pts_mid_stream")
            self.assertIn("视频帧缺失 PTS", str(error))
            generator.close()
        self.assertTrue(fake.closed)

        # ② metadata() 步骤 3 计数路径对同一样本 → metadata_failed / stream_count_failed，
        # 不返回部分计数（这里直接走 _stream_count_frames 的同一样本与包装逻辑）
        fake2 = _FakeContainer([[(0, 0)], [(1, 42)], [(2, None)], [(3, 125)]])
        adapter2 = self._adapter(source)
        with unittest.mock.patch("av.open", return_value=fake2):
            error = _assert_vp_error(
                self,
                "metadata_failed",
                adapter2._stream_count_frames,
                source,
                0.0,
                0.0,
                Fraction(24),
            )
        self.assertEqual(error.details.get("reason"), "stream_count_failed")
        self.assertIn("流式帧计数失败", str(error))
        self.assertIn("视频帧缺失 PTS", str(error))
        self.assertTrue(fake2.closed)

        # ③ 首帧 pts=None 的合成时间轴样本即使后续帧有 pts 也按合成时间轴整段处理（不切换）
        fake3 = _FakeContainer([[(0, None)], [(1, 42)], [(2, 83)], [(3, 125)]])
        adapter3 = self._adapter(source)
        adapter3._metadata = metadata
        with unittest.mock.patch("av.open", return_value=fake3):
            frames = list(adapter3.iter_frames(0, 4))
        self.assertEqual(len(frames), 4)
        for index, frame in enumerate(frames):
            self.assertEqual(frame.source_index, index)
            self.assertIsNone(frame.pts)
            self.assertIsNone(frame.time)

    def test_interface_missing_or_invalid_errors(self):
        def expect(stub, code, reason, cause_type=None):
            error = _assert_vp_error(self, code, vp.StreamSourceAdapter(stub).metadata)
            if reason is not None:
                self.assertEqual(error.details.get("reason"), reason, msg=str(error))
            if cause_type is not None:
                self.assertIsInstance(error.__cause__, cause_type)
            return error

        # get_stream_source 缺失 / 抛错 / 返回非法类型：不回退 save_to()
        stub = _phase21_stream_video(self.base)
        del stub.get_stream_source
        stub.save_to = lambda *a, **k: (_ for _ in ()).throw(AssertionError("不得回退 save_to"))
        expect(stub, "metadata_failed", "unsupported_stream_source")

        stub = _phase21_stream_video(self.base)
        stub.get_stream_source = lambda: (_ for _ in ()).throw(RuntimeError("source boom"))
        error = expect(stub, "metadata_failed", "unsupported_stream_source", RuntimeError)
        self.assertIn("source boom", str(error))
        for bad_source in (b"raw-bytes", None, 123, object()):
            stub = _phase21_stream_video(bad_source)
            expect(stub, "metadata_failed", "unsupported_stream_source")

        # get_active_trim_window 缺失 → missing_trim_api
        stub = _phase21_stream_video(self.base)
        del stub.get_active_trim_window
        expect(stub, "metadata_failed", "missing_trim_api")

        # trim 非法值 / 调用抛错 → invalid_trim_window
        for bad_trim in (
            (1.0,), ("a", 1), (float("nan"), 0), (float("inf"), 0),
            (-0.1, 0), (0, -1), (True, 0), (0, False), None, 1.0,
        ):
            stub = _phase21_stream_video(self.base, trim=bad_trim)
            expect(stub, "metadata_failed", "invalid_trim_window")
        stub = _phase21_stream_video(self.base)
        stub.get_active_trim_window = lambda: (_ for _ in ()).throw(RuntimeError("trim boom"))
        error = expect(stub, "metadata_failed", "invalid_trim_window", RuntimeError)
        self.assertIn("trim boom", str(error))

        # get_active_crop_rect 缺失 → missing_crop_api
        stub = _phase21_stream_video(self.base)
        del stub.get_active_crop_rect
        expect(stub, "metadata_failed", "missing_crop_api")

        # crop 非法结构/数值 → invalid_crop_rect
        for bad_crop in ((1, 2, 3), (1, 2, 3, 4, 5), (1, 2, 3.0, 4), ("1", 2, 3, 4), (1, 2, 3, True), "bad"):
            stub = _phase21_stream_video(self.base, crop=bad_crop)
            expect(stub, "metadata_failed", "invalid_crop_rect")
        stub = _phase21_stream_video(self.base)
        stub.get_active_crop_rect = lambda: (_ for _ in ()).throw(RuntimeError("crop boom"))
        error = expect(stub, "metadata_failed", "invalid_crop_rect", RuntimeError)
        self.assertIn("crop boom", str(error))

    def test_broken_file_and_decode_failure(self):
        work = tempfile.mkdtemp(prefix="adaptive_phase21_broken_")
        try:
            broken = os.path.join(work, "broken.mp4")
            with open(broken, "wb") as handle:
                handle.write(b"this is not a video")
            error = _assert_vp_error(self, "metadata_failed", self._adapter(broken).metadata)
            self.assertEqual(error.details.get("reason"), "open_failed")

            # metadata 成功后源被破坏：逐帧解码失败映射为 decode_failed
            target = os.path.join(work, "flip.mp4")
            shutil.copyfile(self.base, target)
            adapter = self._adapter(target)
            self.assertEqual(adapter.metadata().total_frames, 8)
            with open(target, "wb") as handle:
                handle.write(b"garbage after metadata")
            generator = adapter.iter_frames(0, 2)
            error = _assert_vp_error(self, "decode_failed", next, generator)
            self.assertIn("视频解码失败", str(error))
            generator.close()
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def test_bytesio_ownership_and_repeatable_decode(self):
        with open(self.base, "rb") as handle:
            data = handle.read()
        stream = io.BytesIO(data)
        adapter = self._adapter(stream)
        metadata = adapter.metadata()
        self.assertEqual(metadata.total_frames, 8)
        self.assertTrue(metadata.total_frames_exact)
        self.assertFalse(stream.closed)
        stream.seek(50)  # 外部游标位置不影响（每次打开前 seek(0)）
        first = list(adapter.iter_frames(0, 2))
        self.assertFalse(stream.closed)
        stream.seek(123)
        second = list(adapter.iter_frames(0, 2))
        self.assertFalse(stream.closed)
        self.assertTrue(np.array_equal(first[0].image_rgb, second[0].image_rgb))
        self.assertTrue(np.array_equal(first[0].image_rgb, self.base_raw[0]))
        self.assertTrue(np.array_equal(first[1].image_rgb, self.base_raw[1]))

    def test_generator_early_close_and_handle_stability(self):
        work = tempfile.mkdtemp(prefix="adaptive_phase21_handles_")
        try:
            path = os.path.join(work, "lockcheck.mp4")
            shutil.copyfile(self.base, path)
            for iteration in range(30):
                adapter = self._adapter(path)
                self.assertEqual(adapter.metadata().total_frames, 8)
                generator = adapter.iter_frames(0, 3)
                first = next(generator)
                self.assertEqual(first.source_index, 0)
                if iteration % 2:
                    generator.close()
                else:
                    self.assertEqual(len(list(generator)), 2)
                del adapter, generator, first
            gc.collect()
            os.remove(path)  # Windows 下若容器句柄泄漏会占用文件导致失败
            self.assertFalse(os.path.exists(path))

            # 损坏文件重复失败后句柄同样释放
            broken = os.path.join(work, "broken.mp4")
            with open(broken, "wb") as handle:
                handle.write(b"broken")
            for _ in range(10):
                _assert_vp_error(self, "metadata_failed", self._adapter(broken).metadata)
            gc.collect()
            os.remove(broken)
            self.assertFalse(os.path.exists(broken))
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def test_generator_releases_previous_frame_buffers(self):
        # REV-9：_generate_frames 在 yield 后释放上一帧全部局部引用（帧/RGB/Alpha），
        # 请求下一帧前不保留上一帧输出缓冲。
        adapter = self._adapter(self.alpha_mov)
        self.assertTrue(adapter.metadata().has_alpha)
        generator = adapter.iter_frames(0, 4)
        first = next(generator)
        self.assertIsNotNone(first.alpha)
        previous_refs = (
            weakref.ref(first),
            weakref.ref(first.image_rgb),
            weakref.ref(first.alpha),
        )
        del first
        second = next(generator)
        gc.collect()
        for ref in previous_refs:
            self.assertIsNone(ref())
        self.assertEqual(second.source_index, 1)
        frames = list(generator)
        self.assertEqual(len(frames), 2)

    def test_generate_frames_releases_raw_frame_and_rgba_buffer(self):
        # REV-9：_generate_frames 跨 yield 释放 raw_frame 与 RGBA 整帧缓冲 array。
        metadata = _phase21_metadata(
            width=8,
            height=6,
            decoded_width=8,
            decoded_height=6,
            total_frames=2,
            total_frames_exact=True,
            frame_rate=Fraction(12),
            has_alpha=True,
        )

        class _RawFormat:
            components = [types.SimpleNamespace(is_alpha=True)]

        class _FakeRawFrame:
            def __init__(self, index, tracker):
                self.pts = index * 1000
                self.format = _RawFormat()
                self._index = index
                self._tracker = tracker

            def to_ndarray(self, format=None):
                rgba = np.zeros((6, 8, 4), dtype=np.uint8)
                rgba[..., 0] = self._index * 30
                rgba[..., 3] = 255
                self._tracker.append(weakref.ref(rgba))
                return rgba

        refs = []

        def fake_raw_frames(*args, **kwargs):
            for index in range(2):
                raw = _FakeRawFrame(index, refs)
                refs.append(weakref.ref(raw))
                yield raw, Fraction(1, 1000)

        adapter = vp.StreamSourceAdapter(types.SimpleNamespace(get_stream_source=lambda: "fake.mp4",
                                                               get_active_trim_window=lambda: (0.0, 0.0),
                                                               get_active_crop_rect=lambda: None))
        adapter._metadata = metadata
        with unittest.mock.patch.object(vp, "_iter_source_raw_frames", side_effect=fake_raw_frames):
            generator = adapter.iter_frames(0, 2)
            first = next(generator)
            self.assertEqual(first.source_index, 0)
            self.assertIsNotNone(first.alpha)
            first_ref = weakref.ref(first)
            del first
            second = next(generator)
            gc.collect()
            self.assertIsNone(first_ref())
            # 第一次迭代的原始帧与 RGBA 缓冲均已释放（第二次迭代仍有各自的新对象）
            self.assertIsNone(refs[0]())
            self.assertIsNone(refs[1]())
            self.assertEqual(second.source_index, 1)
            generator.close()

    def test_closed_bytesio_maps_to_metadata_failed(self):
        # REV-13：已关闭 BytesIO 的 seek(0) 映射为 metadata_failed / unsupported_stream_source
        import av as av_module

        stream = io.BytesIO(b"closed")
        stream.close()
        adapter = self._adapter(stream)
        error = _assert_vp_error(self, "metadata_failed", adapter.metadata)
        self.assertEqual(error.details.get("reason"), "unsupported_stream_source")
        self.assertIn("BytesIO", str(error))

        error2 = _assert_vp_error(
            self, "metadata_failed", vp._open_source_container, av_module, stream
        )
        self.assertEqual(error2.details.get("reason"), "unsupported_stream_source")

        # 首流访问异常时关闭容器并向上传播
        class _BadStreams:
            @property
            def video(self):
                raise RuntimeError("streams boom")

        class _FakeContainer:
            def __init__(self):
                self.streams = _BadStreams()
                self.closed = False

            def close(self):
                self.closed = True

        fake = _FakeContainer()
        fake_av = types.SimpleNamespace(open=lambda *a, **k: fake)
        with self.assertRaises(RuntimeError) as ctx:
            vp._open_source_container(fake_av, "fake.mp4")
        self.assertIn("streams boom", str(ctx.exception))
        self.assertTrue(fake.closed)

    def test_open_video_adapter_with_registered_stream_type(self):
        try:
            vp.register_video_adapter(_Phase21RegisteredStreamVideo, vp.StreamSourceAdapter)
            adapter = vp.open_video_adapter(_Phase21RegisteredStreamVideo(self.base))
            self.assertIsInstance(adapter, vp.StreamSourceAdapter)
            metadata = adapter.metadata()
            self.assertEqual(metadata.total_frames, 8)
            frames = list(adapter.iter_frames(0, 2))
            self.assertEqual(len(frames), 2)
            self.assertTrue(np.array_equal(frames[0].image_rgb, self.base_raw[0]))
        finally:
            vp.ADAPTER_REGISTRY.pop(_Phase21RegisteredStreamVideo, None)

    def test_orientation_reader_close_releases_c_resources(self):
        reader = vp._OrientationReader()
        graph, encoder, reformatter = (
            unittest.mock.Mock(), unittest.mock.Mock(), unittest.mock.Mock()
        )
        reader._graph, reader._encoder, reader._reformatter = graph, encoder, reformatter
        reader.close()
        for obj in (graph, encoder, reformatter):
            obj.close.assert_called_once_with()
        self.assertIsNone(reader._graph)
        self.assertIsNone(reader._encoder)
        self.assertIsNone(reader._reformatter)

    # ---- P2-10（阶段 4 / B6）：seek 后 flush_buffers 与顺序解码回退 ----

    def _collect_raw(
        self, source, start_index, count, *, trim_start=0.0, trim_duration=0.0, frame_rate=None
    ):
        frame_rate = Fraction(12) if frame_rate is None else frame_rate
        iterator = vp._iter_source_raw_frames(
            source, trim_start, trim_duration, frame_rate, start_index, count=count
        )
        try:
            return list(iterator)
        finally:
            iterator.close()

    def _spy_open(self, opened, *, first=None, later=None):
        real_open = _av.open

        def fake_open(source, mode="r", **kwargs):
            if not opened:
                container = _SeekSpyContainer(real_open(source, mode=mode), **(first or {}))
            elif later is not None:
                container = later(source, real_open, mode)
            else:
                container = real_open(source, mode=mode)
            opened.append(container)
            return container

        return fake_open

    def _assert_frames_match_base(self, raw, start, count=3):
        self.assertEqual(len(raw), count)
        for offset, (frame, time_base) in enumerate(raw):
            self.assertTrue(
                np.array_equal(
                    frame.to_ndarray(format="rgb24"), self.base_raw[start + offset]
                ),
                msg=f"frame {start + offset} 不一致",
            )
            self.assertIsNotNone(time_base)

    def test_seek_flushes_decoder_buffers_after_seek(self):
        opened = []
        with unittest.mock.patch("av.open", side_effect=self._spy_open(opened)):
            with unittest.mock.patch.object(vp.logger, "warning") as warn:
                raw = self._collect_raw(self.base, 2, 3)
        self.assertFalse(warn.called, msg="seek 成功路径不应记录回退 warning")
        self.assertEqual(len(opened), 1)
        spy = opened[0]
        self.assertEqual(len(spy.seek_calls), 1)
        self.assertGreater(spy.seek_calls[0], 0)
        self.assertEqual(spy.flush_calls, 1)
        self.assertTrue(spy.closed)
        self._assert_frames_match_base(raw, 2)

        # 无 codec_context.flush_buffers 属性时判空跳过，seek 路径仍正常
        opened2 = []
        with unittest.mock.patch(
            "av.open",
            side_effect=self._spy_open(opened2, first={"hide_codec_context": True}),
        ):
            raw2 = self._collect_raw(self.base, 2, 3)
        self.assertEqual(len(opened2), 1)
        self.assertEqual(len(opened2[0].seek_calls), 1)
        self.assertEqual(opened2[0].flush_calls, 0)
        self._assert_frames_match_base(raw2, 2)

    def test_seek_error_falls_back_to_sequential_decode(self):
        opened = []
        with unittest.mock.patch(
            "av.open",
            side_effect=self._spy_open(opened, first={"seek_error": RuntimeError("seek boom")}),
        ):
            with self.assertLogs(vp.logger, level="WARNING") as logs:
                raw = self._collect_raw(self.base, 2, 3)
        self.assertEqual(len(opened), 2)
        spy = opened[0]
        self.assertEqual(len(spy.seek_calls), 1)
        self.assertEqual(spy.flush_calls, 0)
        self.assertTrue(spy.closed)
        fallback_logs = [
            line for line in logs.output if "falling back to sequential decode" in line
        ]
        self.assertEqual(len(fallback_logs), 1)
        self.assertIn("seek boom", fallback_logs[0])
        self._assert_frames_match_base(raw, 2)

    def test_flush_error_falls_back_to_sequential_decode(self):
        opened = []
        with unittest.mock.patch(
            "av.open",
            side_effect=self._spy_open(opened, first={"flush_error": RuntimeError("flush boom")}),
        ):
            with self.assertLogs(vp.logger, level="WARNING") as logs:
                raw = self._collect_raw(self.base, 2, 3)
        self.assertEqual(len(opened), 2)
        spy = opened[0]
        self.assertEqual(len(spy.seek_calls), 1)
        self.assertEqual(spy.flush_calls, 1)
        self.assertTrue(spy.closed)
        fallback_logs = [
            line for line in logs.output if "falling back to sequential decode" in line
        ]
        self.assertEqual(len(fallback_logs), 1)
        self.assertIn("flush boom", fallback_logs[0])
        self._assert_frames_match_base(raw, 2)

    def test_bytesio_source_resets_before_fallback_reopen(self):
        class _TrackingBytesIO(io.BytesIO):
            def __init__(self, data):
                super().__init__(data)
                self.zero_seeks = 0

            def seek(self, pos, whence=0):
                if pos == 0 and whence == 0:
                    self.zero_seeks += 1
                return super().seek(pos, whence)

        with open(self.base, "rb") as handle:
            stream = _TrackingBytesIO(handle.read())
        opened = []
        with unittest.mock.patch(
            "av.open",
            side_effect=self._spy_open(
                opened,
                first={
                    "seek_error": RuntimeError("seek boom"),
                    # 模拟首次容器读取后外部游标偏离，回退必须显式 seek(0)
                    "on_seek_error": lambda: stream.seek(97),
                },
            ),
        ):
            with self.assertLogs(vp.logger, level="WARNING") as logs:
                raw = self._collect_raw(stream, 2, 3)
        self.assertEqual(len(opened), 2)
        self.assertTrue(opened[0].closed)
        self.assertGreaterEqual(stream.zero_seeks, 2)
        self.assertFalse(stream.closed)
        self.assertTrue(
            any("falling back to sequential decode" in line for line in logs.output)
        )
        self._assert_frames_match_base(raw, 2)

    def test_seek_fallback_failures_report_seek_fallback_failed(self):
        # ① 回退重开失败 → decode_failed / seek_fallback_failed
        opened = []
        with unittest.mock.patch(
            "av.open",
            side_effect=self._spy_open(
                opened,
                first={"seek_error": RuntimeError("seek boom")},
                later=lambda source, real_open, mode: (_ for _ in ()).throw(
                    RuntimeError("reopen boom")
                ),
            ),
        ):
            iterator = vp._iter_source_raw_frames(self.base, 0.0, 0.0, Fraction(12), 2, count=3)
            error = _assert_vp_error(self, "decode_failed", next, iterator)
            iterator.close()
        self.assertEqual(error.details.get("reason"), "seek_fallback_failed")
        self.assertIn("视频解码失败", str(error))
        self.assertIn("reopen boom", str(error))
        self.assertIsInstance(error.__cause__, RuntimeError)
        self.assertEqual(len(opened), 1)
        self.assertTrue(opened[0].closed)

        # ② 回退后解码失败 → 同样 decode_failed / seek_fallback_failed（记一次回退 warning）
        opened2 = []

        def later_failing_decode(source, real_open, mode):
            return _SeekSpyContainer(
                real_open(source, mode=mode), demux_error=RuntimeError("demux boom")
            )

        with unittest.mock.patch(
            "av.open",
            side_effect=self._spy_open(
                opened2,
                first={"seek_error": RuntimeError("seek boom")},
                later=later_failing_decode,
            ),
        ):
            iterator = vp._iter_source_raw_frames(self.base, 0.0, 0.0, Fraction(12), 2, count=3)
            with self.assertLogs(vp.logger, level="WARNING") as logs:
                error2 = _assert_vp_error(self, "decode_failed", next, iterator)
            iterator.close()
        self.assertEqual(error2.details.get("reason"), "seek_fallback_failed")
        self.assertIn("视频解码失败", str(error2))
        self.assertIn("demux boom", str(error2))
        self.assertIsInstance(error2.__cause__, RuntimeError)
        self.assertEqual(len(opened2), 2)
        self.assertTrue(all(container.closed for container in opened2))
        fallback_logs = [
            line for line in logs.output if "falling back to sequential decode" in line
        ]
        self.assertEqual(len(fallback_logs), 1)
        self.assertIn("seek boom", fallback_logs[0])

    def test_no_seek_or_flush_without_start_offset(self):
        opened = []
        with unittest.mock.patch("av.open", side_effect=self._spy_open(opened)):
            raw = self._collect_raw(self.base, 0, 3)
        self.assertEqual(len(opened), 1)
        spy = opened[0]
        self.assertEqual(spy.seek_calls, [])
        self.assertEqual(spy.flush_calls, 0)
        self.assertTrue(spy.closed)
        self._assert_frames_match_base(raw, 0)

    def test_synthetic_timeline_never_seeks_or_flushes(self):
        opened = []
        with unittest.mock.patch("av.open", side_effect=self._spy_open(opened)):
            raw = self._collect_raw(self.raw_h264_25, 10, 5, frame_rate=Fraction(25))
        self.assertEqual(len(opened), 1)
        spy = opened[0]
        self.assertEqual(spy.seek_calls, [])
        self.assertEqual(spy.flush_calls, 0)
        self.assertTrue(spy.closed)
        self.assertEqual(len(raw), 5)
        for frame, time_base in raw:
            self.assertIsNone(time_base)
            self.assertIsNone(frame.pts)


def _phase21_components_images(count, height, width, channels=3, dtype="float32", seed=5):
    rng = np.random.default_rng(seed)
    if dtype == "float32":
        return rng.random((count, height, width, channels), dtype=np.float32)
    if dtype == "float64":
        return rng.random((count, height, width, channels), dtype=np.float64)
    if dtype == "uint8":
        return rng.integers(0, 256, size=(count, height, width, channels), dtype=np.uint8)
    raise ValueError(dtype)


def _phase21_float_reference_u8(array):
    values = np.array(array, dtype=np.float32, copy=True)
    np.nan_to_num(values, copy=False, nan=0.0, posinf=1.0, neginf=0.0)
    np.clip(values, 0.0, 1.0, out=values)
    values *= 255.0
    np.rint(values, out=values)
    return values.astype(np.uint8)


def _phase21_components_video(images, alpha=None, frame_rate=12, *, with_stream_source=True, stream_calls=None):
    components = types.SimpleNamespace(images=images, alpha=alpha, frame_rate=frame_rate)
    obj = types.SimpleNamespace(get_components=lambda: components)
    if with_stream_source:
        def _get_stream_source():
            if stream_calls is not None:
                stream_calls.append(1)
            raise AssertionError("Components 路径不得调用 get_stream_source")

        obj.get_stream_source = _get_stream_source
    return obj


@unittest.skipUnless(vp is not None and np is not None, f"需要 numpy 与可加载模块：{LOAD_ERROR}")
class TestPhase21ComponentsAdapter(unittest.TestCase):
    """阶段 2.1：ComponentsAdapter（给定张量切片，不调用 get_stream_source）。"""

    def test_metadata_frames_geometry_and_time(self):
        calls = []
        images = _phase21_components_images(5, 24, 32, seed=7)
        adapter = vp.ComponentsAdapter(
            _phase21_components_video(images, frame_rate=Fraction(12), stream_calls=calls)
        )
        metadata = adapter.metadata()
        self.assertIs(adapter.metadata(), metadata)
        self.assertEqual(metadata.kind, "components")
        self.assertEqual((metadata.width, metadata.height), (32, 24))
        self.assertEqual((metadata.decoded_width, metadata.decoded_height), (32, 24))
        self.assertEqual(metadata.frame_rate, Fraction(12))
        self.assertEqual(metadata.total_frames, 5)
        self.assertTrue(metadata.total_frames_exact)
        self.assertAlmostEqual(metadata.duration, 5 / 12, places=9)
        self.assertEqual((metadata.trim_start, metadata.trim_duration), (0.0, 0.0))
        self.assertIsNone(metadata.crop_rect)
        self.assertEqual((metadata.rotation_quadrant, metadata.mirrored), (0, False))
        self.assertFalse(metadata.has_alpha)
        self.assertIsNone(metadata.container_format)
        self.assertIsNone(metadata.time_base)

        frames = list(adapter.iter_frames(1, 3))
        self.assertEqual(len(frames), 3)
        for offset, frame in enumerate(frames):
            index = 1 + offset
            vp.validate_frame_geometry(frame, metadata)
            self.assertEqual(frame.source_index, index)
            self.assertIsNone(frame.pts)
            self.assertAlmostEqual(frame.time, index / 12.0, places=9)
            self.assertEqual((frame.width, frame.height), (32, 24))
            self.assertEqual(frame.image_rgb.shape, (24, 32, 3))
            self.assertEqual(frame.image_rgb.dtype, np.uint8)
            self.assertTrue(frame.image_rgb.flags["C_CONTIGUOUS"])
            self.assertIsNone(frame.alpha)
            self.assertTrue(np.array_equal(frame.image_rgb, _phase21_float_reference_u8(images[index])))
        self.assertEqual(calls, [])

        tail = list(adapter.iter_frames(3, 10))
        self.assertEqual([f.source_index for f in tail], [3, 4])
        self.assertEqual(list(adapter.iter_frames(5, 2)), [])
        self.assertEqual(list(adapter.iter_frames(10, 3)), [])
        self.assertEqual(list(adapter.iter_frames(0, 0)), [])
        self.assertEqual(calls, [])

        # 无 get_stream_source 属性的对象同样可用
        without_source = vp.ComponentsAdapter(
            _phase21_components_video(images, frame_rate=12, with_stream_source=False)
        )
        self.assertEqual(without_source.metadata().total_frames, 5)
        self.assertEqual(len(list(without_source.iter_frames(0, 5))), 5)

    def test_iter_frames_argument_validation(self):
        adapter = vp.ComponentsAdapter(_phase21_components_video(_phase21_components_images(3, 8, 8)))
        adapter.metadata()
        for args in ((-1, 2), (0, -1), (1.0, 2), (0, 2.0), (True, 2), (0, False), ("0", 1), (0, None)):
            with self.assertRaises(ValueError, msg=repr(args)):
                adapter.iter_frames(*args)

    def test_dtype_and_value_conversion(self):
        values = [0.0, 1.0, 0.5, 0.25, np.nan, np.inf, -np.inf, -0.2, 1.2]
        expected_values = [0, 255, 128, 64, 0, 255, 0, 0, 255]
        base = np.array(values, dtype=np.float32).reshape(1, 3, 3, 1)
        rgb = np.repeat(base, 3, axis=3)
        adapter = vp.ComponentsAdapter(_phase21_components_video(rgb, frame_rate=12))
        frame = next(adapter.iter_frames(0, 1))
        expected = np.repeat(
            np.array(expected_values, dtype=np.uint8).reshape(3, 3, 1), 3, axis=2
        )
        self.assertTrue(np.array_equal(frame.image_rgb, expected))

        # float64
        float64_images = _phase21_components_images(2, 8, 8, dtype="float64", seed=9)
        adapter = vp.ComponentsAdapter(_phase21_components_video(float64_images, frame_rate=12))
        frames = list(adapter.iter_frames(0, 2))
        for index, frame in enumerate(frames):
            self.assertTrue(
                np.array_equal(frame.image_rgb, _phase21_float_reference_u8(float64_images[index]))
            )

        # uint8 原值直通
        uint8_images = _phase21_components_images(2, 8, 8, dtype="uint8", seed=10)
        adapter = vp.ComponentsAdapter(_phase21_components_video(uint8_images, frame_rate=12))
        frames = list(adapter.iter_frames(0, 2))
        for index, frame in enumerate(frames):
            self.assertEqual(frame.image_rgb.dtype, np.uint8)
            self.assertTrue(np.array_equal(frame.image_rgb, uint8_images[index]))

        # 不支持的 dtype → invalid_video
        for bad_dtype in ("uint16", "int32", "int8", "int64", "bool"):
            if bad_dtype == "bool":
                bad_images = np.zeros((2, 8, 8, 3), dtype=bool)
            else:
                bad_images = np.zeros((2, 8, 8, 3), dtype=bad_dtype)
            adapter = vp.ComponentsAdapter(_phase21_components_video(bad_images, frame_rate=12))
            error = _assert_vp_error(self, "invalid_video", adapter.metadata)
            self.assertIn("dtype", str(error))

    def test_shape_validation(self):
        bad_images = (
            _phase21_components_images(3, 8, 8)[0],  # 3D
            np.zeros((3, 8, 8, 2), dtype=np.float32),
            np.zeros((3, 8, 8, 5), dtype=np.float32),
            np.zeros((0, 8, 8, 3), dtype=np.float32),
            np.zeros((3, 8, 8, 3), dtype=np.uint16),
        )
        for images in bad_images:
            with self.subTest(shape=getattr(images, "shape", None)):
                adapter = vp.ComponentsAdapter(_phase21_components_video(images, frame_rate=12))
                _assert_vp_error(self, "invalid_video", adapter.metadata)

        images = _phase21_components_images(5, 8, 8)
        for bad_alpha in (
            np.zeros((2, 8, 8), dtype=np.float32),
            np.zeros((5, 8, 8, 2), dtype=np.float32),
            np.zeros((8, 8), dtype=np.float32),
            np.zeros((5, 8, 8), dtype=np.uint16),
        ):
            with self.subTest(alpha=getattr(bad_alpha, "shape", None)):
                adapter = vp.ComponentsAdapter(
                    _phase21_components_video(images, alpha=bad_alpha, frame_rate=12)
                )
                _assert_vp_error(self, "invalid_video", adapter.metadata)

        # 组件读取失败 / 缺少 images / 帧率不可用
        adapter = vp.ComponentsAdapter(types.SimpleNamespace())
        error = _assert_vp_error(self, "metadata_failed", adapter.metadata)
        self.assertEqual(error.details.get("reason"), "components_unavailable")

        def _raising_components():
            raise RuntimeError("components boom")

        adapter = vp.ComponentsAdapter(types.SimpleNamespace(get_components=_raising_components))
        error = _assert_vp_error(self, "metadata_failed", adapter.metadata)
        self.assertEqual(error.details.get("reason"), "components_unavailable")
        self.assertIn("components boom", str(error))

        adapter = vp.ComponentsAdapter(
            types.SimpleNamespace(get_components=lambda: types.SimpleNamespace(images=None, frame_rate=12))
        )
        _assert_vp_error(self, "invalid_video", adapter.metadata)

        for bad_rate in (None, 0, -1, "abc", Fraction(0)):
            adapter = vp.ComponentsAdapter(
                _phase21_components_video(images, frame_rate=bad_rate)
            )
            error = _assert_vp_error(self, "metadata_failed", adapter.metadata)
            self.assertEqual(error.details.get("reason"), "frame_rate_unavailable")

    def test_alpha_modes(self):
        # 1) 第四通道 Alpha（C=4）
        rgba = _phase21_components_images(3, 16, 20, channels=4, seed=13)
        adapter = vp.ComponentsAdapter(_phase21_components_video(rgba, frame_rate=12))
        metadata = adapter.metadata()
        self.assertTrue(metadata.has_alpha)
        frames = list(adapter.iter_frames(0, 3))
        for index, frame in enumerate(frames):
            vp.validate_frame_geometry(frame, metadata)
            self.assertTrue(
                np.array_equal(frame.image_rgb, _phase21_float_reference_u8(rgba[index][..., :3]))
            )
            self.assertIsNotNone(frame.alpha)
            self.assertEqual(frame.alpha.shape, (16, 20))
            self.assertTrue(
                np.array_equal(frame.alpha, _phase21_float_reference_u8(rgba[index][..., 3]))
            )

        # 2) 独立 Alpha 3D [T,H,W]（RGB uint8）
        rgb_u8 = _phase21_components_images(3, 16, 20, dtype="uint8", seed=14)
        alpha_u8 = _phase21_components_images(3, 16, 20, channels=1, dtype="uint8", seed=15)[..., 0]
        adapter = vp.ComponentsAdapter(
            _phase21_components_video(rgb_u8, alpha=alpha_u8, frame_rate=Fraction(12))
        )
        self.assertTrue(adapter.metadata().has_alpha)
        frames = list(adapter.iter_frames(0, 3))
        for index, frame in enumerate(frames):
            self.assertTrue(np.array_equal(frame.image_rgb, rgb_u8[index]))
            self.assertTrue(np.array_equal(frame.alpha, alpha_u8[index]))
            self.assertEqual(frame.alpha.shape, (16, 20))
            self.assertTrue(frame.alpha.flags["C_CONTIGUOUS"])

        # 3) 独立 Alpha 4D [T,H,W,1]，浮点
        rgb_f = _phase21_components_images(3, 16, 20, seed=16)
        alpha_f4 = _phase21_components_images(3, 16, 20, channels=1, seed=17)
        adapter = vp.ComponentsAdapter(
            _phase21_components_video(rgb_f, alpha=alpha_f4, frame_rate=12)
        )
        frames = list(adapter.iter_frames(0, 3))
        for index, frame in enumerate(frames):
            self.assertEqual(frame.alpha.shape, (16, 20))
            self.assertTrue(
                np.array_equal(frame.alpha, _phase21_float_reference_u8(alpha_f4[index][..., 0]))
            )
            self.assertTrue(
                np.array_equal(frame.image_rgb, _phase21_float_reference_u8(rgb_f[index]))
            )

        # 4) 同时提供独立 Alpha 与 4 通道 images：使用独立 Alpha（warning 说明忽略第 4 通道）
        both_images = np.zeros((2, 8, 8, 4), dtype=np.uint8)
        both_images[..., :3] = 77
        both_images[..., 3] = 200
        separate_alpha = np.full((2, 8, 8), 40, dtype=np.uint8)
        adapter = vp.ComponentsAdapter(
            _phase21_components_video(both_images, alpha=separate_alpha, frame_rate=12)
        )
        with self.assertLogs(vp.logger, level="WARNING") as logs:
            metadata = adapter.metadata()
        self.assertTrue(any("使用独立 alpha" in line for line in logs.output), logs.output)
        self.assertTrue(metadata.has_alpha)
        frames = list(adapter.iter_frames(0, 2))
        for index, frame in enumerate(frames):
            self.assertTrue(np.array_equal(frame.image_rgb, both_images[index][..., :3]))
            self.assertTrue(np.array_equal(frame.alpha, np.full((8, 8), 40, dtype=np.uint8)))

    def test_non_contiguous_inputs(self):
        base = _phase21_components_images(3, 16, 40, seed=21)
        view = base[:, :, ::2, :]
        self.assertFalse(view.flags["C_CONTIGUOUS"])
        adapter = vp.ComponentsAdapter(_phase21_components_video(view, frame_rate=12))
        metadata = adapter.metadata()
        self.assertEqual((metadata.width, metadata.height), (20, 16))
        frames = list(adapter.iter_frames(0, 3))
        for index, frame in enumerate(frames):
            vp.validate_frame_geometry(frame, metadata)
            self.assertTrue(frame.image_rgb.flags["C_CONTIGUOUS"])
            self.assertTrue(
                np.array_equal(
                    frame.image_rgb, _phase21_float_reference_u8(np.ascontiguousarray(view[index]))
                )
            )

        base_u8 = _phase21_components_images(3, 16, 40, dtype="uint8", seed=22)
        alpha_base = _phase21_components_images(3, 16, 40, channels=1, dtype="uint8", seed=23)[..., 0]
        view_u8 = base_u8[:, :, ::2, :]
        alpha_view = alpha_base[:, :, ::2]
        self.assertFalse(view_u8.flags["C_CONTIGUOUS"])
        self.assertFalse(alpha_view.flags["C_CONTIGUOUS"])
        adapter = vp.ComponentsAdapter(
            _phase21_components_video(view_u8, alpha=alpha_view, frame_rate=12)
        )
        metadata = adapter.metadata()
        self.assertEqual((metadata.width, metadata.height), (20, 16))
        frames = list(adapter.iter_frames(0, 3))
        for index, frame in enumerate(frames):
            vp.validate_frame_geometry(frame, metadata)
            self.assertTrue(frame.image_rgb.flags["C_CONTIGUOUS"])
            self.assertTrue(frame.alpha.flags["C_CONTIGUOUS"])
            self.assertTrue(np.array_equal(frame.image_rgb, np.ascontiguousarray(view_u8[index])))
            self.assertTrue(np.array_equal(frame.alpha, np.ascontiguousarray(alpha_view[index])))

    def test_per_frame_conversion_failure(self):
        good = _phase21_components_images(3, 24, 32, dtype="uint8", seed=31)

        class _BadFrameImages:
            shape = good.shape
            dtype = good.dtype

            def __getitem__(self, index):
                if index == 1:
                    return np.zeros((24, 31, 3), dtype=np.uint8)
                return good[index]

        adapter = vp.ComponentsAdapter(_phase21_components_video(_BadFrameImages(), frame_rate=12))
        self.assertEqual(adapter.metadata().total_frames, 3)
        generator = adapter.iter_frames(0, 3)
        first = next(generator)
        self.assertEqual(first.source_index, 0)
        error = _assert_vp_error(self, "decode_failed", next, generator)
        self.assertEqual(error.details.get("source_index"), 1)
        self.assertIn("Components 帧转换失败", str(error))

    def test_frame_lifecycle_and_stream_source_not_called(self):
        calls = []
        images = _phase21_components_images(60, 16, 20, seed=41)
        alpha = _phase21_components_images(60, 16, 20, channels=1, seed=42)[..., 0]
        adapter = vp.ComponentsAdapter(
            _phase21_components_video(images, alpha=alpha, frame_rate=12, stream_calls=calls)
        )
        metadata = adapter.metadata()
        self.assertTrue(metadata.has_alpha)
        self.assertEqual(calls, [])

        generator = adapter.iter_frames(0, 60)
        frame = next(generator)
        self.assertIsNotNone(frame.alpha)
        refs = (weakref.ref(frame), weakref.ref(frame.image_rgb), weakref.ref(frame.alpha))
        previous_id = id(frame.image_rgb)
        for _ in range(12):
            frame = next(generator)
            gc.collect()
            # 生成器恢复时清空上一帧局部引用；调用方覆盖变量后旧帧与其 RGB/Alpha 不再被持有
            self.assertIsNone(refs[0]())
            self.assertIsNone(refs[1]())
            self.assertIsNone(refs[2]())
            self.assertNotEqual(id(frame.image_rgb), previous_id)
            refs = (weakref.ref(frame), weakref.ref(frame.image_rgb), weakref.ref(frame.alpha))
            previous_id = id(frame.image_rgb)
        generator.close()
        del frame
        gc.collect()
        self.assertIsNone(refs[0]())
        self.assertIsNone(refs[1]())
        self.assertIsNone(refs[2]())
        self.assertEqual(calls, [])

    def test_adapter_does_not_hold_input_tensors_and_close_clears_refs(self):
        # REV-10：metadata() 只用局部引用（不写入实例字段）；iter_frames 生成器内按需
        # get_components() 并在 finally 释放；close() 幂等并清空缓存引用；无未使用字段。
        refs = []

        def get_components():
            images = _phase21_components_images(3, 8, 8, dtype="uint8", seed=61)
            alpha = _phase21_components_images(3, 8, 8, channels=1, dtype="uint8", seed=62)[..., 0]
            refs.append((weakref.ref(images), weakref.ref(alpha)))
            return types.SimpleNamespace(images=images, alpha=alpha, frame_rate=12)

        video = types.SimpleNamespace(get_components=get_components)
        adapter = vp.ComponentsAdapter(video)
        metadata = adapter.metadata()
        self.assertEqual(metadata.total_frames, 3)
        gc.collect()
        self.assertEqual(len(refs), 1)
        self.assertIsNone(refs[0][0]())
        self.assertIsNone(refs[0][1]())
        for field in ("_images", "_alpha", "_rgb_kind", "_alpha_kind", "_fps", "_alpha_mode"):
            self.assertFalse(hasattr(adapter, field), field)

        generator = adapter.iter_frames(0, 3)
        first = next(generator)
        self.assertEqual(len(refs), 2)
        frame_ref = weakref.ref(first)
        rgb_ref = weakref.ref(first.image_rgb)
        alpha_ref = weakref.ref(first.alpha)
        del first
        second = next(generator)
        gc.collect()
        self.assertIsNone(frame_ref())
        self.assertIsNone(rgb_ref())
        self.assertIsNone(alpha_ref())
        # iter_frames 生成器存活期间允许按需持有输入引用
        self.assertIsNotNone(refs[1][0]())
        generator.close()
        del second
        gc.collect()
        self.assertIsNone(refs[1][0]())
        self.assertIsNone(refs[1][1]())

        adapter.close()
        adapter.close()  # 幂等
        self.assertIsNone(adapter._video)
        self.assertIsNone(adapter._metadata)
        closed_error = _assert_vp_error(self, "metadata_failed", adapter.metadata)
        self.assertEqual(closed_error.details.get("reason"), "components_unavailable")

    def test_long_sequence_rss_subprocess(self):
        script = textwrap.dedent(
            r"""
            import ctypes
            import json
            import os
            import sys
            import tempfile
            import types
            from fractions import Fraction

            repo = sys.argv[1]
            sys.path.insert(0, repo)
            temp_dir = tempfile.mkdtemp(prefix="adaptive_comp_rss_")
            sys.modules["folder_paths"] = types.SimpleNamespace(get_temp_directory=lambda: temp_dir)

            import numpy as np
            import video_preview as vp

            def rss_bytes():
                if os.name == "nt":
                    from ctypes import wintypes

                    class PMC(ctypes.Structure):
                        _fields_ = [
                            ("cb", wintypes.DWORD),
                            ("PageFaultCount", wintypes.DWORD),
                            ("PeakWorkingSetSize", ctypes.c_size_t),
                            ("WorkingSetSize", ctypes.c_size_t),
                            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                            ("PagefileUsage", ctypes.c_size_t),
                            ("PeakPagefileUsage", ctypes.c_size_t),
                        ]

                    counters = PMC()
                    counters.cb = ctypes.sizeof(counters)
                    kernel32 = ctypes.windll.kernel32
                    get_current = kernel32.GetCurrentProcess
                    get_current.restype = wintypes.HANDLE
                    handle = get_current()
                    for getter in (
                        ctypes.windll.psapi.GetProcessMemoryInfo,
                        kernel32.K32GetProcessMemoryInfo,
                    ):
                        try:
                            getter.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
                            getter.restype = wintypes.BOOL
                            if getter(handle, ctypes.byref(counters), counters.cb):
                                return int(counters.WorkingSetSize)
                        except Exception:
                            continue
                    raise OSError("GetProcessMemoryInfo 不可用")
                with open("/proc/self/statm") as handle:
                    pages = int(handle.read().split()[1])
                return pages * os.sysconf("SC_PAGE_SIZE")

            total_frames = 360
            images = np.empty((total_frames, 180, 256, 3), dtype=np.uint8)
            for index in range(total_frames):
                images[index] = (index * 5) % 251
            alpha = np.empty((total_frames, 180, 256), dtype=np.float32)
            alpha[:] = 0.5

            class FakeVideo:
                def get_components(self):
                    return types.SimpleNamespace(
                        images=images, alpha=alpha, frame_rate=Fraction(12)
                    )

            adapter = vp.ComponentsAdapter(FakeVideo())
            metadata = adapter.metadata()
            samples = {"start": rss_bytes()}
            count = 0
            for frame in adapter.iter_frames(0, metadata.total_frames):
                count += 1
                if count in (90, 180, 270, 360):
                    samples[str(count)] = rss_bytes()
            print(json.dumps({"frames": count, "total": metadata.total_frames, "samples": samples}))
            """
        )
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        process = subprocess.run(
            [sys.executable, "-c", script, ROOT],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=240,
            env=env,
        )
        self.assertEqual(process.returncode, 0, msg=f"stdout={process.stdout}\nstderr={process.stderr}")
        lines = [line for line in process.stdout.splitlines() if line.strip()]
        info = json.loads(lines[-1])
        self.assertEqual(info["total"], 360)
        self.assertEqual(info["frames"], 360)
        samples = info["samples"]
        for key in ("start", "90", "180", "270", "360"):
            self.assertIn(key, samples)
            self.assertGreater(samples[key], 0)
        start = samples["start"]
        growth = samples["360"] - start
        peak_growth = max(samples.values()) - start
        # 两层验收之 RSS 层：单帧转换中间数组不得跨帧累积（源图像本身在 metadata 前已就位）
        self.assertLess(growth, 32 * 1024 * 1024, msg=f"RSS 增长过大：{samples}")
        self.assertLess(peak_growth, 48 * 1024 * 1024, msg=f"RSS 峰值增长过大：{samples}")


@unittest.skipUnless(
    _ComfyInputImpl is not None and MEDIA_OK,
    f"需要可导入的 comfy_api.latest.InputImpl（PYTHONPATH 含 ComfyUI 根目录）与 PyAV：{COMFY_IMPORT_ERROR or MEDIA_SKIP_REASON}",
)
class TestPhase21RealComfyContract(unittest.TestCase):
    """阶段 2.1：真实 ComfyUI 类型（VideoFromFile / VideoFromComponents / VideoFromList）契约。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="adaptive_phase21_contract_")
        try:
            cls.base = os.path.join(cls.tmp, "base_64x48_12fps_8.mp4")
            _phase21_encode(
                cls.base,
                [_phase21_frame(i, 64, 48) for i in range(8)],
                12,
                options={"crf": "12", "preset": "veryfast", "g": "4"},
            )
            cls.rotated = os.path.join(cls.tmp, "quadrant1_64x48_12fps_8.mp4")
            shutil.copyfile(cls.base, cls.rotated)
            _patch_tkhd_matrix(cls.rotated, _ORIENTATION_MATRICES["quadrant1"])
            cls.base_raw = _decode_raw_rgb(cls.base)
        except Exception:
            shutil.rmtree(cls.tmp, ignore_errors=True)
            raise

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_builtin_registry_for_real_types(self):
        vp._register_builtin_adapters()
        self.assertIs(vp.ADAPTER_REGISTRY.get(_ComfyInputImpl.VideoFromFile), vp.StreamSourceAdapter)
        self.assertIs(vp.ADAPTER_REGISTRY.get(_ComfyInputImpl.VideoFromComponents), vp.ComponentsAdapter)
        self.assertIn(_ComfyInputImpl.VideoFromList, vp.ADAPTER_REGISTRY)
        self.assertIsNone(vp.ADAPTER_REGISTRY.get(_ComfyInputImpl.VideoFromList))

    def test_videofromfile_contract(self):
        video = _ComfyInputImpl.VideoFromFile(self.base)
        adapter = vp.open_video_adapter(video)
        self.assertIsInstance(adapter, vp.StreamSourceAdapter)
        metadata = adapter.metadata()
        self.assertEqual(metadata.kind, "file")
        self.assertEqual((metadata.width, metadata.height), (64, 48))
        self.assertEqual(metadata.frame_rate, Fraction(12))
        self.assertEqual(metadata.total_frames, 8)
        self.assertTrue(metadata.total_frames_exact)
        self.assertEqual(metadata.container_format, "mov,mp4,m4a,3gp,3g2,mj2")
        frames = list(adapter.iter_frames(0, 3))
        self.assertEqual(len(frames), 3)
        for index, frame in enumerate(frames):
            vp.validate_frame_geometry(frame, metadata)
            self.assertTrue(np.array_equal(frame.image_rgb, self.base_raw[index]))

        # trim 窗口（start_time/duration）
        trimmed = vp.open_video_adapter(
            _ComfyInputImpl.VideoFromFile(self.base, start_time=0.25, duration=0.25)
        )
        trimmed_metadata = trimmed.metadata()
        self.assertEqual(
            (trimmed_metadata.trim_start, trimmed_metadata.trim_duration), (0.25, 0.25)
        )
        self.assertEqual(trimmed_metadata.total_frames, 3)
        self.assertFalse(trimmed_metadata.total_frames_exact)
        plan = vp.plan_preview_window(trimmed_metadata, 1)
        self.assertEqual((plan.start_index, plan.expected_frame_count), (0, 3))
        trimmed_frames = list(trimmed.iter_frames(plan.start_index, plan.expected_frame_count))
        self.assertEqual(len(trimmed_frames), 3)
        for offset, frame in enumerate(trimmed_frames):
            self.assertTrue(np.array_equal(frame.image_rgb, self.base_raw[3 + offset]))
            self.assertAlmostEqual(frame.time, offset / 12.0, places=6)

        # crop（旋转后显示坐标系）
        cropped = vp.open_video_adapter(
            _ComfyInputImpl.VideoFromFile(self.base, crop=(8, 6, 32, 24))
        )
        cropped_metadata = cropped.metadata()
        self.assertEqual(cropped_metadata.crop_rect, (8, 6, 32, 24))
        self.assertEqual((cropped_metadata.width, cropped_metadata.height), (32, 24))
        cropped_frame = next(cropped.iter_frames(0, 1))
        self.assertEqual(cropped_frame.image_rgb.shape, (24, 32, 3))
        self.assertTrue(
            np.array_equal(cropped_frame.image_rgb, self.base_raw[0][6:30, 8:40])
        )

        # 方向（tkhd 显示矩阵）
        rotated = vp.open_video_adapter(_ComfyInputImpl.VideoFromFile(self.rotated))
        rotated_metadata = rotated.metadata()
        self.assertEqual(rotated_metadata.rotation_quadrant, 1)
        self.assertEqual((rotated_metadata.width, rotated_metadata.height), (48, 64))
        rotated_frame = next(rotated.iter_frames(0, 1))
        expected = _phase21_expected_orientation(self.base_raw[0], 1, False)
        self.assertEqual(rotated_frame.image_rgb.shape, (64, 48, 3))
        self.assertTrue(np.array_equal(rotated_frame.image_rgb, expected))

    def test_videofromcomponents_contract(self):
        try:
            import torch
            from comfy_api.latest._util.video_types import VideoComponents
        except Exception as exc:
            self.skipTest(f"需要 torch / VideoComponents：{exc}")
        images_np = _phase21_components_images(4, 24, 32, seed=51)
        alpha_np = _phase21_components_images(4, 24, 32, channels=1, seed=52)
        components = VideoComponents(
            images=torch.from_numpy(images_np),
            frame_rate=Fraction(12),
            alpha=torch.from_numpy(alpha_np),
        )
        video = _ComfyInputImpl.VideoFromComponents(components)
        adapter = vp.open_video_adapter(video)
        self.assertIsInstance(adapter, vp.ComponentsAdapter)
        metadata = adapter.metadata()
        self.assertEqual(metadata.kind, "components")
        self.assertEqual((metadata.width, metadata.height), (32, 24))
        self.assertEqual(metadata.total_frames, 4)
        self.assertTrue(metadata.total_frames_exact)
        self.assertTrue(metadata.has_alpha)
        frames = list(adapter.iter_frames(0, 4))
        self.assertEqual(len(frames), 4)
        for index, frame in enumerate(frames):
            vp.validate_frame_geometry(frame, metadata)
            self.assertTrue(
                np.array_equal(frame.image_rgb, _phase21_float_reference_u8(images_np[index]))
            )
            self.assertTrue(
                np.array_equal(frame.alpha, _phase21_float_reference_u8(alpha_np[index][..., 0]))
            )

        # VideoFromList（CreateVideo 非 none codec 输出类型）→ streaming_unavailable
        video_list = _ComfyInputImpl.VideoFromList([_ComfyInputImpl.VideoFromFile(self.base)])
        error = _assert_vp_error(self, "streaming_unavailable", vp.open_video_adapter, video_list)
        self.assertEqual(error.details.get("video_type"), "VideoFromList")
        self.assertIn("CreateVideo", str(error))


@unittest.skipIf(vcv is None, f"需要 numpy / Pillow（{LOAD_ERROR}）")
class TestPhase23VideoIntegration(unittest.TestCase):
    """阶段 2.3：build_video_side_preview 新链路、诊断字段、资源关闭与旧接口移除。"""

    def setUp(self):
        self._prev_adapter = vp.ADAPTER_REGISTRY.get(FakeVideo, _MISSING)
        vp.register_video_adapter(FakeVideo, FakeVideoAdapter)
        self.node = vcv.AdaptiveTileVideoCompare()

    def tearDown(self):
        if self._prev_adapter is _MISSING:
            vp.ADAPTER_REGISTRY.pop(FakeVideo, None)
        else:
            vp.ADAPTER_REGISTRY[FakeVideo] = self._prev_adapter

    def _payload(self, result):
        return result["ui"][vcv.UI_KEY][0]

    def test_streaming_unavailable_for_unregistered_and_none_registered_type(self):
        class UnregisteredVideo:
            def get_components(self):
                raise AssertionError("must not call get_components")

            def get_frame_count(self):
                return 2

            def get_frame_rate(self):
                return Fraction(12)

            def get_dimensions(self):
                return (8, 8)

        class ExplicitlyUnsupportedVideo(UnregisteredVideo):
            pass

        video = UnregisteredVideo()
        result = self.node.compare(video_a=[video])
        self.assertIs(result["result"][0][0], video)
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "error")
        self.assertEqual(side["code"], "streaming_unavailable")
        self.assertEqual(side["video_type"], "UnregisteredVideo")
        self.assertIn("未注册", side["message"])

        previous = vp.ADAPTER_REGISTRY.get(ExplicitlyUnsupportedVideo, _MISSING)
        try:
            vp.register_video_adapter(ExplicitlyUnsupportedVideo, None)
            unsupported = ExplicitlyUnsupportedVideo()
            result = self.node.compare(video_a=[unsupported], video_b=[FakeVideo(_make_frames(1, 8, 8))])
            self.assertIs(result["result"][0][0], unsupported)
            payload = self._payload(result)
            self.assertEqual(payload["a"]["kind"], "error")
            self.assertEqual(payload["a"]["code"], "streaming_unavailable")
            self.assertEqual(payload["a"]["video_type"], "ExplicitlyUnsupportedVideo")
            self.assertIn("CreateVideo", payload["a"]["message"])
            self.assertIn('codec="none"', payload["a"]["message"])
            self.assertIn("LoadVideo", payload["a"]["message"])
            # 单侧不支持不影响另一侧
            self.assertEqual(payload["b"]["kind"], "image")
            self.assertEqual(payload["b"]["frame_count"], 1)
        finally:
            if previous is _MISSING:
                vp.ADAPTER_REGISTRY.pop(ExplicitlyUnsupportedVideo, None)
            else:
                vp.ADAPTER_REGISTRY[ExplicitlyUnsupportedVideo] = previous

    def test_build_video_side_preview_signature_and_removed_old_api(self):
        import inspect

        signature = inspect.signature(vp.build_video_side_preview)
        self.assertEqual(
            list(signature.parameters),
            ["video", "side", "preview_start", "temp_dir", "progress", "crf", "run_id"],
        )
        self.assertEqual(signature.parameters["crf"].kind, inspect.Parameter.KEYWORD_ONLY)
        self.assertEqual(signature.parameters["run_id"].kind, inspect.Parameter.KEYWORD_ONLY)
        for name in (
            "read_video_metadata",
            "decode_preview_window",
            "_legacy_plan_preview_window",
            "_AlphaCompositedFrames",
            "VIDEO_DECODE_MEMORY_BUDGET_BYTES",
            "_resource_limit_error",
            "_to_numpy",
        ):
            self.assertFalse(hasattr(vp, name), f"旧接口应已删除：{name}")

        video = FakeVideo(_make_frames(2, 8, 8), 12)
        with self.assertRaises(TypeError):
            vp.build_video_side_preview(
                video, "a", 1, temp_dir=TEMP_DIR, memory_budget_bytes=6144
            )
        self.assertEqual(video.events, [])

        # 1080p / 4K 完整窗口只由 300 帧 / 30 秒决定，不再受整窗预算收紧。
        for width, height in ((1920, 1080), (3840, 2160)):
            with self.subTest(size=f"{width}x{height}"):
                metadata = _phase21_metadata(
                    width=width,
                    height=height,
                    decoded_width=width,
                    decoded_height=height,
                    frame_rate=Fraction(24),
                    total_frames=1000,
                    container_format="matroska,webm",
                )
                plan = vp.plan_preview_window(metadata, 1)
                self.assertEqual(plan.expected_frame_count, 300)
                self.assertEqual(plan.frame_limit, 300)
                self.assertTrue(plan.truncated)
                self.assertFalse(plan.end_clamped)

    def test_no_legacy_codes_or_flags_in_sources(self):
        with open(os.path.join(ROOT, "video_preview.py"), encoding="utf-8") as handle:
            vp_source = handle.read()
        with open(os.path.join(ROOT, "video_compare_viewer.py"), encoding="utf-8") as handle:
            viewer_source = handle.read()
        for token in (
            "trim_unavailable",
            "trim_failed",
            "frame_position_uncertain",
            "memory_limited",
            "memory_budget",
            "_legacy_plan_preview_window",
            "VIDEO_DECODE_MEMORY_BUDGET_BYTES",
        ):
            self.assertNotIn(token, vp_source, token)
        for token in (
            "trim_unavailable",
            "trim_failed",
            "frame_position_uncertain",
            "memory_limited",
            "memory_budget",
            "as_trimmed",
        ):
            self.assertNotIn(token, viewer_source, token)

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_vfr_payload_compat_and_total_frames_exact(self):
        # v6：VFR 样本估算 total=49 但实际只有 30 帧（读至 EOF）：truncated 兼容公式为 True，
        # 但 shortfall_reason=end_of_stream 且 total_frames_exact=False，不代表仍有未预览帧。
        video = FakeVideo(_make_frames(30, 8, 8), 12, total_frames=49, total_frames_exact=False)
        result = self.node.compare(video_a=[video])
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "video")
        self.assertEqual(side["frame_count"], 30)
        self.assertEqual(side["expected_frame_count"], 49)
        self.assertEqual(side["decoded_frame_count"], 30)
        self.assertEqual(side["trimmed_tail_frames"], 0)
        self.assertEqual(side["shortfall_frames"], 19)
        self.assertEqual(side["shortfall_reason"], "end_of_stream")
        self.assertFalse(side["total_frames_exact"])
        self.assertTrue(side["truncated"])  # 0 + 30 < 49
        self.assertEqual(side["duration"], round(30 / 12, 6))
        self.assertIs(result["result"][0][0], video)
        self.assertEqual(video.get_components_calls, 0)

    def test_frames_are_streamed_not_materialized(self):
        total = 100
        video = FakeVideo(_make_frames(total, 6, 4), 12)
        temp_dir = tempfile.mkdtemp(prefix="phase23_stream_")
        try:
            produced_events = []
            consumed = {"count": 0}
            observed = {}

            def fake_encode(frames, path, fps, width, height, crf=None, progress=None):
                produced_events.append(
                    sum(1 for e in video.events if e[1] == "produce")
                )
                max_lookahead = 0
                for _ in frames:
                    consumed["count"] += 1
                    produced_now = sum(1 for e in video.events if e[1] == "produce")
                    max_lookahead = max(max_lookahead, produced_now - consumed["count"])
                observed["max_lookahead"] = max_lookahead
                return consumed["count"]

            with unittest.mock.patch.object(mp, "encode_rgb24_sequence", side_effect=fake_encode):
                payload = vp.build_video_side_preview(video, "a", 1, temp_dir=temp_dir)
            self.assertEqual(payload["kind"], "video")
            self.assertEqual(payload["frame_count"], total)
            self.assertEqual(payload["decoded_frame_count"], total)
            self.assertEqual(payload["expected_frame_count"], total)
            self.assertEqual(payload["shortfall_frames"], 0)
            # 调用编码器前只预读首帧与次帧；整个消费过程提前量不超过 2 帧：
            # 不存在 list(iter_frames) / 整窗数组物化。
            self.assertEqual(produced_events, [2])
            self.assertLessEqual(observed["max_lookahead"], 2)
            self.assertEqual(consumed["count"], total)
            self.assertEqual(video.get_components_calls, 0)
            self.assertIn(("A", "iter_close"), video.events)
            self.assertIn(("A", "close"), video.events)
            self.assertEqual(sum(1 for e in video.events if e[1] == "iter"), 1)
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_encoder_failure_after_consuming_all_frames_keeps_decoded_count(self):
        video = FakeVideo(_make_frames(3, 8, 6, [0.0, 0.5, 1.0]), 12)

        def failing_encode(frames, path, fps, width, height, crf=None, progress=None):
            for _ in frames:
                pass
            raise mp.EncodeError("flush boom")

        before = set(os.listdir(TEMP_DIR))
        with unittest.mock.patch.object(mp, "encode_rgb24_sequence", side_effect=failing_encode):
            result = self.node.compare(video_a=[video])
        after = set(os.listdir(TEMP_DIR)) - before
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "image")
        self.assertEqual(side["fallback"]["code"], "encode_failed")
        self.assertEqual(side["frame_count"], 1)
        # 实际读取了全部 3 帧：decoded 不因最终只展示 PNG 而变成 1。
        self.assertEqual(side["decoded_frame_count"], 3)
        self.assertEqual(side["expected_frame_count"], 3)
        self.assertEqual(side["shortfall_frames"], 0)
        self.assertNotIn("shortfall_reason", side)
        self.assertTrue(side["truncated"])  # 0 + 1 < 3（frame_count=1 为 PNG）
        self.assertIs(result["result"][0][0], video)
        self.assertEqual([n for n in after if n.endswith(".png")], [side["filename"]])
        self.assertEqual([n for n in after if n.endswith(".mp4")], [])

    def test_error_payload_with_shortfall_omits_reason_and_keeps_total_exact(self):
        # 编码失败且降级 PNG 也失败：error payload 的 shortfall 来自读取帧数，
        # 不得误写 shortfall_reason；已知 metadata 时仍带 total_frames_exact。
        video = FakeVideo(_make_frames(3, 8, 6, [0.0, 0.5, 1.0]), 12)
        before = set(os.listdir(TEMP_DIR))
        with unittest.mock.patch.object(
            mp, "encode_rgb24_sequence", side_effect=mp.EncodeError("enc boom")
        ), unittest.mock.patch.object(mp, "_save_png", side_effect=OSError("disk full")):
            with self.assertLogs(vp.logger, level="WARNING") as captured:
                result = self.node.compare(video_a=[video])
        after = set(os.listdir(TEMP_DIR)) - before
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "error")
        self.assertEqual(side["code"], "encode_failed")
        self.assertEqual(side["message"], "Video preview unavailable")
        self.assertEqual((side["start"], side["total"]), (0, 3))
        self.assertEqual(side["expected_frame_count"], 3)
        self.assertEqual(side["decoded_frame_count"], 2)
        self.assertEqual(side["frame_count"], 0)
        self.assertEqual(side["shortfall_frames"], 1)
        self.assertNotIn("shortfall_reason", side)
        self.assertNotIn("fallback", side)
        self.assertTrue(side["total_frames_exact"])
        self.assertTrue(side["truncated"])
        self.assertIs(result["result"][0][0], video)
        self.assertEqual(sum(1 for e in video.events if e[1] == "produce"), 2)
        self.assertIn(("A", "iter_close"), video.events)
        self.assertIn(("A", "close"), video.events)
        self.assertEqual(after, set())
        # 日志按实际原因措辞：错误路径不报「解码少帧」。
        log_text = "\n".join(captured.output)
        self.assertIn("ended with error after reading 2/3 frames", log_text)
        self.assertNotIn("decoded fewer frames than planned", log_text)
        self.assertNotIn("fell back to first-frame PNG", log_text)

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_frame_source_error_at_kth_frame_propagates_without_png_or_leaks(self):
        # 第 3 帧解码失败：编码已启动后帧源异常，原样传播、不降级 PNG、无残留。
        video = FakeVideo(_make_frames(4, 8, 6), 12, decode_error_at=2)
        before = set(os.listdir(TEMP_DIR))
        result = self.node.compare(video_a=[video])
        after = set(os.listdir(TEMP_DIR)) - before
        side = self._payload(result)["a"]
        self.assertEqual(side["kind"], "error")
        self.assertEqual(side["code"], "decode_failed")
        self.assertIn("第 3 帧解码失败", side["message"])
        self.assertNotIn("fallback", side)
        self.assertEqual(side["start"], 0)
        self.assertEqual(side["total"], 4)
        self.assertEqual(side["expected_frame_count"], 4)
        self.assertEqual(side["decoded_frame_count"], 2)
        self.assertEqual(side["frame_count"], 0)
        self.assertTrue(side["truncated"])
        self.assertEqual(after, set())
        self.assertIs(result["result"][0][0], video)
        self.assertEqual(video.get_components_calls, 0)
        self.assertIn(("A", "iter_close"), video.events)
        self.assertIn(("A", "close"), video.events)

        # 第 1 帧解码失败：未启动编码器、无 PNG/半成品残留。
        video_first = FakeVideo(_make_frames(3, 8, 6), 12, decode_error_at=0)
        before = set(os.listdir(TEMP_DIR))
        result = self.node.compare(video_a=[video_first])
        after = set(os.listdir(TEMP_DIR)) - before
        side = self._payload(result)["a"]
        self.assertEqual(side["code"], "decode_failed")
        self.assertIn("第 1 帧解码失败", side["message"])
        self.assertEqual(side["decoded_frame_count"], 0)
        self.assertEqual(side["frame_count"], 0)
        self.assertEqual(after, set())
        self.assertIn(("A", "close"), video_first.events)

    @unittest.skipUnless(ENCODER_OK, f"需要 PyAV / libx264：{ENCODER_REASON}")
    def test_a_side_cleanup_before_b_side_begins_both_directions(self):
        events = []
        a = FakeVideo(_make_frames(4, 8, 8), 12, decode_error_at=1, name="A", events=events)
        b = FakeVideo(_make_frames(3, 8, 8), 12, name="B", events=events)
        before = set(os.listdir(TEMP_DIR))
        result = self.node.compare(video_a=[a], video_b=[b])
        side_a, side_b = self._payload(result)["a"], self._payload(result)["b"]
        self.assertEqual(side_a["kind"], "error")
        self.assertEqual(side_a["code"], "decode_failed")
        self.assertEqual(side_b["kind"], "video")
        self.assertEqual(side_b["frame_count"], 3)
        names = [event[0] for event in events]
        last_a = max(index for index, name in enumerate(names) if name == "A")
        first_b = names.index("B")
        self.assertLess(last_a, first_b)
        self.assertEqual(sum(1 for e in events if e == ("A", "iter_close")), 1)
        self.assertEqual(sum(1 for e in events if e == ("A", "close")), 1)
        self.assertEqual(sum(1 for e in events if e == ("B", "close")), 1)
        added = set(os.listdir(TEMP_DIR)) - before
        self.assertEqual([n for n in added if n.endswith(".png")], [])
        self.assertEqual(len([n for n in added if n.endswith(".mp4")]), 1)

        # A 正常、B 在第 2 帧失败：A 先完整清理再启动 B；B 失败后也完成清理、无残留。
        events2 = []
        a2 = FakeVideo(_make_frames(2, 8, 8), 12, name="A", events=events2)
        b2 = FakeVideo(_make_frames(4, 8, 8), 12, decode_error_at=1, name="B", events=events2)
        before = set(os.listdir(TEMP_DIR))
        result2 = self.node.compare(video_a=[a2], video_b=[b2])
        side_a2, side_b2 = self._payload(result2)["a"], self._payload(result2)["b"]
        self.assertEqual(side_a2["kind"], "video")
        self.assertEqual(side_b2["kind"], "error")
        self.assertEqual(side_b2["code"], "decode_failed")
        names2 = [event[0] for event in events2]
        last_a2 = max(index for index, name in enumerate(names2) if name == "A")
        first_b2 = names2.index("B")
        self.assertLess(last_a2, first_b2)
        self.assertEqual(sum(1 for e in events2 if e == ("B", "iter_close")), 1)
        self.assertEqual(sum(1 for e in events2 if e == ("B", "close")), 1)
        added2 = set(os.listdir(TEMP_DIR)) - before
        self.assertEqual(len([n for n in added2 if n.endswith(".mp4")]), 1)
        self.assertEqual([n for n in added2 if n.endswith(".png")], [])

    def test_adapter_closed_on_invalid_preview_start_and_metadata_error(self):
        video = FakeVideo(_make_frames(3, 8, 8), 12)
        with self.assertRaises(vp.VideoPreviewError) as ctx:
            vp.build_video_side_preview(video, "a", 0, temp_dir=TEMP_DIR)
        self.assertEqual(ctx.exception.code, "invalid_preview_start")
        self.assertEqual([e[1] for e in video.events], ["open", "metadata", "close"])

        metadata_video = FakeVideo(_make_frames(3, 8, 8), 12, metadata_error="auto broken")
        with self.assertRaises(vp.VideoPreviewError) as ctx:
            vp.build_video_side_preview(metadata_video, "a", 1, temp_dir=TEMP_DIR)
        self.assertEqual(ctx.exception.code, "metadata_failed")
        self.assertEqual(
            [e[1] for e in metadata_video.events], ["open", "metadata", "close"]
        )

        # 直接调用成功路径：适配器与生成器均关闭一次
        ok_video = FakeVideo(_make_frames(1, 8, 8), 12)
        payload = vp.build_video_side_preview(ok_video, "a", 1, temp_dir=TEMP_DIR)
        self.assertEqual(payload["kind"], "image")
        self.assertEqual(sum(1 for e in ok_video.events if e == ("A", "close")), 1)
        self.assertEqual(sum(1 for e in ok_video.events if e == ("A", "iter_close")), 1)


    def test_composited_frames_releases_previous_frame_before_next(self):
        # REV-9：composited_frames() 在 yield rgb 后、请求下一帧前释放上一帧引用。
        metadata = _phase21_metadata(
            width=8,
            height=6,
            decoded_width=8,
            decoded_height=6,
            total_frames=3,
            total_frames_exact=True,
            frame_rate=Fraction(12),
        )

        class _SourceVideo:
            pass

        class _LifecycleAdapter(vp.VideoFrameAdapter):
            def __init__(self, video):
                self.video = video
                self.previous_alive = []
                self.closed = False

            def metadata(self):
                return metadata

            def iter_frames(self, start_index, count):
                def gen():
                    previous_ref = None
                    for offset in range(int(count)):
                        if previous_ref is not None:
                            gc.collect()
                            self.previous_alive.append(previous_ref() is not None)
                        frame = vp.VideoFrame(
                            image_rgb=np.full((6, 8, 3), offset * 40, dtype=np.uint8),
                            alpha=None,
                            width=8,
                            height=6,
                            source_index=start_index + offset,
                            pts=start_index + offset,
                            time=float(start_index + offset) / 12.0,
                        )
                        previous_ref = weakref.ref(frame)
                        yield frame
                        frame = None

                return gen()

            def close(self):
                self.closed = True

        adapter = _LifecycleAdapter(_SourceVideo())
        consumed = []

        def fake_build_stream(frames, side, fps, **kwargs):
            for rgb in frames:
                consumed.append(rgb.shape)
            return {
                "kind": "video",
                "filename": "fake.mp4",
                "subfolder": "",
                "type": "temp",
                "frame_count": len(consumed),
            }

        with unittest.mock.patch.object(vp, "open_video_adapter", return_value=adapter), \
                unittest.mock.patch.object(
                    vp.media_preview, "build_window_media_stream", side_effect=fake_build_stream
                ):
            payload = vp.build_video_side_preview(_SourceVideo(), "a", 1)
        self.assertEqual(payload["kind"], "video")
        self.assertEqual(consumed, [(6, 8, 3)] * 3)
        self.assertEqual(adapter.previous_alive, [False, False])
        self.assertTrue(adapter.closed)


@unittest.skipUnless(
    _ComfyInputImpl is not None and ENCODER_OK,
    f"需要可导入的 comfy_api.latest.InputImpl（PYTHONPATH 含 ComfyUI 根目录）与 PyAV/libx264：{COMFY_IMPORT_ERROR or ENCODER_REASON}",
)
class TestPhase23RealComfyBackend(unittest.TestCase):
    """阶段 2.3：真实 VideoFromFile / VideoFromList 经节点新链路端到端。"""

    @classmethod
    def setUpClass(cls):
        import av

        cls.tmp = tempfile.mkdtemp(prefix="adaptive_phase23_real_")
        try:
            cls.base = os.path.join(cls.tmp, "base_64x48_12fps_8.mp4")
            _phase21_encode(
                cls.base,
                [_phase21_frame(index, 64, 48) for index in range(8)],
                12,
                options={"crf": "12", "preset": "veryfast", "g": "4"},
            )
            cls.decode = av
        except Exception:
            shutil.rmtree(cls.tmp, ignore_errors=True)
            raise

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_build_video_side_preview_real_file_and_trim(self):
        video = _ComfyInputImpl.VideoFromFile(self.base)
        temp_dir = tempfile.mkdtemp(prefix="phase23_real_preview_")
        try:
            payload = vp.build_video_side_preview(video, "a", 1, temp_dir=temp_dir)
            self.assertEqual(payload["kind"], "video")
            self.assertEqual(payload["frame_count"], 8)
            self.assertEqual(payload["expected_frame_count"], 8)
            self.assertEqual(payload["decoded_frame_count"], 8)
            self.assertEqual(payload["trimmed_tail_frames"], 0)
            self.assertEqual(payload["shortfall_frames"], 0)
            self.assertNotIn("shortfall_reason", payload)
            self.assertTrue(payload["total_frames_exact"])
            self.assertEqual((payload["width"], payload["height"]), (64, 48))
            self.assertEqual((payload["source_width"], payload["source_height"]), (64, 48))
            self.assertFalse(payload["downscaled"])
            self.assertFalse(payload["truncated"])
            self.assertEqual(payload["source_fps"], {"numerator": 12, "denominator": 1})
            with self.decode.open(os.path.join(temp_dir, payload["filename"])) as container:
                frames = list(container.decode(video=0))
            self.assertEqual(len(frames), 8)
            self.assertEqual((frames[0].width, frames[0].height), (64, 48))

            # trim 窗口走真实 VideoFromFile：total 来自时长估算、exact=False
            trimmed = _ComfyInputImpl.VideoFromFile(self.base, start_time=0.25, duration=0.25)
            trimmed_payload = vp.build_video_side_preview(
                trimmed, "b", 1, temp_dir=temp_dir
            )
            self.assertEqual(trimmed_payload["kind"], "video")
            self.assertEqual(trimmed_payload["frame_count"], 3)
            self.assertEqual(trimmed_payload["expected_frame_count"], 3)
            self.assertEqual(trimmed_payload["decoded_frame_count"], 3)
            self.assertEqual(trimmed_payload["total"], 3)
            self.assertEqual(trimmed_payload["shortfall_frames"], 0)
            self.assertFalse(trimmed_payload["total_frames_exact"])

            # 节点端到端：预览 payload + 透传对象身份
            node = vcv.AdaptiveTileVideoCompare()
            video_a = _ComfyInputImpl.VideoFromFile(self.base)
            video_b = _ComfyInputImpl.VideoFromFile(self.base)
            result = node.compare([video_a], [video_b], [1], unique_id=None)
            res_a, res_b = result["result"]
            self.assertIs(res_a[0], video_a)
            self.assertIs(res_b[0], video_b)
            payloads = result["ui"][vcv.UI_KEY][0]
            self.assertEqual(payloads["a"]["kind"], "video")
            self.assertEqual(payloads["a"]["frame_count"], 8)
            self.assertEqual(payloads["b"]["kind"], "video")
            self.assertEqual(payloads["b"]["frame_count"], 8)
            self.assertTrue(payloads["a"]["total_frames_exact"])
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_video_from_list_streaming_unavailable_keeps_passthrough(self):
        node = vcv.AdaptiveTileVideoCompare()
        video_list = _ComfyInputImpl.VideoFromList(
            [_ComfyInputImpl.VideoFromFile(self.base)]
        )
        file_video = _ComfyInputImpl.VideoFromFile(self.base)
        result = node.compare([video_list], [file_video], [1], unique_id=None)
        res_a, res_b = result["result"]
        self.assertIs(res_a[0], video_list)
        self.assertIs(res_b[0], file_video)
        payload = result["ui"][vcv.UI_KEY][0]
        self.assertEqual(payload["a"]["kind"], "error")
        self.assertEqual(payload["a"]["code"], "streaming_unavailable")
        self.assertEqual(payload["a"]["video_type"], "VideoFromList")
        self.assertIn("CreateVideo", payload["a"]["message"])
        self.assertEqual(payload["b"]["kind"], "video")
        self.assertEqual(payload["b"]["frame_count"], 8)


@unittest.skipIf(vcv is None or np is None, f"需要 numpy / Pillow（{LOAD_ERROR}）")
class TestVideoSharedRunIdContract(unittest.TestCase):
    """2.9.2：VIDEO 共享执行级 run_id 的文件命名、校验与透传契约。"""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="atc_video_runid_")
        self.run_id = "abcdef012345"

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _frame(self):
        return np.full((4, 6, 3), 128, dtype=np.uint8)

    def _call(self, frames, side="a", run_id=None, temp_dir=None, total=None):
        total = len(frames) if total is None else total
        return mp.build_window_media_stream(
            iter(frames),
            side,
            12,
            total=total,
            total_frames_exact=True,
            start=0,
            width=6,
            height=4,
            expected_frame_count=total,
            temp_dir=self.temp_dir if temp_dir is None else temp_dir,
            run_id=run_id,
        )

    def test_single_frame_png_uses_shared_run_id(self):
        payload = self._call([self._frame()], side="a", run_id=self.run_id)
        self.assertEqual(payload["kind"], "image")
        self.assertEqual(payload["filename"], f"adaptive_compare_a_{self.run_id}.png")
        self.assertTrue(os.path.isfile(os.path.join(self.temp_dir, payload["filename"])))

    def test_fallback_png_uses_shared_run_id(self):
        with unittest.mock.patch.object(
            mp, "encode_rgb24_sequence",
            side_effect=mp.EncoderUnavailable("no encoder"),
        ):
            payload = self._call(
                [self._frame(), self._frame()], side="b", run_id=self.run_id
            )
        self.assertEqual(payload["kind"], "image")
        self.assertEqual(payload["fallback"]["code"], "encoder_missing")
        self.assertEqual(
            payload["filename"], f"adaptive_compare_b_01_{self.run_id}.png"
        )

    def test_invalid_run_id_or_side_rejected_before_consuming_frames(self):
        consumed = []

        def frames():
            consumed.append(True)
            yield self._frame()

        with self.assertRaisesRegex(ValueError, "run_id"):
            self._call(frames(), run_id="NOTHEX", total=1)
        with self.assertRaisesRegex(ValueError, "side"):
            self._call(frames(), side="c", run_id=self.run_id, total=1)
        self.assertEqual(consumed, [])

    def test_omitted_run_id_is_random_12hex(self):
        payload = self._call([self._frame()])
        matched = re.fullmatch(r"adaptive_compare_a_([0-9a-f]{12})\.png", payload["filename"])
        self.assertIsNotNone(matched, payload["filename"])

    def test_video_side_preview_forwards_run_id(self):
        video = FakeVideo(_make_frames(2, 8, 8), 12)
        previous = vp.ADAPTER_REGISTRY.get(FakeVideo, _MISSING)
        vp.register_video_adapter(FakeVideo, FakeVideoAdapter)
        try:
            with unittest.mock.patch.object(
                mp, "build_window_media_stream",
                side_effect=RuntimeError("stop-after-capture"),
            ) as stream_mock:
                with self.assertRaises(RuntimeError):
                    vp.build_video_side_preview(
                        video, "a", 1, temp_dir=self.temp_dir, run_id=self.run_id
                    )
            self.assertEqual(stream_mock.call_args.kwargs["run_id"], self.run_id)
        finally:
            if previous is _MISSING:
                vp.ADAPTER_REGISTRY.pop(FakeVideo, None)
            else:
                vp.ADAPTER_REGISTRY[FakeVideo] = previous


if __name__ == "__main__":
    unittest.main(verbosity=2)
