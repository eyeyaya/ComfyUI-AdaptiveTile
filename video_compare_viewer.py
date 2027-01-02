"""专用 VIDEO 对比查看节点（Adaptive Tile 附带工具节点）。

与图像对比节点 ``AdaptiveTileCompare`` 完全独立：
  - 输入 ``video_a`` / ``video_b`` 仅接受 ``VIDEO``（每侧单个 VIDEO 对象）；
  - 输出同名槽位原样透传原始 VIDEO 对象（不重新封装、不复制）；未连接侧返回
    ``[None]``；预览解码 / 编码失败不影响透传输出；
  - 预览按每侧源视频帧率流式生成，``preview_start`` 为每侧源视频帧序号（从 1 开始，
    越界夹到最后一帧）；联动播放按预览窗口相对时间同步，不承诺源视频绝对时间对齐；
  - 预览走有效视频 Adapter：``VideoFromFile`` 直接读取有界流、``VideoFromComponents``
    直接按帧切片（``VideoFromList`` 与其他未注册类型返回 ``streaming_unavailable``）；
    保留源有效分辨率（旋转 + 裁剪后），逐帧解码 / Alpha 黑底合成 / uint8 持续编码，
    不物化整窗帧缓存、不再有 768 MiB 整窗预算；
  - 预览 payload 使用 v3 信封（仅版本号同步为 3，无 ``run_id``；单侧结构保持
    2.7.1 / v2 字段不变），``UI_KEY = "adaptive_video_compare"``，在单侧
    结构上增加 ``source_fps`` 有理数、``total_frames_exact``、实际解码帧数等 VIDEO
    诊断字段；``truncated`` 保留 2.6.0 兼容语义（基于 metadata 估算 ``total``）。
  - 2.9.2 起每次执行生成一个内部 ``run_id``（12 位十六进制）同时传给 A/B 两侧作为
    临时 MP4 / 降级 PNG 文件名的一部分，使两侧文件归入同一清理组，并由进程内
    active 保护与清理 ``keep_run_id`` 同时保护；**payload v3 仍不含 run_id 字段**。
"""

from __future__ import annotations

import logging
import uuid

import folder_paths

try:
    from . import media_preview, video_preview
    from .compare_viewer import _build_progress_reporter
    from .node_utils import unwrap_single_input as _unwrap_single_input
except ImportError:  # 兼容测试中以顶层模块方式加载本文件
    import media_preview
    import video_preview
    from compare_viewer import _build_progress_reporter
    from node_utils import unwrap_single_input as _unwrap_single_input

logger = logging.getLogger(__name__)

UI_KEY = "adaptive_video_compare"
DEFAULT_PREVIEW_START = media_preview.MIN_PREVIEW_START

PREVIEW_START_TOOLTIP = (
    "预览起始帧（从 1 开始，默认 1）。A/B 两侧分别按各自源视频帧序号定位，"
    "联动播放按预览窗口相对时间同步，不保证源视频绝对时间对齐；"
    "超出末尾时停在最后一帧；仅影响预览，不改变透传输出，修改后需重新运行工作流"
)


def _passthrough_video_output(raw_input, video_obj):
    """按 OUTPUT_IS_LIST 语义返回透传输出容器，保持 VIDEO 对象身份不变。

    - 未连接（None / []）-> ``[None]``；
    - ``[video]`` -> 浅拷贝为新的 list，元素仍是同一个 VIDEO 对象；
    - 直接 Python 调用传入的裸 VIDEO -> ``[video]``。
    """
    if video_obj is None:
        return [None]
    if isinstance(raw_input, (list, tuple)):
        return list(raw_input)
    return [video_obj]


def _preview_error_payload(exc):
    payload = {"kind": "error", "code": exc.code, "message": str(exc)}
    for key, value in exc.details.items():
        payload.setdefault(key, value)
    return payload


def _build_side(video_obj, side, preview_start, temp_dir, reporter, run_id=None):
    """生成单侧预览 payload；空输入返回 empty，预览失败返回 error（不影响透传）。"""
    if video_obj is None:
        return {"kind": "empty"}
    progress = (
        (lambda done, total: reporter(side, done, total))
        if reporter is not None
        else None
    )
    try:
        return video_preview.build_video_side_preview(
            video_obj,
            side,
            preview_start,
            temp_dir=temp_dir,
            progress=progress,
            run_id=run_id,
        )
    except video_preview.VideoPreviewError as exc:
        logger.warning(
            "AdaptiveTile VIDEO %s side preview failed (%s): %s",
            side.upper(), exc.code, exc,
        )
        return _preview_error_payload(exc)
    except Exception as exc:  # 预览异常绝不能影响 VIDEO 透传输出
        logger.warning(
            "AdaptiveTile VIDEO %s side preview failed unexpectedly: %s",
            side.upper(), exc, exc_info=True,
        )
        return {
            "kind": "error",
            "code": "preview_failed",
            "message": str(exc),
        }


class AdaptiveTileVideoCompare:
    """节点内 VIDEO 对比查看器；输出原样透传两侧 VIDEO（每侧单个对象）。"""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {},
            "optional": {
                "video_a": ("VIDEO", {
                    "tooltip": "A 侧视频，可选；每侧只支持单个 VIDEO 对象，节点内角标显示为 A",
                }),
                "video_b": ("VIDEO", {
                    "tooltip": "B 侧视频，可选；每侧只支持单个 VIDEO 对象，节点内角标显示为 B",
                }),
                "preview_start": ("INT", {
                    "default": DEFAULT_PREVIEW_START,
                    "min": media_preview.MIN_PREVIEW_START,
                    "max": media_preview.MAX_PREVIEW_START,
                    "step": 1,
                    "tooltip": PREVIEW_START_TOOLTIP,
                }),
            },
            # 仅用于读取节点 ID 以在界面进度区显示编码进度，不进入 API prompt。
            "hidden": {"unique_id": "UNIQUE_ID"},
        }

    RETURN_TYPES = ("VIDEO", "VIDEO")
    RETURN_NAMES = ("video_a", "video_b")
    FUNCTION = "compare"
    OUTPUT_NODE = True
    INPUT_IS_LIST = True
    OUTPUT_IS_LIST = (True, True)
    CATEGORY = "Adaptive Tile"
    DESCRIPTION = (
        "在节点内对比两段原生 VIDEO（滑动 / 左右 / 上下），预览按每侧源视频帧率流式解码并保留"
        "源有效分辨率（旋转 / 裁剪后，不缩放）；preview_start 按各自源视频帧序号定位；支持 "
        "Load Video（VideoFromFile）与 CreateVideo 默认 codec=\"none\" 的 VideoFromComponents，"
        "VideoFromList 需改用默认 codec 或落盘后 Load Video；输出槽原样透传 A / B 两侧 VIDEO "
        "对象（API 名 video_a 与 video_b），支持带音频视频完整透传。"
    )
    SEARCH_ALIASES = [
        "video compare", "compare video", "video comparer", "side by side video",
        "视频对比", "对比视频", "视频比较",
    ]

    def compare(self, video_a=None, video_b=None, preview_start=None, unique_id=None):
        start_value = media_preview.validate_preview_start(
            _unwrap_single_input(
                preview_start, "preview_start", default=DEFAULT_PREVIEW_START
            )
        )
        # 容器 / 类型校验先于预览生成：多 VIDEO、[None]、图像等输入明确报错。
        video_a_obj = video_preview.unwrap_single_video(video_a, "video_a")
        video_b_obj = video_preview.unwrap_single_video(video_b, "video_b")

        temp_dir = folder_paths.get_temp_directory()
        reporter = _build_progress_reporter(unique_id, media="video")
        # 执行级 run_id：A/B 两侧共用同一组临时文件名（MP4 与降级 PNG）。
        run_id = uuid.uuid4().hex[:12]
        with media_preview.protect_sequence_run(run_id):
            payload = {
                "version": media_preview.MEDIA_PAYLOAD_VERSION,
                "a": _build_side(
                    video_a_obj, "a", start_value, temp_dir, reporter, run_id=run_id
                ),
                "b": _build_side(
                    video_b_obj, "b", start_value, temp_dir, reporter, run_id=run_id
                ),
            }
            # 纯 VIDEO 工作流也顺带清理过期的 adaptive_compare_* 预览（含本节点生成的 MP4）；
            # 清理不删除 active run；recent 登记在 active 释放前完成。
            media_preview.cleanup_expired_sequences(temp_dir, keep_run_id=run_id)
            try:
                media_preview.enforce_sequence_capacity(temp_dir, keep_run_id=run_id)
            except Exception as exc:
                logger.warning("AdaptiveTile video compare sequence capacity cleanup failed: %s", exc)
            try:
                media_preview.note_issued_sequence_group(run_id)
            except Exception as exc:
                logger.warning("AdaptiveTile video compare note issued sequence failed: %s", exc)
        return {
            "ui": {UI_KEY: [payload]},
            "result": (
                _passthrough_video_output(video_a, video_a_obj),
                _passthrough_video_output(video_b, video_b_obj),
            ),
        }
