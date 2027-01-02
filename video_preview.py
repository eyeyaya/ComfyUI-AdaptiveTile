"""VIDEO 预览辅助：有效视频 Adapter、窗口规划、逐帧读取、单帧合成与节点预览构建。

VIDEO 流式链路（2.7.0 起）：

1. ``open_video_adapter(video)`` 按**精确类型**从显式注册表选择 Adapter：
   ``VideoFromFile → StreamSourceAdapter``、``VideoFromComponents → ComponentsAdapter``；
   ``VideoFromList`` 与其他未注册类型返回 ``streaming_unavailable``；
2. ``adapter.metadata()`` 返回有效视频 ``VideoMetadata``（旋转后/裁剪后有效尺寸、
   trim/crop、帧率、Alpha、总帧数与可信度、容器格式）；
3. ``plan_preview_window(metadata, preview_start)`` 统一做 1 起始 → 0 起始转换与
   300 帧 / 30 秒窗口规划，并在解码前做单帧资源预检；
4. ``adapter.iter_frames(start_index, count)`` 逐帧产出 uint8 ``VideoFrame``
   （已按 镜像 → 旋转 → 裁剪 处理），不物化整窗张量、不跨帧保留上一帧缓冲；
5. ``build_video_side_preview`` 逐帧合成 Alpha 后交给
   ``media_preview.build_window_media_stream`` 持续编码并写回诊断字段。
"""

from __future__ import annotations

import io
import logging
import math
import struct
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from fractions import Fraction
from typing import Iterator

import numpy as np

try:
    from . import media_preview
except ImportError:  # 兼容测试中以顶层模块方式加载本文件
    import media_preview

logger = logging.getLogger(__name__)

# 单帧资源预检阈值（2.7.0 阶段 2.4 依据 4K 必过 / 8K 实测数据定稿）。
# 仅用于解码前按解码尺寸拒绝明显超限的源，不是已验证的 RSS 上限：实测峰值还受 FFmpeg
# 解码线程缓冲与 libx264 内部缓冲影响（4K 完整编码增量约 1.07 GiB，8K 约 1.2–1.3 GiB）。
MAX_FRAME_PIXELS = 33_177_600                    # 7680 × 4320（8K UHD）像素上限
MAX_FRAME_WORKING_SET_BYTES = 512 * 1024 * 1024  # 单帧解码 + 预处理估算工作集上限

# 精确帧数白名单：FFmpeg demuxer 名称（不是文件扩展名）。
EXACT_FRAME_COUNT_CONTAINERS = frozenset({"mov"})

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


def preview_frame_limit(fps):
    """按源帧率沿用现有上限：min(MAX_PREVIEW_FRAMES, floor(MAX_PREVIEW_SECONDS × fps))。"""
    rate = media_preview.coerce_positive_fps(fps)
    seconds_cap = int(Fraction(media_preview.MAX_PREVIEW_SECONDS) * rate)
    return max(1, min(int(media_preview.MAX_PREVIEW_FRAMES), seconds_cap))


# ===========================================================================
# VIDEO 流式新链路（2.7.0 起）：Adapter 层 / 窗口规划 / 单帧合成（阶段 2.1）
# ===========================================================================


def is_exact_frame_count_container(format_name):
    """判断 FFmpeg 容器格式名是否属于精确帧数白名单（按逗号拆分 demuxer 别名）。

    ``container.format.name`` 可能为 ``"mov,mp4,m4a,3gp,3g2,mj2"`` 这类逗号分隔别名串；
    白名单成员是 FFmpeg demuxer 名称，不是用户文件扩展名。白名单不扩大。
    """
    if not format_name:
        return False
    names = {name.strip().lower() for name in str(format_name).split(",") if name.strip()}
    return bool(names & EXACT_FRAME_COUNT_CONTAINERS)


@dataclass(frozen=True)
class VideoMetadata:
    kind: str                                   # "file" | "components"
    width: int                                  # 有效显示宽（旋转后、裁剪后）
    height: int                                 # 有效显示高
    decoded_width: int                          # 解码帧显示宽（旋转后、裁剪前）
    decoded_height: int                         # 解码帧显示高（旋转后、裁剪前）
    frame_rate: Fraction                        # 源帧率（精确有理数）
    total_frames: int                           # 有效视频总帧数（可能为估算值）
    total_frames_exact: bool                    # True=可确认的精确计数；False=估算/不可确认
    duration: float                             # 有效视频时长（秒）
    trim_start: float                           # 有效 trim 起点（相对原始流）
    trim_duration: float                        # 有效 trim 时长；0 表示到末尾
    crop_rect: tuple | None                     # (x, y, w, h)，相对已旋转显示坐标系
    rotation_quadrant: int                      # 0..3
    mirrored: bool
    has_alpha: bool
    container_format: str | None                # 仅 file 来源（原始 format.name）
    time_base: Fraction | None                  # 仅 file 来源


@dataclass(frozen=True)
class VideoFrame:
    image_rgb: np.ndarray                       # uint8 [H, W, 3] C 连续，已应用旋转/镜像/裁剪
    alpha: np.ndarray | None                    # uint8 [H, W] C 连续（未合成）；无 Alpha 为 None
    width: int                                  # 有效显示宽（= metadata.width）
    height: int                                 # 有效显示高（= metadata.height）
    source_index: int                           # 有效视频内 0 起始帧序号
    pts: int | None                             # 容器原始 pts（未减 trim 起点；合成时间轴/Components 为 None）
    time: float | None                          # 源时间轴时间戳 − trim 起点（仅诊断；不保证未 trim 首帧为 0；合成时间轴为 None）


@dataclass(frozen=True)
class PreviewPlan:
    start_index: int            # 0 起，有效视频内
    expected_frame_count: int   # min(total - start_index, preview_frame_limit(fps))
    total: int                  # metadata.total_frames（可能为估算值）
    total_frames_exact: bool
    fps: Fraction               # 源帧率（精确有理数）
    preview_start: int          # 1 起用户值（已校验）
    available: int              # total - start_index
    frame_limit: int            # preview_frame_limit(fps)
    truncated: bool             # 兼容字段（基于 metadata total，不代表实际存在未预览帧）
    end_clamped: bool           # start_index + expected_frame_count >= total


def _meta_failed(reason, message):
    return VideoPreviewError("metadata_failed", message, details={"reason": reason})


def _invalid_video(message):
    return VideoPreviewError("invalid_video", message)


def validate_frame_geometry(frame, metadata):
    """固定不变量：帧 RGB / Alpha shape、dtype 与 metadata 有效尺寸严格一致。"""
    expected_rgb = (int(metadata.height), int(metadata.width), 3)
    rgb = frame.image_rgb
    if (
        not isinstance(rgb, np.ndarray)
        or rgb.dtype != np.uint8
        or rgb.shape != expected_rgb
        or not rgb.flags["C_CONTIGUOUS"]
    ):
        actual = f"shape={getattr(rgb, 'shape', None)}, dtype={getattr(rgb, 'dtype', None)}"
        raise VideoPreviewError(
            "decode_failed",
            f"解码帧 RGB 与有效视频元数据不一致：期望 shape={expected_rgb} uint8 C 连续，实际 {actual}。",
        )
    if frame.alpha is not None:
        expected_alpha = (int(metadata.height), int(metadata.width))
        alpha = frame.alpha
        if (
            not isinstance(alpha, np.ndarray)
            or alpha.dtype != np.uint8
            or alpha.shape != expected_alpha
            or not alpha.flags["C_CONTIGUOUS"]
        ):
            raise VideoPreviewError(
                "decode_failed",
                f"解码帧 Alpha 与有效视频元数据不一致：期望 shape={expected_alpha} uint8 C 连续，"
                f"实际 shape={getattr(alpha, 'shape', None)}, dtype={getattr(alpha, 'dtype', None)}。",
            )


class VideoFrameAdapter(ABC):
    """有效视频适配器基类；内置 Adapter 不持有跨调用容器句柄。"""

    @abstractmethod
    def metadata(self) -> VideoMetadata: ...

    @abstractmethod
    def iter_frames(self, start_index: int, count: int) -> Iterator[VideoFrame]:
        """从有效视频第 start_index 帧（0 起）开始最多产出 count 帧。

        允许少于 count（EOF），不补帧、不重复帧。生成器提前关闭或异常时释放资源。
        """

    def close(self) -> None:
        return None

    def __enter__(self) -> "VideoFrameAdapter":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


_ADAPTER_UNREGISTERED = object()
ADAPTER_REGISTRY: dict[type, type[VideoFrameAdapter] | None] = {}


def register_video_adapter(video_cls, adapter_cls):
    """显式注册 VIDEO 精确类型 → Adapter 类（或 None 表示明确不支持）。"""
    if not isinstance(video_cls, type):
        raise TypeError(f"video_cls 必须是类型对象，收到 {video_cls!r}")
    if adapter_cls is not None:
        if not isinstance(adapter_cls, type) or not issubclass(adapter_cls, VideoFrameAdapter):
            raise TypeError("adapter_cls 必须是 VideoFrameAdapter 的子类或 None")
    ADAPTER_REGISTRY[video_cls] = adapter_cls


def _register_builtin_adapters():
    try:
        from comfy_api.latest import InputImpl
    except Exception:  # 缺少 ComfyUI 时内置表为空，不影响测试显式注册
        return
    builtins = (
        ("VideoFromFile", StreamSourceAdapter),
        ("VideoFromComponents", ComponentsAdapter),
        ("VideoFromList", None),
    )
    for name, adapter_cls in builtins:
        video_cls = getattr(InputImpl, name, None)
        if isinstance(video_cls, type) and video_cls not in ADAPTER_REGISTRY:
            ADAPTER_REGISTRY[video_cls] = adapter_cls


def open_video_adapter(video):
    """按精确类型选择并构造 Adapter；不支持类型抛 ``streaming_unavailable``。"""
    video_cls = type(video)
    if video_cls not in ADAPTER_REGISTRY:
        _register_builtin_adapters()
    adapter_cls = ADAPTER_REGISTRY.get(video_cls, _ADAPTER_UNREGISTERED)
    type_name = video_cls.__name__
    if adapter_cls is _ADAPTER_UNREGISTERED:
        raise VideoPreviewError(
            "streaming_unavailable",
            f"VIDEO 类型 {type_name} 未注册流式适配器；当前仅支持 VideoFromFile 与 "
            f"VideoFromComponents（VideoFromList 及其他类型暂不支持）。",
            details={"video_type": type_name},
        )
    if adapter_cls is None:
        raise VideoPreviewError(
            "streaming_unavailable",
            f"VIDEO 来源 {type_name} 暂不支持流式预览（例如 CreateVideo 的 codec 非 \"none\" "
            f"时输出为 VideoFromList）；请改用 CreateVideo 的默认 codec=\"none\"（输出 "
            f"VideoFromComponents），或先将视频保存为文件后用 LoadVideo 加载。",
            details={"video_type": type_name},
        )
    return adapter_cls(video)


def _rotation_quadrant(frame):
    return int(round(frame.rotation // 90)) % 4 if frame.rotation else 0


class _OrientationReader:
    """独立的显示方向读取（复刻 ComfyUI v0.50.0 ``_FrameOrientationReader``）。"""

    def __init__(self):
        self._graph = None
        self._encoder = None
        self._reformatter = None

    def read(self, frame):
        import av
        from av.video.reformatter import VideoReformatter

        if self._graph is None:
            graph = av.filter.Graph()
            graph.threads = 1
            graph.link_nodes(
                graph.add_buffer(template=frame),
                graph.add("sidedata", "mode=select:type=DISPLAYMATRIX"),
                graph.add("buffersink"),
            )
            graph.configure()
            self._graph = graph
        self._graph.push(frame)
        try:
            sample = self._graph.pull()
        except av.error.BlockingIOError:  # 无显示矩阵
            return 0, False
        if self._encoder is None:
            encoder = av.CodecContext.create("tiff", "w")
            encoder.width = encoder.height = 1
            encoder.pix_fmt = "gray"
            encoder.time_base = frame.time_base
            encoder.thread_count = 1
            self._reformatter = VideoReformatter()
            self._encoder = encoder
        sample = self._reformatter.reformat(
            sample, 1, 1, "gray", interpolation="POINT", threads=1
        )
        packet, = self._encoder.encode(sample)
        data = memoryview(packet)
        directory, = struct.unpack_from("<I", data, 4)
        count, = struct.unpack_from("<H", data, directory)
        start = directory + 2
        for tag, value in struct.iter_unpack("<H6xH2x", data[start:start + 12 * count]):
            if tag == 274:
                return _rotation_quadrant(frame), value in (2, 4, 5, 7)
        return 0, False

    def close(self):
        """显式释放 FFmpeg 滤镜图 / 编码器上下文 / reformatter，不依赖 GC 回收 C 层资源。"""
        for name in ("_graph", "_encoder", "_reformatter"):
            obj = getattr(self, name, None)
            setattr(self, name, None)
            closer = getattr(obj, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:
                    logger.warning("AdaptiveTile failed to close _OrientationReader.%s", name, exc_info=True)


def composite_on_black(rgb_u8, alpha_u8):
    """uint8 整数黑底合成：``round(rgb * alpha / 255)``，按行块计算避免整帧 float 中间数组。"""
    rgb = np.asarray(rgb_u8)
    alpha = np.asarray(alpha_u8)
    if rgb.dtype != np.uint8 or rgb.ndim != 3 or rgb.shape[2] != 3:
        raise ValueError(f"rgb_u8 必须是 uint8 [H, W, 3]，收到 shape={rgb.shape} dtype={rgb.dtype}")
    if alpha.dtype != np.uint8 or alpha.shape != rgb.shape[:2]:
        raise ValueError(
            f"alpha_u8 必须是 uint8 [H, W] 且与 RGB 匹配，收到 shape={alpha.shape} dtype={alpha.dtype}"
        )
    height, width = rgb.shape[:2]
    out = np.empty_like(rgb)
    block_rows = max(1, 2_000_000 // max(1, width))
    for y0 in range(0, height, block_rows):
        y1 = min(height, y0 + block_rows)
        block = rgb[y0:y1].astype(np.uint16)
        a = alpha[y0:y1, :, None].astype(np.uint16)
        out[y0:y1] = ((block * a + 127) // 255).astype(np.uint8)
        del block, a
    return out


def plan_preview_window(metadata, preview_start):
    """按有效视频元数据规划预览窗口（不解码）；超单帧资源预检上限抛 ``preview_resource_limit``。"""
    if not isinstance(metadata, VideoMetadata):
        raise TypeError(f"metadata 必须是 VideoMetadata，收到 {type(metadata).__name__}")
    total = int(metadata.total_frames)
    width = int(metadata.width)
    height = int(metadata.height)
    decoded_width = int(metadata.decoded_width)
    decoded_height = int(metadata.decoded_height)
    if total <= 0 or width <= 0 or height <= 0 or decoded_width <= 0 or decoded_height <= 0:
        raise _invalid_video(
            f"无效的视频元数据：总帧数 {total}，可见尺寸 {width}x{height}，解码尺寸 {decoded_width}x{decoded_height}。"
        )
    try:
        rate = media_preview.coerce_positive_fps(metadata.frame_rate)
    except ValueError as exc:
        raise _meta_failed("invalid_frame_rate", f"无法读取源视频帧率：{exc}") from exc

    try:
        start_value = media_preview.validate_preview_start(preview_start)
    except ValueError as exc:
        raise VideoPreviewError("invalid_preview_start", str(exc)) from exc

    start_index = min(max(0, start_value - 1), total - 1)
    frame_limit = preview_frame_limit(rate)
    available = total - start_index
    expected = min(available, frame_limit)

    pixels = decoded_width * decoded_height
    factor = 10 if metadata.has_alpha else 6
    estimated_frame_bytes = pixels * factor
    if pixels > MAX_FRAME_PIXELS or estimated_frame_bytes > MAX_FRAME_WORKING_SET_BYTES:
        raise VideoPreviewError(
            "preview_resource_limit",
            f"单帧解码估算工作集约 {estimated_frame_bytes} 字节（{pixels} 像素 × {factor}），"
            f"超过单帧资源预检上限（像素上限 {MAX_FRAME_PIXELS}，估算工作集上限 "
            f"{MAX_FRAME_WORKING_SET_BYTES} 字节）；未进行解码。",
            details={
                "start": int(start_index),
                "total": total,
                "total_frames_exact": bool(metadata.total_frames_exact),
                "expected_frame_count": 0,
                "decoded_frame_count": 0,
                "frame_count": 0,
                "trimmed_tail_frames": 0,
                "duration": 0,
                "truncated": True,
                "width": width,
                "height": height,
                "decoded_width": decoded_width,
                "decoded_height": decoded_height,
                "estimated_frame_bytes": int(estimated_frame_bytes),
                "pixel_limit": int(MAX_FRAME_PIXELS),
                "byte_limit": int(MAX_FRAME_WORKING_SET_BYTES),
            },
        )

    return PreviewPlan(
        start_index=int(start_index),
        expected_frame_count=int(expected),
        total=total,
        total_frames_exact=bool(metadata.total_frames_exact),
        fps=rate,
        preview_start=int(start_value),
        available=int(available),
        frame_limit=int(frame_limit),
        truncated=bool(start_index > 0 or start_index + expected < total),
        end_clamped=bool(start_index + expected >= total),
    )


# ---- 内部：来源打开与流式原始帧迭代 --------------------------------------


def _validate_index_and_count(start_index, count):
    if isinstance(start_index, bool) or not isinstance(start_index, (int, np.integer)) or int(start_index) < 0:
        raise ValueError(f"start_index 必须是非负整数，收到 {start_index!r}")
    if isinstance(count, bool) or not isinstance(count, (int, np.integer)) or int(count) < 0:
        raise ValueError(f"count 必须是非负整数，收到 {count!r}")


def _to_exact_seconds(value):
    """秒值转精确 Fraction：Fraction 原样，其他数值经十进制字符串转换。"""
    if isinstance(value, Fraction):
        return value
    return Fraction(str(float(value)))


def fraction_ceil(value):
    """精确向上取整（Fraction，支持负数；不使用 float 除法与 int() 截断）。"""
    value = Fraction(value)
    return -(-value.numerator // value.denominator)


def _resolve_effective_window(trim_start, trim_duration, frame_rate, start_index):
    """统一有效视频窗口（v6 r2）：计数与 iter_frames 共用同一份 Trim 窗口定义。

    返回 ``(trim_start_time, trim_end_time, start_time)``，全部为精确 Fraction 秒；
    ``trim_end_time`` 仅在 ``trim_duration > 0`` 时非 None（到流末尾）。
    """
    trim_start_time = _to_exact_seconds(trim_start)
    if trim_duration is not None and trim_duration > 0:
        trim_end_time = trim_start_time + _to_exact_seconds(trim_duration)
    else:
        trim_end_time = None
    start_time = trim_start_time + Fraction(int(start_index)) / Fraction(frame_rate)
    return trim_start_time, trim_end_time, start_time


def _resolve_pts_bounds(trim_start, trim_duration, frame_rate, start_index, time_base):
    """PTS 时间轴的有效窗口 tick 边界：起点/终点均精确向上取整（v6 r2）。

    纳入条件：``pts >= start_pts`` 且（``end_pts is None`` 或 ``pts < end_pts``），
    终点为独占上界；``end_pts`` 仅在 ``trim_duration > 0`` 时非 None。
    """
    _trim_start_time, trim_end_time, start_time = _resolve_effective_window(
        trim_start, trim_duration, frame_rate, start_index
    )
    time_base = Fraction(time_base)
    start_pts = fraction_ceil(start_time / time_base)
    end_pts = (
        fraction_ceil(trim_end_time / time_base)
        if trim_end_time is not None
        else None
    )
    return start_pts, end_pts


def _missing_pts_error():
    return VideoPreviewError(
        "decode_failed",
        "视频帧缺失 PTS（时间轴中途变化不受支持）",
        details={"reason": "missing_pts_mid_stream"},
    )


def _iter_source_raw_frames(source, trim_start, trim_duration, frame_rate, start_index, count=None):
    """共享解码逻辑：时间轴模式判定 + 有效窗口过滤 + 计数/EOF 停止。

    时间轴模式由从流起点解码的首个视频帧固定（先于任何 seek）：
    - 首帧 ``pts is None`` → 整段合成时间轴 ``t_k = Fraction(k) / frame_rate``
      （不 seek，从流起点顺序解码，产出 ``time_base=None``）；
    - 首帧有 ``pts`` → 整段 PTS 时间轴（``pts >= start_pts`` 且
      ``pts < end_pts``，终点为独占上界；中途出现 ``pts is None`` 报
      ``decode_failed`` / ``missing_pts_mid_stream``，不切换时间轴）。

    产出 ``(av.VideoFrame, time_base | None)``；生成器关闭/异常时容器在 ``finally`` 中关闭。
    PTS 时间轴需要跳过起点（``start_pts != 0``）时先 ``container.seek`` 并刷新解码器
    缓存（``codec_context.flush_buffers``）；seek/flush 失败则关闭旧容器并重开，从头
    顺序解码按 ``pts`` 过滤（仅 seek 不支持/失败时触发的 O(start) 回退），回退重开或
    解码失败报 ``decode_failed`` / ``seek_fallback_failed``。
    """
    import av

    if isinstance(source, io.BytesIO):
        try:
            source.seek(0)
        except Exception as exc:
            raise VideoPreviewError(
                "decode_failed",
                f"视频解码失败：{exc}",
                details={"reason": "unsupported_stream_source"},
            ) from exc
    try:
        container = av.open(source, mode="r")
    except Exception as exc:
        raise VideoPreviewError("decode_failed", f"视频解码失败：{exc}") from exc
    try:
        try:
            if len(container.streams.video) == 0:
                raise ValueError("未找到视频流")
            stream = container.streams.video[0]
            stream.thread_type = "AUTO"
            tb_raw = stream.time_base
            if tb_raw is None:
                raise ValueError("视频流缺少 time_base")
            time_base = Fraction(tb_raw)
            _trim_start_time, trim_end_time, start_time = _resolve_effective_window(
                trim_start, trim_duration, frame_rate, start_index
            )

            def _decoded_frames():
                for packet in container.demux(stream):
                    for frame in packet.decode():
                        yield frame
                        # REV-9：请求下一帧前释放上一帧引用，避免跨 yield 保留解码缓冲。
                        frame = None
                    packet = None

            frames_iter = _decoded_frames()
            mode = None                 # None | "pts" | "synthetic"
            start_pts = None
            end_pts = None
            synthetic_index = 0
            produced = 0
            seek_fallback = False
            while True:
                try:
                    frame = next(frames_iter)
                except StopIteration:
                    return
                if mode is None:
                    if frame.pts is None:
                        mode = "synthetic"
                    else:
                        mode = "pts"
                        start_pts, end_pts = _resolve_pts_bounds(
                            trim_start, trim_duration, frame_rate, start_index, time_base
                        )
                        if start_pts != 0:
                            # 需要从起点 seek：丢弃当前解码会话，重新定位后顺序解码。
                            # P2-10：seek 后刷新解码器缓存（避免残留/乱序帧）；seek 或
                            # flush 失败则关闭并重开容器，从头顺序解码按 pts 过滤。
                            try:
                                frames_iter.close()
                            except Exception:
                                pass
                            try:
                                container.seek(start_pts, stream=stream)
                                codec_context = getattr(stream, "codec_context", None)
                                flush_buffers = getattr(codec_context, "flush_buffers", None)
                                if flush_buffers is not None:
                                    flush_buffers()
                            except Exception as seek_exc:
                                try:
                                    container.close()
                                except Exception:
                                    logger.warning(
                                        "AdaptiveTile failed to close video container",
                                        exc_info=True,
                                    )
                                container = None
                                try:
                                    if isinstance(source, io.BytesIO):
                                        source.seek(0)
                                    container = av.open(source, mode="r")
                                    if len(container.streams.video) == 0:
                                        raise ValueError("未找到视频流")
                                    stream = container.streams.video[0]
                                    stream.thread_type = "AUTO"
                                    tb_raw = stream.time_base
                                    if tb_raw is None:
                                        raise ValueError("视频流缺少 time_base")
                                    time_base = Fraction(tb_raw)
                                    start_pts, end_pts = _resolve_pts_bounds(
                                        trim_start, trim_duration, frame_rate,
                                        start_index, time_base,
                                    )
                                    frames_iter = _decoded_frames()
                                except Exception as reopen_exc:
                                    raise VideoPreviewError(
                                        "decode_failed",
                                        f"视频解码失败：{reopen_exc}",
                                        details={"reason": "seek_fallback_failed"},
                                    ) from reopen_exc
                                seek_fallback = True
                                logger.warning(
                                    "AdaptiveTile video seek failed, falling back to "
                                    "sequential decode: %s",
                                    seek_exc,
                                )
                            else:
                                frames_iter = _decoded_frames()
                            continue
                if mode == "synthetic":
                    current_index = synthetic_index
                    synthetic_index += 1
                    t_k = Fraction(current_index) / Fraction(frame_rate)
                    if t_k < start_time:
                        continue
                    if trim_end_time is not None and t_k >= trim_end_time:
                        return
                    yield frame, None
                    frame = None
                    produced += 1
                    if count is not None and produced >= count:
                        return
                    continue
                if frame.pts is None:
                    raise _missing_pts_error()
                if frame.pts < start_pts:
                    frame = None
                    continue
                if end_pts is not None and frame.pts >= end_pts:
                    return
                yield frame, time_base
                frame = None
                produced += 1
                if count is not None and produced >= count:
                    return
        except VideoPreviewError:
            raise
        except Exception as exc:
            if seek_fallback:
                raise VideoPreviewError(
                    "decode_failed",
                    f"视频解码失败：{exc}",
                    details={"reason": "seek_fallback_failed"},
                ) from exc
            raise VideoPreviewError("decode_failed", f"视频解码失败：{exc}") from exc
    finally:
        if container is not None:
            try:
                container.close()
            except Exception:
                logger.warning("AdaptiveTile failed to close video container", exc_info=True)


def _open_source_container(av_module, source):
    if isinstance(source, io.BytesIO):
        try:
            source.seek(0)
        except Exception as exc:
            raise _meta_failed(
                "unsupported_stream_source",
                f"视频流来源不可读（BytesIO 可能已关闭）：{exc}",
            ) from exc
    container = av_module.open(source, mode="r")
    try:
        video_streams = container.streams.video
        if len(video_streams) == 0:
            raise ValueError("未找到视频流")
        stream = video_streams[0]
    except Exception:
        try:
            container.close()
        except Exception:
            logger.warning("AdaptiveTile failed to close video container", exc_info=True)
        raise
    return container, stream


def _resolve_crop_rect(raw, decoded_width, decoded_height):
    if raw is None:
        return None
    x, y, w, h = raw
    if w <= 0 or h <= 0:
        raise _invalid_video(f"裁剪矩形尺寸必须为正：{(x, y, w, h)}")
    if x < 0 or y < 0 or x + w > decoded_width or y + h > decoded_height:
        # 仅越界夹取分支把起点与尺寸对齐到偶数：兼容 yuv420p 色度半采样与
        # ComfyUI 裁剪的偶数边界；未越界路径保持调用方原始矩形（含奇数）不改动。
        cx = max(0, min(int(x), decoded_width - 1))
        cy = max(0, min(int(y), decoded_height - 1))
        cx -= cx % 2
        cy -= cy % 2
        cw = min(int(w), decoded_width - cx)
        ch = min(int(h), decoded_height - cy)
        cw -= cw % 2
        ch -= ch % 2
        if cw <= 0 or ch <= 0:
            raise _invalid_video(
                f"裁剪矩形越界且夹取后非法：{(x, y, w, h)}，解码尺寸 {decoded_width}x{decoded_height}"
            )
        return (int(cx), int(cy), int(cw), int(ch))
    return (int(x), int(y), int(w), int(h))


class StreamSourceAdapter(VideoFrameAdapter):
    """``VideoFromFile`` 的流式适配器：直接读取流来源，逐帧解码为 uint8。"""

    def __init__(self, video):
        self._video = video
        self._metadata = None

    def close(self) -> None:
        return None

    def _get_source(self):
        get_source = getattr(self._video, "get_stream_source", None)
        if not callable(get_source):
            raise VideoPreviewError(
                "metadata_failed",
                "VIDEO 对象缺少 get_stream_source()，无法读取流来源；不回退 save_to()。",
                details={"reason": "unsupported_stream_source"},
            )
        try:
            source = get_source()
        except Exception as exc:
            raise VideoPreviewError(
                "metadata_failed",
                f"get_stream_source() 调用失败：{exc}",
                details={"reason": "unsupported_stream_source"},
            ) from exc
        if isinstance(source, io.BytesIO):
            try:
                source.seek(0)
            except Exception as exc:
                raise _meta_failed(
                    "unsupported_stream_source",
                    f"视频流来源不可读（BytesIO 可能已关闭）：{exc}",
                ) from exc
            return source
        if isinstance(source, str):
            return source
        raise VideoPreviewError(
            "metadata_failed",
            f"get_stream_source() 返回类型 {type(source).__name__} 不受支持（仅支持路径 str 与 "
            f"io.BytesIO）；不回退 save_to()。",
            details={"reason": "unsupported_stream_source"},
        )

    def _read_trim_window(self):
        get_trim = getattr(self._video, "get_active_trim_window", None)
        if not callable(get_trim):
            raise _meta_failed(
                "missing_trim_api",
                "VIDEO 对象缺少 get_active_trim_window()，无法确认有效裁剪窗口；不按无裁剪处理，"
                "请使用已验证的 ComfyUI 版本。",
            )
        try:
            raw = get_trim()
        except Exception as exc:
            raise _meta_failed(
                "invalid_trim_window", f"get_active_trim_window() 调用失败：{exc}"
            ) from exc
        if not isinstance(raw, (tuple, list)) or len(raw) != 2:
            raise _meta_failed(
                "invalid_trim_window",
                f"get_active_trim_window() 必须返回 (start_time, duration)，收到 {raw!r}",
            )
        if isinstance(raw[0], bool) or isinstance(raw[1], bool):
            raise _meta_failed(
                "invalid_trim_window", f"get_active_trim_window() 返回值不是数值：{raw!r}"
            )
        try:
            start = float(raw[0])
            duration = float(raw[1])
        except (TypeError, ValueError) as exc:
            raise _meta_failed(
                "invalid_trim_window", f"get_active_trim_window() 返回值不是数值：{raw!r}"
            ) from exc
        if not (math.isfinite(start) and math.isfinite(duration)) or start < 0 or duration < 0:
            raise _meta_failed(
                "invalid_trim_window", f"get_active_trim_window() 返回值非法：{raw!r}"
            )
        return start, duration

    def _read_crop_rect(self):
        get_crop = getattr(self._video, "get_active_crop_rect", None)
        if not callable(get_crop):
            raise _meta_failed(
                "missing_crop_api",
                "VIDEO 对象缺少 get_active_crop_rect()，无法确认有效裁剪区域；不按无裁剪处理，"
                "请使用已验证的 ComfyUI 版本。",
            )
        try:
            raw = get_crop()
        except Exception as exc:
            raise _meta_failed(
                "invalid_crop_rect", f"get_active_crop_rect() 调用失败：{exc}"
            ) from exc
        if raw is None:
            return None
        if (
            not isinstance(raw, (tuple, list))
            or len(raw) != 4
            or any(isinstance(v, bool) or not isinstance(v, (int, np.integer)) for v in raw)
        ):
            raise _meta_failed(
                "invalid_crop_rect",
                f"get_active_crop_rect() 必须返回 None 或 (x, y, w, h) 整数四元组，收到 {raw!r}",
            )
        return tuple(int(v) for v in raw)

    def _stream_count_frames(self, source, trim_start, trim_duration, frame_rate):
        """帧解码流式计数回退（步骤 3）：返回 ``(count, exact)``。

        与 ``iter_frames`` 共用同一有效窗口逻辑（``_iter_source_raw_frames``：
        时间轴模式判定、trim 起点/终点过滤、合成时间轴）；正常遍历完有效窗口
        （到达 trim 终点或流末尾 EOF）才 ``exact=True``；任一路径异常都抛
        ``metadata_failed``（``stream_count_failed``），不返回部分计数。
        """
        started = time.perf_counter()
        try:
            count = 0
            frame_iter = _iter_source_raw_frames(
                source, trim_start, trim_duration, frame_rate, 0, count=None
            )
            try:
                for _frame, _time_base in frame_iter:
                    count += 1
                    _frame = None
            finally:
                close = getattr(frame_iter, "close", None)
                if callable(close):
                    close()
            exact = True
            mode = "frames"
        except VideoPreviewError as exc:
            raise _meta_failed("stream_count_failed", f"流式帧计数失败：{exc}") from exc
        except Exception as exc:
            raise _meta_failed("stream_count_failed", f"流式帧计数失败：{exc}") from exc
        elapsed = time.perf_counter() - started
        logger.warning(
            "AdaptiveTile VIDEO metadata streaming frame count fallback: counted=%d mode=%s elapsed=%.3fs "
            "(missing container frame count/duration).",
            count, mode, elapsed,
        )
        return count, exact

    def metadata(self):
        if self._metadata is not None:
            return self._metadata
        try:
            import av
        except Exception as exc:
            raise _meta_failed("pyav_unavailable", f"缺少 PyAV，无法读取视频元数据：{exc}") from exc

        source = self._get_source()
        trim_start, trim_duration = self._read_trim_window()
        crop_raw = self._read_crop_rect()
        try:
            container, stream = _open_source_container(av, source)
        except VideoPreviewError:
            raise
        except Exception as exc:
            raise _meta_failed("open_failed", f"无法打开视频容器：{exc}") from exc

        first_frame = None
        try:
            try:
                container_format = container.format.name if container.format is not None else None
                stream_frames = int(stream.frames) if stream.frames else 0
                stream_duration = stream.duration
                average_rate = stream.average_rate
                container_duration = container.duration
                video_stream_count = len(container.streams.video)
                raw_width = int(stream.width or 0)
                raw_height = int(stream.height or 0)
                tb_raw = stream.time_base
                if tb_raw is None:
                    raise _meta_failed("time_base_missing", "视频流缺少 time_base。")
                time_base = Fraction(tb_raw)

                try:
                    first_frame = next(container.decode(stream), None)
                except Exception as exc:
                    raise _meta_failed(
                        "first_frame_failed", f"读取首帧方向/Alpha 失败：{exc}"
                    ) from exc
                if first_frame is None:
                    raise _invalid_video("视频没有可解码帧。")
                orientation_reader = _OrientationReader()
                try:
                    rotation_quadrant, mirrored = orientation_reader.read(first_frame)
                    has_alpha = any(
                        bool(getattr(comp, "is_alpha", False))
                        for comp in first_frame.format.components
                    )
                except Exception as exc:
                    raise _meta_failed(
                        "orientation_failed", f"读取显示方向失败：{exc}"
                    ) from exc
                finally:
                    orientation_reader.close()
            except VideoPreviewError:
                raise
            except Exception as exc:
                raise _meta_failed("read_failed", f"无法读取视频元数据：{exc}") from exc
        finally:
            first_frame = None
            try:
                container.close()
            except Exception:
                logger.warning("AdaptiveTile failed to close container after metadata", exc_info=True)

        if raw_width <= 0 or raw_height <= 0:
            raise _invalid_video(f"无效的视频尺寸：{raw_width}x{raw_height}。")
        decoded_width, decoded_height = raw_width, raw_height
        if rotation_quadrant in (1, 3):
            decoded_width, decoded_height = raw_height, raw_width
        crop_rect = _resolve_crop_rect(crop_raw, decoded_width, decoded_height)
        if crop_rect is not None:
            width, height = crop_rect[2], crop_rect[3]
        else:
            width, height = decoded_width, decoded_height
        if width <= 0 or height <= 0:
            raise _invalid_video(f"无效的有效视频尺寸：{width}x{height}。")

        # 源时长 source_duration：仅容器/流元数据实际观测（v6 r2），供计数优先级 2 判定。
        source_duration = None
        if stream_duration is not None:
            try:
                source_duration = float(Fraction(stream_duration) * time_base)
            except Exception:
                source_duration = None
        if source_duration is None and container_duration is not None and video_stream_count == 1:
            try:
                source_duration = float(container_duration / av.time_base)
            except Exception:
                source_duration = None
        if source_duration is not None and (
            not math.isfinite(source_duration) or source_duration < 0
        ):
            raise _meta_failed(
                "invalid_duration",
                f"视频时长非法：{source_duration!r}（stream.duration={stream_duration!r}）",
            )

        rate = None
        if average_rate:
            try:
                rate = media_preview.coerce_positive_fps(Fraction(average_rate))
            except Exception:
                rate = None
        if rate is None and stream_frames > 0 and source_duration and source_duration > 0:
            try:
                rate = media_preview.coerce_positive_fps(
                    Fraction(stream_frames / source_duration).limit_denominator()
                )
            except Exception:
                rate = None
        estimated_rate = rate
        frame_rate = rate if rate is not None else Fraction(1)

        # 有效时长（VideoMetadata.duration）：source_duration 可用时按 trim 裁剪；
        # source_duration 缺失且带 trim 时取 trim_duration（仅展示/合成时间轴终点，
        # 不表示源时长可用，不得据此进入计数步骤 2）。
        duration = None
        if source_duration is not None:
            if trim_duration > 0:
                duration = min(trim_duration, max(0.0, source_duration - trim_start))
            else:
                duration = max(0.0, source_duration - trim_start)
        elif trim_duration > 0:
            duration = float(trim_duration)

        trim_active = trim_start != 0 or trim_duration != 0
        total = None
        exact = False
        if not trim_active and stream_frames > 0:
            # 步骤 1：可信精确帧数（仅 mov 白名单标 exact=True）
            total = int(stream_frames)
            exact = is_exact_frame_count_container(container_format)
        elif source_duration is not None and estimated_rate is not None:
            # 步骤 2：源时长 + 帧率元数据估算（不解码；仅 trim_duration 得到的有效时长不进入）
            if duration is None or duration <= 0:
                raise _invalid_video("视频没有有效帧。")
            total = max(1, int(round(duration * float(estimated_rate))))
            exact = False
        else:
            # 步骤 3：帧解码流式计数回退（与 iter_frames 同一有效窗口 helper）
            total, exact = self._stream_count_frames(
                source, trim_start, trim_duration, frame_rate
            )
            if total <= 0:
                raise _invalid_video("视频没有有效帧。")
        if duration is None:
            duration = float(Fraction(int(total)) / frame_rate)

        metadata = VideoMetadata(
            kind="file",
            width=int(width),
            height=int(height),
            decoded_width=int(decoded_width),
            decoded_height=int(decoded_height),
            frame_rate=frame_rate,
            total_frames=int(total),
            total_frames_exact=bool(exact),
            duration=float(duration),
            trim_start=float(trim_start),
            trim_duration=float(trim_duration),
            crop_rect=crop_rect,
            rotation_quadrant=int(rotation_quadrant),
            mirrored=bool(mirrored),
            has_alpha=bool(has_alpha),
            container_format=container_format,
            time_base=time_base,
        )
        self._metadata = metadata
        return metadata

    def iter_frames(self, start_index, count):
        _validate_index_and_count(start_index, count)
        metadata = self._metadata if self._metadata is not None else self.metadata()
        if int(count) == 0:
            return iter(())
        return self._generate_frames(metadata, int(start_index), int(count))

    def _generate_frames(self, metadata, start_index, count):
        source = self._get_source()
        apng = metadata.container_format == "apng"
        reader = _OrientationReader() if apng else None
        produced = 0
        raw_iter = _iter_source_raw_frames(
            source,
            metadata.trim_start,
            metadata.trim_duration,
            metadata.frame_rate,
            start_index,
            count=count,
        )
        try:
            for raw_frame, time_base in raw_iter:
                try:
                    alpha_channel = any(
                        bool(getattr(comp, "is_alpha", False))
                        for comp in raw_frame.format.components
                    )
                    if alpha_channel:
                        array = raw_frame.to_ndarray(format="rgba")
                        rgb = array[..., :3]
                        alpha = array[..., 3]
                    else:
                        rgb = raw_frame.to_ndarray(format="rgb24")
                        alpha = None
                    if apng:
                        rotation_quadrant, mirrored = reader.read(raw_frame)
                    else:
                        rotation_quadrant = metadata.rotation_quadrant
                        mirrored = metadata.mirrored
                    if mirrored:
                        rgb = rgb[::-1]
                        if alpha is not None:
                            alpha = alpha[::-1]
                    if rotation_quadrant:
                        rgb = np.rot90(rgb, k=rotation_quadrant)
                        if alpha is not None:
                            alpha = np.rot90(alpha, k=rotation_quadrant)
                    if metadata.crop_rect is not None:
                        cx, cy, cw, ch = metadata.crop_rect
                        rgb = rgb[cy:cy + ch, cx:cx + cw]
                        if alpha is not None:
                            alpha = alpha[cy:cy + ch, cx:cx + cw]
                    image_rgb = np.ascontiguousarray(rgb)
                    alpha_out = None if alpha is None else np.ascontiguousarray(alpha)
                    if time_base is None:
                        # 合成时间轴模式（首帧无 pts）：pts/time 均为 None，不合成诊断时间
                        pts = None
                        frame_time = None
                    else:
                        pts = int(raw_frame.pts) if raw_frame.pts is not None else None
                        # REV-4：源时间轴时间戳 − trim 起点，仅诊断用途；不保证未 trim 首帧为 0
                        frame_time = (
                            float(pts * time_base) - metadata.trim_start
                            if pts is not None
                            else None
                        )
                    frame = VideoFrame(
                        image_rgb=image_rgb,
                        alpha=alpha_out,
                        width=metadata.width,
                        height=metadata.height,
                        source_index=start_index + produced,
                        pts=pts,
                        time=frame_time,
                    )
                    validate_frame_geometry(frame, metadata)
                except VideoPreviewError:
                    raise
                except Exception as exc:
                    raise VideoPreviewError(
                        "decode_failed",
                        f"视频解码失败：{exc}",
                        details={"start": start_index, "source_index": start_index + produced},
                    ) from exc
                produced += 1
                yield frame
                # REV-9：yield 后释放上一帧全部局部引用（含 RGBA 整帧缓冲与原始帧）。
                frame = None
                image_rgb = None
                alpha_out = None
                rgb = None
                alpha = None
                array = None
                raw_frame = None
        finally:
            try:
                raw_iter.close()
            except Exception:
                pass
            if reader is not None:
                reader.close()


def _shape_of(value):
    shape = getattr(value, "shape", None)
    if shape is None:
        shape = np.asarray(value).shape
    return tuple(int(dim) for dim in shape)


def _classify_dtype(value):
    dtype = getattr(value, "dtype", None)
    if dtype is None:
        try:
            dtype = np.asarray(value).dtype
        except Exception:
            return None
    if isinstance(dtype, np.dtype):
        if dtype == np.uint8:
            return "uint8"
        if dtype.kind == "f":
            return "float"
        return None
    name = str(dtype)
    if name in ("uint8", "torch.uint8"):
        return "uint8"
    if name in (
        "float16", "float32", "float64", "bfloat16",
        "torch.float16", "torch.float32", "torch.float64", "torch.bfloat16",
    ):
        return "float"
    return None


def _component_to_uint8(value):
    """单帧切片转 uint8：浮点 [0,1] 用 clip + rint(x*255)，uint8 原值；不做整段复制。"""
    if hasattr(value, "detach"):
        value = value.detach()
        name = str(value.dtype)
        if name == "torch.uint8":
            arr = value.cpu().numpy()
        elif name in ("torch.float16", "torch.float32", "torch.float64", "torch.bfloat16"):
            arr = value.cpu().float().numpy()
        else:
            raise ValueError(f"不支持的帧 dtype：{name}")
    else:
        arr = np.asarray(value)
    if arr.dtype == np.uint8:
        return np.ascontiguousarray(arr)
    if arr.dtype.kind == "f":
        arr32 = np.array(arr, dtype=np.float32, copy=True)
        np.nan_to_num(arr32, copy=False, nan=0.0, posinf=1.0, neginf=0.0)
        np.clip(arr32, 0.0, 1.0, out=arr32)
        arr32 *= 255.0
        np.rint(arr32, out=arr32)
        return np.ascontiguousarray(arr32.astype(np.uint8))
    raise ValueError(f"不支持的帧 dtype：{arr.dtype}")


class ComponentsAdapter(VideoFrameAdapter):
    """``VideoFromComponents`` 的流式适配器：逐帧切片读取 Tensor 输入。

    REV-10：实例不保存 ``images`` / ``alpha`` 张量引用（不克隆输入）；``metadata()``
    仅用局部引用校验，``iter_frames`` 生成器内按需调用 ``get_components()`` 并在
    ``finally`` 释放，``close()`` 幂等并清空缓存引用。
    """

    def __init__(self, video):
        self._video = video
        self._metadata = None

    def close(self) -> None:
        self._video = None
        self._metadata = None

    def metadata(self):
        if self._metadata is not None:
            return self._metadata
        if self._video is None:
            raise _meta_failed("components_unavailable", "VIDEO 适配器已关闭，无法读取视频组件。")
        get_components = getattr(self._video, "get_components", None)
        if not callable(get_components):
            raise _meta_failed("components_unavailable", "VIDEO 对象缺少 get_components()。")
        try:
            components = get_components()
        except Exception as exc:
            raise _meta_failed("components_unavailable", f"无法读取视频组件：{exc}") from exc
        images = getattr(components, "images", None)
        alpha = getattr(components, "alpha", None)
        if images is None:
            raise _invalid_video("视频组件缺少 images。")
        try:
            shape = _shape_of(images)
        except Exception as exc:
            raise _invalid_video(f"无法读取 images 形状：{exc}") from exc
        if len(shape) != 4:
            raise _invalid_video(f"images 必须是 [T, H, W, C]，收到 shape={shape}")
        total, height, width, channels = shape
        if total <= 0 or height <= 0 or width <= 0:
            raise _invalid_video(f"无效的视频尺寸/帧数：T={total}, {width}x{height}")
        if channels not in (3, 4):
            raise _invalid_video(
                f"images 通道数仅支持 3（RGB）或 4（RGBA），收到 C={channels}"
            )
        rgb_kind = _classify_dtype(images)
        if rgb_kind is None:
            raise _invalid_video(
                f"images dtype 不受支持（仅支持浮点 [0,1] 与 uint8）：{getattr(images, 'dtype', type(images).__name__)}"
            )
        alpha_mode = "none"
        alpha_kind = rgb_kind
        if alpha is not None:
            try:
                alpha_shape = _shape_of(alpha)
            except Exception as exc:
                raise _invalid_video(f"无法读取 alpha 形状：{exc}") from exc
            if len(alpha_shape) == 4:
                if alpha_shape[3] != 1 or alpha_shape[:3] != (total, height, width):
                    raise _invalid_video(
                        f"alpha 形状必须为 [T, H, W] 或 [T, H, W, 1] 且与 images 匹配，收到 {alpha_shape}"
                    )
            elif len(alpha_shape) == 3:
                if alpha_shape != (total, height, width):
                    raise _invalid_video(
                        f"alpha 形状必须为 [T, H, W] 或 [T, H, W, 1] 且与 images 匹配，收到 {alpha_shape}"
                    )
            else:
                raise _invalid_video(
                    f"alpha 形状必须为 [T, H, W] 或 [T, H, W, 1]，收到 {alpha_shape}"
                )
            alpha_kind = _classify_dtype(alpha)
            if alpha_kind is None:
                raise _invalid_video(
                    f"alpha dtype 不受支持（仅支持浮点 [0,1] 与 uint8）：{getattr(alpha, 'dtype', type(alpha).__name__)}"
                )
            alpha_mode = "separate"
            if channels == 4:
                logger.warning(
                    "AdaptiveTile Components 同时提供独立 alpha 与 4 通道 images：使用独立 alpha，忽略 images 第 4 通道。"
                )
        elif channels == 4:
            alpha_mode = "fourth"
        try:
            frame_rate = media_preview.coerce_positive_fps(
                getattr(components, "frame_rate", None)
            )
        except Exception as exc:
            raise _meta_failed("frame_rate_unavailable", f"无法读取 Components 帧率：{exc}") from exc

        metadata = VideoMetadata(
            kind="components",
            width=int(width),
            height=int(height),
            decoded_width=int(width),
            decoded_height=int(height),
            frame_rate=frame_rate,
            total_frames=int(total),
            total_frames_exact=True,
            duration=float(Fraction(int(total)) / frame_rate),
            trim_start=0.0,
            trim_duration=0.0,
            crop_rect=None,
            rotation_quadrant=0,
            mirrored=False,
            has_alpha=bool(alpha_mode != "none"),
            container_format=None,
            time_base=None,
        )
        self._metadata = metadata
        return metadata

    def iter_frames(self, start_index, count):
        _validate_index_and_count(start_index, count)
        metadata = self._metadata if self._metadata is not None else self.metadata()
        if int(count) == 0:
            return iter(())
        return self._generate_frames(metadata, int(start_index), int(count))

    def _generate_frames(self, metadata, start_index, count):
        total = metadata.total_frames
        begin = min(max(0, start_index), total)
        end = min(total, begin + count)
        if begin >= end:
            return
        fps_float = float(metadata.frame_rate)
        components = None
        images = None
        alpha = None
        frame = None
        try:
            try:
                video = self._video
                get_components = getattr(video, "get_components", None) if video is not None else None
                if not callable(get_components):
                    raise ValueError("VIDEO 对象缺少 get_components()")
                components = get_components()
                images = getattr(components, "images", None)
                alpha = getattr(components, "alpha", None)
                if images is None:
                    raise ValueError("视频组件缺少 images")
                image_shape = _shape_of(images)
                alpha_mode = "separate" if alpha is not None else (
                    "fourth" if len(image_shape) == 4 and image_shape[3] == 4 else "none"
                )
            except Exception as exc:
                raise VideoPreviewError(
                    "decode_failed",
                    f"Components 帧转换失败：{exc}",
                    details={"source_index": begin},
                ) from exc
            for index in range(begin, end):
                try:
                    frame = self._convert_frame(
                        index, metadata, fps_float, images, alpha, alpha_mode
                    )
                except VideoPreviewError:
                    raise
                except Exception as exc:
                    raise VideoPreviewError(
                        "decode_failed",
                        f"Components 帧转换失败：{exc}",
                        details={"source_index": index},
                    ) from exc
                yield frame
                frame = None
        finally:
            # 生成器结束/提前关闭时释放全部输入与帧引用（REV-10 / 规格 §7.2.6–7）。
            frame = None
            images = None
            alpha = None
            components = None

    def _convert_frame(self, index, metadata, fps_float, images, alpha, alpha_mode):
        height, width = metadata.height, metadata.width
        rgb_full = _component_to_uint8(images[index])
        if rgb_full.ndim != 3 or rgb_full.shape[0] != height or rgb_full.shape[1] != width:
            raise ValueError(
                f"images[{index}] shape={rgb_full.shape} 与有效尺寸 {(height, width)} 不一致"
            )
        if alpha_mode == "fourth":
            if rgb_full.shape[2] != 4:
                raise ValueError(
                    f"images[{index}] 应有 4 个通道（第四通道为 Alpha），实际 {rgb_full.shape[2]}"
                )
            rgb = np.ascontiguousarray(rgb_full[..., :3])
            alpha_out = np.ascontiguousarray(rgb_full[..., 3])
        elif alpha_mode == "separate":
            if rgb_full.shape[2] == 4:
                rgb = np.ascontiguousarray(rgb_full[..., :3])
            elif rgb_full.shape[2] == 3:
                rgb = rgb_full
            else:
                raise ValueError(
                    f"images[{index}] 通道数不受支持：{rgb_full.shape[2]}"
                )
            alpha_full = _component_to_uint8(alpha[index])
            if alpha_full.ndim == 3 and alpha_full.shape[2] == 1:
                alpha_full = alpha_full[..., 0]
            if alpha_full.shape != (height, width):
                raise ValueError(
                    f"alpha[{index}] shape={alpha_full.shape} 与有效尺寸 {(height, width)} 不一致"
                )
            alpha_out = np.ascontiguousarray(alpha_full)
        else:
            if rgb_full.shape[2] != 3:
                raise ValueError(
                    f"images[{index}] 应有 3 个通道，实际 {rgb_full.shape[2]}"
                )
            rgb = rgb_full
            alpha_out = None
        frame = VideoFrame(
            image_rgb=np.ascontiguousarray(rgb),
            alpha=alpha_out,
            width=width,
            height=height,
            source_index=index,
            pts=None,
            time=float(index) / fps_float,
        )
        validate_frame_geometry(frame, metadata)
        return frame


def _window_error_details(plan, **overrides):
    """错误 payload details：基于 PreviewPlan 的窗口摘要，可用调用方字段覆盖。"""
    details = {
        "start": int(plan.start_index),
        "total": int(plan.total),
        "total_frames_exact": bool(plan.total_frames_exact),
        "expected_frame_count": int(plan.expected_frame_count),
        "decoded_frame_count": 0,
        "frame_count": 0,
        "trimmed_tail_frames": 0,
        "duration": 0,
        "truncated": True,
    }
    details.update(overrides)
    return details


def _apply_stream_diagnostics(payload, plan, stats, side):
    """写回 VIDEO 诊断字段（仅在``shortfall_frames > 0``时写 ``shortfall_reason``）。

    ``decoded_frame_count`` 始终是实际读取并进入合成的帧数；编码降级（``fallback``）
    或 ``kind="error"`` 时不写 ``shortfall_reason``，避免把编码失败/错误误标为
    ``end_of_stream``。``truncated`` 保持 2.6.0 兼容公式（由 ``build_window_media_stream``
    按实际 ``frame_count`` 计算，基于 metadata ``total``）。
    """
    expected = int(plan.expected_frame_count)
    decoded = int(stats["decoded"])
    payload.setdefault("expected_frame_count", expected)
    # 已知 metadata 的 payload（含降级 PNG 与 error）统一带 total_frames_exact，
    # 与正常完成 payload 保持一致；metadata 阶段失败时无此字段。
    payload.setdefault("total_frames_exact", bool(plan.total_frames_exact))
    payload["decoded_frame_count"] = decoded
    payload["trimmed_tail_frames"] = 0
    shortfall = max(0, expected - decoded)
    payload["shortfall_frames"] = int(shortfall)
    is_plain_error = payload.get("kind") == "error"
    has_fallback = payload.get("fallback") is not None
    if shortfall > 0 and not has_fallback and not is_plain_error:
        payload["shortfall_reason"] = (
            "end_of_stream"
            if plan.start_index + plan.expected_frame_count >= plan.total
            else "decode_shortfall"
        )
    else:
        payload.pop("shortfall_reason", None)
    if shortfall > 0:
        upper_side = str(side).upper()
        if has_fallback:
            # 编码降级：少读的帧是编码失败后提前停读，不是解码短帧或 EOF。
            logger.warning(
                "AdaptiveTile VIDEO %s side preview encoding failed after reading %d/%d frames "
                "(start=%d total=%d); fell back to first-frame PNG, not a decode shortfall.",
                upper_side, decoded, expected, int(plan.start_index), int(plan.total),
            )
        elif is_plain_error:
            logger.warning(
                "AdaptiveTile VIDEO %s side preview ended with error after reading %d/%d frames "
                "(start=%d total=%d code=%s).",
                upper_side, decoded, expected, int(plan.start_index), int(plan.total),
                payload.get("code"),
            )
        else:
            logger.warning(
                "AdaptiveTile VIDEO %s side preview decoded fewer frames than planned: "
                "start=%d expected=%d actual=%d total=%d; not padding.",
                upper_side, int(plan.start_index), expected, decoded, int(plan.total),
            )


def build_video_side_preview(
    video,
    side,
    preview_start,
    temp_dir=None,
    progress=None,
    *,
    crf=media_preview.DEFAULT_CRF,
    run_id=None,
):
    """生成 VIDEO 节点一侧的预览 payload；失败抛 ``VideoPreviewError``。

    VIDEO 流式链路（2.7.0 起）：``open_video_adapter`` → ``metadata`` → ``plan_preview_window`` →
    ``iter_frames``（逐帧 Alpha 黑底合成）→ ``build_window_media_stream``（持续编码，
    不物化整窗帧缓存）。帧源异常原样传播（由 ``video_compare_viewer._build_side``
    转为该侧错误 payload）；编码侧失败由 ``build_window_media_stream`` 降级首帧 PNG。
    返回/异常前 ``with adapter`` 关闭适配器，生成器及其底层资源由流式层关闭。

    ``run_id``（2.9.2）由节点传入执行级 12 位十六进制 ID，A/B 两侧共用同一组临时
    文件名；未传时由 ``build_window_media_stream`` 随机生成。仅内部文件名使用，
    VIDEO payload v3 结构不含 ``run_id`` 字段。
    """
    adapter = open_video_adapter(video)
    with adapter:
        metadata = adapter.metadata()
        plan = plan_preview_window(metadata, preview_start)
        stats = {"decoded": 0}

        def composited_frames():
            frame_iter = None
            try:
                frame_iter = adapter.iter_frames(
                    plan.start_index, plan.expected_frame_count
                )
                for frame in frame_iter:
                    stats["decoded"] += 1
                    rgb = frame.image_rgb
                    if frame.alpha is not None:
                        rgb = composite_on_black(rgb, frame.alpha)
                    yield rgb
                    # REV-9：yield 后释放上一帧引用，再请求下一帧。
                    rgb = None
                    frame = None
            except VideoPreviewError as exc:
                raise VideoPreviewError(
                    exc.code,
                    str(exc),
                    details={
                        **_window_error_details(plan, decoded_frame_count=stats["decoded"]),
                        **exc.details,
                    },
                ) from exc
            except Exception as exc:
                raise VideoPreviewError(
                    "decode_failed",
                    f"视频解码失败：{exc}",
                    details=_window_error_details(plan, decoded_frame_count=stats["decoded"]),
                ) from exc
            finally:
                close = getattr(frame_iter, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        logger.warning(
                            "AdaptiveTile VIDEO %s side failed to close frame iterator",
                            str(side).upper(), exc_info=True,
                        )

        payload = media_preview.build_window_media_stream(
            composited_frames(),
            side,
            metadata.frame_rate,
            total=metadata.total_frames,
            total_frames_exact=metadata.total_frames_exact,
            start=plan.start_index,
            width=metadata.width,
            height=metadata.height,
            expected_frame_count=plan.expected_frame_count,
            temp_dir=temp_dir,
            progress=progress,
            crf=crf,
            run_id=run_id,
        )

        if isinstance(payload, dict):
            empty_window = payload.get("code") == "empty_frames"
            zero_decoded = stats["decoded"] == 0 and plan.expected_frame_count > 0
            if empty_window or zero_decoded:
                raise VideoPreviewError(
                    "decode_failed",
                    "视频解码结果为空帧。",
                    details=_window_error_details(plan, decoded_frame_count=0),
                )
            _apply_stream_diagnostics(payload, plan, stats, side)
        return payload
