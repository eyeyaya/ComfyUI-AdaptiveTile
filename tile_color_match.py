"""分块颜色匹配节点：在拼图前逐块校正模型链带来的偏色 / 亮度 / 对比度漂移。

分块采样 + 拼图时，每块由模型独立处理，块与块之间常出现轻微色差，
即使有 sine 羽化也会在接缝处留下色带。颜色匹配放在「采样之后、拼图之前」，
按块做仿射校正 y = gain * x + bias（逐通道增益 + 偏置），选择两种方式之一：

  - reference：向参考图对齐。每块按 tile_info 里的真实 coords 在参考图上裁出
    对应区域，逐通道做均值 / 标准差匹配（Reinhard 式）。接原图作为参考图
    时最稳，不受邻块影响、无累积误差。
  - overlap：重叠区自洽。利用已知 coords / overlap 找出相邻块的重叠区域，
    以「变换后两块在重叠区的均值与标准差一致」为约束，加正则项把增益拉回 1、
    偏置拉回 0（防止整图整体漂移），全局最小二乘一次解出每块的 gain / bias。
    不依赖块顺序，3x3 及以上网格也稳定；overlap=0 或单块时自动跳过。

输出张量的数量、尺寸与输入完全一致（模型链改变了块分辨率也照常输出原尺寸），
直接接 unified 的 AdaptiveTileMerge 即可。颜色匹配必须在拼图之前，
拼合后再调整只能改变整体色调，无法消除接缝。
"""

import logging

import torch

logger = logging.getLogger(__name__)

try:  # 作为包模块（ComfyUI 加载）时
    from . import tile_geometry as _geometry
    from .adaptive_tile import (
        _as_image_tensor, _image_frames, _scale_image, validate_tile_info,
        UPSCALE_METHODS, OUTPUT_SCALES,
    )
    from .node_utils import (
        unwrap_single_input as _unwrap_single_input,
        validate_option as _validate_option,
        validate_unit_interval as _validate_unit_interval,
    )
except ImportError:  # 独立脚本 / 单文件测试时
    import tile_geometry as _geometry
    from adaptive_tile import (
        _as_image_tensor, _image_frames, _scale_image, validate_tile_info,
        UPSCALE_METHODS, OUTPUT_SCALES,
    )
    from node_utils import (
        unwrap_single_input as _unwrap_single_input,
        validate_option as _validate_option,
        validate_unit_interval as _validate_unit_interval,
    )

COLOR_MATCH_METHODS = ["auto", "reference", "overlap"]

# INPUT_IS_LIST 节点里 reference 只接受单张 / 单批参考图：上游若输出多元素列表
# （如 AdaptiveTileSplitList 的 tiles），无法确定该取哪一张，直接报错并给出接法，
# 不静默取第一个、也不把分块列表当参考帧拼接。
_REFERENCE_LIST_HINT = (
    "请接单张 / 单批参考图（普通 IMAGE 输出，或只含 1 个元素的列表），"
    "直接连接原图 / Load Image 等 IMAGE 输出，不要接输出多元素列表的节点"
    "（如 AdaptiveTileSplitList 的 tiles）；若手里只有逐块列表，"
    "请先经 AdaptiveTileMerge 拼回整图后再接入 reference。"
)

GAIN_LIMIT = 1.6      # 允许的最大增益（范围 1/1.6 .. 1.6），防止极端色块过曝 / 过暗
MIN_STD = 1e-4        # 低于该标准差的区域视为纯色，不计算增益
RIDGE_WEIGHT = 1e-3   # 数值稳定性用的极小岭正则（避免孤立块 / 奇异矩阵）
STD_WEIGHT = 0.5      # 标准差约束相对均值约束的权重

_METHOD_LABELS = {
    "reference": "参考图对齐",
    "overlap": "重叠区自洽",
    "off": "关闭",
}


def _region_stats(region):
    """返回区域 [..., C] 的逐通道均值与总体标准差（float32）。"""
    flat = region.reshape(-1, region.shape[-1]).float()
    return flat.mean(dim=0), flat.std(dim=0, unbiased=False)


def _region_mean(region):
    """返回区域 [..., C] 的逐通道均值（float32），与 `_region_stats()[0]` 同口径。"""
    return region.reshape(-1, region.shape[-1]).float().mean(dim=0)


def _local_rect(coord, overlap_rect, tile_h, tile_w):
    """把最终图坐标下的重叠区域换算成某一真实块内的像素范围。"""
    ax0, ay0, ax1, ay1 = coord
    ox0, oy0, ox1, oy1 = overlap_rect
    sx = tile_w / float(max(1, ax1 - ax0))
    sy = tile_h / float(max(1, ay1 - ay0))
    x0 = max(0, min(tile_w - 1, int(round((ox0 - ax0) * sx))))
    x1 = max(x0 + 1, min(tile_w, int(round((ox1 - ax0) * sx))))
    y0 = max(0, min(tile_h - 1, int(round((oy0 - ay0) * sy))))
    y1 = max(y0 + 1, min(tile_h, int(round((oy1 - ay0) * sy))))
    return x0, y0, x1, y1


def _overlap_transform(tiles_b, coords):
    """对同一 batch 的全部块求解重叠区自洽的 gain / bias。

    返回 (gain [N, C], bias [N, C], 重叠对数, 参与校正的块数, 是否回退)。
    没有重叠约束的块保持恒等变换（gain=1, bias=0）；同一批块尺寸必须一致，
    线性方程组求解失败（奇异 / 非有限结果）时回退为恒等变换并返回
    ``fallback=True``，由调用方在 info 中提示。解在 float64 下有限、但转回
    输入 dtype（如 float16）时溢出为 inf，同样按求解失败回退。
    """
    n = len(coords)
    if len(tiles_b) < n:
        raise ValueError(
            f"颜色匹配的块数量不足：需要 {n} 块，实际 {len(tiles_b)} 块。"
        )
    channels = tiles_b[0].shape[-1]
    device = tiles_b[0].device
    dtype = tiles_b[0].dtype
    identity_gain = torch.ones((n, channels), device=device, dtype=dtype)
    zero_bias = torch.zeros((n, channels), device=device, dtype=dtype)

    tile_h = int(tiles_b[0].shape[1])
    tile_w = int(tiles_b[0].shape[2])
    for index, tile in enumerate(tiles_b):
        if int(tile.shape[1]) != tile_h or int(tile.shape[2]) != tile_w:
            raise ValueError(
                "颜色匹配要求同一批的块尺寸一致："
                f"第 0 块为 {tile_h}x{tile_w}，第 {index} 块为 "
                f"{int(tile.shape[1])}x{int(tile.shape[2])}。"
            )
    if n <= 1:
        return identity_gain, zero_bias, 0, 0, False

    pair_stats = []
    used = set()
    for i in range(n):
        ax0, ay0, ax1, ay1 = coords[i]
        for j in range(i + 1, n):
            bx0, by0, bx1, by1 = coords[j]
            ox0, oy0 = max(ax0, bx0), max(ay0, by0)
            ox1, oy1 = min(ax1, bx1), min(ay1, by1)
            if ox1 <= ox0 or oy1 <= oy0:
                continue
            ix0, iy0, ix1, iy1 = _local_rect(coords[i], (ox0, oy0, ox1, oy1), tile_h, tile_w)
            jx0, jy0, jx1, jy1 = _local_rect(coords[j], (ox0, oy0, ox1, oy1), tile_h, tile_w)
            mu_i, sd_i = _region_stats(tiles_b[i][0, iy0:iy1, ix0:ix1, :])
            mu_j, sd_j = _region_stats(tiles_b[j][0, jy0:jy1, jx0:jx1, :])
            pair_stats.append((
                i, j,
                mu_i.double().cpu(), sd_i.double().cpu(),
                mu_j.double().cpu(), sd_j.double().cpu(),
            ))
            used.add(i)
            used.add(j)

    if not pair_stats:
        return identity_gain, zero_bias, 0, 0, False

    used_list = sorted(used)
    tile_mu = []
    tile_sd = []
    for index in used_list:
        mu, sd = _region_stats(tiles_b[index][0])
        tile_mu.append(mu.double().cpu())
        tile_sd.append(sd.double().cpu())

    rows = len(pair_stats) * 2 + 2 + 2 * n
    cols = 2 * n
    mat = torch.zeros((channels, rows, cols), dtype=torch.float64)
    rhs = torch.zeros((channels, rows), dtype=torch.float64)
    weights = torch.zeros((rows,), dtype=torch.float64)

    row = 0
    for i, j, mu_i, sd_i, mu_j, sd_j in pair_stats:
        # 均值约束：s_i * mu_i + b_i = s_j * mu_j + b_j
        mat[:, row, i] = mu_i
        mat[:, row, j] = -mu_j
        mat[:, row, n + i] = 1.0
        mat[:, row, n + j] = -1.0
        weights[row] = 1.0
        row += 1
        # 标准差约束：s_i * sd_i = s_j * sd_j。按两块的较大标准差归一化，
        # 让约束衡量的是相对误差，避免窄重叠区因方差很小而被增益正则淹没。
        std_scale = torch.clamp(torch.maximum(sd_i, sd_j), min=0.01)
        mat[:, row, i] = sd_i / std_scale
        mat[:, row, j] = -sd_j / std_scale
        weights[row] = STD_WEIGHT
        row += 1

    # 基准约束：参与校正的块在校正后，按块平均的均值与标准差仍等于校正前，
    # 即只消除块间色差、不让整图整体变亮 / 变暗 / 反差漂移。
    share = 1.0 / len(used_list)
    mean_row = row
    std_row = row + 1
    mean_before = torch.zeros((channels,), dtype=torch.float64)
    std_before = torch.zeros((channels,), dtype=torch.float64)
    for index, mu, sd in zip(used_list, tile_mu, tile_sd):
        mat[:, mean_row, index] = share * mu
        mat[:, mean_row, n + index] = share
        mat[:, std_row, index] = share * sd
        mean_before += share * mu
        std_before += share * sd
    rhs[:, mean_row] = mean_before
    weights[mean_row] = 1.0
    rhs[:, std_row] = std_before
    weights[std_row] = STD_WEIGHT
    row += 2

    # 极小岭正则：孤立块（无重叠约束）保持恒等变换，并保证矩阵可解。
    for i in range(n):
        mat[:, row, i] = 1.0
        rhs[:, row] = 1.0
        weights[row] = RIDGE_WEIGHT
        row += 1
        mat[:, row, n + i] = 1.0
        weights[row] = RIDGE_WEIGHT
        row += 1

    weighted = mat * weights.view(1, rows, 1)
    normal = torch.einsum("cmi,cmj->cij", weighted, mat)
    target = torch.einsum("cmi,cm->ci", weighted, rhs)
    normal = normal + torch.eye(cols, dtype=torch.float64).unsqueeze(0) * 1e-8
    try:
        solution = torch.linalg.solve(normal, target.unsqueeze(-1)).squeeze(-1)  # [C, 2N]
    except RuntimeError as exc:  # 包含 torch.linalg.LinAlgError
        logger.warning("AdaptiveTile color match overlap solve failed: %s", exc)
        return identity_gain, zero_bias, len(pair_stats), 0, True
    if not bool(torch.isfinite(solution).all()):
        logger.warning("AdaptiveTile color match overlap solve returned non-finite values")
        return identity_gain, zero_bias, len(pair_stats), 0, True
    gain = solution[:, :n].T.to(device=device, dtype=dtype)
    bias = solution[:, n:].T.to(device=device, dtype=dtype)
    if not (bool(torch.isfinite(gain).all()) and bool(torch.isfinite(bias).all())):
        # float64 求解结果有限，但转回低精度 dtype（float16 / bfloat16）时溢出为 inf，
        # 若直接使用会被后续 clamp 成 1.0 并输出脏数据，这里一律按求解失败回退恒等。
        logger.warning(
            "AdaptiveTile color match overlap solution overflows %s after cast", dtype
        )
        return identity_gain, zero_bias, len(pair_stats), 0, True
    return gain, bias, len(pair_stats), len(used), False


def _match_frame(tile, target, strength):
    """把单帧 tile [1,H,W,C] 向同尺寸的 target 做逐通道均值 / 标准差匹配。

    返回 (校正后的帧，gain [C]，bias [C])；gain 已限幅并按 strength 混合。
    """
    channels = int(tile.shape[-1])
    common = min(channels, int(target.shape[-1]))
    t = tile[0, ..., :common]
    r = target[0, ..., :common].to(device=tile.device, dtype=tile.dtype)
    mu_t, sd_t = _region_stats(t)
    mu_r, sd_r = _region_stats(r)

    raw_gain = torch.where(
        sd_t > MIN_STD,
        sd_r / torch.clamp(sd_t, min=MIN_STD),
        torch.ones_like(sd_t),
    )
    raw_gain = torch.clamp(raw_gain, 1.0 / GAIN_LIMIT, GAIN_LIMIT)
    raw_bias = mu_r - raw_gain * mu_t

    gain = 1.0 + (raw_gain - 1.0) * strength
    bias = raw_bias * strength

    if common < channels:
        pad = channels - common
        gain = torch.cat([gain, torch.ones(pad, device=gain.device, dtype=gain.dtype)])
        bias = torch.cat([bias, torch.zeros(pad, device=bias.device, dtype=bias.dtype)])

    out = tile * gain.view(1, 1, 1, channels) + bias.view(1, 1, 1, channels)
    return out, gain, bias


def _reference_region_rect(ref_h, ref_w, meta, regions, out_w, out_h, p):
    """返回参考图坐标系下第 p 块对应的矩形 ``(x0, y0, x1, y1)``（左闭右开）。

    不再把整张参考图放大到输出画布再裁剪，而是按参考图尺寸分三档取矩形：

      - T1 参考图尺寸 == 输出画布：直接取 ``regions[p]``（输出画布坐标），
        与旧「整图拉伸到输出画布再裁剪」逐像素同源；
      - T2 参考图尺寸 == 原图尺寸：直接取 ``meta["coords"][p]``（原图坐标），
        避免经 ``regions`` 逆映射产生二次取整偏差；
      - T3 其他尺寸：从输出画布矩形按比例逆映射（floor 起点 / ceil 终点，
        clamp 至参考图范围，宽高至少 1px），复刻旧实现的几何语义。

    全程整数有理数运算（``//`` 与取负 ``//`` 实现 floor / ceil），
    避免大尺寸下浮点误差导致 1px 漂移。
    """
    if ref_w == out_w and ref_h == out_h:
        region = regions[p]
        return region["x0"], region["y0"], region["x1"], region["y1"]
    if ref_w == meta["source_width"] and ref_h == meta["source_height"]:
        x0, y0, x1, y1 = meta["coords"][p]
        return x0, y0, x1, y1
    region = regions[p]
    rx0 = (region["x0"] * ref_w) // out_w
    ry0 = (region["y0"] * ref_h) // out_h
    rx1 = -((-(region["x1"] * ref_w)) // out_w)
    ry1 = -((-(region["y1"] * ref_h)) // out_h)
    rx0 = max(0, min(rx0, ref_w))
    ry0 = max(0, min(ry0, ref_h))
    rx1 = max(0, min(rx1, ref_w))
    ry1 = max(0, min(ry1, ref_h))
    if rx1 <= rx0:
        rx0 = min(rx0, ref_w - 1)
        rx1 = rx0 + 1
    if ry1 <= ry0:
        ry0 = min(ry0, ref_h - 1)
        ry1 = ry0 + 1
    return rx0, ry0, rx1, ry1


def _format_ranges(gains, biases):
    if not gains:
        return ""
    all_gain = torch.cat([g.reshape(-1).float() for g in gains])
    all_bias = torch.cat([b.reshape(-1).float() for b in biases])
    gain_min, gain_max = all_gain.aminmax()
    bias_min, bias_max = all_bias.aminmax()
    return (
        f" | 增益 {gain_min.item():.3f}–{gain_max.item():.3f}"
        f" | 偏置 {bias_min.item():+.3f}–{bias_max.item():+.3f}"
    )


def _color_match_core(
    tiles, tile_info, method="auto", strength=1.0, reference=None,
    as_list=False, output_scale="split", resample_method="lanczos",
):
    """颜色匹配核心实现，batch 与 list 两个节点共用。

    List 输入按块视图直接处理：不再先 torch.cat 成整批再 clone 一份输出，
    只给实际校正过的块分配新张量，跳过的块复用原视图，降低拼图前的峰值显存。

    几何解析与 Merge 共用 tile_geometry.resolve_output_geometry()：
      - "split"（默认）：参考图按原图分辨率裁切；
      - "auto"：按输入块尺寸与原始块尺寸求统一标量倍率，保留放大模型块尺寸，
        参考图缩放到映射后的画布尺寸并按映射后的 Region 裁切；
      - 输出块尺寸恒等于输入块尺寸 in_w x in_h；
      - reference 缩放与 Region target 尺寸适配使用 resample_method（默认 lanczos）。
    """
    meta = validate_tile_info(tile_info)
    _validate_option(method, COLOR_MATCH_METHODS, "method")
    _validate_option(resample_method, UPSCALE_METHODS, "resample_method")
    strength = _validate_unit_interval(strength, "strength")
    if output_scale is None:
        output_scale = "split"
    _validate_option(output_scale, OUTPUT_SCALES, "output_scale")

    frames, input_shape, device, dtype = _image_frames(tiles)
    count, in_h, in_w, channels = input_shape

    batch_size = meta["batch_size"]
    coords = meta["coords"]

    expected = batch_size * len(coords)
    if count != expected:
        raise ValueError(
            f"块数量不匹配：收到 {count} 块，但 split 时记录了 {expected} 块"
            f"（原 batch {batch_size} × 位置数 {len(coords)}）。"
            "请确认输入来自同一次 split，且模型链没有改变 batch 大小或块数。"
        )

    geometry = _geometry.resolve_output_geometry(meta, in_h, in_w, output_scale, validate=False)
    mode = geometry["mode"]
    scale = geometry["scale"]
    out_final_w = geometry["out_w"]
    out_final_h = geometry["out_h"]
    out_coords = geometry["out_coords"]
    regions = geometry["regions"]
    scale_method = resample_method

    # 颜色匹配本质是「输出尺寸 = 输入块尺寸」，不负责把块缩放归位，
    # 因此输出块尺寸恒等于输入块实际尺寸 (in_w x in_h)。
    out_tile_w = in_w
    out_tile_h = in_h
    upscale_output = scale != 1.0

    resolved = method
    notes = []
    if resolved == "auto":
        resolved = "reference" if reference is not None else "overlap"
    if resolved == "reference" and reference is None:
        resolved = "overlap"
        notes.append("未接入 reference，已回退到 overlap")
    if strength <= 0.0:
        resolved = "off"
        notes.append("强度为 0，未做校正")

    def _passthrough():
        if as_list:
            return list(frames)
        if isinstance(tiles, torch.Tensor):
            return tiles
        # batch 节点收到 list 输入时才需要合成张量；正常 List 链路不会走到这里。
        return torch.cat(frames, dim=0)

    if resolved == "off":
        info = "颜色匹配：关闭 | 强度 0.00 | 未做校正"
        return _passthrough(), info

    results = list(frames) if as_list else None
    modified_flags = [False] * count
    out_tiles = None
    changed = False
    gains = []
    biases = []
    skipped = 0
    pair_count = 0
    ref_text = ""
    positions = len(coords)

    with torch.no_grad():
        if resolved == "reference":
            ref_tensor = _as_image_tensor(reference)
            ref_h = int(ref_tensor.shape[1])
            ref_w = int(ref_tensor.shape[2])
            ref_text = f" | 参考图 {ref_w}x{ref_h}"
            # 不再整图缩放到输出画布（4K × 4x 会分配 16K² FP32 整图），
            # 逐块按参考图坐标切出目标区域，仅对切片做必要缩放。
            ref_rects = [
                _reference_region_rect(
                    ref_h, ref_w, meta, regions, out_final_w, out_final_h, p
                )
                for p in range(positions)
            ]
            ref_batch = int(ref_tensor.shape[0])
            if ref_batch != 1 and ref_batch != batch_size:
                notes.append(
                    f"参考图 batch {ref_batch} 与分块 batch {batch_size} 不一致，按序号循环取参考帧"
                )
            if not as_list:
                out_tiles = torch.empty(
                    (count, out_tile_h, out_tile_w, channels), device=device, dtype=dtype
                )
            for b in range(batch_size):
                if ref_batch == 1:
                    ref_index = 0
                elif b < ref_batch:
                    ref_index = b
                else:
                    ref_index = b % ref_batch
                for p in range(positions):
                    index = b * positions + p
                    tile = frames[index]
                    rx0, ry0, rx1, ry1 = ref_rects[p]
                    target = ref_tensor[
                        ref_index:ref_index + 1, ry0:ry1, rx0:rx1, :
                    ]
                    if target.shape[1] != out_tile_h or target.shape[2] != out_tile_w:
                        target = _scale_image(target, out_tile_w, out_tile_h, scale_method)
                    corrected, gain, bias = _match_frame(tile, target, strength)
                    corrected = corrected.to(dtype)
                    if as_list:
                        results[index] = corrected
                        modified_flags[index] = True
                    else:
                        out_tiles[index:index + 1] = corrected
                    gains.append(gain)
                    biases.append(bias)
            changed = True

        elif resolved == "overlap":
            solutions = []
            any_pairs = False
            for b in range(batch_size):
                tiles_b = frames[b * positions:(b + 1) * positions]
                gain, bias, pairs, used, fallback = _overlap_transform(tiles_b, out_coords)
                pair_count += pairs
                if pairs == 0:
                    skipped += positions
                    solutions.append(None)
                    continue
                if fallback:
                    solutions.append(None)
                    fallback_note = "重叠区线性求解失败，已回退为恒等变换"
                    if fallback_note not in notes:
                        notes.append(fallback_note)
                    continue
                any_pairs = True
                skipped += positions - used
                gain_raw = gain
                gain_clamped = gain_raw.clamp(1.0 / GAIN_LIMIT, GAIN_LIMIT)
                clamped_rows = (gain_raw != gain_clamped).any(dim=-1)
                # 最小二乘解可能出现「高增益 + 负偏置」，只钳 gain 会使块均值骤降甚至截黑。
                # 按块自身均值补偿 bias：gain_clamped * tile_mu + bias_adj == gain_raw * tile_mu + bias_raw，
                # 再乘 strength 混合后均值与未钳制解一致（仅标准差受增益限幅影响）。
                # 仅对实际被限幅的块计算均值；中间量提升到至少 float32（float16 输入避免低精度累积）。
                calc_dtype = torch.promote_types(gain_raw.dtype, torch.float32)
                gain_raw_calc = gain_raw.to(calc_dtype)
                gain_clamped_calc = gain_clamped.to(calc_dtype)
                bias_calc = bias.to(calc_dtype)
                if bool(clamped_rows.any()):
                    clamp_note = "增益已限幅并按块均值补偿偏置"
                    if clamp_note not in notes:
                        notes.append(clamp_note)
                    tile_mu = torch.zeros(
                        (positions, gain_raw.shape[-1]),
                        device=gain_raw.device, dtype=calc_dtype,
                    )
                    for p in clamped_rows.nonzero(as_tuple=False).flatten().tolist():
                        tile_mu[p] = _region_mean(frames[b * positions + p][0]).to(
                            device=gain_raw.device, dtype=calc_dtype
                        )
                    bias_calc = (
                        (gain_raw_calc - gain_clamped_calc) * tile_mu + bias_calc
                    )
                gain = (1.0 + (gain_clamped_calc - 1.0) * strength).to(gain_raw.dtype)
                bias = (bias_calc * strength).to(gain_raw.dtype)
                solutions.append((gain, bias))
                gains.append(gain)
                biases.append(bias)

            if any_pairs:
                changed = True
                if not as_list:
                    out_tiles = torch.empty(
                        (count, out_tile_h, out_tile_w, channels), device=device, dtype=dtype
                    )
                for b, solution in enumerate(solutions):
                    for p in range(positions):
                        index = b * positions + p
                        if solution is None:
                            if not as_list:
                                out_tiles[index:index + 1] = frames[index]
                            continue
                        gain, bias = solution
                        frame = frames[index]
                        corrected = (
                            frame * gain[p].view(1, 1, 1, channels)
                            + bias[p].view(1, 1, 1, channels)
                        ).to(dtype)
                        if as_list:
                            results[index] = corrected
                            modified_flags[index] = True
                        else:
                            out_tiles[index:index + 1] = corrected

        if changed:
            if as_list:
                # 逐个收集 min/max（不立刻和 CPU 同步），最后只同步一次判断是否截断；
                # 仅统计并截断实际校正过的块，跳过块继续复用原视图且不被裁掉合法值。
                lo = hi = None
                modified = []
                for index, item in enumerate(results):
                    if not modified_flags[index]:
                        continue
                    item_min, item_max = item.detach().aminmax()
                    lo = item_min if lo is None else torch.minimum(lo, item_min)
                    hi = item_max if hi is None else torch.maximum(hi, item_max)
                    modified.append(index)
                if lo is not None and bool((lo < 0.0) | (hi > 1.0)):
                    for index in modified:
                        results[index] = results[index].clamp(0.0, 1.0)
                    notes.append("超出 [0,1] 的数值已截断")
            else:
                lo, hi = out_tiles.aminmax()
                if bool((lo < 0.0) | (hi > 1.0)):
                    out_tiles.clamp_(0.0, 1.0)
                    notes.append("超出 [0,1] 的数值已截断")

    if skipped:
        if resolved == "overlap" and pair_count == 0:
            notes.append("没有可用的重叠区域（overlap=0 或单块），未做校正；可接入 reference 使用参考图对齐")
        else:
            notes.append(f"跳过 {skipped} 块（无重叠约束）")

    info = (
        f"颜色匹配：{_METHOD_LABELS.get(resolved, resolved)} | 强度 {strength:.2f} | 块 {count}"
        + (f" | 重叠对 {pair_count}" if resolved == "overlap" else "")
        + ref_text
        + _format_ranges(gains, biases)
    )
    if upscale_output:
        info += f" | 已按统一倍率 {scale:.4g}x 保留放大模型块尺寸"
    if notes:
        info += " | " + "；".join(notes)

    if not changed:
        return _passthrough(), info
    if as_list:
        return results, info
    return out_tiles, info


class AdaptiveTileColorMatch:
    """分块颜色匹配（统一 Batch / List 入口）：采样之后、拼图之前逐块校正色差。

    声明 INPUT_IS_LIST = True、OUTPUT_IS_LIST = (True, False)，与统一 Merge 一样
    同时接收 Batch 与 List 两种 tiles 形态：
      - Batch 链路（AdaptiveTileSplit 输出）：tiles 为 [batch_tensor]，整批计算，
        输出 [校正后整批张量]（下游普通节点仍只执行一次）；
      - List 链路（AdaptiveTileSplitList 输出）：tiles 为 [tile1, tile2, ...]，
        按块视图处理（不 cat 整批），返回逐块 list 供 AdaptiveTileMerge 拼接。
    tile_info / method / strength / reference / output_scale / resample_method 等
    单值输入与 AdaptiveTileMerge 共用严格解包（单元素 list 解包、空 list 用默认值、
    多元素报错），tiles 保留完整容器再按形态分派。直接 Python 调用时裸张量进 →
    张量出（保持旧 Batch 调用语义），list 进 → list 出。
    """

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "tiles": ("IMAGE",),
                "tile_info": ("TILE_INFO",),
                "method": (
                    COLOR_MATCH_METHODS,
                    {
                        "default": "auto",
                        "tooltip": (
                            "auto：接了 reference 用参考图对齐，否则用重叠区自洽；"
                            "reference：向参考图对齐（有原图 / 低降噪时最稳）；"
                            "overlap：只用块间重叠区域自洽校正"
                        ),
                    },
                ),
                "strength": (
                    "FLOAT",
                    {"default": 1.0, "min": 0.0, "max": 1.0, "step": 0.01,
                     "tooltip": "校正强度：0=关闭，1=完全校正，中间值线性混合"},
                ),
                "output_scale": (OUTPUT_SCALES, {"default": "split"}),
                "resample_method": (
                    UPSCALE_METHODS,
                    {"default": "lanczos",
                     "tooltip": "参考图缩放 / Region 目标尺寸适配所用的重采样方法，默认 lanczos"},
                ),
            },
            "optional": {
                "reference": (
                    "IMAGE",
                    {"tooltip": "参考图，可直接接原图（Split 只输出真实切片，不再提供 scaled_image）"},
                ),
            },
        }

    RETURN_TYPES = ("IMAGE", "STRING")
    RETURN_NAMES = ("tiles", "info")
    FUNCTION = "match"
    CATEGORY = "Adaptive Tile"
    INPUT_IS_LIST = True
    OUTPUT_IS_LIST = (True, False)
    DESCRIPTION = (
        "在拼图前逐块校正模型链带来的色差（参考图对齐 / 重叠区自洽），"
        "同时支持 Batch 与逐块 List 输入，输出结构与尺寸同输入，"
        "直接接 AdaptiveTileMerge。"
    )
    SEARCH_ALIASES = [
        "color match", "color match list", "tile color",
        "颜色匹配", "颜色匹配-逐块", "分块色差", "接缝色差",
    ]

    def match(
        self, tiles, tile_info, method="auto", strength=1.0, reference=None,
        output_scale="split", resample_method="lanczos",
    ):
        # 单值参数统一严格解包（与 AdaptiveTileMerge 共用 node_utils）；
        # tiles 保留完整容器，再由下方分派到 Batch / List 两条计算路径。
        tile_info = _unwrap_single_input(tile_info, "tile_info")
        method = _unwrap_single_input(method, "method", "auto")
        strength = _unwrap_single_input(strength, "strength", 1.0)
        reference = _unwrap_single_input(
            reference, "reference", None, hint=_REFERENCE_LIST_HINT
        )
        output_scale = _unwrap_single_input(output_scale, "output_scale", "split")
        resample_method = _unwrap_single_input(
            resample_method, "resample_method", "lanczos"
        )

        # 直接 Python 调用：裸张量进 → 张量出（保持旧 AdaptiveTileColorMatch 语义）。
        if isinstance(tiles, torch.Tensor):
            return _color_match_core(
                tiles, tile_info, method, strength, reference, as_list=False,
                output_scale=output_scale, resample_method=resample_method,
            )

        # ComfyUI 输入：Batch 上游为 [batch_tensor]，List 上游为 [tile1, tile2, ...]。
        # 单块 List（[tensor]）与 Batch 不可区分，两者数值结果一致，统一按 Batch 处理。
        is_batch = (
            isinstance(tiles, (list, tuple))
            and len(tiles) == 1
            and isinstance(tiles[0], torch.Tensor)
        )
        if is_batch:
            out, info = _color_match_core(
                tiles[0], tile_info, method, strength, reference, as_list=False,
                output_scale=output_scale, resample_method=resample_method,
            )
            return [out], info

        out, info = _color_match_core(
            tiles, tile_info, method, strength, reference, as_list=True,
            output_scale=output_scale, resample_method=resample_method,
        )
        return out, info
