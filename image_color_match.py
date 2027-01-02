"""图像颜色匹配节点：不经过分块，把整张（或整批）图像向参考图做调色。

与分块颜色匹配（AdaptiveTileColorMatch）互补：普通单图 / 单帧链路不需要
Split / Merge，也不需要 tile_info，直接输入源图与参考图即可。逐通道支持：

  - mean_std：均值 / 标准差匹配（Reinhard 式仿射 y = gain * x + bias），
    只校正整体色调、亮度与对比度，尽量保持画面结构，最稳。
  - histogram：逐通道直方图（分位 / CDF）匹配，输出分布更贴近参考图，
    适合源图与参考图内容不同、只追求色彩分布一致的场景；局部反差可能变化。

参考图尺寸与源图不同时会自动缩放到源图尺寸；参考图为单帧时广播到整个
batch，多帧时按序号匹配（数量不一致时循环取帧并在 info 说明）。strength 在
[0, 1] 线性混合；结果截断到 [0, 1] 并在 info 说明。

输入契约：未知 ``method`` 值回退到 ``mean_std`` 并在 ``info`` 中提示（保留既有
API 行为，不抛异常）；非法 ``strength``（非数值 / 超出 [0, 1]）抛 ``ValueError``。
"""

import torch

try:  # 作为包模块（ComfyUI 加载）时
    from .adaptive_tile import _as_image_tensor, _scale_image
    from .node_utils import validate_unit_interval
    from .tile_color_match import _format_ranges, _match_frame
except ImportError:  # 独立脚本 / 单文件测试时
    from adaptive_tile import _as_image_tensor, _scale_image
    from node_utils import validate_unit_interval
    from tile_color_match import _format_ranges, _match_frame

IMAGE_COLOR_MATCH_METHODS = ["mean_std", "histogram"]
REF_SCALE_METHOD = "lanczos"

_METHOD_LABELS = {
    "mean_std": "均值/标准差",
    "histogram": "直方图匹配",
}


def _needs_cpu_float64(device):
    """是否需要把 float64 中间量放到 CPU 计算（仅 MPS 设备为真）。

    MPS 不支持 float64 设备张量；CPU / CUDA 路径保持设备端 float64，结果与 2.9.1
    完全一致。测试可 patch 本函数强制走回退分支（只验证逻辑与数值路径，不等同于
    真实 MPS 硬件验证）。
    """
    return torch.device(device).type == "mps"


def _histogram_match_frame(frame, target, strength, sorted_target=None):
    """把单帧 [1,H,W,C] 向 target 做逐通道分位（直方图）匹配。

    sorted_target 可传入预先排序好的参考图各通道一维张量列表，批量复用。
    通道数不一致时只处理公共通道，多余通道保持原值；超出 [0,1] 的部分
    由调用方统一截断。
    """
    channels = int(frame.shape[-1])
    common = min(channels, int(target.shape[-1]))
    out = frame.clone()
    for c in range(common):
        src_vals = frame[0, ..., c].reshape(-1)
        n = int(src_vals.numel())
        if n == 0:
            continue
        if sorted_target is not None and c < len(sorted_target):
            ref_sorted = sorted_target[c]
        else:
            ref_sorted = target[0, ..., c].reshape(-1).sort().values
        m = int(ref_sorted.numel())
        if m == 0:
            continue
        cpu_float64 = _needs_cpu_float64(src_vals.device)

        if n <= 1:
            idx = torch.full(
                (1,), m // 2, device=src_vals.device, dtype=torch.long
            )
        elif cpu_float64:
            # MPS 回退：float64 分位索引在 CPU 生成后搬回设备。
            pos = torch.arange(n, device="cpu", dtype=torch.float64)
            pos = pos * ((m - 1) / float(n - 1))
            idx = torch.round(pos).long().clamp_(0, m - 1).to(src_vals.device)
        else:
            # 源图第 k 个分位位置映射到参考图同分位处的排序索引。
            pos = torch.arange(n, device=src_vals.device, dtype=torch.float64)
            pos = pos * ((m - 1) / float(n - 1))
            idx = torch.round(pos).long().clamp_(0, m - 1)

        # 一次排序同时拿到有序值与索引（与 argsort 同代价，免去额外 gather）。
        sorted_src, order = torch.sort(src_vals)
        mapped_sorted = ref_sorted[idx]
        if n > 1 and bool((sorted_src[1:] == sorted_src[:-1]).any()):
            # tie 感知：源图同值像素（纯黑背景 / 过曝高光等）排序后顺序任意，
            # 直接映射会落到不同参考分位产生颗粒噪点；同值组内取旧分位映射的均值。
            # 无 tie 时只多一次相邻比较，与旧实现逐位一致。
            if bool(sorted_src[0] == sorted_src[-1]):
                # 全图同一值：单组直接取整体均值，避免整幅分组索引。
                if cpu_float64:
                    mean = mapped_sorted.to(
                        device="cpu", dtype=torch.float64
                    ).mean().to(device=ref_sorted.device, dtype=ref_sorted.dtype)
                    mapped_sorted.fill_(mean)
                else:
                    mapped_sorted.fill_(
                        mapped_sorted.to(torch.float64).mean().to(ref_sorted.dtype)
                    )
            elif cpu_float64:
                # MPS 回退：unique_consecutive 与 float64 组均值均在 CPU 计算，
                # 结果搬回原设备与 ref_sorted.dtype。
                src_cpu = sorted_src.to(device="cpu")
                mapped_cpu = mapped_sorted.to(device="cpu")
                _, inverse, counts = torch.unique_consecutive(
                    src_cpu, return_inverse=True, return_counts=True
                )
                sums = torch.zeros(
                    counts.shape[0], dtype=torch.float64, device="cpu"
                )
                sums.index_add_(0, inverse, mapped_cpu.to(torch.float64))
                grouped = (sums / counts.to(torch.float64)).to(ref_sorted.dtype)
                tie_mask = counts > 1
                merged_cpu = torch.where(
                    tie_mask[inverse], grouped[inverse], mapped_cpu
                )
                mapped_sorted = merged_cpu.to(
                    device=src_vals.device, dtype=ref_sorted.dtype
                )
            else:
                _, inverse, counts = torch.unique_consecutive(
                    sorted_src, return_inverse=True, return_counts=True
                )
                sums = torch.zeros(
                    counts.shape[0], dtype=torch.float64, device=src_vals.device
                )
                sums.index_add_(0, inverse, mapped_sorted.to(torch.float64))
                grouped = (sums / counts.to(torch.float64)).to(ref_sorted.dtype)
                # 仅替换 tie 组（counts > 1），非 tie 组保留旧 mapped_sorted 原值。
                tie_mask = counts > 1
                mapped_sorted = torch.where(
                    tie_mask[inverse], grouped[inverse], mapped_sorted
                )
        mapped = torch.empty_like(src_vals)
        mapped[order] = mapped_sorted
        if strength < 1.0:
            mapped = src_vals + (mapped - src_vals) * strength
        out[0, ..., c] = mapped.reshape(out[0, ..., c].shape)
    return out


def _image_color_match_core(image, reference, method="mean_std", strength=1.0):
    """整图颜色匹配核心实现。

    未知 ``method`` 值回退 ``mean_std`` 并在 ``info`` 中提示（既有契约，不抛异常）；
    非法 ``strength`` 由 ``validate_unit_interval`` 抛 ``ValueError``。
    """
    source = _as_image_tensor(image)
    if reference is None:
        raise ValueError("单图颜色匹配需要接入 reference 参考图。")
    ref = _as_image_tensor(reference)

    batch_size, height, width, channels = (int(v) for v in source.shape)
    ref_h, ref_w = int(ref.shape[1]), int(ref.shape[2])

    strength = validate_unit_interval(strength, "strength")
    resolved = method if method in IMAGE_COLOR_MATCH_METHODS else "mean_std"
    notes = []
    if resolved != method:
        notes.append(f"未知方法 {method}，已回退到 mean_std")

    if strength <= 0.0:
        info = "颜色匹配：关闭 | 强度 0.00 | 未做校正"
        return source, info

    ref_text = f"参考图 {ref_w}x{ref_h}"
    if ref_h != height or ref_w != width:
        ref = _scale_image(ref, width, height, REF_SCALE_METHOD)
        notes.append(f"参考图已缩放到 {width}x{height}")
    ref = ref.to(device=source.device, dtype=source.dtype)

    ref_batch = int(ref.shape[0])
    if ref_batch != 1 and ref_batch != batch_size:
        notes.append(
            f"参考图 batch {ref_batch} 与图像 batch {batch_size} 不一致，按序号循环取参考帧"
        )

    out = source.clone()
    gains = []
    biases = []
    hist_cache = {}

    with torch.no_grad():
        for b in range(batch_size):
            if ref_batch == 1:
                ref_index = 0
            elif b < ref_batch:
                ref_index = b
            else:
                ref_index = b % ref_batch

            frame = source[b:b + 1]
            target = ref[ref_index:ref_index + 1]
            if resolved == "histogram":
                if ref_index not in hist_cache:
                    common = min(channels, int(ref.shape[-1]))
                    hist_cache[ref_index] = [
                        ref[ref_index, ..., c].reshape(-1).sort().values
                        for c in range(common)
                    ]
                out[b:b + 1] = _histogram_match_frame(
                    frame, target, strength, hist_cache[ref_index]
                )
            else:
                corrected, gain, bias = _match_frame(frame, target, strength)
                out[b:b + 1] = corrected
                gains.append(gain)
                biases.append(bias)

        needs_clip = bool(
            torch.any(out < 0.0).item() or torch.any(out > 1.0).item()
        )
        if needs_clip:
            out = torch.clamp(out, 0.0, 1.0)
            notes.append("超出 [0,1] 的数值已截断")

    range_text = _format_ranges(gains, biases)
    info = (
        f"颜色匹配：{_METHOD_LABELS.get(resolved, resolved)}"
        f" | 强度 {strength:.2f} | 图像 {batch_size} 张 | {ref_text}"
        + range_text
    )
    if notes:
        info += " | " + "；".join(notes)
    return out, info


class AdaptiveTileImageColorMatch:
    """图像颜色匹配：单张 / 批量整图向参考图调色，不依赖分块与 tile_info。"""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "image": ("IMAGE",),
                "reference": (
                    "IMAGE",
                    {"tooltip": "参考图：提供目标色调 / 亮度 / 对比度"},
                ),
                "method": (
                    IMAGE_COLOR_MATCH_METHODS,
                    {
                        "default": "mean_std",
                        "tooltip": (
                            "mean_std：逐通道均值 / 标准差匹配，稳、保结构；"
                            "histogram：逐通道直方图（分位）匹配，更贴近参考图的色彩分布"
                        ),
                    },
                ),
                "strength": (
                    "FLOAT",
                    {
                        "default": 1.0,
                        "min": 0.0,
                        "max": 1.0,
                        "step": 0.01,
                        "tooltip": "校正强度：0=关闭，1=完全匹配，中间值线性混合",
                    },
                ),
            },
        }

    RETURN_TYPES = ("IMAGE", "STRING")
    RETURN_NAMES = ("image", "info")
    FUNCTION = "match"
    CATEGORY = "Adaptive Tile"
    DESCRIPTION = (
        "单张 / 批量整图向参考图做颜色匹配（不经过分块），支持均值/标准差与"
        "直方图两种方式；参考图尺寸不同会自动缩放，输出尺寸与输入一致。"
    )
    SEARCH_ALIASES = [
        "color match",
        "image color match",
        "颜色匹配",
        "图像调色",
        "色调匹配",
        "直方图匹配",
    ]

    def match(self, image, reference, method="mean_std", strength=1.0):
        return _image_color_match_core(image, reference, method, strength)
