"""AdaptiveTile 显存 / 耗时基准测试脚本。

每个用例都在独立子进程里运行，避免进程常驻集高水位（RSS high-water）被前一个用例抬高：
  - CUDA：峰值取 torch.cuda.max_memory_allocated()（精确到分配器字节数）
  - CPU ：峰值取进程常驻集高水位（Windows PeakWorkingSetSize / Linux ru_maxrss），
          相对基线 = 峰值 − 运行前已驻留（含测试图，不含导入 torch 的底噪）

用法：
  python scripts/benchmark.py
  python scripts/benchmark.py --resolutions 1024x1024,2048x2048,4096x4096
  python scripts/benchmark.py --dtypes fp32,fp16 --cases merge_batch,merge_list
  python scripts/benchmark.py --json bench.json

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
import subprocess
import sys
import time
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

import torch
import torch.nn.functional as F

_DTYPES = {"fp32": torch.float32, "fp16": torch.float16, "bf16": torch.bfloat16}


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


UPSCALER = _install_comfy_upscaler()
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import adaptive_tile as at  # noqa: E402
import tile_color_match as cm  # noqa: E402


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
        return int(torch.cuda.max_memory_allocated()), "cuda"
    _, peak = _rss_snapshot()
    if peak is None:
        return None, "unavailable"
    return int(peak), "rss"


def _current_memory(device):
    if device == "cuda":
        return int(torch.cuda.memory_allocated())
    current, _ = _rss_snapshot()
    return current


# ---------------------------------------------------------------------------
# 用例
# ---------------------------------------------------------------------------

def _make_image(width, height, dtype, device):
    """构造平滑渐变测试图（避免全黑 / 全白让部分计算退化）。"""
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
    out, _ = cm.AdaptiveTileColorMatchList().match_list(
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
    out, _ = cm.AdaptiveTileColorMatchList().match_list(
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
    corrected, _ = cm.AdaptiveTileColorMatchList().match_list(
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
# 运行与汇总
# ---------------------------------------------------------------------------

def run_case(
    case, width, height, dtype_name, device="cpu", repeats=1,
    base_tile=1024, base_overlap=128, max_tiles=3,
):
    """在当前进程内运行一个基准用例，返回指标字典。"""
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

    dtype = _DTYPES[dtype_name]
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


def _run_worker(args_list, timeout=600):
    cmd = [sys.executable, os.path.abspath(__file__), "--worker"] + args_list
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
    # 内部 worker 参数
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--case", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--width", type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--height", type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--dtype", default=None, help=argparse.SUPPRESS)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.worker:
        if not args.case or not args.width or not args.height or not args.dtype:
            parser.error("worker 模式需要 --case / --width / --height / --dtype。")
        try:
            result = run_case(
                args.case, args.width, args.height, args.dtype,
                device=args.device, repeats=args.repeats,
                base_tile=args.base_tile, base_overlap=args.base_overlap,
                max_tiles=args.max_tiles,
            )
        except ValueError as exc:
            parser.error(str(exc))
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
        device = _resolve_device(args.device)
    except ValueError as exc:
        parser.error(str(exc))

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

    if args.json_path:
        payload = {
            "meta": {
                "device": device,
                "resolutions": [f"{w}x{h}" for w, h in resolutions],
                "dtypes": dtypes,
                "cases": cases,
                "repeats": args.repeats,
                "base_tile": args.base_tile,
                "base_overlap": args.base_overlap,
                "max_tiles": args.max_tiles,
                "upscaler": UPSCALER,
            },
            "results": results,
        }
        with open(args.json_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        print(f"\n已写入 JSON：{args.json_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
