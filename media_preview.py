"""媒体预览生成：PNG 单帧与 H.264 MP4 序列预览。

本模块与 ComfyUI 输入解析解耦：调用方负责把原始输入规范化为帧容器列表
（每个元素是 3D 单帧 ``[H, W, C]`` 或 4D 批次 ``[B, H, W, C]`` 的张量 /
ndarray），本模块只负责：

- 统计总帧数，按预览起点偏移（``start``）取预览窗口，并按
  ``MAX_PREVIEW_FRAMES`` / ``MAX_PREVIEW_SECONDS`` 截断；
- 1 帧输出 PNG（``kind=image``），2 帧及以上输出 H.264 MP4（``kind=video``）；
- 编码器缺失或编码失败时降级为首帧 PNG（``kind=image`` + ``fallback``）；
- 尺寸不同的帧统一到最大画布：黑色背景、整数像素居中补齐，不缩放、不裁切；
- 带 Alpha 的帧（RGBA 或「灰度 + Alpha」）在视频预览链路按黑底预乘合成，
  单帧 / 降级 PNG 则保留原始 Alpha（2 通道存为 LA）；
- 超大画布（长边超过 ``MAX_PREVIEW_EDGE``）仅在**视频预览**链路按长边等比缩小
  编码（透传输出与单帧 / 降级 PNG 仍保持原始分辨率），并记录 ``downscaled``、
  ``source_width`` / ``source_height``；
- 奇数画布在编码侧用 1px 边缘补齐到偶数（yuv420p 要求），元数据保留可见尺寸。

编码过程逐帧进行：帧容器按需切片 -> uint8 -> 画布 -> PyAV，不预先物化完整
的 numpy 帧序列，避免大分辨率序列造成额外内存峰值。
"""

from __future__ import annotations

import itertools
import logging
import math
import os
import uuid
from fractions import Fraction

import numpy as np
from PIL import Image

logger = logging.getLogger(__name__)

MEDIA_PAYLOAD_VERSION = 2
MAX_PREVIEW_FRAMES = 300
MAX_PREVIEW_SECONDS = 30
MAX_PREVIEW_EDGE = 2048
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

_ENCODER_STATUS = None


class EncoderUnavailable(RuntimeError):
    """运行环境缺少视频编码依赖（PyAV 或 libx264 编码器）。"""


class EncodeError(RuntimeError):
    """视频编码过程中的错误。"""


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
    """校验预览起始帧（从 1 开始的正整数）；None 返回默认值 1。"""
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
    if result < MIN_PREVIEW_START:
        raise ValueError(
            f"preview_start 必须 >= {MIN_PREVIEW_START}，收到 {value!r}。"
        )
    return result


def _coerce_start_offset(start):
    """把 ``build_side_media`` 的 0 起偏移参数规范化为非负整数。"""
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

    保留通道语义：1 通道 → 灰度 ``[H, W]``；2 通道 → 灰度 + Alpha ``[H, W, 2]``
    （Pillow 存为 ``LA``）；3 通道 → RGB；4 通道及以上取前 4 通道（RGBA）。
    视频编码路径经 ``_to_rgb`` 把 Alpha 合成到黑底；PNG 路径（单帧 / 降级）
    直接保存该数组，保留原始 Alpha。
    """
    if hasattr(frame, "detach"):
        frame = frame.detach().cpu().float().numpy()
    array = np.asarray(frame)
    if array.ndim == 2:
        array = array[..., None]
    if array.ndim != 3:
        raise ValueError("IMAGE 的每一帧必须是 [H, W, C] 三维数组。")

    array = np.nan_to_num(
        array.astype(np.float32, copy=False),
        nan=0.0,
        posinf=1.0,
        neginf=0.0,
    )
    array = np.clip(array * 255.0, 0, 255).astype(np.uint8)

    channels = array.shape[-1]
    if channels == 1:
        return array[..., 0]
    if channels == 2:
        return array[..., :2]
    if channels >= 4:
        return array[..., :4]
    return array[..., :3]


def _inspect_container(image):
    """返回 (容器, 帧数, ndim, 帧宽, 帧高)，并校验秩。"""
    shape = getattr(image, "shape", None)
    if shape is None:
        image = np.asarray(image)
        shape = image.shape
    ndim = len(shape)
    if ndim == 3:
        count = 1
        height, width = int(shape[0]), int(shape[1])
    elif ndim == 4:
        count = int(shape[0])
        height, width = int(shape[1]), int(shape[2])
    else:
        raise ValueError(UNSUPPORTED_FRAME_ERROR)
    if count < 0:
        count = 0
    return image, count, ndim, width, height


def count_frames(tensors):
    """统计所有帧容器的总帧数（只读取 shape，不做像素转换）。"""
    total = 0
    for image in tensors:
        _, count, _, _, _ = _inspect_container(image)
        if count > 0:
            total += count
    return total


def _preview_sizes(tensors, limit, start=0):
    """返回从 ``start``（0 起偏移）开始、至多 ``limit`` 个待预览帧的尺寸列表。"""
    skip = max(0, int(start))
    sizes = []
    for image in tensors:
        _, count, _, width, height = _inspect_container(image)
        if count <= 0:
            continue
        if skip >= count:
            skip -= count
            continue
        available = count - skip
        skip = 0
        remaining = limit - len(sizes)
        if remaining <= 0:
            continue
        sizes.extend([(width, height)] * min(available, remaining))
    return sizes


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


def fit_preview_size(width, height, max_edge=None):
    """计算预览视频画布尺寸，返回 ``(preview_width, preview_height, downscaled)``。

    长边不超过 ``MAX_PREVIEW_EDGE`` 时原样返回；超过时按长边等比缩小（不放大，
    四边取整），避免超大画布触发 H.264 级别 / 编码失败。只在视频预览链路使用，
    透传输出与单帧 / 降级 PNG 仍保持原始分辨率。
    """
    width, height = int(width), int(height)
    if width <= 0 or height <= 0:
        raise EncodeError(f"画布尺寸必须为正数，收到 {width}x{height}。")
    limit = MAX_PREVIEW_EDGE if max_edge is None else int(max_edge)
    longest = max(width, height)
    if longest <= limit:
        return width, height, False
    scale = limit / float(longest)
    preview_width = max(1, int(round(width * scale)))
    preview_height = max(1, int(round(height * scale)))
    if preview_width == width and preview_height == height:
        return width, height, False
    return preview_width, preview_height, True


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


def _composite_black(rgb, alpha):
    """把 uint8 RGB 按 Alpha 预乘合成到黑色背景（四舍五入）。"""
    alpha_f = alpha.astype(np.float32) / 255.0
    return np.clip(np.rint(rgb.astype(np.float32) * alpha_f), 0, 255).astype(np.uint8)


def _to_rgb(array):
    """把 uint8 帧转成 RGB 三通道；带 Alpha 的帧按黑底预乘合成。

    2 通道视为「灰度 + Alpha」，4 通道及以上取 RGB + Alpha；全透明像素合成后为
    黑色，与混合尺寸画布的黑色背景一致。单帧 / 降级 PNG 不经过这里，保留 Alpha。
    """
    if array.ndim == 2:
        array = array[..., None]
    channels = array.shape[-1]
    if channels == 1:
        return np.repeat(array, 3, axis=-1)
    if channels == 2:
        gray = np.repeat(array[..., :1], 3, axis=-1)
        return _composite_black(gray, array[..., 1:2])
    if channels == 3:
        return array
    return _composite_black(array[..., :3], array[..., 3:4])


def _resize_rgb(array, width, height):
    """把 RGB uint8 数组缩放到目标尺寸（LANCZOS，预览用）。"""
    if array.shape[1] == width and array.shape[0] == height:
        return np.ascontiguousarray(array)
    resample = getattr(Image, "Resampling", Image).LANCZOS
    return np.asarray(Image.fromarray(array).resize((int(width), int(height)), resample))


def _canvas_frame(frame, width, height, preview_width=None, preview_height=None):
    """把单帧转为 RGB uint8，按最大画布黑色居中补齐（不缩放源帧）。

    ``width`` / ``height`` 是源画布尺寸（各帧的最大宽高）。给出 ``preview_width`` /
    ``preview_height`` 且小于源画布时，会把补齐后的画面等比缩小到预览尺寸：
    等尺寸帧整体缩放；混合尺寸帧先按比例缩放自身，再在预览画布中整数像素居中，
    黑边语义保持不变。
    """
    array = _to_rgb(frame_to_uint8(frame))
    frame_h, frame_w = array.shape[:2]
    if frame_h > height or frame_w > width:
        raise EncodeError(
            f"帧尺寸 {frame_w}x{frame_h} 超出画布 {width}x{height}。"
        )
    out_w = width if preview_width is None else int(preview_width)
    out_h = height if preview_height is None else int(preview_height)
    if out_w <= 0 or out_h <= 0:
        raise EncodeError(f"预览画布尺寸必须为正数，收到 {out_w}x{out_h}。")
    if out_w == width and out_h == height:
        if frame_h == height and frame_w == width:
            return np.ascontiguousarray(array)
        canvas = np.zeros((height, width, 3), dtype=np.uint8)
        offset_y = (height - frame_h) // 2
        offset_x = (width - frame_w) // 2
        canvas[offset_y:offset_y + frame_h, offset_x:offset_x + frame_w] = array
        return canvas
    if frame_h == height and frame_w == width:
        return _resize_rgb(array, out_w, out_h)
    scaled_w = max(1, min(out_w, int(round(frame_w * out_w / float(width)))))
    scaled_h = max(1, min(out_h, int(round(frame_h * out_h / float(height)))))
    resized = _resize_rgb(array, scaled_w, scaled_h)
    canvas = np.zeros((out_h, out_w, 3), dtype=np.uint8)
    offset_y = (out_h - scaled_h) // 2
    offset_x = (out_w - scaled_w) // 2
    canvas[offset_y:offset_y + scaled_h, offset_x:offset_x + scaled_w] = resized
    return canvas


def _remove_quietly(path):
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except Exception as exc:
        logger.warning("AdaptiveTile failed to remove file %s: %s", path, exc)


def _cleanup_failed(container, output_path):
    if container is not None:
        try:
            container.close()
        except Exception:
            pass
    _remove_quietly(output_path)


def encode_sequence(
    frames,
    output_path,
    fps,
    width,
    height,
    crf=DEFAULT_CRF,
    preset=VIDEO_PRESET,
    preview_width=None,
    preview_height=None,
    progress=None,
):
    """逐帧把可迭代帧序列编码为 H.264 / yuv420p / faststart MP4。

    ``frames`` 只需是可迭代对象（生成器即可），每项为单帧 3D 张量 / ndarray；
    逐帧转换、补画布、写入编码器并释放。``width`` / ``height`` 是源画布尺寸；
    可选 ``preview_width`` / ``preview_height`` 用于把源画布等比缩小后编码
    （缺省与源画布一致，不缩放）。编码画布奇数边长会在编码侧用 1px 边缘补齐到
    偶数，元数据尺寸仍由调用方保留为可见尺寸。

    可选 ``progress`` 为每写入一帧后回调 ``progress(written)``（回调异常不影响编码），
    用于向 ComfyUI 上报编码进度。

    返回实际写入的帧数；编码器不可用抛 ``EncoderUnavailable``，编码失败抛
    ``EncodeError``，并尽量清理失败的半成品输出文件。
    """
    ok, reason = probe_encoder()
    if not ok:
        raise EncoderUnavailable(reason or "video encoder is unavailable")
    # 允许 VIDEO 源帧率（如 24000/1001、59.94）按精确有理数编码；IMAGE 路径仍由
    # validate_fps() 在调用前限制为 1–60 的整数。
    fps_value = coerce_positive_fps(fps)
    if int(width) <= 0 or int(height) <= 0:
        raise EncodeError(f"画布尺寸必须为正数，收到 {width}x{height}。")
    width, height = int(width), int(height)
    out_width = width if preview_width is None else int(preview_width)
    out_height = height if preview_height is None else int(preview_height)
    if out_width <= 0 or out_height <= 0:
        raise EncodeError(f"预览画布尺寸必须为正数，收到 {out_width}x{out_height}。")

    import av

    encoded_width = out_width + (out_width & 1)
    encoded_height = out_height + (out_height & 1)

    container = None
    try:
        container = av.open(output_path, mode="w", options={"movflags": "+faststart"})
        stream = container.add_stream(CODEC_NAME, rate=fps_value)
        stream.width = encoded_width
        stream.height = encoded_height
        stream.pix_fmt = "yuv420p"
        stream.codec_context.options = {
            "crf": str(crf),
            "preset": str(preset),
        }

        written = 0
        for frame in frames:
            canvas = _canvas_frame(frame, width, height, out_width, out_height)
            if canvas.shape[1] != encoded_width or canvas.shape[0] != encoded_height:
                canvas = np.pad(
                    canvas,
                    (
                        (0, encoded_height - canvas.shape[0]),
                        (0, encoded_width - canvas.shape[1]),
                        (0, 0),
                    ),
                    mode="edge",
                )
            video_frame = av.VideoFrame.from_ndarray(canvas, format="rgb24")
            for packet in stream.encode(video_frame):
                container.mux(packet)
            written += 1
            if progress is not None:
                try:
                    progress(written)
                except Exception:
                    # 进度回调只用于界面提示，不应影响编码结果。
                    pass

        if written <= 0:
            raise EncodeError("没有可编码的视频帧。")
        for packet in stream.encode():
            container.mux(packet)
        container.close()
        container = None
        return written
    except EncoderUnavailable:
        _cleanup_failed(container, output_path)
        raise
    except Exception as exc:
        _cleanup_failed(container, output_path)
        if isinstance(exc, EncodeError):
            raise
        raise EncodeError(str(exc)) from exc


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
    """把 uint8 RGB 帧序列持续写入同一个 H.264 编码器（2.7.0 视频预览编码入口）。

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
        try:
            container.close()
        except Exception as exc:
            raise EncodeError(f"编码容器关闭失败：{exc}") from exc
        container = None
        return written
    except BaseException:
        # 清理异常一律只记 warning，绝不覆盖正在传播的原始异常。
        # 显式关闭帧迭代器（REV-6）：容器关闭、半成品删除之后调用，不依赖引用计数。
        _cleanup_encode_failure(container, output_path, iterator)
        raise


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
        Image.fromarray(array).save(path, format="PNG", compress_level=4)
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


def _image_payload(ref, total, fallback=None, start=0):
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
    if fallback:
        payload["fallback"] = fallback
    return payload


def _fallback_image_payload(tensors, temp_dir, side, token, total, code, start=0):
    """多帧视频预览失败时，降级为预览窗口首帧 PNG（保留总帧数、起始偏移与降级原因）。"""
    try:
        array = frame_to_uint8(next(iter_preview_frames(tensors, 1, start=start)))
        ref = _save_png(array, temp_dir, side, token, index=0)
        return _image_payload(
            ref,
            total,
            fallback={"code": code, "message": "Video preview unavailable"},
            start=start,
        )
    except Exception as exc:  # pragma: no cover - 极端情况下的最后兜底
        logger.warning("AdaptiveTile compare fallback PNG failed: %s", exc)
        return {"kind": "error", "code": code}


def build_side_media(frames, side, fps=DEFAULT_FPS, temp_dir=None, crf=DEFAULT_CRF, start=0, progress=None):
    """为对比节点的一侧生成媒体预览 payload（payload v2 的单侧结构）。

    ``frames`` 必须是已规范化的帧容器列表（3D/4D，不含 None 与嵌套 list）；
    ``start`` 是 0 起预览起始偏移，超出总帧数时夹到最后一帧。返回 ``kind`` 为
    ``empty`` / ``image`` / ``video`` / ``error`` 之一的字典，并记录 ``start``
    （实际起用的偏移）与 ``total``（全局总帧数）：
    - 预览窗口仅 1 帧：PNG（含起点落在末帧的情况）；
    - 预览窗口 2 帧及以上：优先 MP4；编码器缺失或编码失败时降级为该窗口首帧
      PNG 并附带 ``fallback`` 信息；
    - 空输入：``{"kind": "empty"}``。
    ``truncated`` 表示预览窗口未覆盖完整序列（起点非 0 或窗口未到末尾）。
    可选 ``progress`` 在视频编码时逐帧回调 ``progress(written, limit)``。
    """
    fps_value = validate_fps(fps)
    tensors = list(frames)
    total = count_frames(tensors)
    if total <= 0:
        return {"kind": "empty"}
    offset = min(_coerce_start_offset(start), total - 1)

    if temp_dir is None:
        temp_dir = _default_temp_dir()
    os.makedirs(temp_dir, exist_ok=True)
    token = uuid.uuid4().hex[:12]

    frame_limit = max(1, min(MAX_PREVIEW_FRAMES, int(MAX_PREVIEW_SECONDS * fps_value)))
    limit = min(total - offset, frame_limit)

    if limit == 1:
        array = frame_to_uint8(next(iter_preview_frames(tensors, 1, start=offset)))
        ref = _save_png(array, temp_dir, side, token)
        return _image_payload(ref, total, start=offset)

    sizes = _preview_sizes(tensors, limit, start=offset)
    canvas_width = max(width for width, _ in sizes)
    canvas_height = max(height for _, height in sizes)
    mixed_sizes = len(set(sizes)) > 1

    video_filename = f"{TEMP_PREFIX}_{side}_{token}.mp4"
    video_path = os.path.join(temp_dir, video_filename)
    preview_width, preview_height, downscaled = fit_preview_size(
        canvas_width, canvas_height
    )

    def _report_progress(written):
        if not callable(progress):
            return
        try:
            progress(written, limit)
        except Exception:
            pass

    try:
        encoded = encode_sequence(
            iter_preview_frames(tensors, limit, start=offset),
            video_path,
            fps_value,
            canvas_width,
            canvas_height,
            crf=crf,
            preview_width=preview_width,
            preview_height=preview_height,
            progress=_report_progress if callable(progress) else None,
        )
    except EncoderUnavailable as exc:
        logger.warning("AdaptiveTile compare video encoder unavailable: %s", exc)
        _remove_quietly(video_path)
        return _fallback_image_payload(
            tensors, temp_dir, side, token, total, "encoder_missing", start=offset
        )
    except Exception as exc:
        logger.warning("AdaptiveTile compare video encoding failed: %s", exc)
        _remove_quietly(video_path)
        return _fallback_image_payload(
            tensors, temp_dir, side, token, total, "encode_failed", start=offset
        )

    return {
        "kind": "video",
        "filename": video_filename,
        "subfolder": "",
        "type": "temp",
        "width": int(preview_width),
        "height": int(preview_height),
        "source_width": int(canvas_width),
        "source_height": int(canvas_height),
        "downscaled": bool(downscaled),
        "fps": fps_value,
        "frame_count": int(encoded),
        "duration": round(encoded / fps_value, 6),
        "start": int(offset),
        "total": int(total),
        "truncated": bool(offset > 0 or total > offset + encoded),
        "mixed_sizes": bool(mixed_sizes),
    }


def _fallback_window_image_payload(
    tensors, temp_dir, side, token, total, code, start, fps_float, source_fps,
):
    """VIDEO 预览编码失败时降级为首帧 PNG，保留起始偏移、总帧数与视频元数据。"""
    try:
        array = frame_to_uint8(next(iter_preview_frames(tensors, 1, start=0)))
        ref = _save_png(array, temp_dir, side, token, index=0)
        payload = _image_payload(
            ref,
            total,
            fallback={"code": code, "message": "Video preview unavailable"},
            start=start,
        )
        payload.update({
            "fps": fps_float,
            "source_fps": dict(source_fps),
            "frame_count": 1,
            "truncated": bool(start > 0 or start + 1 < total),
        })
        return payload
    except Exception as exc:  # pragma: no cover - 极端情况下的最后兜底
        logger.warning("AdaptiveTile video compare fallback PNG failed: %s", exc)
        return {
            "kind": "error",
            "code": code,
            "message": "Video preview unavailable",
            "start": int(start),
            "total": int(total),
            "frame_count": 0,
            "truncated": True,
        }


def build_window_media(
    frames,
    side,
    fps,
    *,
    total,
    start,
    temp_dir=None,
    crf=DEFAULT_CRF,
    progress=None,
):
    """为 VIDEO 对比节点的一侧生成 payload v2；``frames`` 已是待预览窗口。

    与 :func:`build_side_media` 的区别：
      - ``fps`` 支持精确分数 / 浮点源帧率（如 ``Fraction(24000, 1001)``），
        payload 同时给出兼容浮点 ``fps`` 与有理数 ``source_fps``；
      - 调用方已完成窗口裁剪，这里用显式 ``total``（源视频总帧数）与 0 起
        ``start``（全局起始偏移）计算 ``truncated`` / ``duration``；
      - 实际帧数以传入的 ``frames`` 为准（解码少帧时不会被预期帧数覆盖）。

    返回 ``kind=image``（单帧 / 编码降级）或 ``kind=video``；编码器缺失或编码
    失败时降级为首帧 PNG 并附带 ``fallback``。
    """
    fps_rate = coerce_positive_fps(fps)
    fps_float = float(fps_rate)
    source_fps = {
        "numerator": int(fps_rate.numerator),
        "denominator": int(fps_rate.denominator),
    }
    total = int(total)
    start = int(start)
    if total <= 0:
        return {"kind": "empty"}
    if start < 0:
        raise ValueError(f"start 必须 >= 0，收到 {start}。")

    tensors = list(frames) if isinstance(frames, (list, tuple)) else [frames]
    count = count_frames(tensors)
    if count <= 0:
        return {
            "kind": "error",
            "code": "empty_frames",
            "message": "VIDEO 预览窗口没有可编码帧。",
            "start": start,
            "total": total,
            "frame_count": 0,
            "truncated": True,
        }

    if temp_dir is None:
        temp_dir = _default_temp_dir()
    os.makedirs(temp_dir, exist_ok=True)
    token = uuid.uuid4().hex[:12]

    def _with_video_fields(payload, frame_count):
        encoded_count = int(frame_count)
        payload.update({
            "fps": fps_float,
            "source_fps": dict(source_fps),
            "frame_count": encoded_count,
            "truncated": bool(start > 0 or start + encoded_count < total),
        })
        return payload

    if count == 1:
        try:
            array = frame_to_uint8(next(iter_preview_frames(tensors, 1, start=0)))
            ref = _save_png(array, temp_dir, side, token)
        except Exception as exc:
            logger.warning("AdaptiveTile video compare PNG preview failed: %s", exc)
            return {
                "kind": "error",
                "code": "preview_failed",
                "message": str(exc),
                "start": start,
                "total": total,
                "frame_count": 0,
                "truncated": True,
            }
        return _with_video_fields(_image_payload(ref, total, start=start), 1)

    sizes = _preview_sizes(tensors, count, start=0)
    canvas_width = max(width for width, _ in sizes)
    canvas_height = max(height for _, height in sizes)
    mixed_sizes = len(set(sizes)) > 1

    video_filename = f"{TEMP_PREFIX}_{side}_{token}.mp4"
    video_path = os.path.join(temp_dir, video_filename)
    preview_width, preview_height, downscaled = fit_preview_size(
        canvas_width, canvas_height
    )

    def _report_progress(written):
        if not callable(progress):
            return
        try:
            progress(written, count)
        except Exception:
            pass

    try:
        encoded = encode_sequence(
            iter_preview_frames(tensors, count, start=0),
            video_path,
            fps_rate,
            canvas_width,
            canvas_height,
            crf=crf,
            preview_width=preview_width,
            preview_height=preview_height,
            progress=_report_progress if callable(progress) else None,
        )
    except EncoderUnavailable as exc:
        logger.warning("AdaptiveTile video compare encoder unavailable: %s", exc)
        _remove_quietly(video_path)
        return _fallback_window_image_payload(
            tensors, temp_dir, side, token, total, "encoder_missing",
            start, fps_float, source_fps,
        )
    except Exception as exc:
        logger.warning("AdaptiveTile video compare encoding failed: %s", exc)
        _remove_quietly(video_path)
        return _fallback_window_image_payload(
            tensors, temp_dir, side, token, total, "encode_failed",
            start, fps_float, source_fps,
        )

    payload = {
        "kind": "video",
        "filename": video_filename,
        "subfolder": "",
        "type": "temp",
        "width": int(preview_width),
        "height": int(preview_height),
        "source_width": int(canvas_width),
        "source_height": int(canvas_height),
        "downscaled": bool(downscaled),
        "fps": fps_float,
        "frame_count": int(encoded),
        "duration": round(float(Fraction(int(encoded)) / fps_rate), 6),
        "start": start,
        "total": total,
        "truncated": bool(start > 0 or start + int(encoded) < total),
        "mixed_sizes": bool(mixed_sizes),
    }
    payload["source_fps"] = dict(source_fps)
    return payload


# ---------------------------------------------------------------------------
# 2.7.0 VIDEO 流式窗口 payload 构建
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
    payload = _image_payload(
        ref,
        int(total),
        fallback={"code": code, "message": "Video preview unavailable"},
        start=int(start),
    )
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
):
    """为 VIDEO 对比节点的一侧构建 payload v2（2.7.0 流式路径，单次遍历）。

    与 :func:`build_window_media` 的区别：
      - ``frames`` 是**单次遍历**的 uint8 RGB 帧流（已合成/旋转/裁剪），严格
        ``(height, width, 3)``；不缩放、不重读源、不物化整窗帧缓存；
      - 首帧用于单帧 PNG 与编码失败降级缓存（``copy``），仅编码期间持有，
        成功或返回前释放；
      - **帧源异常原样向上抛出**（不降级 PNG、不改写 code/message）；仅编码侧
        异常（``EncoderUnavailable`` / ``EncodeError`` 等）降级为首帧 PNG。
    """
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
        token = uuid.uuid4().hex[:12]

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
            payload = _image_payload(ref, int(total), start=int(start))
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
