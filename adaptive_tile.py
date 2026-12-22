"""
从工作流中提取出来的自适应分块逻辑。

核心公式（与四份参考工作流一致）：
    cols        = min(最大分块数, ceil((W - 标准重叠) / max(1, 标准块边长 - 标准重叠)))
    rows        = min(最大分块数, ceil((H - 标准重叠) / max(1, 标准块边长 - 标准重叠)))
    overlap     = max((W // cols) // 横向重叠除数, (H // rows) // 纵向重叠除数)
    tile_width  = ceil((W + overlap * (cols - 1)) / cols)
    tile_height = ceil((H + overlap * (rows - 1)) / rows)
    proc_w/h    = round(tile_width / align) * align   # 送模型的块尺寸对齐到 16 的倍数

切块坐标和正弦羽化融合与 ComfyUI 内置节点
SplitImageToTileList / ImageMergeTileList 保持一致。
"""

import math

import torch
from comfy.utils import common_upscale

MAX_RESOLUTION = 32768

UPSCALE_METHODS = ["nearest-exact", "bilinear", "area", "bicubic", "lanczos"]
BLEND_MODES = ["sine", "none"]

# tile_info 结构版本号。当前只有版本 1；将来字段语义变化时递增，
# 校验时高于本版本的 tile_info 会被拒绝并提示升级插件。
TILE_INFO_VERSION = 1
_TILE_INFO_HINT = (
    "请把 AdaptiveTileSplit / AdaptiveTileSplitList 的 tile_info 输出原样接入，"
    "不要手工构造或修改。"
)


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
    align=16,
    min_tile_size=64,
    target_tile=0,
):
    """根据目标图像尺寸计算分块网格参数。纯 Python，可单独复用。

    target_tile>0 时，切出的块会先缩放到 target_tile 尺寸再送模型（配合
    Kandinsky ImageSR2 / VOSR2 等要求固定输入分辨率的放大模型）；此时
    tile_info 记录 target_tile 作为「送模型的块尺寸」，merge 端据此与
    output_scale 配合，保留放大模型的输出分辨率。
    """
    width = max(1, int(width))
    height = max(1, int(height))
    base_tile = max(1, int(base_tile))
    base_overlap = max(0, int(base_overlap))
    max_tiles = max(1, int(max_tiles))
    overlap_div_x = max(2, int(overlap_div_x))
    overlap_div_y = max(2, int(overlap_div_y))
    align = max(1, int(align))
    min_tile_size = max(0, int(min_tile_size))
    target_tile = max(0, int(target_tile))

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

    # 保持与原工作流一致：round(a/16)*16 可能会把块轻微缩小（如 740 -> 736），
    # 随后在 merge 端再放大回真实块尺寸。这是忠实复刻，不是向上取整。
    # min_tile_size 只作用于送模型的 proc 尺寸，防止极小块触发 VAE 最小边长限制；
    # 真实切片 tile_width/tile_height 不变，merge 端仍会还原回去。
    proc_width = max(align, min_tile_size, int(round(tile_width / align)) * align)
    proc_height = max(align, min_tile_size, int(round(tile_height / align)) * align)
    # target_tile 优先于 align/min_tile_size：当目标放大模型要求固定输入分辨率
    # （如 ImageSR2 的 768、VOSR2 的 1024）时，把每块缩放到该尺寸送模型。
    if target_tile > 0:
        proc_width = target_tile
        proc_height = target_tile

    return {
        "final_width": width,
        "final_height": height,
        "base_tile": base_tile,
        "base_overlap": base_overlap,
        "max_tiles": max_tiles,
        "overlap_div_x": overlap_div_x,
        "overlap_div_y": overlap_div_y,
        "align": align,
        "min_tile_size": min_tile_size,
        "cols": cols,
        "rows": rows,
        "overlap": overlap,
        "tile_width": tile_width,
        "tile_height": tile_height,
        "proc_width": proc_width,
        "proc_height": proc_height,
        "target_tile": target_tile,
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


def _coerce_int_field(value):
    """把 tile_info 字段转为 int；拒绝布尔值、字符串、非整数浮点等。"""
    if isinstance(value, bool):
        raise TypeError("bool")
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        if value.is_integer():
            return int(value)
        raise TypeError("float")
    index = getattr(value, "__index__", None)
    if index is not None:
        return int(index())
    raise TypeError(type(value).__name__)


def _tile_info_int(tile_info, key, default=None, minimum=None):
    if key not in tile_info or tile_info[key] is None:
        if default is None:
            raise ValueError(f'tile_info 缺少必填字段 "{key}"。{_TILE_INFO_HINT}')
        return default
    value = tile_info[key]
    try:
        result = _coerce_int_field(value)
    except TypeError:
        raise ValueError(
            f'tile_info 字段 "{key}" 必须是整数，收到 {type(value).__name__}：{value!r}。'
        ) from None
    if minimum is not None and result < minimum:
        raise ValueError(f'tile_info 字段 "{key}" 必须 >= {minimum}，收到 {result}。')
    return result


def _tile_info_coords(tile_info, final_w, final_h, tile_w, tile_h):
    if "coords" not in tile_info or tile_info["coords"] is None:
        raise ValueError(f'tile_info 缺少必填字段 "coords"。{_TILE_INFO_HINT}')
    raw = tile_info["coords"]
    if not isinstance(raw, (list, tuple)) or len(raw) == 0:
        raise ValueError(
            'tile_info 字段 "coords" 必须是非空列表，每项为 (x0, y0, x1, y1)。'
            + _TILE_INFO_HINT
        )
    coords = []
    for index, item in enumerate(raw):
        if not isinstance(item, (list, tuple)) or len(item) != 4:
            raise ValueError(
                f'tile_info 字段 "coords" 第 {index} 项必须是 (x0, y0, x1, y1) 四元组，'
                f"收到 {item!r}。"
            )
        try:
            x0, y0, x1, y1 = (_coerce_int_field(v) for v in item)
        except TypeError:
            raise ValueError(
                f'tile_info 字段 "coords" 第 {index} 项必须是 4 个整数，收到 {item!r}。'
            ) from None
        if not (0 <= x0 < x1 <= final_w and 0 <= y0 < y1 <= final_h):
            raise ValueError(
                f'tile_info 字段 "coords" 第 {index} 项 {(x0, y0, x1, y1)} 超出最终图 '
                f"{final_w}x{final_h} 范围（要求 0<=x0<x1<=宽、0<=y0<y1<=高）。"
            )
        if x1 - x0 > tile_w or y1 - y0 > tile_h:
            raise ValueError(
                f'tile_info 字段 "coords" 第 {index} 项 {(x0, y0, x1, y1)} '
                f"大于块尺寸 {tile_w}x{tile_h}。"
            )
        coords.append((x0, y0, x1, y1))
    return coords


def validate_tile_info(tile_info):
    """校验并规整 TILE_INFO 字典；字段缺失、类型错误或版本不兼容时给出明确报错。

    返回只含已校验字段的字典（可选字段补默认值）。拼图与颜色匹配共用本函数，
    保证两边对 tile_info 的判定与报错一致。旧数据没有 version 字段时按 1 处理；
    version 高于 TILE_INFO_VERSION 的 tile_info 直接拒绝并提示升级插件。
    """
    if not isinstance(tile_info, dict):
        raise TypeError("tile_info 必须从 AdaptiveTileSplit 的 tile_info 输出接入。")

    version = _tile_info_int(tile_info, "version", default=1, minimum=1)
    if version > TILE_INFO_VERSION:
        raise ValueError(
            f"tile_info 版本 {version} 高于当前插件支持的版本 {TILE_INFO_VERSION}，"
            "请升级 ComfyUI-AdaptiveTile 后重试。"
        )
    if version < TILE_INFO_VERSION:
        raise ValueError(
            f"tile_info 版本 {version} 过旧（当前支持版本 {TILE_INFO_VERSION}），"
            "请重新运行 AdaptiveTileSplit 生成。"
        )

    final_w = _tile_info_int(tile_info, "final_width", minimum=1)
    final_h = _tile_info_int(tile_info, "final_height", minimum=1)
    tile_w = _tile_info_int(tile_info, "tile_width", minimum=1)
    tile_h = _tile_info_int(tile_info, "tile_height", minimum=1)
    if tile_w > final_w or tile_h > final_h:
        raise ValueError(
            f"tile_info 块尺寸 {tile_w}x{tile_h} 不能大于最终图 {final_w}x{final_h}。"
        )
    overlap = _tile_info_int(tile_info, "overlap", minimum=0)
    if overlap >= min(tile_w, tile_h):
        raise ValueError(
            f'tile_info 字段 "overlap"={overlap} 必须小于块尺寸 {tile_w}x{tile_h}。'
        )
    batch_size = _tile_info_int(tile_info, "batch_size", default=1, minimum=1)
    proc_w = _tile_info_int(tile_info, "proc_width", default=tile_w, minimum=1)
    proc_h = _tile_info_int(tile_info, "proc_height", default=tile_h, minimum=1)
    target_tile = _tile_info_int(tile_info, "target_tile", default=0, minimum=0)

    method = tile_info.get("upscale_method", "lanczos")
    if method not in UPSCALE_METHODS:
        raise ValueError(
            f'tile_info 字段 "upscale_method" 必须是 {UPSCALE_METHODS} 之一，收到 {method!r}。'
        )

    original = tile_info.get("original_final_size")
    if original is not None:
        if not isinstance(original, (list, tuple)) or len(original) != 2:
            raise ValueError(
                'tile_info 字段 "original_final_size" 必须是 [宽, 高] 两项，'
                f"收到 {original!r}。"
            )
        try:
            original_w, original_h = (_coerce_int_field(v) for v in original)
        except TypeError:
            raise ValueError(
                'tile_info 字段 "original_final_size" 必须是两个整数，'
                f"收到 {original!r}。"
            ) from None
        if original_w < 1 or original_h < 1:
            raise ValueError(
                'tile_info 字段 "original_final_size" 必须都 >= 1，'
                f"收到 {original!r}。"
            )
        original = (original_w, original_h)

    megapixels = tile_info.get("target_megapixels", 0.0)
    if isinstance(megapixels, bool) or not isinstance(megapixels, (int, float)):
        raise ValueError(
            'tile_info 字段 "target_megapixels" 必须是数字，'
            f"收到 {type(megapixels).__name__}：{megapixels!r}。"
        )
    megapixels = float(megapixels)
    if not math.isfinite(megapixels) or megapixels < 0.0:
        raise ValueError(
            f'tile_info 字段 "target_megapixels" 必须是有限非负数，收到 {megapixels!r}。'
        )

    coords = _tile_info_coords(tile_info, final_w, final_h, tile_w, tile_h)

    return {
        "version": version,
        "final_width": final_w,
        "final_height": final_h,
        "tile_width": tile_w,
        "tile_height": tile_h,
        "overlap": overlap,
        "batch_size": batch_size,
        "proc_width": proc_w,
        "proc_height": proc_h,
        "target_tile": target_tile,
        "upscale_method": method,
        "original_final_size": original,
        "target_megapixels": megapixels,
        "coords": coords,
    }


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
    align = params["align"]
    if (params["proc_width"] != params["tile_width"]
            or params["proc_height"] != params["tile_height"]):
        notes.append(
            f"处理块/真实块存在缩放误差，按 align={align} 计算 "
            f"round(a/{align})*{align}（原工作流默认 16）"
        )
    if (params["proc_width"] > params["tile_width"] * 2
            or params["proc_height"] > params["tile_height"] * 2):
        notes.append("处理块远大于真实块，内容可能插值失真")
    if params.get("target_tile", 0) > 0:
        notes.append(f"送模型块尺寸已按 target_tile={params['target_tile']} 缩放（配合放大模型）")
        if params["tile_width"] != params["tile_height"]:
            notes.append(
                f"实际块 {params['tile_width']}x{params['tile_height']} 非正方形，"
                f"送入模型前会被拉伸为 {params['target_tile']}x{params['target_tile']}（可能影响纹理/形状）"
            )
    if max(actual_cols, actual_rows) > 2 * max(1, min(actual_cols, actual_rows)):
        notes.append(
            f"宽高比极端，实际网格 {actual_cols}x{actual_rows} 偏离规划，"
            "建议检查 max_tiles/base_tile"
        )
    note_text = (" | " + "；".join(notes)) if notes else ""
    return (
        f"目标 {params['final_width']}x{params['final_height']} | "
        f"规划网格 {params['cols']}x{params['rows']} / 实际网格 {actual_cols}x{actual_rows} | "
        f"实际块 {params['tile_width']}x{params['tile_height']} | "
        f"处理块 {params['proc_width']}x{params['proc_height']} (对齐 {params['align']}) | "
        f"重叠 {params['overlap']}px | "
        f"规划步长 {params['stride_x']}x{params['stride_y']} | "
        f"共 {len(coords) * batch_size} 块{note_text}"
    )


class AdaptiveTileParams:
    """只计算分块参数，便于接回原生 SplitImageToTileList / ImageMergeTileList。"""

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
                "align": ("INT", {"default": 16, "min": 1, "max": 128, "step": 1,
                                  "tooltip": "处理块边长对齐倍数，默认 16"}),
                "min_tile_size": ("INT", {"default": 64, "min": 0, "max": 8192, "step": 1,
                                          "tooltip": "送模型的最小处理块边长，0 表示只按 align 对齐"}),
            }
        }

    RETURN_TYPES = (
        "INT", "INT", "INT", "INT", "INT",
        "INT", "INT", "INT", "INT", "STRING",
    )
    RETURN_NAMES = (
        "tile_width", "tile_height", "overlap",
        "proc_width", "proc_height",
        "cols", "rows", "tile_count", "planned_grid_cells", "info",
    )
    FUNCTION = "calculate"
    CATEGORY = "Adaptive Tile"

    def calculate(
        self, width, height, base_tile=1024, base_overlap=128,
        max_tiles=3, overlap_div_x=8, overlap_div_y=8, align=16,
        min_tile_size=64,
    ):
        params = compute_tile_params(
            width, height, base_tile, base_overlap,
            max_tiles, overlap_div_x, overlap_div_y, align, min_tile_size,
        )
        coords = get_grid_coords(
            params["final_width"], params["final_height"],
            params["tile_width"], params["tile_height"], params["overlap"],
        )
        actual_cols = len(set(x0 for x0, _, _, _ in coords))
        actual_rows = len(set(y0 for _, y0, _, _ in coords))
        return (
            params["tile_width"],
            params["tile_height"],
            params["overlap"],
            params["proc_width"],
            params["proc_height"],
            actual_cols,
            actual_rows,
            len(coords),
            params["cols"] * params["rows"],
            _describe(params, coords, 1),
        )


class AdaptiveTileSplit:
    """自动算网格 -> 切块 -> 对齐到 16 倍数，输出可直接送采样器的 IMAGE batch。"""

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
                "align": ("INT", {"default": 16, "min": 1, "max": 128, "step": 1,
                                  "tooltip": "处理块边长对齐倍数，默认 16"}),
                "min_tile_size": ("INT", {"default": 64, "min": 0, "max": 8192, "step": 1,
                                          "tooltip": "送模型的最小处理块边长，0 表示只按 align 对齐"}),
                "target_tile": ("INT", {"default": 0, "min": 0, "max": 8192, "step": 1,
                                        "tooltip": "0=不缩放；>0 时把每块缩放到该边长再送模型（配合 Kandinsky ImageSR2/VOSR2 等要求固定输入分辨率的放大模型）"}),
                "target_megapixels": (
                    "FLOAT",
                    {"default": 0.0, "min": 0.0, "max": 256.0, "step": 0.1,
                     "tooltip": "0=不缩放；>0 时按 ComfyUI 惯例 megapixels*1024*1024 缩放，并输出缩放后底图"},
                ),
                "upscale_method": (UPSCALE_METHODS, {"default": "lanczos"}),
            }
        }

    RETURN_TYPES = ("IMAGE", "TILE_INFO", "STRING", "IMAGE")
    RETURN_NAMES = ("tiles", "tile_info", "info", "scaled_image")
    FUNCTION = "split"
    CATEGORY = "Adaptive Tile"

    def _split_core(
        self, image, base_tile=1024, base_overlap=128, max_tiles=3,
        overlap_div_x=8, overlap_div_y=8, align=16, min_tile_size=64,
        target_tile=0, target_megapixels=0.0, upscale_method="lanczos", as_list=False,
    ):
        img = _as_image_tensor(image)
        batch, h, w, channels = img.shape
        original_w, original_h = w, h

        # 可选：先把控制图缩放到目标百万像素，对应工作流里的 ResizeImageMaskNode。
        # 注意 ComfyUI 原生 scale_total_pixels 用 megapixels * 1024 * 1024（不是 1e6），
        # 这里保持一致；缩放后的整图会作为第 4 个输出 scaled_image 透传，便于后续 ImageBlend。
        if target_megapixels > 0:
            total = int(float(target_megapixels) * 1024 * 1024)
            scale = math.sqrt(total / float(w * h))
            new_w = max(1, round(w * scale))
            new_h = max(1, round(h * scale))
            img = _scale_image(img, new_w, new_h, upscale_method)
            batch, h, w, channels = img.shape

        params = compute_tile_params(
            w, h, base_tile, base_overlap,
            max_tiles, overlap_div_x, overlap_div_y, align, min_tile_size,
            target_tile,
        )
        coords = get_grid_coords(
            w, h, params["tile_width"], params["tile_height"], params["overlap"],
        )
        if not coords:
            raise ValueError("未能生成任何分块坐标，请检查图像尺寸和分块参数。")

        need_scale = (params["proc_width"] != params["tile_width"]
                      or params["proc_height"] != params["tile_height"])
        if as_list:
            # List 模式：每个元素是一块 [1,H,W,C]，ComfyUI 会对下游节点逐项迭代，
            # 推理阶段显存峰值只取决于单块大小（与原工作流 SplitImageToTileList 一致）。
            # 边切边缩放，不先攒一份完整的 tile_tensors 再复制成缩放列表；
            # 不需要缩放时各块仍是原图 img 的切片视图，不额外分配内存。
            tiles = []
            for batch_index in range(batch):
                source = img[batch_index:batch_index + 1]
                for x0, y0, x1, y1 in coords:
                    tile = source[:, y0:y1, x0:x1, :]
                    if need_scale:
                        tile = _scale_image(
                            tile, params["proc_width"], params["proc_height"], upscale_method
                        )
                    tiles.append(tile)
        else:
            # Batch 模式：一次性送入采样器，速度更快但显存峰值更高。
            tile_tensors = []
            for batch_index in range(batch):
                source = img[batch_index:batch_index + 1]
                for x0, y0, x1, y1 in coords:
                    tile_tensors.append(source[:, y0:y1, x0:x1, :])
            tiles = torch.cat(tile_tensors, dim=0)
            if need_scale:
                tiles = _scale_image(tiles, params["proc_width"], params["proc_height"], upscale_method)

        tile_info = dict(params)
        tile_info.update({
            "version": TILE_INFO_VERSION,
            "coords": coords,
            "batch_size": batch,
            "upscale_method": upscale_method,
            "original_final_size": [original_w, original_h],
            "target_megapixels": float(target_megapixels),
            "actual_cols": len(set(x0 for x0, _, _, _ in coords)),
            "actual_rows": len(set(y0 for _, y0, _, _ in coords)),
            "actual_tile_count": len(coords),
        })

        return tiles, tile_info, _describe(params, coords, batch), img

    def split(
        self, image, base_tile=1024, base_overlap=128, max_tiles=3,
        overlap_div_x=8, overlap_div_y=8, align=16, min_tile_size=64,
        target_tile=0, target_megapixels=0.0, upscale_method="lanczos",
    ):
        return self._split_core(
            image, base_tile, base_overlap, max_tiles,
            overlap_div_x, overlap_div_y, align, min_tile_size,
            target_tile, target_megapixels, upscale_method, as_list=False,
        )


class AdaptiveTileSplitList(AdaptiveTileSplit):
    """与 AdaptiveTileSplit 参数相同，但 tiles 以 Image List 输出。

    下游 VAE Encode / Sampler / VAE Decode 会被 ComfyUI 逐块执行一次，
    显存峰值只取决于单块大小；适合超大分辨率、显存紧张的场景。

    拼图必须接本插件的 AdaptiveTileMergeList：
      原生 ImageMergeTileList 只从「采样后第一块的尺寸」反推坐标，
      而本节点的块被缩放到 proc 尺寸（如 740 -> 736），overlap 却按
      真实块尺寸计算，两者反推出的网格会不一致（2048x2048 时 9 块 vs 16 块），
      导致拼图错位。AdaptiveTileMergeList 直接使用 tile_info 里的真实 coords，
      不受块尺寸缩放影响。

    OUTPUT_IS_LIST 只有 tiles 为 True；tile_info / info / scaled_image 为 False，
    ComfyUI 会把单元素输出切片后传给下游，因此 scaled_image 对下游仍是单个
    [B,H,W,C] 张量，可直接接 ImageBlend / ColorMatch。

    注意：RETURN_TYPES 与父类相同（list 与 batch 在类型系统里都是 IMAGE），
    区别仅在 OUTPUT_IS_LIST。请调用 split_list()，不要直接调用父类 split()
    （那会返回 batch 张量而不是 list）。
    """

    OUTPUT_IS_LIST = (True, False, False, False)
    FUNCTION = "split_list"

    def split_list(
        self, image, base_tile=1024, base_overlap=128, max_tiles=3,
        overlap_div_x=8, overlap_div_y=8, align=16, min_tile_size=64,
        target_tile=0, target_megapixels=0.0, upscale_method="lanczos",
    ):
        return self._split_core(
            image, base_tile, base_overlap, max_tiles,
            overlap_div_x, overlap_div_y, align, min_tile_size,
            target_tile, target_megapixels, upscale_method, as_list=True,
        )


OUTPUT_SCALES = ["split", "auto"]

# auto 模式下横纵放大比例允许的误差，以送模型块（proc）上的像素计：
# 模型输出尺寸取整可能造成 1–2 像素差异；超过该值说明模型改变了块宽高比，
# 继续拼接会得到被非等比拉伸的输出，应明确报错而不是静默执行。
SCALE_ASPECT_TOLERANCE_PX = 2.0


def _resolve_output_scale(output_scale, proc_w, proc_h, in_h, in_w):
    """把 merge 的 output_scale 解析为 (scale_x, scale_y)。

    output_scale 只有两个固定取值：
      - "split"（默认）：保持原分辨率，块缩放回真实块尺寸，输出 final_w x final_h；
      - "auto"：从输入块实际尺寸推导统一放大比例，保留放大模型的输出分辨率。

    返回 (sx, sy)。"split" 恒为 (1.0, 1.0)；"auto" 用 in_w/proc_w、in_h/proc_h
    推导（proc 尺寸是真正送模型的块尺寸，含 target_tile 与 align 缩放），
    因此「先按 target_tile 缩到 768 送模型、模型再 2x 放大到 1536」时，
    auto 得到 1536/768=2 而非 1536/425≈3.6。非法取值抛 ValueError。
    """
    if output_scale is None or output_scale == "split":
        return 1.0, 1.0
    if output_scale == "auto":
        sx = float(in_w) / float(proc_w)
        sy = float(in_h) / float(proc_h)
        if abs(sx - sy) * max(proc_w, proc_h) > SCALE_ASPECT_TOLERANCE_PX:
            raise ValueError(
                f"output_scale='auto' 推导出的横纵放大比例不一致："
                f"横向 {sx:.4g}x、纵向 {sy:.4g}x（输入块 {in_w}x{in_h}，送模型块 {proc_w}x{proc_h}）。"
                "说明模型改变了块宽高比，继续拼接会得到非等比拉伸的图像。"
                "请检查放大模型是否保持宽高比，或关闭 target_tile 后重试。"
            )
        return sx, sy
    raise ValueError(
        f"output_scale 必须是 {OUTPUT_SCALES} 之一，收到 {output_scale!r}。"
    )


def _merge_impl(tiles, tile_info, blend_mode="sine", feather_strength=1.0, output_scale="split"):
    """合并的核心实现，AdaptiveTileMerge 与 AdaptiveTileMergeList 共用。

    两个节点无论 batch 还是 list 输入，最终都走到这里，因此数值结果等价。
    tiles 可以是 [N,H,W,C] batch 张量，也可以是 N 个 [1,H,W,C] 的 list。
    List 输入按块视图直接累加进画布，不再先 torch.cat 成整批，省掉一整份
    分块 batch 的峰值显存；需要缩放时也逐块进行，画布外只多一块临时张量。

    output_scale 控制输出分辨率（配合放大模型保留放大后的分辨率）：
      - "split"（默认）：模型链若改变了块分辨率，把块缩放回 tile_w x tile_h，
        按原始 coords 拼回 final_w x final_h（兼容 Qwen Image 2.1 等把参考图
        归位的模型，行为与历史版本一致）。
      - "auto"：根据输入块实际尺寸推导统一放大比例，重建放大后的 coords 与
        画布，输出放大模型的真实输出分辨率（例如 Kandinsky ImageSR2 / VOSR2
        把每块放大 2 倍时，合并输出也是 2 倍分辨率，不再丢失）。
    """
    meta = validate_tile_info(tile_info)
    if blend_mode not in BLEND_MODES:
        raise ValueError(
            f"blend_mode 必须是 {BLEND_MODES} 之一，收到 {blend_mode!r}。"
        )
    if isinstance(feather_strength, bool):
        raise ValueError(f"feather_strength 必须是 0–1 之间的数字，收到 {feather_strength!r}。")
    try:
        feather_strength = float(feather_strength)
    except (TypeError, ValueError):
        raise ValueError(
            f"feather_strength 必须是 0–1 之间的数字，收到 {feather_strength!r}。"
        ) from None
    if not (0.0 <= feather_strength <= 1.0):
        raise ValueError(
            f"feather_strength 必须在 0–1 之间，收到 {feather_strength!r}。"
        )

    frames, input_shape, device, dtype = _image_frames(tiles)
    count, in_h, in_w, channels = input_shape

    final_w = meta["final_width"]
    final_h = meta["final_height"]
    tile_w = meta["tile_width"]
    tile_h = meta["tile_height"]
    overlap = meta["overlap"]
    batch_size = meta["batch_size"]
    coords = meta["coords"]
    method = meta["upscale_method"]
    proc_h = meta["proc_height"]
    proc_w = meta["proc_width"]

    expected = batch_size * len(coords)
    if count != expected:
        raise ValueError(
            f"块数量不匹配：收到 {count} 块，但 split 时记录了 "
            f"{expected} 块（原 batch {batch_size} × 位置数 {len(coords)}）。"
            "请确认采样没有改变 batch 大小，且 tile_info 来自同一次 split。"
            "如果你用的是 AdaptiveTileSplitList 的 List 输出，请改接 "
            "AdaptiveTileMergeList（本节点会把 list 逐项调用，导致块数不符）。"
        )

    scale_x, scale_y = _resolve_output_scale(output_scale, proc_w, proc_h, in_h, in_w)
    if not (math.isfinite(scale_x) and math.isfinite(scale_y)):
        raise ValueError(
            f"output_scale 推导出的放大比例必须是有限数，收到 ({scale_x}, {scale_y})。"
        )
    if scale_x <= 0 or scale_y <= 0:
        raise ValueError(
            f"output_scale 放大比例必须 > 0，收到 ({scale_x}, {scale_y})。"
        )

    # 放大模式：重建放大后的几何量。画布尺寸、坐标、overlap 都按比例放大，
    # 使放大模型的输出分辨率完整保留。比例通常为整数（如 2 倍），但允许非整数
    # （如模型把 736 缩到 1024），因此坐标取整并保证边界一致。
    upscale_output = scale_x != 1.0 or scale_y != 1.0

    if upscale_output:
        out_w = max(1, int(round(final_w * scale_x)))
        out_h = max(1, int(round(final_h * scale_y)))
        # 放大后的 tile 尺寸（用于生成 sine mask 与防御性裁剪）
        out_tile_w = max(1, int(round(tile_w * scale_x)))
        out_tile_h = max(1, int(round(tile_h * scale_y)))
        out_overlap = int(round(overlap * max(scale_x, scale_y)))
        out_coords = [
            (
                int(round(x0 * scale_x)), int(round(y0 * scale_y)),
                int(round(x1 * scale_x)), int(round(y1 * scale_y)),
            )
            for (x0, y0, x1, y1) in coords
        ]
        # 需要把块缩放到放大后的 tile 尺寸（而不是原 tile 尺寸）
        target_tile_w, target_tile_h = out_tile_w, out_tile_h
    else:
        out_w, out_h = final_w, final_h
        out_tile_w, out_tile_h = tile_w, tile_h
        out_overlap = overlap
        out_coords = coords
        target_tile_w, target_tile_h = tile_w, tile_h

    # 模型链可能改变块的实际分辨率。split 模式（默认）下统一缩放回真实块尺寸再拼接；
    # 放大模式下缩放回「放大后的 tile 尺寸」以匹配放大后的坐标。
    resized_from = None
    need_resize = in_h != target_tile_h or in_w != target_tile_w
    if need_resize:
        resized_from = f"{in_h}x{in_w}"

    # 至少用 FP32 累加与生成权重：FP16 下角落 sine 权重（约 1e-5 × 1e-5 = 1e-10）
    # 会下溢为 0，被 weights[weights == 0] = 1 兜底后输出 0，图像四角变黑；
    # 多块重叠时低精度累加也会累积误差。最后再转回输入 dtype。
    accum_dtype = torch.promote_types(dtype, torch.float32)

    canvas = torch.zeros((batch_size, out_h, out_w, channels), device=device, dtype=accum_dtype)
    weights = torch.zeros((batch_size, out_h, out_w, 1), device=device, dtype=accum_dtype)

    # 与内置 ImageMergeTileList 一致：先按完整 tile 尺寸生成一个 sine mask，
    # 累加时再按区域裁剪。由于切块坐标是贴边回退的，每个区域都是完整 tile 尺寸，
    # 因此不会出现「只取到 mask 左上角、边缘无羽化」的问题。
    if out_overlap > 0 and blend_mode == "sine":
        y_w = torch.sin(math.pi * torch.linspace(0, 1, out_tile_h, device=device, dtype=accum_dtype))
        x_w = torch.sin(math.pi * torch.linspace(0, 1, out_tile_w, device=device, dtype=accum_dtype))
        y_w = torch.clamp(y_w, min=1e-5)
        x_w = torch.clamp(x_w, min=1e-5)
        sine_mask = (y_w.unsqueeze(1) * x_w.unsqueeze(0)).unsqueeze(0).unsqueeze(-1)
        weight_mask = torch.lerp(
            torch.ones_like(sine_mask), sine_mask, float(feather_strength)
        )
    else:
        weight_mask = torch.ones((1, out_tile_h, out_tile_w, 1), device=device, dtype=accum_dtype)

    index = 0
    for batch_index in range(batch_size):
        # 必须只写当前帧的槽位：tile_crop 的 batch 维是 1，若用 canvas[:, ...] +=
        # 会广播到全部 batch，多 batch 拼接时各帧会被混成同一份平均结果。
        slot = slice(batch_index, batch_index + 1)
        for x0, y0, x1, y1 in out_coords:
            tile = frames[index]
            index += 1
            if need_resize:
                tile = _scale_image(tile, target_tile_w, target_tile_h, method)

            # 由 get_grid_coords 的证明，y1-y0/tile.shape[1] 与 x1-x0/tile.shape[2]
            # 恒等于 tile_h/tile_w（放大后为 out_tile_h/out_tile_w），这里的 min 仅为防御性写法。
            region_h = min(y1 - y0, tile.shape[1])
            region_w = min(x1 - x0, tile.shape[2])
            tile_crop = tile[:, :region_h, :region_w, :].to(accum_dtype)
            mask_crop = weight_mask[:, :region_h, :region_w, :]

            canvas[slot, y0:y0 + region_h, x0:x0 + region_w, :] += tile_crop * mask_crop
            weights[slot, y0:y0 + region_h, x0:x0 + region_w, :] += mask_crop

    weights[weights == 0] = 1.0
    merged = (canvas / weights).to(dtype)

    extra = []
    if upscale_output:
        extra.append(
            f"已按放大比例 {scale_x:.3g}x{scale_y:.3g} 输出 {out_w}x{out_h}，保留放大模型分辨率"
        )
    if resized_from:
        origin_h, origin_w = (int(v) for v in resized_from.split("x"))
        if upscale_output:
            extra.append(f"输入块 {resized_from} 已缩放回 {target_tile_h}x{target_tile_w}")
        elif (origin_h, origin_w) not in ((proc_h, proc_w), (tile_h, tile_w)):
            extra.append(
                f"输入块 {resized_from} 已缩放回 {tile_h}x{tile_w}（模型链改变了块分辨率）"
            )
        else:
            extra.append(f"输入块 {resized_from} 已缩放回 {tile_h}x{tile_w}")
    original = meta["original_final_size"]
    if original is not None and original != (final_w, final_h) and not upscale_output:
        extra.append(f"如需还原缩放前尺寸，请在后续缩放到 {original[0]}x{original[1]}")
    if out_overlap == 0:
        extra.append("overlap=0，无羽化")
    if (proc_w > tile_w * 2 or proc_h > tile_h * 2):
        extra.append("处理块远大于真实块，内容可能插值失真")
    suffix = (" | " + "；".join(extra)) if extra else ""
    info = (
        f"合并 {out_w}x{out_h} | 模式 {blend_mode} | "
        f"羽化强度 {feather_strength:.2f} | 输入块 {expected}{suffix}"
    )
    return merged, info


class AdaptiveTileMerge:
    """按 tile_info 还原图像，融合方式与原版 ImageMergeTileList 一致。

    接收 AdaptiveTileSplit 输出的 batch 张量。输出单张拼合图（非 list），
    可直接接 PreviewImage / SaveImage。

    output_scale：
      - "split"（默认）：输出原始分块分辨率（final_w x final_h）。
      - "auto"：从块实际尺寸自动推导放大比例，保留放大模型的输出分辨率。
    配合 Kandinsky ImageSR2 / VOSR2 等放大模型时用 "auto"，
    避免合并时把块缩回原始尺寸而丢失放大后的分辨率。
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
            }
        }

    RETURN_TYPES = ("IMAGE", "STRING")
    RETURN_NAMES = ("image", "info")
    FUNCTION = "merge"
    CATEGORY = "Adaptive Tile"

    def merge(self, tiles, tile_info, blend_mode="sine", feather_strength=1.0, output_scale="split"):
        return _merge_impl(tiles, tile_info, blend_mode, feather_strength, output_scale)


class AdaptiveTileMergeList:
    """AdaptiveTileSplitList 的配套拼图节点。

    与 AdaptiveTileMerge 的关键区别：本节点声明 INPUT_IS_LIST = True，
    因此 ComfyUI 会把整批 tiles 一次性传入，而不是逐项调用；合并时直接
    使用 tile_info 里记录的真实 coords 和 tile_width/height，不受采样后
    块尺寸缩放（proc 尺寸）影响。

    不要接原生 ImageMergeTileList：它从采样后第一块的实际尺寸反推坐标。
    以 2048x2048、real tile 740、proc tile 736、overlap 85 为例：原生节点
    用 736 反推得到 stride=651，整张图会被切成 4x4=16 个坐标位，而 split
    实际只切了 3x3=9 块 —— 数量与位置都会错位。本节点用 tile_info 里的
    真实 coords，不受影响。

    output_scale 与 AdaptiveTileMerge 相同：配合放大模型时用 "auto"，
    保留放大后的分辨率。

    本节点输出单张拼合图（非 list），可直接接 PreviewImage / SaveImage。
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
            }
        }

    RETURN_TYPES = ("IMAGE", "STRING")
    RETURN_NAMES = ("image", "info")
    FUNCTION = "merge_list"
    CATEGORY = "Adaptive Tile"
    INPUT_IS_LIST = True
    # tiles 输入是整批 list；scalar 输入在 INPUT_IS_LIST 下可能被 ComfyUI
    # 包成单元素 list（取决于版本与输入来源：widget 直填或上游连线），
    # 因此下面统一做兼容解包。输出是单值，无需 OUTPUT_IS_LIST。

    def merge_list(self, tiles, tile_info, blend_mode="sine", feather_strength=1.0, output_scale="split"):
        # 兼容 scalar 输入被包成单元素 list 或原值直传两种不同的 ComfyUI 行为。
        if isinstance(tile_info, (list, tuple)):
            tile_info = tile_info[0] if tile_info else None
        if isinstance(blend_mode, (list, tuple)):
            blend_mode = blend_mode[0] if blend_mode else "sine"
        if isinstance(feather_strength, (list, tuple)):
            feather_strength = feather_strength[0] if feather_strength else 1.0
        if isinstance(output_scale, (list, tuple)):
            output_scale = output_scale[0] if output_scale else "split"
        return _merge_impl(tiles, tile_info, blend_mode, feather_strength, output_scale)
