"""VIDEO 预览辅助：元数据读取、预览窗口规划、裁剪解码与内存预算。

本模块与 ComfyUI / torch 解耦：VIDEO 对象按鸭子类型调用（``get_frame_count`` /
``get_frame_rate`` / ``get_dimensions`` / ``as_trimmed`` / ``get_components``），
不强制导入 ComfyUI 类型。流程：

1. 只读元数据，计算预览窗口与时间范围（不触碰整段解码）；
2. 按 RGB float32 解码张量的理论字节数做单侧内存预算，超出预算时缩短预览窗口；
3. 通过 ``as_trimmed()`` 只解码窗口内的帧（不提供整段 ``get_components()`` 兜底）；
4. 起点使用**精确帧边界**（不提前），避免带回上一帧；终点保留 1/4 帧容差防止
   末帧因取整被漏掉，因此可能多带回 1 帧尾部帧，由解码端裁掉；
5. 按实际解码帧数裁剪多余尾帧、不补少帧，并保留预期 / 实际解码 / 实际编码帧数
   与少帧原因等诊断字段；再交给 ``media_preview`` 统一编码与生成 payload v2
   （带精确有理数 ``source_fps`` 与兼容浮点 ``fps``）。

第一版以 CFR（恒定帧率）为准确支持目标；VFR 视频按平均帧率近似定位，不承诺
帧级精确。Alpha 预览按黑底预乘逐帧合成（不生成整窗口第二份帧序列）；音频不进入
预览，但原始 VIDEO 对象完整透传。
"""

from __future__ import annotations

import logging
from fractions import Fraction

import numpy as np

try:
    from . import media_preview
except ImportError:  # 兼容测试中以顶层模块方式加载本文件
    import media_preview

logger = logging.getLogger(__name__)

# 单侧「解码后 RGB float32 帧张量」估算预算（理论值 N × W × H × 3 × 4 字节）。
# 该预算只用于限制解码张量本身，不等价于整个节点执行的峰值内存上限：
# Alpha 通道、逐帧合成临时数组、NumPy / PyAV 编码缓冲等都会额外占用，因此保留
# 安全余量。A/B 两侧独立计算（一侧 4K 不会收紧另一侧 1080p）。
VIDEO_DECODE_MEMORY_BUDGET_BYTES = 768 * 1024 * 1024
RGB_CHANNELS = 3
FLOAT32_BYTES = 4

# 起点使用精确帧边界（0 容差）：真实 VideoFromFile 以 `frame.pts < start_pts`
# 过滤帧，start_time = offset / fps 落在目标帧 pts 上（取整后仍包含目标帧），
# 且前一帧 pts 明显更小，不会把前一帧带进窗口；因此无需提前 1/4 帧，也就不存在
# 「额外前置帧」无法判定归属的问题。终点保留 1/4 帧容差，避免末帧因浮点取整落到
# end_pts 之外被漏掉；该容差在 CFR 下最多多带回 1 帧尾部帧，由解码端裁掉。
# 如果裁剪结果比预期多出超过 1 帧（或窗口已到视频末尾仍多帧），说明裁剪实现未
# 遵守窗口语义，无法确认首帧位置，返回 frame_position_uncertain 而不是猜测。
DECODE_START_EPSILON_FRAMES = Fraction(0)
DECODE_END_EPSILON_FRAMES = Fraction(1, 4)
MAX_TAIL_EXTRA_FRAMES = 1


class VideoPreviewError(Exception):
    """VIDEO 预览失败（输出透传不受影响）。``code`` 供前端 / 测试区分原因。"""

    def __init__(self, code, message, *, details=None):
        super().__init__(message)
        self.code = str(code)
        self.details = dict(details or {})


def is_video_like(item):
    """判断对象是否具备 ComfyUI VIDEO 的核心鸭子类型接口。"""
    if item is None or isinstance(item, (list, tuple)):
        return False
    try:
        if not callable(getattr(item, "get_components", None)):
            return False
        return any(
            callable(getattr(item, name, None))
            for name in ("get_frame_count", "get_frame_rate", "as_trimmed")
        )
    except Exception:
        return False


def unwrap_single_video(raw, name="video"):
    """解包 INPUT_IS_LIST 的单侧 VIDEO 输入，返回 VIDEO 对象或 None。

    约定：
      - ``None`` / ``[]``：未连接（返回 None）；
      - ``[video]``：单个 VIDEO（ComfyUI 列表包装）；
      - 裸 VIDEO：直接 Python 调用兼容；
      - ``[None]``、多项列表（多 VIDEO / 混合类型）、非 VIDEO 对象：明确抛
        ``ValueError``，不静默取第一个。
    """
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)):
        if len(raw) == 0:
            return None
        if len(raw) > 1:
            kinds = []
            for item in raw:
                if item is None:
                    kinds.append("空")
                elif is_video_like(item):
                    kinds.append("VIDEO")
                else:
                    kinds.append(type(item).__name__)
            raise ValueError(
                f"{name} 每侧只支持单个 VIDEO 对象，但收到 {len(raw)} 个输入元素"
                f"（{', '.join(kinds)}）；多 VIDEO List 与混合输入第一版不支持。"
            )
        item = raw[0]
        if item is None:
            raise ValueError(
                f"{name} 收到空 VIDEO 输入（[None]）；未连接请省略该输入或传入 None。"
            )
        if not is_video_like(item):
            raise ValueError(f"{name} 只接受 VIDEO 输入，收到 {type(item).__name__}。")
        return item
    if not is_video_like(raw):
        raise ValueError(f"{name} 只接受 VIDEO 输入，收到 {type(raw).__name__}。")
    return raw


def read_video_metadata(video):
    """只读轻量元数据：源总帧数、精确源帧率（Fraction）与显示尺寸。"""
    try:
        get_count = getattr(video, "get_frame_count", None)
        if not callable(get_count):
            raise ValueError("缺少 get_frame_count()")
        total = int(get_count())
        if total <= 0:
            raise ValueError(f"帧数必须为正整数，收到 {total}")
    except Exception as exc:
        raise VideoPreviewError(
            "metadata_failed", f"无法读取视频帧数：{exc}"
        ) from exc

    try:
        get_rate = getattr(video, "get_frame_rate", None)
        if not callable(get_rate):
            raise ValueError("缺少 get_frame_rate()")
        fps = media_preview.coerce_positive_fps(get_rate())
    except Exception as exc:
        raise VideoPreviewError(
            "metadata_failed", f"无法读取源视频帧率：{exc}"
        ) from exc

    try:
        get_dims = getattr(video, "get_dimensions", None)
        if not callable(get_dims):
            raise ValueError("缺少 get_dimensions()")
        dims = get_dims()
        if not isinstance(dims, (tuple, list)) or len(dims) != 2:
            raise ValueError(f"尺寸必须是 (width, height)，收到 {dims!r}")
        width, height = int(dims[0]), int(dims[1])
        if width <= 0 or height <= 0:
            raise ValueError(f"尺寸必须为正数，收到 {width}x{height}")
    except Exception as exc:
        raise VideoPreviewError(
            "metadata_failed", f"无法读取视频尺寸：{exc}"
        ) from exc

    return {
        "total_frames": total,
        "fps": fps,
        "width": width,
        "height": height,
    }


def preview_frame_limit(fps):
    """按源帧率沿用现有上限：min(MAX_PREVIEW_FRAMES, floor(MAX_PREVIEW_SECONDS × fps))。"""
    rate = media_preview.coerce_positive_fps(fps)
    seconds_cap = int(Fraction(media_preview.MAX_PREVIEW_SECONDS) * rate)
    return max(1, min(int(media_preview.MAX_PREVIEW_FRAMES), seconds_cap))


def _resource_limit_error(offset, total, width, height, bytes_per_frame, budget):
    return VideoPreviewError(
        "preview_resource_limit",
        f"单帧 RGB float32 解码约 {bytes_per_frame} 字节，已超出单侧预算 "
        f"{budget} 字节；连一帧都无法在预算内预览，未进行解码。",
        details={
            "start": int(offset),
            "total": int(total),
            "expected_frame_count": 0,
            "decoded_frame_count": 0,
            "frame_count": 0,
            "trimmed_tail_frames": 0,
            "duration": 0,
            "truncated": True,
            "width": int(width),
            "height": int(height),
            "bytes_per_frame": int(bytes_per_frame),
            "budget_bytes": int(budget),
        },
    )


def _window_error_details(plan, **overrides):
    details = {
        "start": int(plan["offset"]),
        "total": int(plan["total"]),
        "expected_frame_count": int(plan["expected"]),
        "decoded_frame_count": 0,
        "frame_count": 0,
        "trimmed_tail_frames": 0,
        "duration": 0,
        "truncated": True,
    }
    details.update(overrides)
    return details


def plan_preview_window(
    total_frames,
    fps,
    preview_start,
    width,
    height,
    memory_budget_bytes=None,
):
    """计算单侧预览窗口（不解码）。

    返回包含 ``offset``（0 起全局偏移）、``expected``（预期预览帧数）、``total``、
    ``truncated`` 与 ``decode_start_time`` / ``decode_duration`` 的字典。
    ``preview_start`` 越界时夹到最后一帧；超过帧数 / 时长 / 内存预算时收紧窗口。
    连一帧都放不进预算时抛 ``VideoPreviewError(code="preview_resource_limit")``。
    """
    total = int(total_frames)
    width = int(width)
    height = int(height)
    if total <= 0 or width <= 0 or height <= 0:
        raise VideoPreviewError(
            "invalid_video",
            f"无效的视频元数据：总帧数 {total}，尺寸 {width}x{height}。",
        )
    try:
        rate = media_preview.coerce_positive_fps(fps)
    except ValueError as exc:
        raise VideoPreviewError("metadata_failed", f"无法读取源视频帧率：{exc}") from exc

    try:
        start_value = media_preview.validate_preview_start(preview_start)
    except ValueError as exc:
        raise VideoPreviewError("invalid_preview_start", str(exc)) from exc

    offset = min(max(0, start_value - 1), total - 1)
    frame_limit = preview_frame_limit(rate)
    available = total - offset
    desired = min(available, frame_limit)

    bytes_per_frame = width * height * RGB_CHANNELS * FLOAT32_BYTES
    budget = (
        VIDEO_DECODE_MEMORY_BUDGET_BYTES
        if memory_budget_bytes is None
        else int(memory_budget_bytes)
    )
    max_budget_frames = budget // bytes_per_frame if bytes_per_frame > 0 else 0
    if max_budget_frames < 1:
        raise _resource_limit_error(
            offset, total, width, height, bytes_per_frame, budget
        )

    limit = min(desired, int(max_budget_frames))
    if limit <= 0:
        raise _resource_limit_error(
            offset, total, width, height, bytes_per_frame, budget
        )

    # 解码时间范围（秒）：起点取精确帧边界（不含前一帧）；终点延后 1/4 帧避免
    # 末帧被漏掉，且不超过按元数据推算的源视频末尾（total / fps）。
    decode_start = max(
        Fraction(0), Fraction(offset) - DECODE_START_EPSILON_FRAMES
    ) / rate
    decode_end = min(
        Fraction(total),
        Fraction(offset + limit) + DECODE_END_EPSILON_FRAMES,
    ) / rate
    if decode_end <= decode_start:  # pragma: no cover - 防御性检查
        raise VideoPreviewError(
            "invalid_video", "预览窗口时间范围为空。", details=_window_error_details(
                {"offset": offset, "total": total, "expected": limit}
            ),
        )

    return {
        "offset": int(offset),
        "total": int(total),
        "expected": int(limit),
        "available": int(available),
        "frame_limit": int(frame_limit),
        "truncated": bool(offset > 0 or offset + limit < total),
        "end_clamped": bool(offset + limit >= total),
        "memory_limited": bool(limit < desired),
        "memory_budget_bytes": int(budget),
        "bytes_per_frame": int(bytes_per_frame),
        "fps": rate,
        "preview_start": int(start_value),
        "decode_start_time": decode_start,
        "decode_duration": decode_end - decode_start,
    }


def _to_numpy(value):
    if hasattr(value, "detach"):
        value = value.detach().cpu()
    if hasattr(value, "numpy"):
        value = value.numpy()
    return np.asarray(value)


class _AlphaCompositedFrames:
    """把 RGB 帧与独立 Alpha 逐帧预乘到黑底，不一次性生成整窗口副本。

    构造时只保存 RGB / Alpha 原张量引用与 ``shape``，不分配合成数组；每次
    ``__getitem__`` 才读取单帧并返回该帧的预乘结果，峰值只增加 1 帧临时内存。
    """

    def __init__(self, images, alpha):
        shape = getattr(images, "shape", None)
        if shape is None:
            images = np.asarray(images)
            shape = images.shape
        self._images = images
        self._alpha = alpha
        self.shape = (int(shape[0]), int(shape[1]), int(shape[2]), RGB_CHANNELS)

    def __len__(self):
        return int(self.shape[0])

    def __getitem__(self, index):
        rgb = _to_numpy(self._images[index])
        alpha = _to_numpy(self._alpha[index])
        rgb = np.asarray(rgb, dtype=np.float32)
        if rgb.ndim == 2:
            rgb = rgb[..., None]
        if rgb.shape[-1] == 1:
            rgb = np.repeat(rgb, RGB_CHANNELS, axis=-1)
        elif rgb.shape[-1] > RGB_CHANNELS:
            rgb = rgb[..., :RGB_CHANNELS]
        alpha = np.asarray(alpha, dtype=np.float32)
        if alpha.ndim == 2:
            alpha = alpha[..., None]
        elif alpha.ndim == 3 and alpha.shape[-1] != 1:
            alpha = alpha[..., :1]
        if alpha.ndim != 3 or rgb.shape[:2] != alpha.shape[:2]:
            raise ValueError(
                f"Alpha 尺寸 {alpha.shape} 与帧尺寸 {rgb.shape} 不匹配。"
            )
        return np.ascontiguousarray(rgb * alpha)


def decode_preview_window(video, plan):
    """按 ``plan`` 通过 ``as_trimmed()`` 只解码预览窗口。

    不提供整段 ``get_components()`` 兜底：``as_trimmed`` 不可用 / 返回 None 时抛
    ``trim_unavailable``。起点是精确帧边界，正常不会出现前置帧；终点 1/4 帧容差
    最多多带回 1 帧尾部帧，裁掉并记录 ``trimmed_tail_frames``；如果多出超过 1 帧
    或窗口已覆盖视频末尾仍多帧，无法确认首帧位置，抛 ``frame_position_uncertain``
    （不猜测前置帧数量）。少于预期时保留实际帧数、不补帧。
    """
    as_trimmed = getattr(video, "as_trimmed", None)
    if not callable(as_trimmed):
        raise VideoPreviewError(
            "trim_unavailable",
            "VIDEO 对象不支持 as_trimmed() 裁剪；第一版拒绝整段 get_components() 解码。",
            details=_window_error_details(plan),
        )

    start_time = float(plan["decode_start_time"])
    duration = float(plan["decode_duration"])
    try:
        try:
            trimmed = as_trimmed(start_time, duration, strict_duration=False)
        except TypeError:
            # 兼容只接受位置参数的鸭子类型实现。
            trimmed = as_trimmed(start_time, duration)
    except Exception as exc:
        raise VideoPreviewError(
            "trim_failed",
            f"as_trimmed() 调用失败：{exc}",
            details=_window_error_details(plan),
        ) from exc
    if trimmed is None:
        raise VideoPreviewError(
            "trim_unavailable",
            "as_trimmed() 未返回可裁剪窗口（可能超出可裁剪范围）；未解码整段视频。",
            details=_window_error_details(plan),
        )

    try:
        get_components = getattr(trimmed, "get_components", None)
        if not callable(get_components):
            raise ValueError("裁剪结果缺少 get_components()")
        components = get_components()
        images = getattr(components, "images", None)
        if images is None:
            raise ValueError("视频组件缺少 images")
        shape = getattr(images, "shape", None)
        if shape is None:
            images = np.asarray(images)
            shape = images.shape
        if len(shape) != 4:
            raise ValueError(
                f"解码帧张量必须是 [T, H, W, C]，收到 shape={tuple(shape)}"
            )
    except Exception as exc:
        raise VideoPreviewError(
            "decode_failed",
            f"视频解码失败：{exc}",
            details=_window_error_details(plan),
        ) from exc

    actual_decoded = int(shape[0])
    if actual_decoded <= 0:
        raise VideoPreviewError(
            "decode_failed",
            "视频解码结果为空帧。",
            details=_window_error_details(plan, decoded_frame_count=0),
        )
    expected = int(plan["expected"])
    trimmed_tail = 0
    if actual_decoded > expected:
        extras = actual_decoded - expected
        # 终点容差最多多带 1 帧尾部帧；窗口已到视频末尾（终点无容差）或超出
        # 尾部容差仍多帧时，无法判断多出的帧在头部还是尾部，不猜测裁剪。
        if plan.get("end_clamped") or extras > MAX_TAIL_EXTRA_FRAMES:
            raise VideoPreviewError(
                "frame_position_uncertain",
                f"裁剪结果比预期多 {extras} 帧（预期 {expected} 帧，实际解码 "
                f"{actual_decoded} 帧），无法确认首帧对应源视频第 "
                f"{int(plan['offset']) + 1} 帧；未生成可能错位的预览。",
                details=_window_error_details(
                    plan,
                    decoded_frame_count=actual_decoded,
                    trimmed_tail_frames=0,
                ),
            )
        images = images[:expected]
        trimmed_tail = extras
        actual = expected
    else:
        actual = actual_decoded

    alpha = getattr(components, "alpha", None)
    frames = images
    if alpha is not None:
        try:
            alpha_shape = getattr(alpha, "shape", None)
            if alpha_shape is None:
                alpha = np.asarray(alpha)
                alpha_shape = alpha.shape
            if len(alpha_shape) not in (3, 4) or int(alpha_shape[0]) < actual:
                raise ValueError(
                    f"Alpha 张量 shape={tuple(alpha_shape)} 与 {actual} 帧不匹配"
                )
            alpha = alpha[:actual]
            frames = _AlphaCompositedFrames(images, alpha)
        except Exception as exc:
            raise VideoPreviewError(
                "decode_failed",
                f"Alpha 处理失败：{exc}",
                details=_window_error_details(plan),
            ) from exc

    return {
        "frames": frames,
        "frame_count": actual,
        "decoded_frame_count": actual_decoded,
        "expected_frame_count": expected,
        "trimmed_tail_frames": trimmed_tail,
        "width": int(shape[2]),
        "height": int(shape[1]),
    }


def build_video_side_preview(
    video,
    side,
    preview_start,
    temp_dir=None,
    progress=None,
    memory_budget_bytes=None,
):
    """生成 VIDEO 节点一侧的预览 payload；失败抛 ``VideoPreviewError``。

    ``side`` 只用于文件名与日志（``a`` / ``b``）；原始 VIDEO 对象不会被修改，
    实际解码帧数少于预期时只按实际帧数生成 payload（不补帧）。
    """
    metadata = read_video_metadata(video)
    plan = plan_preview_window(
        metadata["total_frames"],
        metadata["fps"],
        preview_start,
        metadata["width"],
        metadata["height"],
        memory_budget_bytes=memory_budget_bytes,
    )
    decoded = decode_preview_window(video, plan)
    actual = int(decoded["frame_count"])
    if actual < plan["expected"]:
        logger.warning(
            "AdaptiveTile VIDEO %s side preview decoded fewer frames than planned: "
            "start=%d expected=%d actual=%d total=%d; not padding.",
            str(side).upper(), plan["offset"], plan["expected"], actual, plan["total"],
        )
    if plan["memory_limited"]:
        logger.info(
            "AdaptiveTile VIDEO %s side preview window limited by decode memory budget: "
            "expected=%d (< desired=%d) budget=%d bytes start=%d total=%d.",
            str(side).upper(), plan["expected"], min(plan["available"], plan["frame_limit"]),
            plan["memory_budget_bytes"], plan["offset"], plan["total"],
        )

    payload = media_preview.build_window_media(
        decoded["frames"],
        side,
        plan["fps"],
        total=plan["total"],
        start=plan["offset"],
        temp_dir=temp_dir,
        progress=progress,
    )
    if isinstance(payload, dict):
        expected = int(plan["expected"])
        decoded_count = int(decoded.get("decoded_frame_count", actual))
        payload.setdefault("expected_frame_count", expected)
        payload["decoded_frame_count"] = decoded_count
        payload["trimmed_tail_frames"] = int(decoded.get("trimmed_tail_frames", 0))
        shortfall = max(0, expected - actual)
        payload["shortfall_frames"] = int(shortfall)
        if shortfall > 0:
            # 窗口规划已按源视频剩余帧数截断 expected：
            # - expected 覆盖到源视频末尾（offset + expected >= total）仍少帧：
            #   归因于流末尾 / 元数据帧数偏差（end_of_stream）；
            # - 窗口未到末尾却少帧：裁剪 / 解码异常（decode_shortfall）。
            payload["shortfall_reason"] = (
                "end_of_stream"
                if plan["offset"] + plan["expected"] >= plan["total"]
                else "decode_shortfall"
            )
    return payload
