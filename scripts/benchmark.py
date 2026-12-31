"""AdaptiveTile 显存 / 耗时基准测试脚本。

每个用例都在独立子进程里运行，避免进程常驻集高水位（RSS high-water）被前一个用例抬高：
  - CUDA：峰值取 torch.cuda.max_memory_allocated()（精确到分配器字节数）
  - CPU ：峰值取进程常驻集高水位（Windows PeakWorkingSetSize / Linux ru_maxrss），
          相对基线 = 峰值 − 运行前已驻留（含测试图，不含导入 torch 的底噪）

用法：
  python scripts/benchmark.py
  python scripts/benchmark.py --resolutions 1024x1024,2048x2048,4096x4096
  python scripts/benchmark.py --dtypes fp32,fp16 --cases merge_batch,merge_list
  python scripts/benchmark.py --suite sequence
  python scripts/benchmark.py --suite sequence --seq-scenarios seq_9x1024_rgb,64x64x3x3
  python scripts/benchmark.py --suite sequence --seq-compress-levels 1,4,6,9
  python scripts/benchmark.py --suite all --json bench.json

套件（--suite，默认 merge）：
  merge    分块 / 拼图 / 颜色匹配用例（下文 12 个用例，输出与旧版一致）
  sequence IMAGE PNG 帧序列写出基准（2.8.0 规格 §10.4 场景：9×1024² RGB、
           9×4096² RGBA、60×2048² RGB、300×1080p RGB；可叠加 compress_level
           与自定义小场景 WxHxCxF；每场景独立子进程测量耗时 / 磁盘 / 峰值 RSS）
  all      依次运行 merge 与 sequence 两个套件

用例说明（Batch 与 List 成对出现，便于对比）：
  split_batch / split_list               只切块
  infer_batch / infer_list               切块 + 模拟模型前向的逐块工作区
  merge_batch / merge_list               切块 + 拼图
  color_reference_batch/_list            切块 + 模拟采样偏色 + 参考图对齐 + （不拼图）
  color_overlap_batch/_list              切块 + 模拟采样偏色 + 重叠区自洽 + （不拼图）
  pipeline_batch / pipeline_list         切块 + 偏色 + 参考图对齐 + 拼图（模拟完整链路）

其中 infer_* 用「2 倍块大小的临时工作区」模拟模型前向激活：Batch 模式一次性持有
整批工作区，List 模式逐块只持有一块工作区——这是 List 链路降低推理阶段显存峰值
的主要来源（真实模型的工作区大小取决于具体模型，这里只是同量级的代理指标）。

脚本可在没有 ComfyUI 的环境单独运行：找不到 comfy.utils.common_upscale 时会注入
与测试一致的 F.interpolate 替身（lanczos 映射为 bicubic），输出中会注明。
"""
import argparse
import itertools
import json
import os
import re
import subprocess
import sys
import time
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# dtype 名称 → torch 属性名；torch / 分块模块与 ComfyUI 替身改为按需加载，
# 使 --suite sequence 的 PNG 序列基准不依赖 torch / ComfyUI（进程峰值 RSS 不被 torch 抬高）。
_DTYPES = {"fp32": "float32", "fp16": "float16", "bf16": "bfloat16"}

UPSCALER = None
at = None
cm = None
_merge_import_error = None


def _install_comfy_upscaler():
    """优先用 ComfyUI 真实的 common_upscale；没有 comfy 包时注入替身。

    返回 "comfy" 或 "stand-in"。
    """
    try:
        import comfy.utils  # noqa: F401
        return "comfy"
    except Exception:
        pass

    def _stub(samples, width, height, upscale_method, crop):
        import torch.nn.functional as F

        mode = {
            "nearest": "nearest",
            "nearest-exact": "nearest",
            "bilinear": "bilinear",
            "bicubic": "bicubic",
            "area": "area",
            "lanczos": "bicubic",
        }.get(upscale_method, "bilinear")
        kwargs = {} if mode in ("nearest", "area") else {"align_corners": False}
        return F.interpolate(samples, size=(int(height), int(width)), mode=mode, **kwargs)

    comfy = types.ModuleType("comfy")
    utils = types.ModuleType("comfy.utils")
    utils.common_upscale = _stub
    comfy.utils = utils
    sys.modules.setdefault("comfy", comfy)
    sys.modules["comfy.utils"] = utils
    return "stand-in"


def _ensure_merge_ready():
    """按需导入 merge 套件依赖（torch、ComfyUI 缩放函数、分块与颜色匹配模块）。"""
    global UPSCALER, at, cm, _merge_import_error
    if UPSCALER is not None and at is not None and cm is not None:
        return
    try:
        import torch  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        _merge_import_error = f"merge 套件需要 torch：{type(exc).__name__}: {exc}"
        raise RuntimeError(_merge_import_error) from exc
    if UPSCALER is None:
        UPSCALER = _install_comfy_upscaler()
    try:
        if at is None:
            import adaptive_tile as _adaptive_tile

            at = _adaptive_tile
        if cm is None:
            import tile_color_match as _tile_color_match

            cm = _tile_color_match
    except Exception as exc:  # noqa: BLE001
        _merge_import_error = f"merge 套件依赖导入失败：{type(exc).__name__}: {exc}"
        raise RuntimeError(_merge_import_error) from exc


# ---------------------------------------------------------------------------
# 平台显存 / 内存读取
# ---------------------------------------------------------------------------

def _clamp_rss_peak(current, peak):
    """保证峰值不小于当前常驻集。

    Linux 的 ru_maxrss 由内核延迟更新，进程刚分配内存后立即快照时，
    从 /proc/self/statm 读到的当前值可能略高于 ru_maxrss（实测差几十 KB）。
    当前值本身就是峰值的一个下界，因此取两者较大值作为峰值。
    """
    if current is not None and peak is not None and current > peak:
        return current
    return peak


def _rss_snapshot():
    """返回 (当前常驻集, 峰值常驻集) 字节数；平台不支持时返回 (None, None)。"""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class _PMC(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = _PMC()
            counters.cb = ctypes.sizeof(counters)
            kernel32 = ctypes.WinDLL("kernel32")
            psapi = ctypes.WinDLL("psapi")
            kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            psapi.GetProcessMemoryInfo.argtypes = [
                wintypes.HANDLE, ctypes.POINTER(_PMC), wintypes.DWORD,
            ]
            psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
            handle = kernel32.GetCurrentProcess()
            if not psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                return None, None
            current = int(counters.WorkingSetSize)
            peak = int(counters.PeakWorkingSetSize)
            return current, _clamp_rss_peak(current, peak)
        except Exception:
            return None, None

    if sys.platform.startswith("linux"):
        current = None
        try:
            with open("/proc/self/statm", "r", encoding="ascii") as f:
                current = int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
        except Exception:
            pass
        peak = None
        try:
            import resource
            peak = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) * 1024
        except Exception:
            pass
        return current, _clamp_rss_peak(current, peak)

    if sys.platform == "darwin":
        peak = None
        try:
            import resource
            peak = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        except Exception:
            pass
        current = None
        try:
            import psutil
            current = int(psutil.Process().memory_info().rss)
        except Exception:
            pass
        return current, _clamp_rss_peak(current, peak)

    return None, None


def _resolve_device(device):
    import torch

    if device == "auto":
        return "cuda" if torch.cuda.is_available() else "cpu"
    if device == "cuda" and not torch.cuda.is_available():
        raise ValueError("指定了 --device cuda，但当前环境没有可用的 CUDA 设备。")
    if device not in ("cpu", "cuda"):
        raise ValueError(f"未知设备 {device!r}，可选 auto / cpu / cuda。")
    return device


def _peak_memory(device):
    """返回 (峰值字节数, 来源)。来源为 "cuda" / "rss" / "unavailable"。"""
    if device == "cuda":
        import torch

        return int(torch.cuda.max_memory_allocated()), "cuda"
    _, peak = _rss_snapshot()
    if peak is None:
        return None, "unavailable"
    return int(peak), "rss"


def _current_memory(device):
    if device == "cuda":
        import torch

        return int(torch.cuda.memory_allocated())
    current, _ = _rss_snapshot()
    return current


# ---------------------------------------------------------------------------
# 用例
# ---------------------------------------------------------------------------

def _make_image(width, height, dtype, device):
    """构造平滑渐变测试图（避免全黑 / 全白让部分计算退化）。"""
    import torch

    yy = torch.linspace(0.0, 1.0, height, device=device, dtype=torch.float32).view(height, 1)
    xx = torch.linspace(0.0, 1.0, width, device=device, dtype=torch.float32).view(1, width)
    r = (0.12 + 0.66 * xx).expand(height, width)
    g = (0.12 + 0.66 * yy).expand(height, width)
    b = 0.12 + 0.34 * (xx + yy)
    image = torch.stack([r, g, b], dim=-1).unsqueeze(0)
    return image.to(dtype).contiguous()


def _split_batch(image, base_tile, base_overlap, max_tiles):
    return at.AdaptiveTileSplit().split(
        image, base_tile=base_tile, base_overlap=base_overlap, max_tiles=max_tiles,
    )


def _split_list(image, base_tile, base_overlap, max_tiles):
    return at.AdaptiveTileSplitList().split_list(
        image, base_tile=base_tile, base_overlap=base_overlap, max_tiles=max_tiles,
    )


def _corrupt_batch(tiles):
    return tiles * 0.92 + 0.03


def _corrupt_list(tiles):
    return [tile * 0.92 + 0.03 for tile in tiles]


def _case_split_batch(image, base_tile, base_overlap, max_tiles):
    tiles, _, _ = _split_batch(image, base_tile, base_overlap, max_tiles)
    return tiles


def _case_split_list(image, base_tile, base_overlap, max_tiles):
    tiles, _, _ = _split_list(image, base_tile, base_overlap, max_tiles)
    return tiles


def _case_infer_batch(image, base_tile, base_overlap, max_tiles):
    """模拟模型前向：Batch 模式一次性为整批块分配 2× 临时工作区。"""
    tiles, _, _ = _split_batch(image, base_tile, base_overlap, max_tiles)
    workspace = tiles * 2.0
    return workspace * 0.5 + 0.1


def _case_infer_list(image, base_tile, base_overlap, max_tiles):
    """模拟模型前向：List 模式逐块处理，只持有一块 2× 临时工作区。"""
    tiles, _, _ = _split_list(image, base_tile, base_overlap, max_tiles)
    outputs = []
    for tile in tiles:
        workspace = tile * 2.0
        outputs.append(workspace * 0.5 + 0.1)
    return outputs


def _case_merge_batch(image, base_tile, base_overlap, max_tiles):
    tiles, tile_info, _ = _split_batch(image, base_tile, base_overlap, max_tiles)
    merged, _ = at.AdaptiveTileMerge().merge(tiles, tile_info, "sine", 1.0)
    return merged


def _case_merge_list(image, base_tile, base_overlap, max_tiles):
    # 统一后的 AdaptiveTileMerge 同时接收 List 输入；这里按 ComfyUI 真实
    # List 链路传入 tiles 列表，并模拟 widget 被包成单元素 list 的形态。
    tiles, tile_info, _ = _split_list(image, base_tile, base_overlap, max_tiles)
    merged, _ = at.AdaptiveTileMerge().merge(
        tiles, [tile_info], ["sine"], [1.0],
    )
    return merged


def _case_color_reference_batch(image, base_tile, base_overlap, max_tiles):
    tiles, tile_info, _ = _split_batch(image, base_tile, base_overlap, max_tiles)
    sampled = _corrupt_batch(tiles)
    out, _ = cm.AdaptiveTileColorMatch().match(sampled, tile_info, "reference", 1.0, image)
    return out


def _case_color_reference_list(image, base_tile, base_overlap, max_tiles):
    tiles, tile_info, _ = _split_list(image, base_tile, base_overlap, max_tiles)
    sampled = _corrupt_list(tiles)
    out, _ = cm.AdaptiveTileColorMatch().match(
        sampled, [tile_info], ["reference"], [1.0], [image],
    )
    return out


def _case_color_overlap_batch(image, base_tile, base_overlap, max_tiles):
    tiles, tile_info, _ = _split_batch(image, base_tile, base_overlap, max_tiles)
    sampled = _corrupt_batch(tiles)
    out, _ = cm.AdaptiveTileColorMatch().match(sampled, tile_info, "overlap", 1.0, None)
    return out


def _case_color_overlap_list(image, base_tile, base_overlap, max_tiles):
    tiles, tile_info, _ = _split_list(image, base_tile, base_overlap, max_tiles)
    sampled = _corrupt_list(tiles)
    out, _ = cm.AdaptiveTileColorMatch().match(
        sampled, [tile_info], ["overlap"], [1.0], None,
    )
    return out


def _case_pipeline_batch(image, base_tile, base_overlap, max_tiles):
    tiles, tile_info, _ = _split_batch(image, base_tile, base_overlap, max_tiles)
    sampled = _corrupt_batch(tiles)
    corrected, _ = cm.AdaptiveTileColorMatch().match(
        sampled, tile_info, "reference", 1.0, image,
    )
    merged, _ = at.AdaptiveTileMerge().merge(corrected, tile_info, "sine", 1.0)
    return merged


def _case_pipeline_list(image, base_tile, base_overlap, max_tiles):
    tiles, tile_info, _ = _split_list(image, base_tile, base_overlap, max_tiles)
    sampled = _corrupt_list(tiles)
    corrected, _ = cm.AdaptiveTileColorMatch().match(
        sampled, [tile_info], ["reference"], [1.0], [image],
    )
    merged, _ = at.AdaptiveTileMerge().merge(
        corrected, [tile_info], ["sine"], [1.0],
    )
    return merged


CASES = {
    "split_batch": _case_split_batch,
    "split_list": _case_split_list,
    "infer_batch": _case_infer_batch,
    "infer_list": _case_infer_list,
    "merge_batch": _case_merge_batch,
    "merge_list": _case_merge_list,
    "color_reference_batch": _case_color_reference_batch,
    "color_reference_list": _case_color_reference_list,
    "color_overlap_batch": _case_color_overlap_batch,
    "color_overlap_list": _case_color_overlap_list,
    "pipeline_batch": _case_pipeline_batch,
    "pipeline_list": _case_pipeline_list,
}

COMPARISONS = [
    ("split_batch", "split_list"),
    ("infer_batch", "infer_list"),
    ("merge_batch", "merge_list"),
    ("color_reference_batch", "color_reference_list"),
    ("color_overlap_batch", "color_overlap_list"),
    ("pipeline_batch", "pipeline_list"),
]


# ---------------------------------------------------------------------------
# PNG 序列写出基准（2.9.0 B9；2.8.0 规格 §10.4 场景）
# ---------------------------------------------------------------------------

SEQUENCE_SCENARIOS = [
    {"label": "seq_9x1024_rgb", "width": 1024, "height": 1024, "channels": 3, "frames": 9, "fps": 24},
    {"label": "seq_9x4096_rgba", "width": 4096, "height": 4096, "channels": 4, "frames": 9, "fps": 24},
    {"label": "seq_60x2048_rgb", "width": 2048, "height": 2048, "channels": 3, "frames": 60, "fps": 24},
    {"label": "seq_300x1080p_rgb", "width": 1920, "height": 1080, "channels": 3, "frames": 300, "fps": 24},
]
_SEQUENCE_SCENARIO_BY_LABEL = {item["label"]: item for item in SEQUENCE_SCENARIOS}


def _sequence_dependency_problem():
    """PNG 序列套件依赖检查；缺少 numpy / Pillow 时返回明确原因，否则返回 None。"""
    try:
        import importlib.util

        for module_name, display in (("numpy", "numpy"), ("PIL", "Pillow")):
            if importlib.util.find_spec(module_name) is None:
                return f"缺少依赖 {display}（{module_name}），跳过 PNG 序列套件。"
    except Exception as exc:  # noqa: BLE001
        return f"依赖检测失败（{type(exc).__name__}: {exc}），跳过 PNG 序列套件。"
    return None


def _sequence_default_compress_level():
    try:
        import media_preview

        return int(getattr(media_preview, "SEQUENCE_PNG_COMPRESS_LEVEL", 4))
    except Exception:
        return 4


def _parse_sequence_scenarios(text):
    """解析 --seq-scenarios：all / 预设标签 / 自定义 WxHxCxF（通道 3 或 4）。"""
    if text in (None, "", "all"):
        return [dict(item) for item in SEQUENCE_SCENARIOS]
    scenarios = []
    for raw in text.split(","):
        item = raw.strip().lower()
        if not item:
            continue
        if item == "all":
            scenarios.extend(dict(preset) for preset in SEQUENCE_SCENARIOS)
            continue
        preset = _SEQUENCE_SCENARIO_BY_LABEL.get(item)
        if preset is not None:
            scenarios.append(dict(preset))
            continue
        match = re.fullmatch(r"(\d+)x(\d+)x([34])x(\d+)", item)
        if not match:
            raise ValueError(
                f"未知 PNG 序列场景 {item!r}，可选：{', '.join(_SEQUENCE_SCENARIO_BY_LABEL)}"
                "（或 all / 自定义 宽x高x通道x帧数，如 64x64x3x3）。"
            )
        width, height, channels, frames = (int(part) for part in match.groups())
        if width < 1 or height < 1:
            raise ValueError(f"场景分辨率必须为正，收到 {item!r}。")
        if frames < 1:
            raise ValueError(f"场景帧数必须 >= 1，收到 {item!r}。")
        scenarios.append({
            "label": f"seq_{frames}x{width}x{height}_c{channels}",
            "width": width,
            "height": height,
            "channels": channels,
            "frames": frames,
            "fps": 24,
        })
    if not scenarios:
        raise ValueError("至少需要一个 PNG 序列场景。")
    return scenarios


def _parse_sequence_compress_levels(text, default_level=4):
    if text in (None, ""):
        return [int(default_level)]
    levels = []
    for raw in text.split(","):
        item = raw.strip()
        if not item:
            continue
        try:
            level = int(item)
        except ValueError:
            raise ValueError(f"compress_level 必须为 0–9 的整数，收到 {item!r}。") from None
        if level < 0 or level > 9:
            raise ValueError(f"compress_level 必须在 0–9 之间，收到 {level}。")
        levels.append(level)
    if not levels:
        raise ValueError("至少需要一个 compress_level。")
    return levels


def _make_sequence_frame(width, height, channels, seed=20261230, noise=0.035):
    """生成近似照片频谱的合成帧（float32 [H,W,C]，值域 0..1，与 2.8.0 基准一致）。"""
    import numpy as np
    from PIL import Image

    rng = np.random.default_rng(seed)
    small = rng.integers(0, 256, size=(24, 32, channels), dtype=np.uint8)
    mode = "RGB" if channels == 3 else "RGBA"
    base = np.asarray(Image.fromarray(small, mode=mode).resize((width, height), Image.BICUBIC))
    frame = base.astype(np.float32)
    frame /= 255.0
    fine = rng.random((height, width, channels), dtype=np.float32)
    fine -= 0.5
    fine *= noise
    frame += fine
    del fine
    np.clip(frame, 0.0, 1.0, out=frame)
    return frame


def run_sequence_case(
    label, width, height, *, channels=3, frames=9, fps=24,
    compress_level=None, repeats=1, temp_dir=None, seed=20261230,
):
    """在当前进程运行一个 PNG 序列写出场景并返回指标字典（由子进程 worker 调用）。"""
    problem = _sequence_dependency_problem()
    if problem is not None:
        raise RuntimeError(problem)
    import shutil
    import tempfile

    import media_preview

    width, height = int(width), int(height)
    frames, channels, fps = int(frames), int(channels), int(fps)
    repeats = max(1, int(repeats))
    if width < 1 or height < 1:
        raise ValueError(f"分辨率必须为正：{width}x{height}")
    if channels not in (3, 4):
        raise ValueError(f"通道数只支持 3（RGB）或 4（RGBA），收到 {channels}。")
    if frames < 1 or frames > media_preview.MAX_PREVIEW_FRAMES:
        raise ValueError(f"帧数必须在 1–{media_preview.MAX_PREVIEW_FRAMES} 之间，收到 {frames}。")
    if fps < media_preview.MIN_FPS or fps > media_preview.MAX_FPS:
        raise ValueError(f"fps 必须在 {media_preview.MIN_FPS}–{media_preview.MAX_FPS} 之间，收到 {fps}。")
    if compress_level is None:
        compress_level = int(media_preview.SEQUENCE_PNG_COMPRESS_LEVEL)
    compress_level = int(compress_level)
    if compress_level < 0 or compress_level > 9:
        raise ValueError(f"compress_level 必须在 0–9 之间，收到 {compress_level}。")
    media_preview.SEQUENCE_PNG_COMPRESS_LEVEL = compress_level
    if temp_dir:
        os.makedirs(temp_dir, exist_ok=True)

    frame = _make_sequence_frame(width, height, channels, seed=seed)
    frame_list = [frame] * frames
    rss_before, baseline_peak = _rss_snapshot()
    peak_bytes = baseline_peak
    runs = []
    for index in range(repeats):
        work_dir = tempfile.mkdtemp(prefix="adaptive_tile_bench_", dir=temp_dir or None)
        run_id = f"{0xBE0C00000000 + index:012x}"
        stamps = []

        def progress(done, limit, _stamps=stamps):
            _stamps.append(time.perf_counter())

        try:
            start = time.perf_counter()
            payload = media_preview.build_image_sequence(
                frame_list, "a", fps=fps, temp_dir=work_dir, run_id=run_id, progress=progress,
            )
            elapsed = time.perf_counter() - start
            if not isinstance(payload, dict) or payload.get("kind") != "image":
                code = payload.get("code") if isinstance(payload, dict) else None
                message = payload.get("message") if isinstance(payload, dict) else None
                raise RuntimeError(
                    f"PNG 序列写出失败：{code or 'invalid_payload'} {message or payload!r}"
                )
            if payload.get("frame_count") != frames:
                raise RuntimeError(
                    f"PNG 序列帧数不符：期望 {frames}，得到 {payload.get('frame_count')!r}"
                )
            total_bytes = 0
            file_count = 0
            with os.scandir(work_dir) as entries:
                for entry in entries:
                    if entry.is_file(follow_symlinks=False):
                        total_bytes += entry.stat(follow_symlinks=False).st_size
                        file_count += 1
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

        current_peak = _rss_snapshot()[1]
        if current_peak is not None and (peak_bytes is None or current_peak > peak_bytes):
            peak_bytes = current_peak
        deltas = [(stamps[i] - stamps[i - 1]) * 1000.0 for i in range(1, len(stamps))]
        per_frame_ms = (
            sum(deltas) / len(deltas) if deltas else elapsed * 1000.0 / max(1, frames)
        )
        runs.append({
            "seconds": elapsed,
            "bytes": total_bytes,
            "files": file_count,
            "per_frame_ms": per_frame_ms,
        })

    best = min(runs, key=lambda item: item["seconds"])
    raw_bytes = frames * width * height * channels
    peak_rss_mib = None if peak_bytes is None else round(peak_bytes / 1048576.0, 1)
    peak_delta_mib = None
    if peak_bytes is not None and rss_before is not None:
        peak_delta_mib = round(max(0, peak_bytes - rss_before) / 1048576.0, 1)
    return {
        "label": label,
        "ok": True,
        "frames": frames,
        "width": width,
        "height": height,
        "channels": channels,
        "fps": fps,
        "compress_level": compress_level,
        "seconds": round(best["seconds"], 4),
        "bytes": best["bytes"],
        "mib": round(best["bytes"] / 1048576.0, 3),
        "peak_rss_mib": peak_rss_mib,
        "rss_before_mib": None if rss_before is None else round(rss_before / 1048576.0, 1),
        "peak_delta_mib": peak_delta_mib,
        "per_frame_ms": round(best["per_frame_ms"], 2),
        "files": best["files"],
        "repeats": repeats,
        "size_vs_raw": round(best["bytes"] / max(1, raw_bytes), 4),
        "frames_shared": True,
    }


def _fmt_optional(value, digits=1):
    if value is None:
        return "—"
    return f"{value:.{digits}f}"


def format_sequence_table(results):
    lines = [
        "| 场景 | 帧数 | 尺寸 | 通道 | compress_level | 耗时 (s) | 字节数 | 大小 (MiB) | 峰值 RSS (MiB) | 每帧 (ms) |",
        "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in results:
        if "frames" not in r:
            lines.append(
                f"| {r.get('label', '?')} | — | — | — | — | — | — | — | — | "
                f"失败：{r.get('error', 'unknown')} |"
            )
            continue
        lines.append(
            f"| {r['label']} | {r['frames']} | {r['width']}x{r['height']} | {r['channels']} | "
            f"{r['compress_level']} | {r['seconds']:.4f} | {r['bytes']} | {r['mib']:.2f} | "
            f"{_fmt_optional(r.get('peak_rss_mib'))} | {r['per_frame_ms']:.2f} |"
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 运行与汇总
# ---------------------------------------------------------------------------

def run_case(
    case, width, height, dtype_name, device="cpu", repeats=1,
    base_tile=1024, base_overlap=128, max_tiles=3,
):
    """在当前进程内运行一个基准用例，返回指标字典。"""
    _ensure_merge_ready()
    import torch

    if case not in CASES:
        raise ValueError(f"未知用例 {case!r}，可选：{', '.join(CASES)}")
    if dtype_name not in _DTYPES:
        raise ValueError(f"未知 dtype {dtype_name!r}，可选：{', '.join(_DTYPES)}")
    width = int(width)
    height = int(height)
    if width < 1 or height < 1:
        raise ValueError(f"分辨率必须为正：{width}x{height}")
    repeats = max(1, int(repeats))
    device = _resolve_device(device)

    dtype = getattr(torch, _DTYPES[dtype_name])
    image = _make_image(width, height, dtype, device)
    fn = CASES[case]

    if device == "cuda":
        # 先热身一次（初始化算子缓存），再重置峰值统计；CPU RSS 是历史高水位，
        # 热身反而会垫高基线，所以 CPU 不热身，第一次重复即计入统计。
        fn(image, base_tile, base_overlap, max_tiles)
        torch.cuda.synchronize()
        torch.cuda.reset_peak_memory_stats()
        base_bytes = _current_memory(device)
    else:
        base_bytes = _current_memory(device)

    times = []
    peak = None
    source = "cuda" if device == "cuda" else "rss"
    for _ in range(repeats):
        if device == "cuda":
            torch.cuda.reset_peak_memory_stats()
        start = time.perf_counter()
        result = fn(image, base_tile, base_overlap, max_tiles)
        if device == "cuda":
            torch.cuda.synchronize()
        times.append(time.perf_counter() - start)
        current_peak, source = _peak_memory(device)
        if current_peak is not None:
            peak = current_peak if peak is None else max(peak, current_peak)
        del result

    delta = None
    if peak is not None and base_bytes is not None:
        delta = max(0, peak - base_bytes)

    return {
        "case": case,
        "resolution": f"{width}x{height}",
        "width": width,
        "height": height,
        "dtype": dtype_name,
        "device": device,
        "peak_bytes": peak,
        "base_bytes": base_bytes,
        "delta_bytes": delta,
        "elapsed_s": min(times),
        "repeats": repeats,
        "peak_source": source,
    }


def _fmt_mb(value):
    if value is None:
        return "—"
    return f"{value / 1048576.0:.1f}"


def format_table(results):
    lines = [
        "| 用例 | 分辨率 | dtype | 设备 | 峰值 (MB) | 相对基线 (MB) | 耗时 (s) | 来源 |",
        "|---|---|---|---|---:|---:|---:|---|",
    ]
    for r in results:
        lines.append(
            f"| {r['case']} | {r['resolution']} | {r['dtype']} | {r['device']} | "
            f"{_fmt_mb(r['peak_bytes'])} | {_fmt_mb(r['delta_bytes'])} | "
            f"{r['elapsed_s']:.3f} | {r['peak_source']} |"
        )
    return "\n".join(lines)


def format_comparisons(results):
    """按 (分辨率, dtype) 输出 Batch → List 的峰值 / 耗时变化说明。"""
    by_key = {(r["resolution"], r["dtype"], r["case"]): r for r in results}
    groups = list(dict.fromkeys((r["resolution"], r["dtype"]) for r in results))
    lines = []
    for resolution, dtype in groups:
        for batch_case, list_case in COMPARISONS:
            batch = by_key.get((resolution, dtype, batch_case))
            lst = by_key.get((resolution, dtype, list_case))
            if batch is None or lst is None:
                continue
            if batch["peak_bytes"] is not None and lst["peak_bytes"] is not None:
                saved = batch["peak_bytes"] - lst["peak_bytes"]
                pct = (saved / batch["peak_bytes"] * 100.0) if batch["peak_bytes"] else 0.0
                if saved >= 0:
                    mem_text = f"峰值降低 {saved / 1048576.0:.1f} MB ({pct:.1f}%)"
                else:
                    mem_text = f"峰值增加 {-saved / 1048576.0:.1f} MB ({-pct:.1f}%)"
            else:
                mem_text = "峰值不可用"
            dt = lst["elapsed_s"] - batch["elapsed_s"]
            lines.append(
                f"- {resolution} {dtype}：{batch_case} → {list_case}，"
                f"List 相对 Batch {mem_text}，耗时变化 {dt:+.3f} s"
            )
    return lines


def _run_worker(args_list, timeout=600, mode_flag="--worker"):
    cmd = [sys.executable, os.path.abspath(__file__), mode_flag] + args_list
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(
            "基准子进程失败：\n"
            + " ".join(cmd)
            + "\n"
            + (proc.stderr or proc.stdout).strip()
        )
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    if not lines:
        raise RuntimeError("基准子进程没有输出结果。")
    return json.loads(lines[-1])


def _parse_resolutions(text):
    resolutions = []
    for item in text.split(","):
        item = item.strip().lower()
        if not item:
            continue
        if "x" not in item:
            raise ValueError(f"分辨率格式应为 宽x高，收到 {item!r}。")
        width, height = item.split("x", 1)
        width, height = int(width), int(height)
        if width < 1 or height < 1:
            raise ValueError(f"分辨率必须为正，收到 {item!r}。")
        resolutions.append((width, height))
    if not resolutions:
        raise ValueError("至少需要一个分辨率。")
    return resolutions


def build_parser():
    parser = argparse.ArgumentParser(
        description="AdaptiveTile 显存 / 耗时基准测试（每个用例独立子进程）。",
    )
    parser.add_argument(
        "--resolutions", default="2048x2048",
        help="逗号分隔的分辨率，如 1024x1024,2048x2048（默认 2048x2048）",
    )
    parser.add_argument(
        "--dtypes", default="fp32,fp16",
        help="逗号分隔的精度，可选 fp32,fp16,bf16（默认 fp32,fp16）",
    )
    parser.add_argument("--device", default="auto", choices=["auto", "cpu", "cuda"])
    parser.add_argument("--cases", default="all", help="逗号分隔的用例名，或 all")
    parser.add_argument("--repeats", type=int, default=1, help="每个用例重复次数（耗时取最快一次）")
    parser.add_argument("--base-tile", type=int, default=1024)
    parser.add_argument("--base-overlap", type=int, default=128)
    parser.add_argument("--max-tiles", type=int, default=3)
    parser.add_argument("--json", dest="json_path", default=None, help="把原始结果写入 JSON 文件")
    parser.add_argument("--no-compare", action="store_true", help="不输出 List vs Batch 对比")
    parser.add_argument(
        "--suite", default="merge", choices=["merge", "sequence", "all"],
        help="基准套件：merge（分块/拼图/颜色匹配，默认）、sequence（PNG 序列写出）、all",
    )
    parser.add_argument(
        "--seq-scenarios", default="all",
        help="PNG 序列场景：all、逗号分隔的预设名，或自定义 宽x高x通道x帧数（如 64x64x3x3）",
    )
    parser.add_argument(
        "--seq-compress-levels", default=None,
        help="逗号分隔 PNG compress_level（0–9），默认取 media_preview.SEQUENCE_PNG_COMPRESS_LEVEL",
    )
    parser.add_argument("--seq-repeats", type=int, default=1, help="PNG 序列每个场景重复次数（耗时取最快一次）")
    parser.add_argument("--seq-temp-dir", default=None, help="PNG 序列临时工作目录（默认系统临时目录，运行后清理）")
    # 内部 worker 参数
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--case", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--width", type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--height", type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--dtype", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--seq-worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--seq-label", default="seq", help=argparse.SUPPRESS)
    parser.add_argument("--seq-width", type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--seq-height", type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--seq-channels", type=int, default=3, help=argparse.SUPPRESS)
    parser.add_argument("--seq-frames", type=int, default=9, help=argparse.SUPPRESS)
    parser.add_argument("--seq-fps", type=int, default=24, help=argparse.SUPPRESS)
    parser.add_argument("--seq-compress-level", type=int, default=None, help=argparse.SUPPRESS)
    return parser


def _run_merge_suite(args, resolutions, dtypes, cases, device):
    total = len(resolutions) * len(dtypes) * len(cases)
    show_progress = sys.stderr.isatty()
    results = []
    index = 0
    for (width, height), dtype in itertools.product(resolutions, dtypes):
        for case in cases:
            index += 1
            if show_progress:
                print(
                    f"[{index}/{total}] {width}x{height} {dtype} {case} ...",
                    file=sys.stderr, flush=True,
                )
            result = _run_worker([
                "--case", case,
                "--width", str(width), "--height", str(height),
                "--dtype", dtype,
                "--device", device,
                "--repeats", str(args.repeats),
                "--base-tile", str(args.base_tile),
                "--base-overlap", str(args.base_overlap),
                "--max-tiles", str(args.max_tiles),
            ])
            results.append(result)
    return results


def _print_merge_report(args, resolutions, dtypes, device, results):
    print("# AdaptiveTile 基准测试")
    print()
    print(
        f"- 设备：{device}；分辨率：{', '.join(f'{w}x{h}' for w, h in resolutions)}；"
        f"dtype：{', '.join(dtypes)}；缩放内核：{UPSCALER}"
    )
    print(
        f"- repeats：{args.repeats}；base_tile={args.base_tile}，"
        f"base_overlap={args.base_overlap}，max_tiles={args.max_tiles}"
    )
    print("- 峰值：CUDA 为 torch.cuda.max_memory_allocated()；CPU 为进程常驻集高水位（RSS）")
    print("- 相对基线 = 峰值 − 运行前已驻留（含测试图与已导入模块，便于横向比较）")
    if UPSCALER != "comfy":
        print(
            "- 注意：未找到 comfy.utils.common_upscale，缩放使用 F.interpolate 替身"
            "（lanczos 映射为 bicubic），耗时与峰值仅作近似参考"
        )
    print()
    print(format_table(results))
    if not args.no_compare:
        comparisons = format_comparisons(results)
        if comparisons:
            print()
            print("## List vs Batch")
            print()
            print("\n".join(comparisons))


def _run_sequence_suite(args, scenarios, levels):
    total = len(scenarios) * len(levels)
    show_progress = sys.stderr.isatty()
    results = []
    index = 0
    for scenario, level in itertools.product(scenarios, levels):
        index += 1
        if show_progress:
            print(
                f"[{index}/{total}] {scenario['label']} compress_level={level} ...",
                file=sys.stderr, flush=True,
            )
        worker_args = [
            "--seq-label", scenario["label"],
            "--seq-width", str(scenario["width"]),
            "--seq-height", str(scenario["height"]),
            "--seq-channels", str(scenario.get("channels", 3)),
            "--seq-frames", str(scenario.get("frames", 9)),
            "--seq-fps", str(scenario.get("fps", 24)),
            "--seq-compress-level", str(level),
            "--seq-repeats", str(args.seq_repeats),
        ]
        if args.seq_temp_dir:
            worker_args += ["--seq-temp-dir", args.seq_temp_dir]
        try:
            result = _run_worker(worker_args, timeout=1800, mode_flag="--seq-worker")
        except Exception as exc:  # noqa: BLE001
            result = {
                "label": scenario["label"],
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
        result.setdefault("label", scenario["label"])
        results.append(result)
    return results


def _print_sequence_report(args, scenarios, levels, results, skipped_reason=None):
    print("## PNG 序列基准")
    print()
    if skipped_reason:
        print(f"- 跳过：{skipped_reason}")
        return
    print(
        f"- compress_level：{', '.join(str(level) for level in levels)}；"
        f"repeats：{args.seq_repeats}；写出：media_preview.build_image_sequence（Pillow PNG）"
    )
    print(
        "- 帧内容：24×32 低分辨率随机图双三次放大 + 细噪声合成帧，"
        "场景内所有帧共享同一份帧数据；每场景独立子进程测量进程 RSS 高水位"
    )
    print("- 大小：全部 PNG 文件字节数之和；每帧：帧间写出耗时均值")
    if args.seq_temp_dir:
        print(f"- 临时目录：{args.seq_temp_dir}")
    print()
    print(format_sequence_table(results))
    failures = [result for result in results if not result.get("ok")]
    if failures:
        print()
        print("失败场景：")
        for result in failures:
            print(f"- {result.get('label', '?')}：{result.get('error', 'unknown')}")


def _write_json(path, payload):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"\n已写入 JSON：{path}")


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.worker:
        if not args.case or not args.width or not args.height or not args.dtype:
            parser.error("worker 模式需要 --case / --width / --height / --dtype。")
        try:
            _ensure_merge_ready()
            result = run_case(
                args.case, args.width, args.height, args.dtype,
                device=args.device, repeats=args.repeats,
                base_tile=args.base_tile, base_overlap=args.base_overlap,
                max_tiles=args.max_tiles,
            )
        except (ValueError, RuntimeError) as exc:
            parser.error(str(exc))
        print(json.dumps(result, ensure_ascii=False))
        return 0

    if args.seq_worker:
        if not args.seq_label or not args.seq_width or not args.seq_height:
            parser.error("--seq-worker 模式需要 --seq-label / --seq-width / --seq-height。")
        try:
            result = run_sequence_case(
                args.seq_label, args.seq_width, args.seq_height,
                channels=args.seq_channels, frames=args.seq_frames, fps=args.seq_fps,
                compress_level=args.seq_compress_level, repeats=args.seq_repeats,
                temp_dir=args.seq_temp_dir,
            )
        except Exception as exc:  # noqa: BLE001
            result = {
                "label": args.seq_label,
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
        print(json.dumps(result, ensure_ascii=False))
        return 0

    try:
        resolutions = _parse_resolutions(args.resolutions)
        dtypes = [d.strip() for d in args.dtypes.split(",") if d.strip()]
        if not dtypes:
            raise ValueError("至少需要一个 dtype。")
        for dtype in dtypes:
            if dtype not in _DTYPES:
                raise ValueError(f"未知 dtype {dtype!r}，可选：{', '.join(_DTYPES)}")
        if args.cases in (None, "", "all"):
            cases = list(CASES)
        else:
            cases = [c.strip() for c in args.cases.split(",") if c.strip()]
            unknown = [c for c in cases if c not in CASES]
            if unknown:
                raise ValueError(f"未知用例：{', '.join(unknown)}；可选：{', '.join(CASES)}")
        if args.repeats < 1:
            raise ValueError("--repeats 必须 >= 1。")
        device = "cpu"
        if args.suite in ("merge", "all"):
            _ensure_merge_ready()
            device = _resolve_device(args.device)
        if args.suite in ("sequence", "all"):
            if args.seq_repeats < 1:
                raise ValueError("--seq-repeats 必须 >= 1。")
            scenarios = _parse_sequence_scenarios(args.seq_scenarios)
            levels = _parse_sequence_compress_levels(
                args.seq_compress_levels, _sequence_default_compress_level()
            )
        else:
            scenarios, levels = [], []
    except (ValueError, RuntimeError) as exc:
        parser.error(str(exc))

    merge_results = []
    sequence_results = []
    sequence_skipped_reason = None
    if args.suite in ("merge", "all"):
        merge_results = _run_merge_suite(args, resolutions, dtypes, cases, device)
    if args.suite in ("sequence", "all"):
        sequence_skipped_reason = _sequence_dependency_problem()
        if sequence_skipped_reason is None:
            sequence_results = _run_sequence_suite(args, scenarios, levels)

    if args.suite == "merge":
        _print_merge_report(args, resolutions, dtypes, device, merge_results)
    elif args.suite == "sequence":
        print("# AdaptiveTile 基准测试")
        print()
        _print_sequence_report(
            args, scenarios, levels, sequence_results, sequence_skipped_reason
        )
    else:
        _print_merge_report(args, resolutions, dtypes, device, merge_results)
        print()
        _print_sequence_report(
            args, scenarios, levels, sequence_results, sequence_skipped_reason
        )

    if args.json_path:
        merge_meta = {
            "device": device,
            "resolutions": [f"{w}x{h}" for w, h in resolutions],
            "dtypes": dtypes,
            "cases": cases,
            "repeats": args.repeats,
            "base_tile": args.base_tile,
            "base_overlap": args.base_overlap,
            "max_tiles": args.max_tiles,
            "upscaler": UPSCALER,
        }
        sequence_meta = {
            "skipped": sequence_skipped_reason is not None,
            "skip_reason": sequence_skipped_reason,
            "scenarios": scenarios,
            "compress_levels": levels,
            "repeats": args.seq_repeats,
            "temp_dir": args.seq_temp_dir,
        }
        if args.suite == "merge":
            merge_meta["suite"] = "merge"
            payload = {"meta": merge_meta, "results": merge_results}
        elif args.suite == "sequence":
            sequence_meta["suite"] = "sequence"
            payload = {"meta": sequence_meta, "results": sequence_results}
        else:
            merge_meta["suite"] = "all"
            sequence_meta["suite"] = "sequence"
            payload = {
                "meta": merge_meta,
                "results": merge_results,
                "sequence": {"meta": sequence_meta, "results": sequence_results},
            }
        _write_json(args.json_path, payload)

    if args.suite in ("sequence", "all") and sequence_skipped_reason is None:
        if any(not item.get("ok") for item in sequence_results):
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
