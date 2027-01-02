"""
ComfyUI-AdaptiveTile 节点实现：自适应分块、纯切片与几何重建。

职责边界（2.0）：
  - Split / SplitList 只负责按原图几何切出真实切片并生成 tile_info v2，
    不做任何尺寸对齐、缩放或整图预处理；
  - Merge 只根据 tile_info 的原始几何与最终块尺寸重建图像；
  - 模型输入尺寸适配与输出几何恢复由外部适配器负责。

核心公式（与四份参考工作流一致）：
    cols        = min(最大分块数, ceil((W - 标准重叠) / max(1, 标准块边长 - 标准重叠)))
    rows        = min(最大分块数, ceil((H - 标准重叠) / max(1, 标准块边长 - 标准重叠)))
    overlap     = max((W // cols) // 横向重叠除数, (H // rows) // 纵向重叠除数)
    tile_width  = ceil((W + overlap * (cols - 1)) / cols)
    tile_height = ceil((H + overlap * (rows - 1)) / rows)

切块坐标和正弦羽化融合与 ComfyUI 内置节点
SplitImageToTileList / ImageMergeTileList 保持一致。
"""

import math

import torch
from comfy.utils import common_upscale

try:  # 作为包模块（ComfyUI 加载）时
    from . import tile_geometry as _geometry
    from .node_utils import (
        unwrap_single_input as _unwrap_single_input,
        validate_option as _validate_option,
        validate_unit_interval as _validate_unit_interval,
    )
except ImportError:  # 独立脚本 / 单文件测试时
    import tile_geometry as _geometry
    from node_utils import (
        unwrap_single_input as _unwrap_single_input,
        validate_option as _validate_option,
        validate_unit_interval as _validate_unit_interval,
    )

MAX_RESOLUTION = 32768

UPSCALE_METHODS = ["nearest-exact", "bilinear", "area", "bicubic", "lanczos"]
BLEND_MODES = ["sine", "none"]

# Split 名义 overlap 低于该值时提示羽化可能受限。
OVERLAP_HINT_PX = 4

# tile_info v2 的版本号、构造与校验统一由 tile_geometry 定义（纯几何白名单）。
TILE_INFO_VERSION = _geometry.TILE_INFO_VERSION
build_tile_info = _geometry.build_tile_info
validate_tile_info = _geometry.validate_tile_info


def ceil_div(a, b):
    """整数向上取整除法。"""
    b = max(1, int(b))
    return (int(a) + b - 1) // b


def compute_tile_params(
    width,
    height,
    base_tile=1024,
    base_overlap=128,
    max_tiles=3,
    overlap_div_x=8,
    overlap_div_y=8,
):
    """根据原图尺寸计算分块网格参数（纯几何，纯 Python，可单独复用）。

    只决定 cols / rows / overlap / tile_width / tile_height，不对图像做任何
    缩放、对齐或整图预处理；Split 输出的是坐标对应的原始切片。
    """
    width = max(1, int(width))
    height = max(1, int(height))
    base_tile = max(1, int(base_tile))
    base_overlap = max(0, int(base_overlap))
    max_tiles = max(1, int(max_tiles))
    overlap_div_x = max(2, int(overlap_div_x))
    overlap_div_y = max(2, int(overlap_div_y))

    # 标准步长只用于估算网格数量；真正输出块大小会按图像尺寸反推。
    step = max(1, base_tile - base_overlap)
    cols = min(max_tiles, max(1, ceil_div(width - base_overlap, step)))
    rows = min(max_tiles, max(1, ceil_div(height - base_overlap, step)))

    overlap = max((width // cols) // overlap_div_x, (height // rows) // overlap_div_y)
    # overlap 是横纵共用的。极端宽高比下它可能大于较短边，导致 tile_height > height，
    # 切出不足一块的区域并在 merge 端被错误放大。这里把它限制在较短边以内。
    overlap = min(overlap, min(width, height) - 1)
    overlap = max(0, overlap)

    tile_width = max(1, ceil_div(width + overlap * (cols - 1), cols))
    tile_height = max(1, ceil_div(height + overlap * (rows - 1), rows))

    return {
        "source_width": width,
        "source_height": height,
        "base_tile": base_tile,
        "base_overlap": base_overlap,
        "max_tiles": max_tiles,
        "overlap_div_x": overlap_div_x,
        "overlap_div_y": overlap_div_y,
        "cols": cols,
        "rows": rows,
        "overlap": overlap,
        "tile_width": tile_width,
        "tile_height": tile_height,
        # 仅用于信息展示；真正切块时 stride 由 get_grid_coords 用同一公式重算，
        # 且实际网格可能因边缘贴边回退而少于 cols*rows。
        # 0.25*tile 下限并非永不生效：overlap 横纵共用，当 cols != rows 时，
        # 它相对另一轴的 tile 可能超过 75%（例：512x768 时 overlap=256, tile_h=288）。
        "stride_x": round(max(tile_width * 0.25, tile_width - overlap)),
        "stride_y": round(max(tile_height * 0.25, tile_height - overlap)),
    }


def get_grid_coords(width, height, tile_width, tile_height, overlap):
    """与 ComfyUI SplitImageToTileList.get_grid_coords 完全相同的坐标生成逻辑。

    merge 端能复用整块 sine mask 的前提是「每块都是完整 tile」。
    该前提由 compute_tile_params 保证：
      - overlap 已钳制为 < min(width, height)，因此 overlap < width 且 < height；
      - cols=1 时 tile_width = ceil((W + overlap*0)/1) = W；
      - cols>=2 时 tile_width = ceil((W + overlap*(cols-1))/cols) <= W
        （分子 W + overlap*(cols-1) < W + W*(cols-1) = W*cols）。
      同理 tile_height <= height。
    因此贴边回退 x_start = max(0, x_end - tile_width) 永远能给出恰好
    tile_width 的宽度：x=0 时 x_end = min(tile_width, W) = tile_width；
    x>0 且撞到图像右边界时 x_start = W - tile_width，块宽仍为 tile_width。
    不存在不足一块的边缘块，mask 裁剪不会截断羽化梯度。
    """
    coords = []
    stride_x = round(max(tile_width * 0.25, tile_width - overlap))
    stride_y = round(max(tile_height * 0.25, tile_height - overlap))

    y = 0
    while y < height:
        x = 0
        y_end = min(y + tile_height, height)
        y_start = max(0, y_end - tile_height)

        while x < width:
            x_end = min(x + tile_width, width)
            x_start = max(0, x_end - tile_width)
            coords.append((x_start, y_start, x_end, y_end))
            if x_end >= width:
                break
            x += stride_x

        if y_end >= height:
            break
        y += stride_y

    return coords


def _as_image_tensor(image):
    if isinstance(image, torch.Tensor):
        tensor = image
    elif isinstance(image, (list, tuple)):
        if len(image) == 0:
            raise ValueError("输入图像列表为空。")
        tensor = torch.cat(
            [t if isinstance(t, torch.Tensor) else torch.as_tensor(t) for t in image],
            dim=0,
        )
    else:
        raise TypeError("IMAGE 输入必须是 torch.Tensor 或张量列表。")

    if tensor.ndim != 4:
        raise ValueError("IMAGE 必须是 [B, H, W, C] 四维张量。")
    if any(int(v) <= 0 for v in tensor.shape):
        raise ValueError(f"IMAGE 张量各维必须大于 0，收到 {tuple(tensor.shape)}。")
    if not tensor.is_floating_point():
        raise TypeError(
            f"IMAGE 必须是浮点张量（如 float32 / float16 / bfloat16），收到 {tensor.dtype}。"
        )
    return tensor


def _image_frames(image):
    """把 IMAGE 输入拆成逐帧 [1,H,W,C] 视图，不对整批做 cat 复制。

    返回 (frames, shape, device, dtype)。frames 每项都是输入张量的切片视图，
    调用方只读、不要原地修改。batch 张量按帧切片；list 输入按元素展开
    （元素可以是 [1,H,W,C] 或 [B,H,W,C]），让 List 链路在拼接 / 颜色匹配
    阶段不必先拼出一整份分块 batch 再处理。
    """
    if isinstance(image, torch.Tensor):
        if image.ndim != 4:
            raise ValueError("IMAGE 必须是 [B, H, W, C] 四维张量。")
        if int(image.shape[0]) == 0:
            raise ValueError("IMAGE 输入为空（batch 为 0）。")
        if any(int(v) <= 0 for v in image.shape[1:]):
            raise ValueError(f"IMAGE 的高 / 宽 / 通道数必须大于 0，收到 {tuple(image.shape)}。")
        if not image.is_floating_point():
            raise TypeError(
                f"IMAGE 必须是浮点张量（如 float32 / float16 / bfloat16），收到 {image.dtype}。"
            )
        shape = tuple(int(v) for v in image.shape)
        frames = [image[i:i + 1] for i in range(shape[0])]
        return frames, shape, image.device, image.dtype

    if isinstance(image, (list, tuple)):
        if len(image) == 0:
            raise ValueError("输入图像列表为空。")
        frames = []
        spatial = None
        device = None
        dtype = None
        for item in image:
            tensor = item if isinstance(item, torch.Tensor) else torch.as_tensor(item)
            if tensor.ndim != 4:
                raise ValueError("IMAGE 列表中的元素必须是 [B, H, W, C] 四维张量。")
            if any(int(v) <= 0 for v in tensor.shape):
                raise ValueError(
                    f"IMAGE 列表中的元素各维必须大于 0，收到 {tuple(tensor.shape)}。"
                )
            if not tensor.is_floating_point():
                raise TypeError(
                    "IMAGE 列表中的元素必须是浮点张量（如 float32 / float16 / bfloat16），"
                    f"收到 {tensor.dtype}。"
                )
            item_spatial = tuple(int(v) for v in tensor.shape[1:])
            if spatial is None:
                spatial = item_spatial
                device = tensor.device
                dtype = tensor.dtype
            else:
                if item_spatial != spatial:
                    raise ValueError(
                        f"IMAGE 列表中各块尺寸不一致：{spatial} 与 {item_spatial}。"
                    )
                if tensor.device != device:
                    raise ValueError(
                        f"IMAGE 列表中各块设备不一致：{device} 与 {tensor.device}。"
                    )
                if tensor.dtype != dtype:
                    raise ValueError(
                        f"IMAGE 列表中各块 dtype 不一致：{dtype} 与 {tensor.dtype}。"
                    )
            for index in range(int(tensor.shape[0])):
                frames.append(tensor[index:index + 1])
        if not frames:
            raise ValueError("输入图像列表为空。")
        return frames, (len(frames),) + spatial, device, dtype

    raise TypeError("IMAGE 输入必须是 torch.Tensor 或张量列表。")


# tile_info 的构造与校验（v2 白名单、严格网格与覆盖检查）统一在 tile_geometry 中实现，
# 本模块通过 build_tile_info / validate_tile_info 别名复用同一份实现。


def _scale_image(image, width, height, method):
    samples = image.movedim(-1, 1)
    scaled = common_upscale(samples, int(width), int(height), method, "disabled")
    return scaled.movedim(1, -1)


def _describe(params, coords, batch_size):
    actual_cols = len(set(x0 for x0, _, _, _ in coords))
    actual_rows = len(set(y0 for _, y0, _, _ in coords))
    notes = []
    if params["overlap"] == 0:
        notes.append("overlap=0，羽化已禁用")
    elif params["overlap"] < OVERLAP_HINT_PX:
        notes.append(
            f"重叠区域较窄（{params['overlap']}px），接缝羽化可能受限。"
            "建议增大 base_overlap，或减小 overlap_div_x / overlap_div_y。"
        )
    if max(actual_cols, actual_rows) > 2 * max(1, min(actual_cols, actual_rows)):
        notes.append(
            f"宽高比极端，实际网格 {actual_cols}x{actual_rows} 偏离规划，"
            "建议检查 max_tiles/base_tile"
        )
    note_text = (" | " + "；".join(notes)) if notes else ""
    return (
        f"目标 {params['source_width']}x{params['source_height']} | "
        f"规划网格 {params['cols']}x{params['rows']} / 实际网格 {actual_cols}x{actual_rows} | "
        f"实际块 {params['tile_width']}x{params['tile_height']} | "
        f"重叠 {params['overlap']}px | "
        f"规划步长 {params['stride_x']}x{params['stride_y']} | "
        f"共 {len(coords) * batch_size} 块{note_text}"
    )


class AdaptiveTileParams:
    """只计算分块几何参数（网格、块尺寸、重叠、坐标摘要），不做任何图像处理。

    输出端口保持与 1.x 相同的 10 个槽位：索引 3/4 原为 proc_width/proc_height，
    2.0 已移除「处理尺寸」概念，这两个槽位保留为弃用占位（恒返回 0），
    使旧工作流中连接 cols/rows 等后续槽位的连线不会发生索引错位。
    """

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "width": ("INT", {"default": 2048, "min": 1, "max": MAX_RESOLUTION, "step": 1}),
                "height": ("INT", {"default": 2048, "min": 1, "max": MAX_RESOLUTION, "step": 1}),
                "base_tile": ("INT", {"default": 1024, "min": 64, "max": 8192, "step": 1,
                                      "tooltip": "估算网格用的标准块边长，默认 1024"}),
                "base_overlap": ("INT", {"default": 128, "min": 0, "max": 4096, "step": 1,
                                         "tooltip": "估算网格用的标准重叠像素，默认 128"}),
                "max_tiles": ("INT", {"default": 3, "min": 1, "max": 16, "step": 1,
                                      "tooltip": "单边最大分块数，默认 3；显存吃紧可提高到 4"}),
                "overlap_div_x": ("INT", {"default": 8, "min": 2, "max": 64, "step": 1,
                                          "tooltip": "默认 8（约 12.5% 重叠），超大分辨率显存吃紧时可调至 12"}),
                "overlap_div_y": ("INT", {"default": 8, "min": 2, "max": 64, "step": 1,
                                          "tooltip": "默认 8（约 12.5% 重叠），超大分辨率显存吃紧时可调至 12"}),
            }
        }

    RETURN_TYPES = (
        "INT", "INT", "INT", "INT", "INT",
        "INT", "INT", "INT", "INT", "STRING",
    )
    RETURN_NAMES = (
        "tile_width", "tile_height", "overlap",
        "deprecated_proc_width", "deprecated_proc_height",
        "cols", "rows", "tile_count", "planned_grid_cells", "info",
    )
    FUNCTION = "calculate"
    CATEGORY = "Adaptive Tile"
    DESCRIPTION = (
        "只计算分块几何参数。deprecated_proc_width / deprecated_proc_height 为 2.0 "
        "保留的弃用占位输出（恒为 0），模型输入尺寸适配请在外部完成。"
    )

    def calculate(
        self, width, height, base_tile=1024, base_overlap=128,
        max_tiles=3, overlap_div_x=8, overlap_div_y=8,
    ):
        params = compute_tile_params(
            width, height, base_tile, base_overlap,
            max_tiles, overlap_div_x, overlap_div_y,
        )
        coords = get_grid_coords(
            params["source_width"], params["source_height"],
            params["tile_width"], params["tile_height"], params["overlap"],
        )
        actual_cols = len(set(x0 for x0, _, _, _ in coords))
        actual_rows = len(set(y0 for _, y0, _, _ in coords))
        return (
            params["tile_width"],
            params["tile_height"],
            params["overlap"],
            0,
            0,
            actual_cols,
            actual_rows,
            len(coords),
            params["cols"] * params["rows"],
            _describe(params, coords, 1),
        )


class AdaptiveTileSplit:
    """按原图几何切出真实切片，输出可直接送采样器的 IMAGE batch。

    2.0 起只做纯切片：每个 tile 与原图对应坐标区域逐像素一致，不做任何
    对齐、缩放或整图预处理；模型输入尺寸适配请在上游适配器完成。
    """

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "image": ("IMAGE",),
                "base_tile": ("INT", {"default": 1024, "min": 64, "max": 8192, "step": 1,
                                      "tooltip": "估算网格用的标准块边长，默认 1024"}),
                "base_overlap": ("INT", {"default": 128, "min": 0, "max": 4096, "step": 1,
                                         "tooltip": "估算网格用的标准重叠像素，默认 128"}),
                "max_tiles": ("INT", {"default": 3, "min": 1, "max": 16, "step": 1,
                                      "tooltip": "单边最大分块数，默认 3；显存吃紧可提高到 4"}),
                "overlap_div_x": ("INT", {"default": 8, "min": 2, "max": 64, "step": 1,
                                          "tooltip": "默认 8（约 12.5% 重叠），超大分辨率显存吃紧时可调至 12"}),
                "overlap_div_y": ("INT", {"default": 8, "min": 2, "max": 64, "step": 1,
                                          "tooltip": "默认 8（约 12.5% 重叠），超大分辨率显存吃紧时可调至 12"}),
            }
        }

    RETURN_TYPES = ("IMAGE", "TILE_INFO", "STRING")
    RETURN_NAMES = ("tiles", "tile_info", "info")
    FUNCTION = "split"
    CATEGORY = "Adaptive Tile"
    DESCRIPTION = (
        "按原图几何切出自适应分块（真实切片，不做缩放/对齐），"
        "输出 tiles、tile_info v2 与参数摘要。"
    )

    def _split_core(
        self, image, base_tile=1024, base_overlap=128, max_tiles=3,
        overlap_div_x=8, overlap_div_y=8, as_list=False,
    ):
        img = _as_image_tensor(image)
        batch, h, w, channels = img.shape

        params = compute_tile_params(
            w, h, base_tile, base_overlap, max_tiles, overlap_div_x, overlap_div_y,
        )
        coords = get_grid_coords(
            w, h, params["tile_width"], params["tile_height"], params["overlap"],
        )
        if not coords:
            raise ValueError("未能生成任何分块坐标，请检查图像尺寸和分块参数。")

        if as_list:
            # List 模式：每个元素是原图切片视图，ComfyUI 会逐块送下游，
            # 推理阶段显存峰值只取决于单块大小，不额外分配整图副本。
            tiles = []
            for batch_index in range(batch):
                source = img[batch_index:batch_index + 1]
                for x0, y0, x1, y1 in coords:
                    tiles.append(source[:, y0:y1, x0:x1, :])
        else:
            # Batch 模式：一次性送入采样器，速度更快但显存峰值更高。
            tile_tensors = []
            for batch_index in range(batch):
                source = img[batch_index:batch_index + 1]
                for x0, y0, x1, y1 in coords:
                    tile_tensors.append(source[:, y0:y1, x0:x1, :])
            tiles = torch.cat(tile_tensors, dim=0)

        tile_info = build_tile_info(
            w, h, params["tile_width"], params["tile_height"],
            params["overlap"], coords, batch,
        )
        return tiles, tile_info, _describe(params, coords, batch)

    def split(
        self, image, base_tile=1024, base_overlap=128, max_tiles=3,
        overlap_div_x=8, overlap_div_y=8,
    ):
        return self._split_core(
            image, base_tile, base_overlap, max_tiles,
            overlap_div_x, overlap_div_y, as_list=False,
        )


class AdaptiveTileSplitList(AdaptiveTileSplit):
    """与 AdaptiveTileSplit 参数相同，但 tiles 以 Image List 输出。

    下游 VAE Encode / Sampler / VAE Decode 会被 ComfyUI 逐块执行一次，
    显存峰值只取决于单块大小；适合超大分辨率、显存紧张的场景。
    每个元素都是原图对应坐标的切片视图，不做任何缩放。

    拼图请接 AdaptiveTileMerge（统一入口，同时接收 Batch 与 List 输入，数值等价）。

    OUTPUT_IS_LIST 只有 tiles 为 True；tile_info / info 为 False，
    ComfyUI 会把单元素输出切片后传给下游，因此它们对下游仍是单个值。

    注意：RETURN_TYPES 与父类相同（list 与 batch 在类型系统里都是 IMAGE），
    区别仅在 OUTPUT_IS_LIST。请调用 split_list()，不要直接调用父类 split()
    （那会返回 batch 张量而不是 list）。
    """

    OUTPUT_IS_LIST = (True, False, False)
    FUNCTION = "split_list"

    def split_list(
        self, image, base_tile=1024, base_overlap=128, max_tiles=3,
        overlap_div_x=8, overlap_div_y=8,
    ):
        return self._split_core(
            image, base_tile, base_overlap, max_tiles,
            overlap_div_x, overlap_div_y, as_list=True,
        )


OUTPUT_SCALES = _geometry.OUTPUT_SCALES


def _mask_edge_flags(tile_info, regions, bounds=None):
    """根据网格邻接重叠量计算每个 Region 四条边是否启用羽化。

    regions[i]["neighbors"] 只表示「存在正面积重叠」；羽化还需要安全的重叠宽度：
    实际重叠宽度（水平边界）或高度（垂直边界）< 2px 的边界会退化成首尾相接，
    两端为 0 的正弦权重叠加后在该列/行可能得到 0 权重，因此这类边界不启用羽化
    （权重恒为 1），避免出现除零 / 黑边。

    重叠量统一来自 tile_geometry._grid_boundary_overlaps()（按 tile_info 的
    行列网格邻接计算，水平只取 X 重叠、垂直只取 Y 重叠），与 actual_overlap_stats
    共用同一数据源。
    """
    if bounds is None:
        bounds = _geometry._grid_boundary_overlaps(tile_info, regions)
    directional = bounds["directional"]
    flags = []
    for index, region in enumerate(regions):
        neighbors = region["neighbors"]
        overlaps = directional[index]
        flags.append({
            "left": (
                bool(neighbors["left"])
                and overlaps["left"] >= _geometry.MIN_FEATHER_OVERLAP_PX
            ),
            "right": (
                bool(neighbors["right"])
                and overlaps["right"] >= _geometry.MIN_FEATHER_OVERLAP_PX
            ),
            "top": (
                bool(neighbors["top"])
                and overlaps["top"] >= _geometry.MIN_FEATHER_OVERLAP_PX
            ),
            "bottom": (
                bool(neighbors["bottom"])
                and overlaps["bottom"] >= _geometry.MIN_FEATHER_OVERLAP_PX
            ),
        })
    return flags


def _validate_accum_dtype(device, accum_dtype):
    """MPS 不支持 float64 设备张量：拒绝 (mps, float64) 组合并给出明确提示。

    ``accum_dtype = torch.promote_types(input_dtype, torch.float32)`` 只可能是
    float32 / float64；MPS 支持 float16 / bfloat16 / float32 输入 → accum 恒为
    float32。若输入为 float64，在此提前抛错，避免 CPU float64 权重算完后无法搬回。
    """
    if torch.device(device).type == "mps" and accum_dtype == torch.float64:
        raise ValueError(
            "MPS 不支持 float64 累加：请将输入图像转换为 float32 后再执行 Merge。"
        )


def _axis_blend_weights(length, has_low, has_high, device, dtype):
    """生成单轴的正弦羽化曲线。

    - 两侧都有邻接：沿用原 sin(pi * t) 曲线（两端 0、中间 1）；
    - 仅低侧（左/上）有邻接：sin(pi/2 * t)，低端 0、高端 1；
    - 仅高侧（右/下）有邻接：sin(pi/2 * (1 - t))，低端 1、高端 0；
    - 无邻接边：恒为 1，不在图像外边界引入无意义的衰减。

    曲线始终在 CPU 以 float64 计算，再转回目标设备与累加精度：避免 float32 下
    sin(pi) 为极小负数，也避免 MPS 不支持 float64 张量的问题。``dtype`` 来自
    累加精度（float32 / float64；MPS 上仅 float32，见 :func:`_validate_accum_dtype`）。
    """
    if not has_low and not has_high:
        return torch.ones(length, device=device, dtype=dtype)
    t = torch.linspace(0.0, 1.0, length, device="cpu", dtype=torch.float64)
    if has_low and has_high:
        weights = torch.sin(math.pi * t)
    elif has_low:
        weights = torch.sin(0.5 * math.pi * t)
    else:
        weights = torch.sin(0.5 * math.pi * (1.0 - t))
    return weights.to(device=device, dtype=dtype)


def _get_region_mask(
    region_h,
    region_w,
    left,
    right,
    top,
    bottom,
    blend_mode,
    feather_strength,
    device,
    dtype,
    cache,
):
    """按 Region 尺寸与有效邻接边生成并缓存权重 Mask（[1, H, W, 1]，FP32 累加）。"""
    key = (
        int(region_h),
        int(region_w),
        bool(left),
        bool(right),
        bool(top),
        bool(bottom),
        blend_mode,
        float(feather_strength),
        device,
        dtype,
    )
    cached = cache.get(key)
    if cached is not None:
        return cached

    if blend_mode == "none" or feather_strength <= 0.0:
        mask = torch.ones((1, region_h, region_w, 1), device=device, dtype=dtype)
    else:
        x_weights = _axis_blend_weights(region_w, left, right, device, dtype)
        y_weights = _axis_blend_weights(region_h, top, bottom, device, dtype)
        sine_mask = (y_weights[:, None] * x_weights[None, :]).unsqueeze(0).unsqueeze(-1)
        mask = torch.lerp(
            torch.ones_like(sine_mask), sine_mask, float(feather_strength)
        )
    cache[key] = mask
    return mask


_FINITE_CHECK_ROWS = 256  # 合并结果有限性检测的行分块大小（临时值）


def _validate_merge_accumulation(canvas, weights, out_w, out_h, *, chunk_rows=_FINITE_CHECK_ROWS):
    """校验合并累加结果：权重严格为正且有限，canvas 所有通道有限。

    按 batch 与行块分片计算坏点掩码并累计坏点数与包围盒，只保留块内临时 bool 张量，
    避免 8K–16K 画布下分配整幅 `[B,H,W,C]` 布尔掩码；错误文案与全量掩码实现逐字一致。
    """
    height = int(weights.shape[1])
    batch_size = int(weights.shape[0])
    step = int(chunk_rows)
    if step <= 0:
        raise ValueError(f"chunk_rows 必须为正整数，收到 {chunk_rows!r}。")
    bad_pixels = 0
    y_min = y_max = x_min = x_max = None
    for b in range(batch_size):
        for y0 in range(0, height, step):
            y1 = min(height, y0 + step)
            w_chunk = weights[b, y0:y1]
            c_chunk = canvas[b, y0:y1]
            invalid = (
                (~torch.isfinite(w_chunk))
                | (w_chunk <= 0)
                | (~torch.isfinite(c_chunk)).any(dim=-1, keepdim=True)
            )
            if not bool(invalid.any()):
                continue
            indices = invalid.nonzero(as_tuple=False)  # [K, 3]：(行内 y, x, 权重通道 0)
            bad_pixels += int(indices.shape[0])
            ys = indices[:, 0]
            xs = indices[:, 1]
            cy_min = int(ys.min().item())
            cy_max = int(ys.max().item()) + 1
            cx_min = int(xs.min().item())
            cx_max = int(xs.max().item()) + 1
            y_min = cy_min + y0 if y_min is None else min(y_min, cy_min + y0)
            y_max = cy_max + y0 if y_max is None else max(y_max, cy_max + y0)
            x_min = cx_min if x_min is None else min(x_min, cx_min)
            x_max = cx_max if x_max is None else max(x_max, cx_max)
    if bad_pixels == 0:
        return
    raise ValueError(
        f"合并失败：{bad_pixels} 个输出像素权重无效（<= 0 或非有限值）或结果非有限，"
        f"包围盒 x=[{x_min}, {x_max})、y=[{y_min}, {y_max})，"
        f"输出画布 {out_w}x{out_h}。"
        "请检查 tile_info 的块几何与 output_scale 设置。"
    )


def _merge_impl(
    tiles, tile_info, blend_mode="sine", feather_strength=1.0,
    output_scale="split", resample_method="lanczos",
):
    """合并的核心实现，AdaptiveTileMerge 统一入口直接调用。

    通过 ComfyUI 执行时，节点声明 INPUT_IS_LIST = True：Batch 链路的 tiles
    是 `[batch_tensor]`，List 链路是 `[tile1, tile2, ...]`，两种形态在这里
    经 _image_frames 统一为逐帧视图（Batch 输入按帧切片、List 输入按元素展开），
    因此数值结果等价。直接 Python 调用时也兼容裸 `[N,H,W,C]` 张量或 list。
    List 输入按块视图直接累加进画布，不再先 torch.cat 成整批，省掉一整份
    分块 batch 的峰值显存；需要缩放时也逐块进行，画布外只多一块临时张量。

    几何解析统一交给 tile_geometry.resolve_output_geometry()：
      - "split"（默认）：输出原分辨率（scale=1），模型链若改变了块分辨率，
        每块用 resample_method 缩放回自身 Region 尺寸后拼回 source_w x source_h；
      - "auto"：按输入块尺寸与原始块尺寸求统一标量倍率，保留模型输出分辨率；
      - 每块缩放到自己的 Region 尺寸（映射取整后相邻 Region 可能相差 1px），
        不再先缩到统一 out_tile 再裁剪，消除 1px 空隙；
      - Mask 按 Region 尺寸生成并按邻接边羽化（无邻接边权重 1，1px 重叠边界
        不羽化），FP32 累加后严格校验权重为正且有限。
    """
    meta = validate_tile_info(tile_info)
    _validate_option(blend_mode, BLEND_MODES, "blend_mode")
    _validate_option(resample_method, UPSCALE_METHODS, "resample_method")
    feather_strength = _validate_unit_interval(feather_strength, "feather_strength")
    if output_scale is None:
        output_scale = "split"
    _validate_option(output_scale, OUTPUT_SCALES, "output_scale")

    frames, input_shape, device, dtype = _image_frames(tiles)
    count, in_h, in_w, channels = input_shape

    tile_w = meta["tile_width"]
    tile_h = meta["tile_height"]
    overlap = meta["overlap"]
    batch_size = meta["batch_size"]
    coords = meta["coords"]

    expected = batch_size * len(coords)
    if count != expected:
        raise ValueError(
            f"块数量不匹配：收到 {count} 块，但 split 时记录了 "
            f"{expected} 块（原 batch {batch_size} × 位置数 {len(coords)}）。"
            "请确认模型链没有改变 batch 大小或丢弃 / 合并块，且 tile_info "
            "来自同一次 split。"
        )

    geometry = _geometry.resolve_output_geometry(
        meta, in_h, in_w, output_scale, validate=False
    )
    mode = geometry["mode"]
    scale = geometry["scale"]
    out_w = geometry["out_w"]
    out_h = geometry["out_h"]
    regions = geometry["regions"]

    # 至少用 FP32 累加与生成权重：低精度下正弦权重易下溢，且多块重叠会累积误差。
    accum_dtype = torch.promote_types(dtype, torch.float32)
    _validate_accum_dtype(device, accum_dtype)
    canvas = torch.zeros(
        (batch_size, out_h, out_w, channels), device=device, dtype=accum_dtype
    )
    weights = torch.zeros(
        (batch_size, out_h, out_w, 1), device=device, dtype=accum_dtype
    )

    # 单次 Merge 只校验一次 tile_info：几何、羽化边与重叠统计共用同一份
    # 已校验 meta 与同一次 _grid_boundary_overlaps 结果。
    overlap_bounds = _geometry._grid_boundary_overlaps(meta, regions, validate=False)
    edge_flags = _mask_edge_flags(meta, regions, bounds=overlap_bounds)
    overlap_stats = _geometry.actual_overlap_stats(
        meta, regions, validate=False, bounds=overlap_bounds
    )
    mask_cache = {}
    mismatched_regions = sum(
        1 for region in regions
        if in_h != region["h"] or in_w != region["w"]
    )
    resized_any = mismatched_regions > 0
    scaled_tiles = mismatched_regions * batch_size

    index = 0
    with torch.no_grad():
        for batch_index in range(batch_size):
            # 必须只写当前帧的槽位：tile 的 batch 维是 1，若用 canvas[:, ...] +=
            # 会广播到全部 batch，多 batch 拼接时各帧会被混成同一份平均结果。
            slot = slice(batch_index, batch_index + 1)
            for position, region in enumerate(regions):
                tile = frames[index]
                index += 1
                x0 = region["x0"]
                y0 = region["y0"]
                x1 = region["x1"]
                y1 = region["y1"]
                region_h = region["h"]
                region_w = region["w"]

                if int(tile.shape[1]) != region_h or int(tile.shape[2]) != region_w:
                    tile = _scale_image(tile, region_w, region_h, resample_method)

                flags = edge_flags[position]
                mask = _get_region_mask(
                    region_h,
                    region_w,
                    flags["left"],
                    flags["right"],
                    flags["top"],
                    flags["bottom"],
                    blend_mode,
                    feather_strength,
                    device,
                    accum_dtype,
                    mask_cache,
                )
                tile_fp32 = tile.to(accum_dtype)
                canvas[slot, y0:y1, x0:x1, :] += tile_fp32 * mask
                weights[slot, y0:y1, x0:x1, :] += mask

    # 逐像素检查：权重必须严格为正且有限，累加结果也必须是有限值。
    _validate_merge_accumulation(canvas, weights, out_w, out_h)

    # 原地归一化：canvas 与 weights 始终同为 accum_dtype（float32 / float64），
    # 两个操作数 dtype 相同，div_ 的写回 dtype 与非原地除法结果 dtype 一致，
    # 除法完成后才按需转换为输出 dtype。省去一份整画布等大的临时张量。
    canvas.div_(weights)
    merged = canvas if canvas.dtype == dtype else canvas.to(dtype)

    extra = []
    if mode == "auto" and scale != 1.0:
        extra.append(
            f"已按统一倍率 {scale:.4g}x 输出 {out_w}x{out_h}，保留放大模型分辨率"
        )
    if resized_any:
        scaled_text = f"{scaled_tiles}/{expected} 块"
        if mode == "split":
            extra.append(
                f"输入块 {in_h}x{in_w} 已缩放回 {tile_h}x{tile_w}"
                f"（模型链改变了块分辨率，{scaled_text}重采样 {resample_method}）"
            )
        elif scale != 1.0:
            extra.append(
                f"输入块 {in_h}x{in_w} 已按 Region 尺寸缩放"
                f"（auto 取整对齐，{scaled_text}重采样 {resample_method}）"
            )
        else:
            extra.append(
                f"输入块 {in_h}x{in_w} 已按 Region 尺寸缩放"
                f"（{scaled_text}重采样 {resample_method}）"
            )
    if overlap == 0:
        extra.append("overlap=0，无羽化")
    elif not overlap_stats["has_actual_overlap"]:
        extra.append("映射后无实际重叠，接缝羽化未生效")
    elif overlap_stats["has_thin_overlap"]:
        extra.append("映射后实际重叠不足 2px，接缝羽化已退化为均值融合")
    suffix = (" | " + "；".join(extra)) if extra else ""
    info = (
        f"合并 {out_w}x{out_h} | 模式 {blend_mode} | "
        f"羽化强度 {feather_strength:.2f} | 输入块 {expected}{suffix}"
    )
    return merged, info


class AdaptiveTileMerge:
    """按 tile_info 还原图像，融合方式与原版 ImageMergeTileList 一致。

    统一入口：声明 INPUT_IS_LIST = True，同时接收两种 tiles 形态：
      - Batch 链路（AdaptiveTileSplit / ColorMatch 输出）：[batch_tensor]
      - List 链路（AdaptiveTileSplitList / ColorMatch 的逐块输出）：[tile1, tile2, ...]
    tile_info 等单值参数在 INPUT_IS_LIST 下会被包成单元素 list，入口处严格
    解包；tiles 保留完整 list 交给 _merge_impl。输出始终是单张拼合图（非 list），
    可直接接 PreviewImage / SaveImage。

    output_scale：
      - "split"（默认）：输出原始分辨率（source_width x source_height）。
      - "auto"：从块实际尺寸自动推导统一倍率，保留模型输出分辨率。

    resample_method：模型链改变块分辨率（或 auto 映射取整导致 Region 尺寸不同）时
    每块缩放到自身 Region 尺寸所用的插值方法，默认 lanczos。
    """

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "tiles": ("IMAGE",),
                "tile_info": ("TILE_INFO",),
                "blend_mode": (BLEND_MODES, {"default": "sine"}),
                "feather_strength": (
                    "FLOAT", {"default": 1.0, "min": 0.0, "max": 1.0, "step": 0.01},
                ),
                "output_scale": (OUTPUT_SCALES, {"default": "split"}),
                "resample_method": (
                    UPSCALE_METHODS,
                    {"default": "lanczos",
                     "tooltip": "块尺寸与 Region 不一致时的重采样方法，默认 lanczos"},
                ),
            }
        }

    RETURN_TYPES = ("IMAGE", "STRING")
    RETURN_NAMES = ("image", "info")
    FUNCTION = "merge"
    CATEGORY = "Adaptive Tile"
    INPUT_IS_LIST = True

    def merge(
        self, tiles, tile_info, blend_mode="sine", feather_strength=1.0,
        output_scale="split", resample_method="lanczos",
    ):
        # 单值参数统一严格解包（ComfyUI 会把 widget 包成 [value]）；tiles 保留 list，
        # 由 _image_frames 区分 [batch_tensor] 与 [tile1, tile2, ...]。
        tile_info = _unwrap_single_input(tile_info, "tile_info")
        blend_mode = _unwrap_single_input(blend_mode, "blend_mode", "sine")
        feather_strength = _unwrap_single_input(
            feather_strength, "feather_strength", 1.0
        )
        output_scale = _unwrap_single_input(output_scale, "output_scale", "split")
        resample_method = _unwrap_single_input(
            resample_method, "resample_method", "lanczos"
        )
        return _merge_impl(
            tiles, tile_info, blend_mode, feather_strength,
            output_scale, resample_method,
        )
