"""AdaptiveTile 2.0 的统一几何契约与校验（纯 Python，不依赖 torch / ComfyUI）。

职责边界：
  - Split 负责按原图生成真实切片与 tile_info v2；
  - 外部模型适配器负责模型输入尺寸适配与输出几何恢复；
  - 本模块负责解释 tile_info 的坐标体系：统一倍率、全局坐标映射、
    输出画布尺寸、输出 Region 与邻接关系，以及严格的元数据校验；
  - Merge / ColorMatch 只通过 resolve_output_geometry() 获取几何结果，
    不再各自计算倍率或映射坐标。

关键约定：
  - map_coord() 是全项目唯一的取整入口，规则为 half-up：
        int(floor(value * scale + 0.5))
  - tile_info v2 只保存纯几何信息，不包含任何模型处理尺寸；
  - 所有几何量在返回前完成合法性校验，非法输入直接抛出 ValueError。
"""

import math

TILE_INFO_VERSION = 2
OUTPUT_SCALES = ["split", "auto"]

# auto 模式下模型输出块尺寸允许的取整误差（以输出块像素计）。
# 仅用于判断输出尺寸是否符合某个统一倍率，不代表模型内容几何未被改变。
SCALE_TOLERANCE_PX = 2.0

# 接缝羽化所需的最小实际重叠像素：< 2px 时正弦权重两端为 0 会退化，按均值融合处理。
MIN_FEATHER_OVERLAP_PX = 2

_TILE_INFO_HINT = (
    "请把 AdaptiveTileSplit / AdaptiveTileSplitList 的 tile_info 输出原样接入，"
    "不要手工构造或修改。"
)


def _coerce_int_field(value):
    """把字段转为 int；拒绝布尔值、字符串、非整数浮点等。"""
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


def _require_int(value, name, minimum=None):
    try:
        result = _coerce_int_field(value)
    except TypeError:
        raise ValueError(
            f"{name} 必须是整数，收到 {type(value).__name__}：{value!r}。"
        ) from None
    if minimum is not None and result < minimum:
        raise ValueError(f"{name} 必须 >= {minimum}，收到 {result}。")
    return result


def _require_positive_number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(
            f"{name} 必须是正数，收到 {type(value).__name__}：{value!r}。"
        )
    result = float(value)
    if not math.isfinite(result) or result <= 0.0:
        raise ValueError(f"{name} 必须是有限正数，收到 {value!r}。")
    return result


def map_coord(value, scale):
    """把源坐标按统一倍率映射为输出坐标。

    全项目唯一取整入口，规则固定为 half-up（非 Python round 的 ties-to-even）：
        int(math.floor(value * scale + 0.5))
    仅接受非负整数坐标与有限正数倍率。
    """
    coord = _require_int(value, "坐标", minimum=0)
    factor = _require_positive_number(scale, "缩放倍率")
    return int(math.floor(coord * factor + 0.5))


def map_rect(coord, scale):
    """把 (x0, y0, x1, y1) 四元组按同一函数映射。"""
    if not isinstance(coord, (list, tuple)) or len(coord) != 4:
        raise ValueError(f"坐标必须是 (x0, y0, x1, y1) 四元组，收到 {coord!r}。")
    return tuple(map_coord(value, scale) for value in coord)


def resolve_uniform_scale(tile_w, tile_h, out_w, out_h, tolerance_px=SCALE_TOLERANCE_PX):
    """为模型输出块尺寸求统一标量倍率并校验宽高一致性。

    使用最小二乘意义下的统一倍率：
        S = (Wt*Wo + Ht*Ho) / (Wt^2 + Ht^2)
    然后要求 |Wo - map_coord(Wt, S)| <= tolerance、|Ho - map_coord(Ht, S)| <= tolerance。
    通过后横纵坐标均使用同一个 S 映射，避免分别使用 sx/sy 造成轻微非等比变形。
    """
    tile_w = _require_int(tile_w, "tile_width", minimum=1)
    tile_h = _require_int(tile_h, "tile_height", minimum=1)
    out_w = _require_int(out_w, "输出块宽度", minimum=1)
    out_h = _require_int(out_h, "输出块高度", minimum=1)
    if isinstance(tolerance_px, bool) or not isinstance(tolerance_px, (int, float)):
        raise ValueError(
            f"tolerance_px 必须是非负有限数，收到 {tolerance_px!r}。"
        )
    tolerance_px = float(tolerance_px)
    if not math.isfinite(tolerance_px) or tolerance_px < 0.0:
        raise ValueError(
            f"tolerance_px 必须是非负有限数，收到 {tolerance_px!r}。"
        )

    denom = float(tile_w * tile_w + tile_h * tile_h)
    scale = float(tile_w * out_w + tile_h * out_h) / denom
    if not math.isfinite(scale) or scale <= 0.0:
        raise ValueError(
            f"无法从块尺寸 {tile_w}x{tile_h} → {out_w}x{out_h} 推导有效倍率：{scale!r}。"
        )

    expected_w = map_coord(tile_w, scale)
    expected_h = map_coord(tile_h, scale)
    width_error = out_w - expected_w
    height_error = out_h - expected_h
    if abs(width_error) > tolerance_px or abs(height_error) > tolerance_px:
        raise ValueError(
            "模型输出块尺寸与统一倍率不一致："
            f"estimated uniform scale={scale:.6g}，"
            f"expected output size={expected_w}x{expected_h}，"
            f"actual output size={out_w}x{out_h}，"
            f"width error={width_error:+d}px，"
            f"height error={height_error:+d}px，"
            f"allowed tolerance={tolerance_px:g}px。"
            "模型可能改变了块宽高比，或外部适配器未完成几何恢复；"
            "请检查模型输出尺寸（auto 模式不支持非等比输出）。"
        )
    return scale


def get_output_canvas_size(source_w, source_h, scale):
    """按统一倍率计算输出画布尺寸；映射后小于 1 像素时拒绝。"""
    source_w = _require_int(source_w, "source_width", minimum=1)
    source_h = _require_int(source_h, "source_height", minimum=1)
    factor = _require_positive_number(scale, "缩放倍率")
    out_w = map_coord(source_w, factor)
    out_h = map_coord(source_h, factor)
    if out_w < 1 or out_h < 1:
        raise ValueError(
            f"缩放倍率 {factor:g} 过小：源图 {source_w}x{source_h} 映射为 "
            f"{out_w}x{out_h}，无法保持有效几何结构。"
        )
    return out_w, out_h


def _field_int(tile_info, key, minimum=None):
    if key not in tile_info or tile_info[key] is None:
        raise ValueError(f'tile_info 缺少必填字段 "{key}"。{_TILE_INFO_HINT}')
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


def _normalize_coords(raw, source_w, source_h, tile_w, tile_h):
    if not isinstance(raw, (list, tuple)) or len(raw) == 0:
        raise ValueError(
            'tile_info 字段 "coords" 必须是非空列表，每项为 (x0, y0, x1, y1)。'
            + _TILE_INFO_HINT
        )
    coords = []
    seen = set()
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
        if not (0 <= x0 < x1 <= source_w and 0 <= y0 < y1 <= source_h):
            raise ValueError(
                f'tile_info 字段 "coords" 第 {index} 项 {(x0, y0, x1, y1)} 超出原图 '
                f"{source_w}x{source_h} 范围（要求 0<=x0<x1<=source_width、"
                "0<=y0<y1<=source_height）。"
            )
        if x1 - x0 != tile_w or y1 - y0 != tile_h:
            raise ValueError(
                f'tile_info 字段 "coords" 第 {index} 项 {(x0, y0, x1, y1)} 的尺寸 '
                f"{x1 - x0}x{y1 - y0} 必须严格等于块尺寸 {tile_w}x{tile_h}"
                "（v2 只接受完整 Tile 切片）。"
            )
        rect = (x0, y0, x1, y1)
        if rect in seen:
            raise ValueError(
                f'tile_info 字段 "coords" 存在重复坐标：第 {index} 项 {rect}。'
            )
        seen.add(rect)
        coords.append(rect)

    order_keys = [(y0, x0) for (x0, y0, _, _) in coords]
    if order_keys != sorted(order_keys):
        raise ValueError(
            'tile_info 字段 "coords" 必须按行优先（Row-major：y0 升序、'
            "同 y0 内 x0 升序）排列。"
        )
    return coords


def _check_coverage(coords, source_w, source_h):
    """逐行 / 逐列扫描坐标区间，确认无空洞、无越界地覆盖整个源画布。

    单块尺寸严格等于 tile_w x tile_h 由 `_normalize_coords()` 前置保证，
    此处只检查行 / 列方向的连续覆盖与边界。
    """
    ys = sorted({y0 for (_, y0, _, _) in coords})
    xs = sorted({x0 for (x0, _, _, _) in coords})

    for y in ys:
        row = sorted((x0, x1) for (x0, y0, x1, _) in coords if y0 == y)
        if row[0][0] != 0:
            raise ValueError(
                f'tile_info 第 y={y} 行未从 x=0 开始（首块 x0={row[0][0]}），'
                "无法完整覆盖原图宽度。"
            )
        prev_end = row[0][1]
        for x0, x1 in row[1:]:
            if x0 > prev_end:
                raise ValueError(
                    f'tile_info 第 y={y} 行在 x=[{prev_end}, {x0}) 出现覆盖空洞。'
                )
            prev_end = max(prev_end, x1)
        if prev_end != source_w:
            raise ValueError(
                f"tile_info 第 y={y} 行未覆盖到原图右边界："
                f"实际到 x={prev_end}，应为 {source_w}。"
            )

    for x in xs:
        col = sorted((y0, y1) for (x0, y0, _, y1) in coords if x0 == x)
        if col[0][0] != 0:
            raise ValueError(
                f'tile_info 第 x={x} 列未从 y=0 开始（首块 y0={col[0][0]}），'
                "无法完整覆盖原图高度。"
            )
        prev_end = col[0][1]
        for y0, y1 in col[1:]:
            if y0 > prev_end:
                raise ValueError(
                    f'tile_info 第 x={x} 列在 y=[{prev_end}, {y0}) 出现覆盖空洞。'
                )
            prev_end = max(prev_end, y1)
        if prev_end != source_h:
            raise ValueError(
                f'tile_info 第 x={x} 列未覆盖到原图下边界：'
                f"实际到 y={prev_end}，应为 {source_h}。"
            )


def validate_tile_info(tile_info):
    """校验并规整 TILE_INFO v2 字典，返回仅含白名单字段的副本。

    分两层校验：
      1. 结构层：版本、字段类型/范围、坐标严格等于块尺寸、唯一性、
         行优先顺序、行列数与网格完整性；
      2. 覆盖层：逐行/逐列扫描确认无空洞地覆盖整个源画布。
    实际重叠量由坐标决定，不要求与名义 overlap 相等；v1 旧元数据无法
    可靠迁移（其分块可能已被缩放），直接拒绝并提示重新运行 Split。
    """
    if not isinstance(tile_info, dict):
        raise TypeError(
            "tile_info 必须从 AdaptiveTileSplit 的 tile_info 输出接入。"
        )

    version = _field_int(tile_info, "version", minimum=1)
    if version > TILE_INFO_VERSION:
        raise ValueError(
            f"tile_info 版本 {version} 高于当前插件支持的版本 {TILE_INFO_VERSION}，"
            "请升级 ComfyUI-AdaptiveTile 后重试。"
        )
    if version < TILE_INFO_VERSION:
        raise ValueError(
            f"tile_info 版本 {version} 过旧（AdaptiveTile 2.0 仅支持版本 "
            f"{TILE_INFO_VERSION} 的纯几何元数据），请重新运行 AdaptiveTileSplit 生成。"
        )

    source_w = _field_int(tile_info, "source_width", minimum=1)
    source_h = _field_int(tile_info, "source_height", minimum=1)
    tile_w = _field_int(tile_info, "tile_width", minimum=1)
    tile_h = _field_int(tile_info, "tile_height", minimum=1)
    if tile_w > source_w or tile_h > source_h:
        raise ValueError(
            f"tile_info 块尺寸 {tile_w}x{tile_h} 不能大于原图 {source_w}x{source_h}。"
        )
    overlap = _field_int(tile_info, "overlap", minimum=0)
    if overlap >= min(tile_w, tile_h):
        raise ValueError(
            f'tile_info 字段 "overlap"={overlap} 必须小于块尺寸 {tile_w}x{tile_h}。'
        )
    batch_size = _field_int(tile_info, "batch_size", minimum=1)
    actual_cols = _field_int(tile_info, "actual_cols", minimum=1)
    actual_rows = _field_int(tile_info, "actual_rows", minimum=1)
    tile_count = _field_int(tile_info, "tile_count", minimum=1)

    if "coords" not in tile_info or tile_info["coords"] is None:
        raise ValueError(f'tile_info 缺少必填字段 "coords"。{_TILE_INFO_HINT}')
    coords = _normalize_coords(
        tile_info["coords"], source_w, source_h, tile_w, tile_h
    )

    xs = sorted({x0 for (x0, _, _, _) in coords})
    ys = sorted({y0 for (_, y0, _, _) in coords})
    if actual_cols != len(xs):
        raise ValueError(
            f'tile_info 字段 "actual_cols"={actual_cols} 与坐标推导值 {len(xs)} 不一致。'
        )
    if actual_rows != len(ys):
        raise ValueError(
            f'tile_info 字段 "actual_rows"={actual_rows} 与坐标推导值 {len(ys)} 不一致。'
        )
    if tile_count != len(coords):
        raise ValueError(
            f'tile_info 字段 "tile_count"={tile_count} 与 coords 数量 {len(coords)} 不一致。'
        )
    if tile_count != actual_cols * actual_rows:
        raise ValueError(
            f'tile_info 网格不完整：actual_cols×actual_rows={actual_cols}×{actual_rows}'
            f"={actual_cols * actual_rows}，但 tile_count={tile_count}。"
        )

    expected_pairs = {(x, y) for y in ys for x in xs}
    actual_pairs = {(x0, y0) for (x0, y0, _, _) in coords}
    missing = sorted(expected_pairs - actual_pairs)
    if missing:
        raise ValueError(
            f'tile_info 网格缺少坐标位置：{missing[:5]}'
            f"（共缺 {len(missing)} 个），coords 必须覆盖完整网格。"
        )

    for y in ys:
        row_xs = tuple(x0 for (x0, y0, _, _) in coords if y0 == y)
        if row_xs != tuple(xs):
            raise ValueError(
                f"tile_info 第 y={y} 行的列位置 {row_xs} 与其他行 {tuple(xs)} 不一致。"
            )
    for x in xs:
        col_ys = tuple(y0 for (x0, y0, _, _) in coords if x0 == x)
        if col_ys != tuple(ys):
            raise ValueError(
                f"tile_info 第 x={x} 列的行位置 {col_ys} 与其他列 {tuple(ys)} 不一致。"
            )

    _check_coverage(coords, source_w, source_h)

    return {
        "version": version,
        "source_width": source_w,
        "source_height": source_h,
        "tile_width": tile_w,
        "tile_height": tile_h,
        "overlap": overlap,
        "batch_size": batch_size,
        "actual_cols": actual_cols,
        "actual_rows": actual_rows,
        "tile_count": tile_count,
        "coords": coords,
    }


def build_tile_info(
    source_width,
    source_height,
    tile_width,
    tile_height,
    overlap,
    coords,
    batch_size=1,
):
    """构造并校验 tile_info v2（只含几何白名单字段）。

    Split 节点统一通过本函数生成元数据；返回值为 normalize 后的字典
    （coords 为四元组列表），并已完成全部结构与覆盖校验。
    """
    source_w = _require_int(source_width, "source_width", minimum=1)
    source_h = _require_int(source_height, "source_height", minimum=1)
    tile_w = _require_int(tile_width, "tile_width", minimum=1)
    tile_h = _require_int(tile_height, "tile_height", minimum=1)
    overlap = _require_int(overlap, "overlap", minimum=0)
    batch_size = _require_int(batch_size, "batch_size", minimum=1)

    normalized_coords = _normalize_coords(
        coords, source_w, source_h, tile_w, tile_h
    )
    xs = sorted({x0 for (x0, _, _, _) in normalized_coords})
    ys = sorted({y0 for (_, y0, _, _) in normalized_coords})
    tile_info = {
        "version": TILE_INFO_VERSION,
        "source_width": source_w,
        "source_height": source_h,
        "tile_width": tile_w,
        "tile_height": tile_h,
        "overlap": overlap,
        "batch_size": batch_size,
        "actual_cols": len(xs),
        "actual_rows": len(ys),
        "tile_count": len(normalized_coords),
        "coords": normalized_coords,
    }
    return validate_tile_info(tile_info)


def _positive_overlap_rect(a, b):
    ox0 = max(a[0], b[0])
    oy0 = max(a[1], b[1])
    ox1 = min(a[2], b[2])
    oy1 = min(a[3], b[3])
    return ox1 > ox0 and oy1 > oy0


def _compute_neighbors(out_coords):
    """按映射后是否为「正面积重叠」计算每个 Region 的四邻接布尔值与全局重叠标记。"""
    n = len(out_coords)
    neighbor_flags = [
        {"left": False, "right": False, "top": False, "bottom": False}
        for _ in range(n)
    ]
    has_overlap = False
    for i in range(n):
        a = out_coords[i]
        for j in range(i + 1, n):
            b = out_coords[j]
            if not _positive_overlap_rect(a, b):
                continue
            has_overlap = True
            if b[0] < a[0]:
                neighbor_flags[i]["left"] = True
                neighbor_flags[j]["right"] = True
            if b[2] > a[2]:
                neighbor_flags[i]["right"] = True
                neighbor_flags[j]["left"] = True
            if b[1] < a[1]:
                neighbor_flags[i]["top"] = True
                neighbor_flags[j]["bottom"] = True
            if b[3] > a[3]:
                neighbor_flags[i]["bottom"] = True
                neighbor_flags[j]["top"] = True
    return neighbor_flags, has_overlap


def _grid_boundary_overlaps(tile_info, regions, *, validate=True):
    """按 tile_info 的行列网格邻接关系计算相邻 Region 的接缝重叠像素。

    与 regions[i]["neighbors"] 不同，这里只把网格中同一行相邻列（水平边界）
    或同一列相邻行（垂直边界）视为接缝：
      - 水平边界只统计 X 方向重叠 max(0, min(x1a,x1b)-max(x0a,x0b))；
      - 垂直边界只统计 Y 方向重叠 max(0, min(y1a,y1b)-max(y0a,y0b))。
    actual_overlap_stats() 与羽化边判定共用本函数，保证提示与 Mask 行为同源。

    返回 dict：
      directional[i] = {"left","right","top","bottom"} 各方向最大重叠像素；
      horizontal / vertical = [(前块索引, 后块索引, 重叠像素), ...]，
      水平方向前块在左、垂直方向前块在上。
    """
    meta = validate_tile_info(tile_info) if validate else tile_info
    coords = meta["coords"]
    if len(regions) != len(coords):
        raise ValueError(
            f"regions 数量 {len(regions)} 与 tile_info 块数 {len(coords)} 不一致。"
        )
    index_by_pos = {
        (x0, y0): index
        for index, (x0, y0, _, _) in enumerate(coords)
    }
    xs = sorted({x0 for (x0, _, _, _) in coords})
    ys = sorted({y0 for (_, y0, _, _) in coords})
    directional = [
        {"left": 0, "right": 0, "top": 0, "bottom": 0}
        for _ in regions
    ]
    horizontal = []
    vertical = []
    for y in ys:
        for col in range(len(xs) - 1):
            i = index_by_pos[(xs[col], y)]
            j = index_by_pos[(xs[col + 1], y)]
            a = regions[i]
            b = regions[j]
            overlap = max(0, min(a["x1"], b["x1"]) - max(a["x0"], b["x0"]))
            horizontal.append((i, j, overlap))
            directional[i]["right"] = max(directional[i]["right"], overlap)
            directional[j]["left"] = max(directional[j]["left"], overlap)
    for x in xs:
        for row in range(len(ys) - 1):
            i = index_by_pos[(x, ys[row])]
            j = index_by_pos[(x, ys[row + 1])]
            a = regions[i]
            b = regions[j]
            overlap = max(0, min(a["y1"], b["y1"]) - max(a["y0"], b["y0"]))
            vertical.append((i, j, overlap))
            directional[i]["bottom"] = max(directional[i]["bottom"], overlap)
            directional[j]["top"] = max(directional[j]["top"], overlap)
    return {
        "directional": directional,
        "horizontal": horizontal,
        "vertical": vertical,
    }


def actual_overlap_stats(tile_info, regions, *, validate=True, bounds=None):
    """统计映射后网格边界的实际重叠情况，供 Merge info 提示使用。

    返回 dict：
      - has_actual_overlap：任意两块（含对角）存在正面积重叠；
      - horizontal_overlaps / vertical_overlaps：网格邻接边的 (前块, 后块, 重叠)；
      - has_zero_overlap_boundary：存在重叠为 0 的网格边界；
      - has_thin_overlap：存在 0 < 重叠 < 2px 的网格边界（羽化退化为均值融合）。
    """
    if bounds is None:
        bounds = _grid_boundary_overlaps(tile_info, regions, validate=validate)
    horizontal = bounds["horizontal"]
    vertical = bounds["vertical"]
    boundary_values = [ov for _, _, ov in horizontal] + [
        ov for _, _, ov in vertical
    ]

    has_actual_overlap = False
    count = len(regions)
    for i in range(count):
        a = regions[i]
        for j in range(i + 1, count):
            b = regions[j]
            if (
                min(a["x1"], b["x1"]) > max(a["x0"], b["x0"])
                and min(a["y1"], b["y1"]) > max(a["y0"], b["y0"])
            ):
                has_actual_overlap = True
                break
        if has_actual_overlap:
            break

    return {
        "has_actual_overlap": has_actual_overlap,
        "horizontal_overlaps": horizontal,
        "vertical_overlaps": vertical,
        "has_zero_overlap_boundary": any(ov == 0 for ov in boundary_values),
        "has_thin_overlap": any(
            0 < ov < MIN_FEATHER_OVERLAP_PX for ov in boundary_values
        ),
    }


def _check_mapped_coords(meta, out_coords, out_w, out_h, scale):
    """校验映射后的坐标：有效尺寸、范围、按行/列单调、覆盖完整输出画布。"""
    source_w = meta["source_width"]
    source_h = meta["source_height"]
    coords = meta["coords"]

    for index, ((sx0, sy0, sx1, sy1), rect) in enumerate(zip(coords, out_coords)):
        x0, y0, x1, y1 = rect
        if x1 <= x0 or y1 <= y0:
            raise ValueError(
                f"第 {index} 个 Tile 映射为零尺寸 Region：原坐标 "
                f"{(sx0, sy0, sx1, sy1)} → {rect}（scale={scale:.6g}）。"
                "缩放倍率过小，无法保持有效几何结构。"
            )
        if not (0 <= x0 < x1 <= out_w and 0 <= y0 < y1 <= out_h):
            raise ValueError(
                f"第 {index} 个 Tile 的原坐标 {(sx0, sy0, sx1, sy1)} 映射为 "
                f"{rect}，超出输出画布 {out_w}x{out_h}（scale={scale:.6g}）。"
            )

    # 同一行内 x 单调、同一列内 y 单调（按源坐标行优先顺序直接检查，不重新排序）
    ys = sorted({sy0 for (_, sy0, _, _) in coords})
    xs = sorted({sx0 for (sx0, _, _, _) in coords})
    for y in ys:
        row = [
            rect for ((_, sy0, _, _), rect) in zip(coords, out_coords)
            if sy0 == y
        ]
        for prev, cur in zip(row, row[1:]):
            if cur[0] < prev[0] or cur[2] < prev[2]:
                raise ValueError(
                    f"映射后第 y={y} 行的 x 坐标不单调：{prev} 与 {cur}"
                    f"（scale={scale:.6g}）。"
                )
    for x in xs:
        col = [
            rect for ((sx0, _, _, _), rect) in zip(coords, out_coords)
            if sx0 == x
        ]
        for prev, cur in zip(col, col[1:]):
            if cur[1] < prev[1] or cur[3] < prev[3]:
                raise ValueError(
                    f"映射后第 x={x} 列的 y 坐标不单调：{prev} 与 {cur}"
                    f"（scale={scale:.6g}）。"
                )

    # 覆盖完整输出画布（无空洞、边界对齐）
    _check_mapped_coverage(out_coords, out_w, out_h, scale)

    min_x = min(r[0] for r in out_coords)
    min_y = min(r[1] for r in out_coords)
    max_x = max(r[2] for r in out_coords)
    max_y = max(r[3] for r in out_coords)
    if (min_x, min_y, max_x, max_y) != (0, 0, out_w, out_h):
        raise ValueError(
            f"映射后的坐标边界 ({min_x}, {min_y}, {max_x}, {max_y}) 与输出画布 "
            f"{out_w}x{out_h} 不一致（source={source_w}x{source_h}, scale={scale:.6g}）。"
        )


def _check_mapped_coverage(out_coords, out_w, out_h, scale):
    xs = sorted({r[0] for r in out_coords})
    ys = sorted({r[1] for r in out_coords})
    for y in ys:
        row = sorted((r[0], r[2]) for r in out_coords if r[1] == y)
        if row[0][0] != 0:
            raise ValueError(
                f"映射后第 y={y} 行未从 x=0 开始（scale={scale:.6g}）。"
            )
        prev_end = row[0][1]
        for x0, x1 in row[1:]:
            if x0 > prev_end:
                raise ValueError(
                    f"映射后第 y={y} 行在 x=[{prev_end}, {x0}) 出现覆盖空洞"
                    f"（scale={scale:.6g}）。"
                )
            prev_end = max(prev_end, x1)
        if prev_end != out_w:
            raise ValueError(
                f"映射后第 y={y} 行未覆盖到画布右边界：{prev_end} != {out_w}"
                f"（scale={scale:.6g}）。"
            )
    for x in xs:
        col = sorted((r[1], r[3]) for r in out_coords if r[0] == x)
        if col[0][0] != 0:
            raise ValueError(
                f"映射后第 x={x} 列未从 y=0 开始（scale={scale:.6g}）。"
            )
        prev_end = col[0][1]
        for y0, y1 in col[1:]:
            if y0 > prev_end:
                raise ValueError(
                    f"映射后第 x={x} 列在 y=[{prev_end}, {y0}) 出现覆盖空洞"
                    f"（scale={scale:.6g}）。"
                )
            prev_end = max(prev_end, y1)
        if prev_end != out_h:
            raise ValueError(
                f"映射后第 x={x} 列未覆盖到画布下边界：{prev_end} != {out_h}"
                f"（scale={scale:.6g}）。"
            )


def resolve_output_geometry(tile_info, in_h, in_w, output_scale, *, validate=True):
    """Merge / ColorMatch 共用的唯一几何解析入口。

    参数：
      - tile_info: TILE_INFO v2（来自 Split，原样接入）
      - in_h, in_w: 输入块的实际高度 / 宽度（模型输出块尺寸）
      - output_scale: "split"（输出原分辨率，scale=1）或 "auto"
        （按输入块与原始块尺寸求统一倍率，保留模型输出分辨率）

    返回已通过全部合法性检查的完整几何结果：
      mode / scale / out_w / out_h / out_coords / regions / has_actual_overlap
    其中 regions[i] 含矩形、宽高与 neighbors 布尔标记（仅正面积重叠才算邻接）。
    validate=False 时跳过 validate_tile_info，调用方必须保证 tile_info 已经过校验。
    """
    meta = validate_tile_info(tile_info) if validate else tile_info
    in_h = _require_int(in_h, "输入块高度", minimum=1)
    in_w = _require_int(in_w, "输入块宽度", minimum=1)

    if output_scale is None:
        output_scale = "split"
    if output_scale not in OUTPUT_SCALES:
        raise ValueError(
            f"output_scale 必须是 {OUTPUT_SCALES} 之一，收到 {output_scale!r}。"
        )
    mode = output_scale

    if mode == "split":
        scale = 1.0
    else:
        scale = resolve_uniform_scale(
            meta["tile_width"], meta["tile_height"], in_w, in_h
        )

    out_w, out_h = get_output_canvas_size(
        meta["source_width"], meta["source_height"], scale
    )
    out_coords = [map_rect(coord, scale) for coord in meta["coords"]]
    _check_mapped_coords(meta, out_coords, out_w, out_h, scale)

    neighbor_flags, has_overlap = _compute_neighbors(out_coords)
    regions = []
    for rect, flags in zip(out_coords, neighbor_flags):
        x0, y0, x1, y1 = rect
        regions.append({
            "x0": x0,
            "y0": y0,
            "x1": x1,
            "y1": y1,
            "w": x1 - x0,
            "h": y1 - y0,
            "neighbors": {
                "left": bool(flags["left"]),
                "right": bool(flags["right"]),
                "top": bool(flags["top"]),
                "bottom": bool(flags["bottom"]),
            },
        })

    return {
        "mode": mode,
        "scale": scale,
        "out_w": out_w,
        "out_h": out_h,
        "out_coords": out_coords,
        "regions": regions,
        "has_actual_overlap": bool(has_overlap),
    }
