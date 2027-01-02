"""媒体预览生成：IMAGE 原始分辨率 PNG 帧序列与 VIDEO H.264 流式预览。

本模块与 ComfyUI 输入解析解耦：调用方负责把原始输入规范化为帧容器列表
（每个元素是 3D 单帧 ``[H, W, C]`` 或 4D 批次 ``[B, H, W, C]`` 的张量 /
ndarray），本模块只负责：

- IMAGE 对比（2.8.0）：按预览起点偏移（``start``）取预览窗口（``MAX_PREVIEW_FRAMES``
  / ``MAX_PREVIEW_SECONDS`` 截断），窗口内逐帧经 ``frame_to_uint8()`` 转为 uint8
  后以 PNG 无损写出——**原始分辨率**，不缩放、不重采样、不裁剪、不补画布、
  不黑底合成；通道规则 1/2/3/4 → L / LA / RGB / RGBA，通道数为 0 或 >4 抛
  ``PreviewFrameError`` 并映射单侧 ``preview_frame_invalid``（不截断）；
  临时文件按执行独立文件组 ``adaptive_compare_<run_id>_<side>_<frame:04d>.png``
  命名，失败只回滚本组本侧，另提供 best-effort TTL 过期清理
  （``cleanup_expired_sequences``）。
- VIDEO 对比（保持 2.7.1）：持续编码严格 ``(H, W, 3)`` uint8 RGB 帧流为
  H.264 / yuv420p / faststart MP4（``encode_rgb24_sequence`` /
  ``build_window_media_stream``）；奇数边长仅在编码侧 1px 边缘补齐到偶数；
  编码器缺失或编码失败时降级为首帧 PNG（``kind=image`` + ``fallback``）；
  帧源异常原样传播。

编码过程逐帧进行：帧容器按需切片 -> uint8 -> PyAV，不预先物化完整
的 numpy 帧序列，避免大分辨率序列造成额外内存峰值。
"""

from __future__ import annotations

import itertools
import logging
import math
import os
import re
import stat
import threading
import time
import uuid
from collections import OrderedDict
from contextlib import contextmanager
from fractions import Fraction

import numpy as np
from PIL import Image

logger = logging.getLogger(__name__)

MEDIA_PAYLOAD_VERSION = 3
MAX_PREVIEW_FRAMES = 300
MAX_PREVIEW_SECONDS = 30
DEFAULT_FPS = 24
MIN_FPS = 1
MAX_FPS = 60
MIN_PREVIEW_START = 1
MAX_PREVIEW_START = 1000000
DEFAULT_CRF = 15
VIDEO_PRESET = "veryfast"
TEMP_PREFIX = "adaptive_compare"
CODEC_NAME = "libx264"
UNSUPPORTED_FRAME_ERROR = "IMAGE 输入必须是 [B, H, W, C] 或 [H, W, C]。"
# IMAGE PNG 帧序列临时参数（临时值，阶段 4 实测后复核）。
SEQUENCE_TTL_SECONDS = 86400
SEQUENCE_CLEANUP_INTERVAL_SECONDS = 3600
SUPPORTED_CHANNELS = (1, 2, 3, 4)

# 2.9.0 PNG 序列容量治理与写出压缩级别（compress_level=4 经阶段 3 四档基准后维持）。
SEQUENCE_PNG_COMPRESS_LEVEL = 4
SEQUENCE_MAX_TOTAL_BYTES = 2 * 1024 ** 3  # 2 GiB；0 = 关闭字节上限
SEQUENCE_MAX_RUN_GROUPS = 16  # 保留最近 16 组 run_id；0 = 关闭组数上限
SEQUENCE_CAPACITY_MIN_GROUP_AGE_SECONDS = 60  # 整组最新 mtime 距今不足该值视为可能在用
# 2.9.2 进程内保护：最近已发出预览组仅容量治理跳过（最多 4 组 / 600 秒窗口），
# TTL 清理完全不看 recent 身份。
SEQUENCE_PROTECT_RECENT_GROUPS = 4
SEQUENCE_RECENT_PROTECT_SECONDS = 600
SEQUENCE_CAPACITY_INTERVAL_SECONDS = 60  # 容量扫描独立节流窗口
SEQUENCE_MAX_BYTES_ENV = "ADAPTIVE_TILE_SEQUENCE_MAX_BYTES"
SEQUENCE_MAX_GROUPS_ENV = "ADAPTIVE_TILE_SEQUENCE_MAX_GROUPS"

# 文件名安全模式（完整锚定匹配）：新 PNG 序列 / VIDEO 当前 MP4 / 历史遗留 PNG。
_RUN_ID_PATTERN = re.compile(r"^[0-9a-f]{12}$")
_SEQUENCE_FILENAME_PATTERN = re.compile(
    r"^adaptive_compare_[0-9a-f]{12}_[ab]_[0-9]{4,}\.png$"
)
# 当前 AdaptiveTileVideoCompare 的 build_window_media_stream() 仍生成同名 MP4，
# 清理时一并覆盖；保留旧名别名以免破坏外部引用。
_VIDEO_MP4_FILENAME_PATTERN = re.compile(r"^adaptive_compare_[ab]_[0-9a-f]{12}\.mp4$")
_LEGACY_MP4_FILENAME_PATTERN = _VIDEO_MP4_FILENAME_PATTERN
_LEGACY_PNG_FILENAME_PATTERN = re.compile(
    r"^adaptive_compare_[ab](_[0-9]{2,})?_[0-9a-f]{12}\.png$"
)
# 容量治理分组：捕获 12 位十六进制 run_id（参数化 PNG 序列 / VIDEO MP4 / 遗留 PNG）。
_SEQUENCE_RUN_ID_PATTERN = re.compile(
    r"^adaptive_compare_([0-9a-f]{12})_[ab]_[0-9]{4,}\.png$"
)
_VIDEO_MP4_RUN_ID_PATTERN = re.compile(
    r"^adaptive_compare_[ab]_([0-9a-f]{12})\.mp4$"
)
_LEGACY_PNG_RUN_ID_PATTERN = re.compile(
    r"^adaptive_compare_[ab](?:_[0-9]{2,})?_([0-9a-f]{12})\.png$"
)

_ENCODER_STATUS = None
_SEQUENCE_CLEANUP_LAST_BY_DIR = {}
_SEQUENCE_CAPACITY_LAST_BY_DIR = {}
_SEQUENCE_CAPACITY_ENV_WARNED = set()
# 2.9.2 进程级保护登记：active 计数表 + 最近已发出组（run_id -> 发出时间 epoch 秒）。
_SEQUENCE_PROTECT_LOCK = threading.Lock()
_ACTIVE_SEQUENCE_RUNS = {}
_RECENT_SEQUENCE_GROUPS = OrderedDict()


class EncoderUnavailable(RuntimeError):
    """运行环境缺少视频编码依赖（PyAV 或 libx264 编码器）。"""


class EncodeError(RuntimeError):
    """视频编码过程中的错误。"""


class PreviewFrameError(Exception):
    """帧级预览错误（B 类）：容器合法但某一帧无法转换为预览像素。

    统计阶段（``count_frames``）、迭代阶段（``iter_preview_frames``）与像素
    转换阶段（``frame_to_uint8``）遇到帧秩非法、通道数为 0 或 >4、非数值等
    情况时抛出，由 :func:`build_image_sequence` 在单侧错误边界内映射为
    ``preview_frame_invalid``。它不是节点级输入容器契约错误（A 类，保持
    ``ValueError``，由 ``compare_viewer`` 在生成预览前校验）。
    """


def validate_fps(fps):
    """校验 fps 为 1–60 的整数；None 返回默认值 24。"""
    if fps is None:
        return DEFAULT_FPS
    if isinstance(fps, bool):
        raise ValueError(f"fps 必须是 {MIN_FPS}-{MAX_FPS} 之间的整数，收到 {fps!r}。")
    try:
        numeric = float(fps)
    except (TypeError, ValueError):
        raise ValueError(
            f"fps 必须是 {MIN_FPS}-{MAX_FPS} 之间的整数，收到 {fps!r}。"
        ) from None
    if not np.isfinite(numeric) or not numeric.is_integer():
        raise ValueError(f"fps 必须是 {MIN_FPS}-{MAX_FPS} 之间的整数，收到 {fps!r}。")
    value = int(numeric)
    if not (MIN_FPS <= value <= MAX_FPS):
        raise ValueError(f"fps 必须在 {MIN_FPS}-{MAX_FPS} 之间，收到 {fps!r}。")
    return value


def coerce_positive_fps(value):
    """把源视频帧率规范化为正的精确 Fraction（保留 24000/1001 这类有理数）。

    与 :func:`validate_fps` 不同，本函数面向 VIDEO 源帧率：允许整数、浮点、
    Fraction / 其他有理数，不限制 1–60 的整数区间。非法值抛 ``ValueError``。
    """
    if isinstance(value, bool):
        raise ValueError(f"fps 必须为正数，收到 {value!r}。")
    if isinstance(value, Fraction):
        rate = value
    elif isinstance(value, int):
        rate = Fraction(value, 1)
    elif isinstance(value, str):
        try:
            rate = Fraction(value)
        except (ValueError, ZeroDivisionError):
            raise ValueError(f"fps 必须为正数，收到 {value!r}。") from None
    elif hasattr(value, "numerator") and hasattr(value, "denominator"):
        try:
            rate = Fraction(int(value.numerator), int(value.denominator))
        except (TypeError, ValueError, ZeroDivisionError):
            raise ValueError(f"fps 必须为正数，收到 {value!r}。") from None
    else:
        try:
            numeric = float(value)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"fps 必须为正数，收到 {value!r}。") from None
        if not math.isfinite(numeric):
            raise ValueError(f"fps 必须为正数，收到 {value!r}。")
        rate = Fraction(numeric).limit_denominator(1_000_000)
    if rate <= 0:
        raise ValueError(f"fps 必须为正数，收到 {value!r}。")
    return rate


def validate_preview_start(value):
    """校验预览起始帧（1 到 MAX_PREVIEW_START 的正整数）；None 返回默认值 1。"""
    if value is None:
        return MIN_PREVIEW_START
    if isinstance(value, bool):
        raise ValueError(
            f"preview_start 必须是 >= {MIN_PREVIEW_START} 的整数，收到 {value!r}。"
        )
    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(
            f"preview_start 必须是 >= {MIN_PREVIEW_START} 的整数，收到 {value!r}。"
        ) from None
    if not np.isfinite(numeric) or not numeric.is_integer():
        raise ValueError(
            f"preview_start 必须是 >= {MIN_PREVIEW_START} 的整数，收到 {value!r}。"
        )
    result = int(numeric)
    if not (MIN_PREVIEW_START <= result <= MAX_PREVIEW_START):
        raise ValueError(
            f"preview_start 必须在 {MIN_PREVIEW_START}–{MAX_PREVIEW_START} 之间，收到 {value!r}。"
        )
    return result


def _coerce_start_offset(start):
    """把 ``build_image_sequence`` 的 0 起偏移参数规范化为非负整数。"""
    if start is None:
        return 0
    if isinstance(start, bool):
        raise ValueError(f"start 必须是非负整数偏移，收到 {start!r}。")
    try:
        numeric = float(start)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"start 必须是非负整数偏移，收到 {start!r}。") from None
    if not np.isfinite(numeric) or not numeric.is_integer():
        raise ValueError(f"start 必须是非负整数偏移，收到 {start!r}。")
    offset = int(numeric)
    if offset < 0:
        raise ValueError(f"start 必须 >= 0，收到 {start!r}。")
    return offset


def frame_to_uint8(frame):
    """把单帧 IMAGE 张量 / 数组转换成 uint8 数组，并清理 NaN / inf。

    像素口径（2.8.0 冻结，见规格 §3.1）：NaN→0、+inf→1、-inf→0、clip 到
    [0,1]、×255、uint8 取整。通道规则（**先校验通道数，再做任何转换 / 映射 /
    截断**）：1 通道 → 灰度 ``[H, W]``；2 通道 → 灰度 + Alpha ``[H, W, 2]``
    （Pillow 存为 ``LA``）；3 通道 → RGB ``[H, W, 3]``；4 通道 → RGBA
    ``[H, W, 4]``；通道数为 0 或 >4 抛 :class:`PreviewFrameError`，不静默
    截取前 4 通道。
    """
    try:
        if hasattr(frame, "detach"):
            frame = frame.detach().cpu().float().numpy()
        array = np.asarray(frame)
    except PreviewFrameError:
        raise
    except Exception as exc:
        raise PreviewFrameError(f"无法读取帧数据：{type(exc).__name__}: {exc}") from exc
    if array.ndim != 3:
        raise PreviewFrameError("IMAGE 的每一帧必须是 [H, W, C] 三维数组。")
    channels = int(array.shape[-1])
    if channels not in SUPPORTED_CHANNELS:
        raise PreviewFrameError(
            f"IMAGE 帧通道数必须为 1/2/3/4，收到 {channels}（不支持通道布局，不做截断）。"
        )
    if array.dtype.kind not in ("b", "i", "u", "f"):
        raise PreviewFrameError(f"IMAGE 帧不是数值数组（dtype={array.dtype}）。")
    try:
        array = np.nan_to_num(
            array.astype(np.float32, copy=False),
            nan=0.0,
            posinf=1.0,
            neginf=0.0,
        )
    except (TypeError, ValueError) as exc:
        raise PreviewFrameError(f"IMAGE 帧无法转换为数值像素：{exc}") from exc
    array = np.clip(array * 255.0, 0, 255).astype(np.uint8)
    if channels == 1:
        return array[..., 0]
    return array


def _inspect_container(image):
    """返回 (容器, 帧数, ndim, 帧宽, 帧高)，并完成帧级校验（只读取 shape）。

    帧秩非 3/4、通道数为 0 或 >4、shape 无法解析等帧级非法抛
    :class:`PreviewFrameError`（B 类，不做截断），不抛裸 ``ValueError``。
    """
    shape = getattr(image, "shape", None)
    if shape is None:
        try:
            image = np.asarray(image)
            shape = image.shape
        except Exception as exc:
            raise PreviewFrameError(f"无法读取帧容器：{exc}") from exc
    try:
        ndim = len(shape)
    except TypeError as exc:
        raise PreviewFrameError(f"无法读取帧容器 shape：{shape!r}") from exc
    try:
        if ndim == 3:
            count = 1
            height, width = int(shape[0]), int(shape[1])
            channels = int(shape[2])
        elif ndim == 4:
            count = int(shape[0])
            height, width = int(shape[1]), int(shape[2])
            channels = int(shape[3])
        else:
            raise PreviewFrameError(UNSUPPORTED_FRAME_ERROR)
    except PreviewFrameError:
        raise
    except (TypeError, ValueError) as exc:
        raise PreviewFrameError(f"无法解析帧 shape：{shape!r}") from exc
    if height <= 0 or width <= 0:
        raise PreviewFrameError(
            f"IMAGE 帧尺寸必须为正：{height}x{width}（不做补画布或截断）。"
        )
    if channels not in SUPPORTED_CHANNELS:
        raise PreviewFrameError(
            f"IMAGE 帧通道数必须为 1/2/3/4，收到 {channels}（不支持通道布局，不做截断）。"
        )
    if count < 0:
        count = 0
    return image, count, ndim, width, height


def count_frames(tensors):
    """统计所有帧容器的总帧数（只读取 shape，不做像素转换）。

    帧级非法（秩非 3/4、通道数为 0 或 >4 等）抛 :class:`PreviewFrameError`。
    """
    total = 0
    for image in tensors:
        _, count, _, _, _ = _inspect_container(image)
        if count > 0:
            total += count
    return total


def iter_preview_frames(tensors, limit, start=0):
    """按顺序生成从 ``start``（0 起偏移）开始、至多 ``limit`` 个单帧对象。"""
    skip = max(0, int(start))
    produced = 0
    for image in tensors:
        data, count, ndim, _, _ = _inspect_container(image)
        if count <= 0:
            continue
        if skip >= count:
            skip -= count
            continue
        offset = skip
        skip = 0
        for index in range(offset, count):
            if produced >= limit:
                return
            yield data if ndim == 3 else data[index]
            produced += 1


def probe_encoder():
    """检测 PyAV 与 libx264 是否可用，返回 ``(ok, reason)``（结果缓存）。"""
    global _ENCODER_STATUS
    if _ENCODER_STATUS is not None:
        return _ENCODER_STATUS
    try:
        import av
    except Exception as exc:  # pragma: no cover - 取决于运行环境
        _ENCODER_STATUS = (False, f"PyAV is not available: {exc}")
        return _ENCODER_STATUS
    try:
        av.codec.Codec(CODEC_NAME, "w")
    except Exception as exc:
        _ENCODER_STATUS = (False, f"{CODEC_NAME} encoder is not available: {exc}")
        return _ENCODER_STATUS
    _ENCODER_STATUS = (True, None)
    return _ENCODER_STATUS


def _reset_encoder_cache():
    """清除编码器检测缓存（主要供测试使用）。"""
    global _ENCODER_STATUS
    _ENCODER_STATUS = None


def _remove_quietly(path):
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except Exception as exc:
        logger.warning("AdaptiveTile failed to remove file %s: %s", path, exc)


def _validate_rgb24_frame(frame, width, height):
    """校验 ``encode_rgb24_sequence`` 的单帧契约：严格 ``(height, width, 3)`` uint8。

    不做任何 dtype 转换、缩放、裁剪或画布补齐；不符即抛 ``EncodeError``。
    """
    shape = getattr(frame, "shape", None)
    dtype = getattr(frame, "dtype", None)
    try:
        is_uint8 = dtype is not None and np.dtype(dtype) == np.dtype(np.uint8)
    except TypeError:
        is_uint8 = False
    if not is_uint8:
        raise EncodeError(f"帧 dtype 必须为 uint8，收到 {dtype!r}。")
    try:
        actual = tuple(int(dim) for dim in shape)
    except Exception:
        raise EncodeError("帧必须是 [H, W, 3] 的 uint8 numpy 数组。") from None
    expected = (height, width, 3)
    if actual != expected:
        raise EncodeError(
            f"帧 shape 必须严格为 {expected}（[H, W, 3]），收到 {actual}。"
        )


def _cleanup_encode_failure(container, output_path, iterator=None):
    """清理失败的编码容器、半成品文件与帧迭代器；异常只记 warning，不向外抛出。"""
    if container is not None:
        try:
            container.close()
        except Exception as exc:
            logger.warning("AdaptiveTile encode cleanup failed (container.close): %s", exc)
    try:
        if output_path and os.path.exists(output_path):
            os.remove(output_path)
    except Exception as exc:
        logger.warning("AdaptiveTile encode cleanup failed (remove output): %s", exc)
    if iterator is not None:
        close = getattr(iterator, "close", None)
        if callable(close):
            try:
                close()
            except Exception as exc:
                logger.warning("AdaptiveTile encode cleanup failed (iterator.close): %s", exc)


def encode_rgb24_sequence(
    frames,
    output_path,
    fps,
    width,
    height,
    crf=DEFAULT_CRF,
    preset=VIDEO_PRESET,
    progress=None,
):
    """把 uint8 RGB 帧序列持续写入同一个 H.264 编码器（VIDEO 流式编码入口，2.7.0 起）。

    契约：
      - 每帧必须严格为 ``(height, width, 3)`` 的 ``np.uint8`` 数组；不做 dtype
        转换、不乘 255、不缩放、不做隐式画布适配，不符即抛 ``EncodeError``；
      - 单编码器实例贯穿整个窗口：逐帧 ``from_ndarray(rgb24)`` → ``stream.encode``
        → ``container.mux``，结束后先 flush 再关闭容器；
      - 奇数边长仅在编码侧用 1px ``edge`` 补齐到偶数（yuv420p 要求），可见尺寸
        仍由调用方保留；
      - **帧源异常原样传播**：从 ``frames`` 取下一帧时抛出的任何异常都不包装、
        不修改类型/消息/异常链，仍先关闭容器、删除半成品后原样重抛；
      - 仅编码侧异常（编码器探测/初始化、帧格式转换、encode、mux、flush、close）
        包装为 ``EncodeError``（``EncoderUnavailable`` 原样抛出），保留 ``__cause__``；
      - 清理异常（flush/close/删除半成品）不得覆盖已有原始异常，只记 warning 日志。
    """
    ok, reason = probe_encoder()
    if not ok:
        raise EncoderUnavailable(reason or "video encoder is unavailable")
    fps_rate = coerce_positive_fps(fps)
    try:
        width = int(width)
        height = int(height)
    except (TypeError, ValueError):
        raise EncodeError(f"画布尺寸必须为正数，收到 {width!r}x{height!r}。") from None
    if isinstance(width, bool) or isinstance(height, bool) or width <= 0 or height <= 0:
        raise EncodeError(f"画布尺寸必须为正数，收到 {width}x{height}。")
    encoded_width = width + (width & 1)
    encoded_height = height + (height & 1)

    import av

    container = None
    iterator = None
    written = 0
    try:
        try:
            container = av.open(output_path, mode="w", options={"movflags": "+faststart"})
            stream = container.add_stream(CODEC_NAME, rate=fps_rate)
            stream.width = encoded_width
            stream.height = encoded_height
            stream.pix_fmt = "yuv420p"
            stream.codec_context.options = {
                "crf": str(crf),
                "preset": str(preset),
            }
        except EncoderUnavailable:
            raise
        except Exception as exc:
            raise EncodeError(f"编码器初始化失败：{exc}") from exc

        iterator = iter(frames)
        while True:
            # 拉取下一帧：帧源异常不包装、不替换，交由外层清理后原样重抛。
            try:
                frame = next(iterator)
            except StopIteration:
                break

            try:
                _validate_rgb24_frame(frame, width, height)
                if encoded_width != width or encoded_height != height:
                    canvas = np.pad(
                        frame,
                        (
                            (0, encoded_height - height),
                            (0, encoded_width - width),
                            (0, 0),
                        ),
                        mode="edge",
                    )
                else:
                    canvas = np.ascontiguousarray(frame)
                video_frame = av.VideoFrame.from_ndarray(canvas, format="rgb24")
                for packet in stream.encode(video_frame):
                    container.mux(packet)
            except Exception as exc:
                if isinstance(exc, EncodeError):
                    raise
                raise EncodeError(f"视频编码失败：{exc}") from exc
            finally:
                # 逐帧释放引用，避免循环变量保留上一帧的像素缓冲。
                canvas = None
                video_frame = None
                frame = None

            written += 1
            if progress is not None:
                try:
                    progress(written)
                except Exception:
                    # 进度回调只用于界面提示，不应影响编码结果。
                    pass

        if written <= 0:
            raise EncodeError("没有可编码的视频帧。")
        try:
            for packet in stream.encode():
                container.mux(packet)
        except Exception as exc:
            raise EncodeError(f"视频编码刷新失败：{exc}") from exc
        # 先摘除句柄再 close：close 本身抛错时不会让外层清理路径重复 close 同一容器。
        closing = container
        container = None
        try:
            closing.close()
        except Exception as exc:
            raise EncodeError(f"编码容器关闭失败：{exc}") from exc
        return written
    except BaseException:
        # 清理异常一律只记 warning，绝不覆盖正在传播的原始异常。
        # 显式关闭帧迭代器（REV-6）：容器关闭、半成品删除之后调用，不依赖引用计数。
        _cleanup_encode_failure(container, output_path, iterator)
        raise


# ---------------------------------------------------------------------------
# 2.8.0 IMAGE 原始分辨率 PNG 帧序列
# ---------------------------------------------------------------------------

def sequence_error_payload(code, message, *, start=0, total=0, run_id=None):
    """构造 IMAGE 单侧预览错误 payload（规格 §5.3，字段完整）。"""
    payload = {
        "kind": "error",
        "code": str(code),
        "message": str(message),
        "start": int(start),
        "total": int(total),
        "frame_count": 0,
        "truncated": True,
    }
    if run_id is not None:
        payload["run_id"] = str(run_id)
    return payload


class _SequenceWriteError(Exception):
    """PNG 写出失败（内部包装，映射为 ``preview_write_failed``）。"""


def _save_sequence_frame(array, path, filename, index):
    """把 uint8 帧数组无损写成 PNG 并返回帧引用；写出失败清理半成品后原样抛出。"""
    try:
        Image.fromarray(array).save(
            path, format="PNG", compress_level=SEQUENCE_PNG_COMPRESS_LEVEL
        )
    except Exception:
        _remove_quietly(path)
        raise
    height, width = array.shape[:2]
    return {
        "filename": filename,
        "subfolder": "",
        "type": "temp",
        "index": int(index),
        "width": int(width),
        "height": int(height),
    }


def _validate_temp_dir(temp_dir):
    """校验并规范化清理入口的临时目录路径；任何失败返回 ``None``，永不抛出。

    - 仅接受 ``str`` / ``os.PathLike``，``os.fspath()`` 返回 bytes、空字符串 / 空路径、
      ``None`` 均拒绝；
    - 用 ``os.lstat`` 检查**最终分量**：路径不存在、无权限、普通文件、目录符号链接
      （lstat 返回链接自身而非目录）均返回 ``None``；
    - 成功时返回 ``os.path.abspath(path)``（不解析 symlink / realpath）。仅最终分量
      不能是符号链接：祖先目录可以是符号链接（如 macOS ``/var`` → ``/private/var``），
      只要 ``temp_dir`` 自身是真实目录就放行；
    - 威胁模型：防误配置 / 普通目录符号链接被跟随导致越界删除，不承诺抵御同机
      恶意进程在 lstat 与 scandir 之间替换目录的 TOCTOU。
    """
    try:
        path = os.fspath(temp_dir)
    except (TypeError, ValueError):
        return None
    if not isinstance(path, str) or not path:
        return None
    try:
        info = os.lstat(path)
    except (OSError, ValueError):
        return None
    if not stat.S_ISDIR(info.st_mode):
        return None
    try:
        return os.path.abspath(path)
    except (OSError, ValueError):
        return None


def _clean_run_id(value):
    """仅接受 12 位小写十六进制字符串 run_id；其余返回 ``None``。"""
    if isinstance(value, str) and _RUN_ID_PATTERN.fullmatch(value):
        return value
    return None


def _prune_recent_sequence_groups_locked(current):
    """锁内清理已超过 recent 保护窗口（或时间异常）的登记。"""
    window = SEQUENCE_RECENT_PROTECT_SECONDS
    for run_id, issued in list(_RECENT_SEQUENCE_GROUPS.items()):
        age = current - issued
        if age < 0 or age > window:
            _RECENT_SEQUENCE_GROUPS.pop(run_id, None)


@contextmanager
def protect_sequence_run(group_id):
    """登记进程内 active run，保护期内 TTL / 容量治理都不删除该组文件。

    计数式可重入：嵌套进入只增加计数，退出只减少计数，归零才释放；非法 / 空 ID
    直接透传不登记。run_id 唯一性由调用方负责（每次独立执行使用全新 ID）。
    """
    run_id = _clean_run_id(group_id)
    if run_id is None:
        yield
        return
    with _SEQUENCE_PROTECT_LOCK:
        _ACTIVE_SEQUENCE_RUNS[run_id] = _ACTIVE_SEQUENCE_RUNS.get(run_id, 0) + 1
    try:
        yield
    finally:
        with _SEQUENCE_PROTECT_LOCK:
            remaining = _ACTIVE_SEQUENCE_RUNS.get(run_id, 0) - 1
            if remaining > 0:
                _ACTIVE_SEQUENCE_RUNS[run_id] = remaining
            else:
                _ACTIVE_SEQUENCE_RUNS.pop(run_id, None)


def note_issued_sequence_group(group_id, *, now=None):
    """登记最近向前端发出预览 payload 的组（容量治理跳过，TTL 不受影响）。

    仅保留最近 ``SEQUENCE_PROTECT_RECENT_GROUPS`` 组且发出时间在
    ``SEQUENCE_RECENT_PROTECT_SECONDS`` 窗口内；重复登记会刷新位置与时间。
    """
    run_id = _clean_run_id(group_id)
    if run_id is None:
        return
    try:
        current = time.time() if now is None else float(now)
    except (TypeError, ValueError):
        current = time.time()
    with _SEQUENCE_PROTECT_LOCK:
        _prune_recent_sequence_groups_locked(current)
        _RECENT_SEQUENCE_GROUPS.pop(run_id, None)
        _RECENT_SEQUENCE_GROUPS[run_id] = current
        while len(_RECENT_SEQUENCE_GROUPS) > SEQUENCE_PROTECT_RECENT_GROUPS:
            _RECENT_SEQUENCE_GROUPS.popitem(last=False)


def _sequence_protection_snapshot(current, *, include_recent):
    """锁内一次性拷贝 active / recent 保护集合（并清理过期 recent 登记）。

    快照后立即释放锁，磁盘扫描与删除都在锁外执行；因此快照与删除不是原子屏障，
    该窗口由「每次执行使用全新 run_id」契约与 60 s mtime 缓冲兜底。
    TTL 入口传 ``include_recent=False``（不看 recent），容量治理入口传 ``True``。
    """
    with _SEQUENCE_PROTECT_LOCK:
        _prune_recent_sequence_groups_locked(current)
        active = frozenset(
            run_id for run_id, count in _ACTIVE_SEQUENCE_RUNS.items() if count > 0
        )
        recent = (
            frozenset(_RECENT_SEQUENCE_GROUPS.keys()) if include_recent else frozenset()
        )
    return active, recent


def _cleanup_sequence_group(temp_dir, run_id, side):
    """回滚本组本侧已写出的 PNG（仅顶层普通文件、完整文件名匹配、不跟随符号链接）。

    ``temp_dir`` 经 :func:`_validate_temp_dir` 校验（拒绝目录符号链接等）；校验失败
    只记 warning 并返回，不删除、不覆盖原始失败原因，永不抛出。
    """
    path = _validate_temp_dir(temp_dir)
    if path is None:
        logger.warning(
            "AdaptiveTile sequence rollback skipped: temp directory rejected (%r)",
            temp_dir,
        )
        return
    pattern = re.compile(
        rf"^{re.escape(TEMP_PREFIX)}_{re.escape(run_id)}_{re.escape(side)}_[0-9]{{4,}}\.png$"
    )
    try:
        with os.scandir(path) as entries:
            for entry in entries:
                try:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    if not pattern.fullmatch(entry.name):
                        continue
                    os.remove(entry.path)
                except Exception as exc:
                    logger.warning(
                        "AdaptiveTile sequence rollback failed (%s): %s",
                        getattr(entry, "name", "?"),
                        exc,
                    )
    except Exception as exc:
        logger.warning("AdaptiveTile sequence rollback scan failed: %s", exc)


def build_image_sequence(
    frames,
    side,
    fps=DEFAULT_FPS,
    *,
    temp_dir=None,
    start=0,
    run_id=None,
    progress=None,
):
    """为 IMAGE 对比节点的一侧生成原始分辨率 PNG 帧序列的 v3 单侧 payload。

    输入契约、像素与通道规则、失败语义与 payload 字段见规格 §4.4 / §4.5 /
    §4.6 / §5.2 / §5.3：

    - ``frames`` 是已规范化的帧容器列表（3D 单帧 / 4D 批次，不含 None 与嵌套
      list）；窗口起点夹取、``limit`` 与 ``start`` 只在本函数内部应用一次；
    - 逐帧 ``frame_to_uint8()`` → PNG 无损写出（原始分辨率，不缩放、不采样、
      不裁剪、不补画布、不黑底合成）；1/2/3/4 通道分别存为 L / LA / RGB / RGBA；
    - 文件名 ``adaptive_compare_<run_id>_<side>_<frame:04d>.png``（frame 为窗口内
      1 起序号，与 ``preview_start`` 无关）；
    - 单侧帧错误 → ``preview_frame_invalid``、写出失败 → ``preview_write_failed``、
      其余未预期异常 → ``preview_failed``；失败时清理本组本侧已写出的 PNG 并
      返回单侧 error payload（不抛出）；空输入返回 ``{"kind": "empty"}``；
    - ``progress(done, limit)`` 每写出一帧回调一次（回调异常忽略）；
    - 生成期间登记进程内 active 保护（``protect_sequence_run``）：直接调用本函数时
      同样受 TTL / 容量治理保护；``run_id`` 必须由调用方保证每次独立执行全新，
      同一执行的 A/B 侧与嵌套构建只复用本执行 ID。
    """
    fps_value = validate_fps(fps)
    if side not in ("a", "b"):
        raise ValueError(f"side 必须是 'a' 或 'b'，收到 {side!r}。")
    if run_id is None:
        run_id = uuid.uuid4().hex[:12]
    run_id = str(run_id)
    if not _RUN_ID_PATTERN.fullmatch(run_id):
        raise ValueError(f"run_id 必须是 12 位小写十六进制，收到 {run_id!r}。")
    with protect_sequence_run(run_id):
        return _build_image_sequence_impl(
            list(frames),
            side,
            fps_value,
            start,
            temp_dir=temp_dir,
            run_id=run_id,
            progress=progress,
        )


def _build_image_sequence_impl(
    tensors, side, fps_value, start, *, temp_dir, run_id, progress
):
    """已通过参数校验与 active 保护登记的 PNG 序列写出实现。"""
    requested_offset = _coerce_start_offset(start)

    try:
        total = count_frames(tensors)
    except PreviewFrameError as exc:
        return sequence_error_payload(
            "preview_frame_invalid", f"预览帧无效：{exc}", start=0, total=0, run_id=run_id
        )
    except Exception as exc:
        logger.warning("AdaptiveTile compare frame counting failed: %s", exc)
        return sequence_error_payload(
            "preview_failed",
            f"预览生成失败：{type(exc).__name__}: {exc}",
            start=0,
            total=0,
            run_id=run_id,
        )
    if total <= 0:
        return {"kind": "empty"}

    offset = min(requested_offset, total - 1)
    frame_limit = max(1, min(MAX_PREVIEW_FRAMES, int(MAX_PREVIEW_SECONDS * fps_value)))
    limit = min(total - offset, frame_limit)
    if temp_dir is None:
        temp_dir = _default_temp_dir()

    try:
        os.makedirs(temp_dir, exist_ok=True)
    except Exception as exc:
        logger.warning("AdaptiveTile compare preview temp dir failed: %s", exc)
        return sequence_error_payload(
            "preview_write_failed", f"PNG 写入失败：{exc}",
            start=offset, total=total, run_id=run_id,
        )

    refs = []
    try:
        for done, frame in enumerate(
            iter_preview_frames(tensors, limit, start=offset), start=1
        ):
            array = None
            try:
                array = frame_to_uint8(frame)
            finally:
                frame = None
            filename = f"{TEMP_PREFIX}_{run_id}_{side}_{done:04d}.png"
            path = os.path.join(temp_dir, filename)
            try:
                ref = _save_sequence_frame(array, path, filename, done - 1)
            except Exception as exc:
                raise _SequenceWriteError(str(exc)) from exc
            finally:
                array = None
            refs.append(ref)
            if callable(progress):
                try:
                    progress(done, limit)
                except Exception:
                    # 进度回调只用于界面提示，不影响写出与结果。
                    pass
    except PreviewFrameError as exc:
        _cleanup_sequence_group(temp_dir, run_id, side)
        return sequence_error_payload(
            "preview_frame_invalid", f"预览帧无效：{exc}",
            start=offset, total=total, run_id=run_id,
        )
    except _SequenceWriteError as exc:
        logger.warning("AdaptiveTile compare preview PNG write failed: %s", exc)
        _cleanup_sequence_group(temp_dir, run_id, side)
        return sequence_error_payload(
            "preview_write_failed", f"PNG 写入失败：{exc}",
            start=offset, total=total, run_id=run_id,
        )
    except Exception as exc:
        logger.warning("AdaptiveTile compare preview generation failed: %s", exc)
        _cleanup_sequence_group(temp_dir, run_id, side)
        return sequence_error_payload(
            "preview_failed", f"预览生成失败：{type(exc).__name__}: {exc}",
            start=offset, total=total, run_id=run_id,
        )

    if not refs:
        return sequence_error_payload(
            "preview_failed", "预览生成失败：未写出任何预览帧",
            start=offset, total=total, run_id=run_id,
        )
    frame_count = len(refs)
    first = refs[0]
    return {
        "kind": "image",
        "format": "png_sequence",
        "images": refs,
        "filename": first["filename"],
        "subfolder": "",
        "type": "temp",
        "width": first["width"],
        "height": first["height"],
        "frame_count": frame_count,
        "fps": fps_value,
        "duration": round(frame_count / fps_value, 6),
        "start": int(offset),
        "total": int(total),
        "truncated": bool(offset > 0 or total > offset + frame_count),
        "mixed_sizes": bool(len({(ref["width"], ref["height"]) for ref in refs}) > 1),
        "run_id": run_id,
        "fallback": None,
    }


def reset_sequence_cleanup_throttle():
    """重置每进程清理 / 容量节流与 recent 登记（主要供测试 / 阶段验证使用）。

    不清 active 登记：active 由 ``protect_sequence_run`` 上下文计数管理，上下文退出
    自动归零，避免测试重置意外释放仍在生成的保护。
    """
    _SEQUENCE_CLEANUP_LAST_BY_DIR.clear()
    _SEQUENCE_CAPACITY_LAST_BY_DIR.clear()
    _SEQUENCE_CAPACITY_ENV_WARNED.clear()
    with _SEQUENCE_PROTECT_LOCK:
        _RECENT_SEQUENCE_GROUPS.clear()


def _is_sequence_cleanup_candidate(name):
    return bool(
        _SEQUENCE_FILENAME_PATTERN.fullmatch(name)
        or _VIDEO_MP4_FILENAME_PATTERN.fullmatch(name)
        or _LEGACY_PNG_FILENAME_PATTERN.fullmatch(name)
    )


def cleanup_expired_sequences(
    temp_dir,
    *,
    now=None,
    ttl_seconds=SEQUENCE_TTL_SECONDS,
    keep_run_id=None,
):
    """best-effort 清理已确认的 ComfyUI temp 目录顶层超过 TTL 的 adaptive_compare_*
    普通文件（目录边界 / 完整文件名匹配 / 不跟随符号链接 / 跳过 keep_run_id），
    返回删除数；目录异常时返回 0；永不抛出。

    安全边界（规格 §6.3）：``temp_dir`` 经 :func:`_validate_temp_dir` 校验（存在且
    最终分量为真实目录，拒绝目录符号链接，不创建、不回退上层）；只扫描顶层、只删
    普通文件（``lstat`` / ``follow_symlinks=False``）、文件名完整匹配新 PNG /
    VIDEO MP4 / 遗留 PNG（旧序号 ``[0-9]{2,}``）之一、仅
    ``mtime < now - ttl_seconds``、跳过 ``keep_run_id`` 与进程内 active run、
    **不因 recent 身份跳过**、删除失败仅 warning。每个 ``temp_dir`` 目录最多每
    ``SEQUENCE_CLEANUP_INTERVAL_SECONDS`` 扫描一次，且只在 ``scandir`` 成功完成后
    记录节流时间（瞬时 I/O 异常不会让接下来一小时都跳过清理）；
    ``reset_sequence_cleanup_throttle()`` 可重置，``now`` 可注入。
    """
    try:
        path = _validate_temp_dir(temp_dir)
        if path is None:
            return 0
        try:
            current = time.time() if now is None else float(now)
        except (TypeError, ValueError):
            return 0
        dir_key = os.path.normcase(os.path.abspath(path))
        last = _SEQUENCE_CLEANUP_LAST_BY_DIR.get(dir_key)
        if last is not None:
            try:
                elapsed = current - last
            except TypeError:
                elapsed = None
            if elapsed is not None and 0 <= elapsed < SEQUENCE_CLEANUP_INTERVAL_SECONDS:
                return 0
        try:
            cutoff = current - float(ttl_seconds)
        except (TypeError, ValueError):
            return 0
        keep = str(keep_run_id) if keep_run_id else None
        # TTL 只看 active（与 keep_run_id），不看 recent：24h TTL 是最终兜底。
        active_ids, _ = _sequence_protection_snapshot(current, include_recent=False)
        removed = 0
        with os.scandir(path) as entries:
            for entry in entries:
                try:
                    name = entry.name
                    if not _is_sequence_cleanup_candidate(name):
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        # 目录 / 符号链接 / 设备等非普通文件一律跳过，不跟随链接。
                        continue
                    run_id = _sequence_file_run_id(name)
                    if keep is not None and run_id == keep:
                        continue
                    if run_id in active_ids:
                        continue
                    mtime = entry.stat(follow_symlinks=False).st_mtime
                    if mtime >= cutoff:
                        continue
                    os.remove(entry.path)
                    removed += 1
                except Exception as exc:
                    logger.warning(
                        "AdaptiveTile sequence cleanup skipped %s: %s",
                        getattr(entry, "name", "?"),
                        exc,
                    )
        # 仅在 scandir 成功完成后记录节流时间，避免瞬时 I/O 异常导致一小时跳过清理。
        _SEQUENCE_CLEANUP_LAST_BY_DIR[dir_key] = current
        return removed
    except Exception as exc:  # 清理永不抛出，绝不影响节点结果。
        logger.warning("AdaptiveTile sequence cleanup failed: %s", exc)
        return 0


def _empty_capacity_stats():
    return {
        "removed_groups": 0,
        "removed_files": 0,
        "freed_bytes": 0,
        "remaining_bytes": 0,
        "remaining_groups": 0,
    }


def _sequence_file_run_id(name):
    """从候选预览文件名解析 12 位 run_id 组键；非候选返回 None。"""
    for pattern in (
        _SEQUENCE_RUN_ID_PATTERN,
        _VIDEO_MP4_RUN_ID_PATTERN,
        _LEGACY_PNG_RUN_ID_PATTERN,
    ):
        matched = pattern.fullmatch(name)
        if matched is not None:
            return matched.group(1)
    return None


def _capacity_env_override(env_name, default):
    """读取容量环境变量覆盖；未设置 / 空串回落默认值，非法值 warning 一次后回落。"""
    raw = os.environ.get(env_name)
    if raw is None or raw == "":
        return default
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        value = None
    if value is None or value < 0:
        key = (env_name, str(raw))
        if key not in _SEQUENCE_CAPACITY_ENV_WARNED:
            _SEQUENCE_CAPACITY_ENV_WARNED.add(key)
            logger.warning(
                "AdaptiveTile sequence capacity env %s=%r is invalid; using default %r.",
                env_name,
                raw,
                default,
            )
        return default
    return value


def _capacity_limit(explicit, env_name, default):
    if explicit is None:
        return _capacity_env_override(env_name, default)
    if isinstance(explicit, bool):
        return default
    try:
        value = int(explicit)
    except (TypeError, ValueError):
        return default
    return max(0, value)


def enforce_sequence_capacity(
    temp_dir,
    *,
    keep_run_id=None,
    now=None,
    max_total_bytes=None,
    max_run_groups=None,
    min_group_age_seconds=None,
):
    """按总字节 / 组数上限淘汰最旧的 adaptive_compare_* 预览文件组（整组删除）。

    安全边界与 :func:`cleanup_expired_sequences` 一致：``temp_dir`` 经
    :func:`_validate_temp_dir` 校验（拒绝目录符号链接）；只扫顶层、只动普通文件
    （``follow_symlinks=False``）、文件名完整匹配新 PNG 序列 / VIDEO MP4 / 遗留
    PNG 三类候选；删除失败仅 warning、永不抛出。

    分组：从文件名解析 12 位十六进制 ``run_id`` 作为组键，同组包含两侧 a/b、
    全部帧与同 run 的 MP4。超出 ``max_total_bytes``（``0`` 关闭）或
    ``max_run_groups``（``0`` 关闭）时按组最新 mtime 从旧到新整组删除；受保护组：
    进程内 active run、最近发出且未超过 600 秒窗口的 recent 组（最多 4 组）、
    ``run_id == keep_run_id``、最新组、最新 mtime 距今 ``< min_group_age_seconds``；
    软上限：全部可删组删完仍超限时只 warning（受保护组保留，由 24h TTL 兜底）。
    保护快照在锁内拷贝后立即释放锁，扫描 / 删除不持锁；快照与删除不是原子屏障，
    由「每次独立执行使用全新 run_id」契约与 60 s mtime 缓冲兜底。

    ``max_total_bytes`` / ``max_run_groups`` 为 ``None`` 时依次取环境变量
    ``ADAPTIVE_TILE_SEQUENCE_MAX_BYTES`` / ``ADAPTIVE_TILE_SEQUENCE_MAX_GROUPS``
    覆盖（非法值 warning 一次后回落常量），否则取模块常量。每个目录最多每
    ``SEQUENCE_CAPACITY_INTERVAL_SECONDS`` 扫描一次（独立节流表，仅 ``scandir``
    成功后记录；窗口内不扫描直接返回全 0 统计）。

    返回 ``dict(removed_groups, removed_files, freed_bytes, remaining_bytes,
    remaining_groups)``。
    """
    stats = _empty_capacity_stats()
    try:
        path = _validate_temp_dir(temp_dir)
        if path is None:
            return stats
        try:
            current = time.time() if now is None else float(now)
        except (TypeError, ValueError):
            return stats

        max_bytes = _capacity_limit(
            max_total_bytes, SEQUENCE_MAX_BYTES_ENV, SEQUENCE_MAX_TOTAL_BYTES
        )
        max_groups = _capacity_limit(
            max_run_groups, SEQUENCE_MAX_GROUPS_ENV, SEQUENCE_MAX_RUN_GROUPS
        )
        if max_bytes == 0 and max_groups == 0:
            return stats
        if min_group_age_seconds is None:
            min_age = float(SEQUENCE_CAPACITY_MIN_GROUP_AGE_SECONDS)
        else:
            try:
                min_age = float(min_group_age_seconds)
            except (TypeError, ValueError):
                min_age = float(SEQUENCE_CAPACITY_MIN_GROUP_AGE_SECONDS)

        dir_key = os.path.normcase(os.path.abspath(path))
        last = _SEQUENCE_CAPACITY_LAST_BY_DIR.get(dir_key)
        if last is not None:
            try:
                elapsed = current - last
            except TypeError:
                elapsed = None
            if elapsed is not None and 0 <= elapsed < SEQUENCE_CAPACITY_INTERVAL_SECONDS:
                return stats

        groups = {}
        with os.scandir(path) as entries:
            for entry in entries:
                try:
                    name = entry.name
                    run_id = _sequence_file_run_id(name)
                    if run_id is None:
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        # 目录 / 符号链接 / 设备等非普通文件一律跳过，不跟随链接。
                        continue
                    entry_stat = entry.stat(follow_symlinks=False)
                    bucket = groups.get(run_id)
                    if bucket is None:
                        bucket = {
                            "files": [],
                            "bytes": 0,
                            "max_mtime": entry_stat.st_mtime,
                        }
                        groups[run_id] = bucket
                    bucket["files"].append(
                        (entry.path, name, int(entry_stat.st_size), entry_stat.st_mtime)
                    )
                    bucket["bytes"] += int(entry_stat.st_size)
                    if entry_stat.st_mtime > bucket["max_mtime"]:
                        bucket["max_mtime"] = entry_stat.st_mtime
                except Exception as exc:
                    logger.warning(
                        "AdaptiveTile sequence capacity skipped %s: %s",
                        getattr(entry, "name", "?"),
                        exc,
                    )
        # 仅在 scandir 成功完成后记录节流时间，避免瞬时 I/O 异常导致整窗口跳过。
        _SEQUENCE_CAPACITY_LAST_BY_DIR[dir_key] = current

        remaining_bytes = sum(bucket["bytes"] for bucket in groups.values())
        remaining_groups = len(groups)

        def _over_bytes(value):
            return max_bytes > 0 and value > max_bytes

        def _over_groups(value):
            return max_groups > 0 and value > max_groups

        if not (_over_bytes(remaining_bytes) or _over_groups(remaining_groups)):
            stats["remaining_bytes"] = remaining_bytes
            stats["remaining_groups"] = remaining_groups
            return stats

        keep = str(keep_run_id) if keep_run_id else None
        active_ids, recent_ids = _sequence_protection_snapshot(
            current, include_recent=True
        )
        ordered = sorted(
            groups.items(), key=lambda item: (item[1]["max_mtime"], item[0])
        )
        newest_id = ordered[-1][0] if ordered else None
        removed_groups = 0
        removed_files = 0
        freed_bytes = 0
        for run_id, bucket in ordered:
            if not (_over_bytes(remaining_bytes) or _over_groups(remaining_groups)):
                break
            if run_id == newest_id:
                # 软上限：最新组保持不动（单次运行本身超限时由 TTL 24h 兜底）。
                continue
            if run_id in active_ids:
                continue
            if run_id in recent_ids:
                continue
            if keep is not None and run_id == keep:
                continue
            if current - bucket["max_mtime"] < min_age:
                continue
            group_removed_any = False
            group_all_removed = True
            for file_path, file_name, file_bytes, _ in bucket["files"]:
                try:
                    os.remove(file_path)
                except Exception as exc:
                    group_all_removed = False
                    logger.warning(
                        "AdaptiveTile sequence capacity delete failed (%s): %s",
                        file_name,
                        exc,
                    )
                    continue
                removed_files += 1
                freed_bytes += file_bytes
                remaining_bytes -= file_bytes
                group_removed_any = True
            if group_removed_any:
                removed_groups += 1
            if group_all_removed:
                remaining_groups -= 1

        stats["removed_groups"] = removed_groups
        stats["removed_files"] = removed_files
        stats["freed_bytes"] = freed_bytes
        stats["remaining_bytes"] = remaining_bytes
        stats["remaining_groups"] = remaining_groups
        if removed_files > 0:
            logger.info(
                "AdaptiveTile sequence capacity cleanup: removed %d groups / %d files, "
                "freed %.2f MiB, remaining %.2f MiB in %d groups",
                removed_groups,
                removed_files,
                freed_bytes / (1024.0 * 1024.0),
                remaining_bytes / (1024.0 * 1024.0),
                remaining_groups,
            )
        if _over_bytes(remaining_bytes) or _over_groups(remaining_groups):
            logger.warning(
                "AdaptiveTile sequence capacity still exceeded after cleanup: "
                "%d bytes in %d groups (limits %d bytes / %d groups); "
                "protected or newest groups retained.",
                remaining_bytes,
                remaining_groups,
                max_bytes,
                max_groups,
            )
        return stats
    except Exception as exc:  # 容量治理永不抛出，绝不影响节点结果。
        logger.warning("AdaptiveTile sequence capacity cleanup failed: %s", exc)
        return _empty_capacity_stats()


def _default_temp_dir():
    try:
        import folder_paths

        return folder_paths.get_temp_directory()
    except Exception:
        import tempfile

        return tempfile.gettempdir()


def _save_png(array, temp_dir, side, token, index=None):
    if index is None:
        filename = f"{TEMP_PREFIX}_{side}_{token}.png"
    else:
        filename = f"{TEMP_PREFIX}_{side}_{index + 1:02d}_{token}.png"
    path = os.path.join(temp_dir, filename)
    try:
        Image.fromarray(array).save(
            path, format="PNG", compress_level=SEQUENCE_PNG_COMPRESS_LEVEL
        )
    except Exception:
        # REV-7：写出失败（磁盘满/权限/编码异常）时清理已部分写入的目标文件，
        # 清理自身失败仅记 warning，原始异常按既有路径继续传播。
        _remove_quietly(path)
        raise
    height, width = array.shape[:2]
    return {
        "filename": filename,
        "subfolder": "",
        "type": "temp",
        "width": int(width),
        "height": int(height),
        "index": 0 if index is None else int(index),
    }


# ---------------------------------------------------------------------------
# VIDEO 流式窗口 payload 构建（2.7.0 起）
# ---------------------------------------------------------------------------

def _coerce_window_param(value, name, minimum=None):
    """把窗口参数规范化为整数；非法值抛 ``ValueError``。``minimum=None`` 不限制下界。"""
    if value is None or isinstance(value, bool):
        raise ValueError(f"{name} 必须是整数，收到 {value!r}。")
    if isinstance(value, (int, np.integer)):
        result = int(value)
    else:
        try:
            numeric = float(value)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"{name} 必须是整数，收到 {value!r}。") from None
        if not math.isfinite(numeric) or not numeric.is_integer():
            raise ValueError(f"{name} 必须是整数，收到 {value!r}。")
        result = int(numeric)
    if minimum is not None and result < minimum:
        raise ValueError(f"{name} 必须 >= {minimum}，收到 {value!r}。")
    return result


def _track_frames(source, state):
    """逐帧转发帧源并把帧源异常记入 ``state["error"]``（不包装、原样重抛）。

    同时保证消费结束或提前关闭时关闭底层迭代器（若支持 ``close``），
    让上游生成器/Adapter 能及时释放帧源资源。
    """
    iterator = None
    try:
        iterator = iter(source)
        while True:
            try:
                frame = next(iterator)
            except StopIteration:
                return
            yield frame
            frame = None
    except GeneratorExit:
        raise
    except BaseException as exc:
        if state["error"] is None:
            state["error"] = exc
        raise
    finally:
        _close_quietly(iterator, "frame source")


def _close_quietly(generator, what="frame iterator"):
    """受保护地关闭帧迭代器；关闭失败只记 warning，不覆盖正在传播的异常。"""
    close = getattr(generator, "close", None)
    if callable(close):
        try:
            close()
        except Exception as exc:
            logger.warning("AdaptiveTile failed to close %s: %s", what, exc)


def _fallback_stream_image_payload(
    first_rgb,
    video_path,
    temp_dir,
    side,
    token,
    total,
    start,
    fps_float,
    source_fps,
    total_frames_exact,
    exc,
):
    """编码侧失败：删除半成品，用首帧缓存保存降级 PNG；PNG 也失败时返回 error payload。"""
    if isinstance(exc, EncoderUnavailable):
        code = "encoder_missing"
        logger.warning("AdaptiveTile video compare encoder unavailable: %s", exc)
    else:
        code = "encode_failed"
        logger.warning("AdaptiveTile video compare encoding failed: %s", exc)
    _remove_quietly(video_path)
    try:
        ref = _save_png(first_rgb, temp_dir, side, token, index=0)
    except Exception as png_exc:
        logger.warning("AdaptiveTile video compare fallback PNG failed: %s", png_exc)
        return {
            "kind": "error",
            "code": code,
            "message": "Video preview unavailable",
            "start": int(start),
            "total": int(total),
            "total_frames_exact": bool(total_frames_exact),
            "frame_count": 0,
            "truncated": True,
        }
    payload = {
        "kind": "image",
        "filename": ref["filename"],
        "subfolder": ref["subfolder"],
        "type": ref["type"],
        "width": ref["width"],
        "height": ref["height"],
        "start": int(start),
        "total": int(total),
        "images": [ref],
        "fallback": {"code": code, "message": "Video preview unavailable"},
    }
    payload.update({
        "fps": fps_float,
        "source_fps": dict(source_fps),
        "frame_count": 1,
        "truncated": bool(start > 0 or start + 1 < total),
        "total_frames_exact": bool(total_frames_exact),
    })
    return payload


def build_window_media_stream(
    frames,
    side,
    fps,
    *,
    total,
    total_frames_exact,
    start,
    width,
    height,
    expected_frame_count,
    temp_dir=None,
    crf=DEFAULT_CRF,
    progress=None,
    run_id=None,
):
    """为 VIDEO 对比节点的一侧构建 payload v3（VIDEO 流式路径，2.7.0 起，单次遍历）。

    与 2.6.0 已移除的旧 ``build_window_media`` 的区别：
      - ``frames`` 是**单次遍历**的 uint8 RGB 帧流（已合成/旋转/裁剪），严格
        ``(height, width, 3)``；不缩放、不重读源、不物化整窗帧缓存；
      - 首帧用于单帧 PNG 与编码失败降级缓存（``copy``），仅编码期间持有，
        成功或返回前释放；
      - **帧源异常原样向上抛出**（不降级 PNG、不改写 code/message）；仅编码侧
        异常（``EncoderUnavailable`` / ``EncodeError`` 等）降级为首帧 PNG。
    """
    if side not in ("a", "b"):
        raise ValueError(f"side 必须是 'a' 或 'b'，收到 {side!r}。")
    if run_id is None:
        token = uuid.uuid4().hex[:12]
    else:
        token = str(run_id)
        if not _RUN_ID_PATTERN.fullmatch(token):
            raise ValueError(f"run_id 必须是 12 位小写十六进制，收到 {run_id!r}。")
    with protect_sequence_run(token):
        return _build_window_media_stream_with_token(
            frames,
            side,
            fps,
            total=total,
            total_frames_exact=total_frames_exact,
            start=start,
            width=width,
            height=height,
            expected_frame_count=expected_frame_count,
            temp_dir=temp_dir,
            crf=crf,
            progress=progress,
            token=token,
        )


def _build_window_media_stream_with_token(
    frames,
    side,
    fps,
    *,
    total,
    total_frames_exact,
    start,
    width,
    height,
    expected_frame_count,
    temp_dir=None,
    crf=DEFAULT_CRF,
    progress=None,
    token=None,
):
    """VIDEO 流式编码实现（已生成 token 并处于 active 保护上下文内）。"""
    fps_rate = coerce_positive_fps(fps)
    start = _coerce_window_param(start, "start", minimum=0)
    width = _coerce_window_param(width, "width", minimum=1)
    height = _coerce_window_param(height, "height", minimum=1)
    expected_frame_count = _coerce_window_param(
        expected_frame_count, "expected_frame_count", minimum=0
    )
    total = _coerce_window_param(total, "total")
    if total <= 0:
        return {"kind": "empty"}

    fps_float = float(fps_rate)
    source_fps = {
        "numerator": int(fps_rate.numerator),
        "denominator": int(fps_rate.denominator),
    }
    exact_flag = bool(total_frames_exact)

    frame_state = {"error": None}
    tracked = _track_frames(frames, frame_state)
    try:
        try:
            first = next(tracked)
        except StopIteration:
            return {
                "kind": "error",
                "code": "empty_frames",
                "message": "VIDEO 预览窗口没有可编码帧。",
                "start": int(start),
                "total": int(total),
                "total_frames_exact": exact_flag,
                "frame_count": 0,
                "truncated": True,
            }

        # 首帧契约错误属于内部错误，直接向上抛 EncodeError，不降级 PNG。
        try:
            _validate_rgb24_frame(first, width, height)
        except EncodeError:
            raise

        try:
            second = next(tracked)
        except StopIteration:
            second = None

        if temp_dir is None:
            temp_dir = _default_temp_dir()

        if second is None:
            # 单帧：直接 PNG，不启动编码器。
            try:
                os.makedirs(temp_dir, exist_ok=True)
                ref = _save_png(first, temp_dir, side, token)
            except Exception as exc:
                logger.warning("AdaptiveTile video compare PNG preview failed: %s", exc)
                return {
                    "kind": "error",
                    "code": "preview_failed",
                    "message": str(exc),
                    "start": int(start),
                    "total": int(total),
                    "total_frames_exact": exact_flag,
                    "frame_count": 0,
                    "truncated": True,
                }
            payload = {
                "kind": "image",
                "filename": ref["filename"],
                "subfolder": ref["subfolder"],
                "type": ref["type"],
                "width": ref["width"],
                "height": ref["height"],
                "start": int(start),
                "total": int(total),
                "images": [ref],
            }
            payload.update({
                "fps": fps_float,
                "source_fps": dict(source_fps),
                "frame_count": 1,
                "truncated": bool(start > 0 or start + 1 < total),
                "total_frames_exact": exact_flag,
            })
            return payload

        # 连续编码路径：首帧副本仅用于编码失败时的 PNG 降级。
        first_for_fallback = np.array(first, copy=True)
        video_filename = f"{TEMP_PREFIX}_{side}_{token}.mp4"
        video_path = os.path.join(temp_dir, video_filename)

        def _report_progress(written):
            if not callable(progress):
                return
            try:
                progress(written, int(expected_frame_count))
            except Exception:
                pass

        stream_frames = itertools.chain((first, second), tracked)
        try:
            os.makedirs(temp_dir, exist_ok=True)
            encoded = encode_rgb24_sequence(
                stream_frames,
                video_path,
                fps_rate,
                width,
                height,
                crf=crf,
                progress=_report_progress,
            )
        except Exception as exc:
            source_error = frame_state["error"]
            if source_error is not None:
                # 帧源异常：清理已在 encode_rgb24_sequence 内完成，原样重抛。
                if exc is source_error:
                    raise
                raise source_error
            # 仅编码侧异常进入首帧 PNG 降级。
            # REV-6：保存降级 PNG 之前先显式关闭帧源迭代器/底层解码容器（4K/8K 场景避免
            # PNG 写出期间仍持有解码缓冲）；关闭异常仅 warning，不改变 fallback.code。
            _close_quietly(tracked, "frame source")
            stream_frames = None
            first = None
            second = None
            return _fallback_stream_image_payload(
                first_for_fallback,
                video_path,
                temp_dir,
                side,
                token,
                total,
                start,
                fps_float,
                source_fps,
                exact_flag,
                exc,
            )

        # 编码成功：释放首帧缓存与中间引用后再组装 payload。
        stream_frames = None
        first_for_fallback = None
        first = None
        second = None

        return {
            "kind": "video",
            "filename": video_filename,
            "subfolder": "",
            "type": "temp",
            "width": int(width),
            "height": int(height),
            "source_width": int(width),
            "source_height": int(height),
            "downscaled": False,
            "fps": fps_float,
            "source_fps": dict(source_fps),
            "frame_count": int(encoded),
            "duration": round(float(Fraction(int(encoded)) / fps_rate), 6),
            "start": int(start),
            "total": int(total),
            "truncated": bool(start > 0 or start + int(encoded) < total),
            "mixed_sizes": False,
            "total_frames_exact": exact_flag,
        }
    finally:
        _close_quietly(tracked)
