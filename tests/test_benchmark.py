"""scripts/benchmark.py 的基准测试（真实 torch；缺少 torch 时 merge 组跳过）。

验证点：
  - 用例表完整，Batch / List 成对出现
  - 每个用例都能在真实张量上跑通并产出指标（小尺寸）
  - 独立子进程 worker 输出可解析的 JSON 指标
  - main() 输出 Markdown 表格与 List vs Batch 对比，并可写 JSON
  - 非法用例 / dtype / 分辨率给出明确报错
  - 内存读取与表格格式化等辅助函数行为正确
  - 2.9.0 B9：--suite sequence 场景 / compress_level 解析、小场景真实写出、
    worker 子进程 JSON、缺少 Pillow 时跳过套件、suite all 的 JSON 结构

运行：python tests/test_benchmark.py
"""
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "benchmark.py")

try:
    import torch
except ModuleNotFoundError:  # 无 torch 的环境跳过
    torch = None

_MISSING = object()


def _load_benchmark():
    """隔离加载 benchmark.py：加载后恢复 sys.modules，避免 comfy 替身泄漏给其它测试。"""
    keys = ("comfy", "comfy.utils", "adaptive_tile", "tile_color_match")
    previous = {key: sys.modules.get(key, _MISSING) for key in keys}
    try:
        spec = importlib.util.spec_from_file_location("adaptive_tile_benchmark", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        for key, old in previous.items():
            if old is _MISSING:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = old


BENCH = _load_benchmark()
_SEQ_SKIP_REASON = BENCH._sequence_dependency_problem()


@unittest.skipIf(torch is None, "需要 torch（ComfyUI 自带依赖）")
class TestBenchmarkScript(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls._saved_modules = {
            key: sys.modules.get(key, _MISSING)
            for key in ("comfy", "comfy.utils", "adaptive_tile", "tile_color_match")
        }
        cls.bench = BENCH
        cls.bench._ensure_merge_ready()

    @classmethod
    def tearDownClass(cls):
        for key, old in cls._saved_modules.items():
            if old is _MISSING:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = old

    def test_cases_and_comparisons_are_paired(self):
        b = self.bench
        self.assertEqual(len(b.CASES), 12)
        for batch_case, list_case in b.COMPARISONS:
            with self.subTest(pair=(batch_case, list_case)):
                self.assertIn(batch_case, b.CASES)
                self.assertIn(list_case, b.CASES)
                self.assertTrue(batch_case.endswith("_batch"))
                self.assertTrue(list_case.endswith("_list"))
        self.assertEqual(set(b._DTYPES), {"fp32", "fp16", "bf16"})
        b._ensure_merge_ready()
        self.assertIn(b.UPSCALER, ("comfy", "stand-in"))

    def test_all_cases_run_with_real_tensors(self):
        b = self.bench
        for case in b.CASES:
            with self.subTest(case=case):
                result = b.run_case(
                    case, 192, 192, "fp32", device="cpu", repeats=1,
                    base_tile=128, base_overlap=16, max_tiles=2,
                )
                self.assertEqual(result["case"], case)
                self.assertEqual(result["resolution"], "192x192")
                self.assertEqual(result["dtype"], "fp32")
                self.assertEqual(result["device"], "cpu")
                self.assertIn(result["peak_source"], ("rss", "unavailable"))
                self.assertGreater(result["elapsed_s"], 0.0)
                if result["peak_bytes"] is not None:
                    self.assertGreater(result["peak_bytes"], 0)
                    self.assertIsNotNone(result["delta_bytes"])
                    self.assertGreaterEqual(result["delta_bytes"], 0)

    def test_fp16_case_runs(self):
        result = self.bench.run_case(
            "pipeline_list", 192, 192, "fp16", device="cpu", repeats=1,
            base_tile=128, base_overlap=16, max_tiles=2,
        )
        self.assertEqual(result["dtype"], "fp16")
        self.assertGreater(result["elapsed_s"], 0.0)

    def test_unknown_case_dtype_and_size_rejected(self):
        b = self.bench
        with self.assertRaisesRegex(ValueError, "未知用例"):
            b.run_case("nope", 64, 64, "fp32", device="cpu")
        with self.assertRaisesRegex(ValueError, "未知 dtype"):
            b.run_case("merge_list", 64, 64, "fp64", device="cpu")
        with self.assertRaisesRegex(ValueError, "分辨率"):
            b.run_case("merge_list", 0, 64, "fp32", device="cpu")

    def test_rss_snapshot_returns_positive_numbers(self):
        current, peak = self.bench._rss_snapshot()
        if peak is None:
            self.skipTest("当前平台无法读取进程常驻集")
        self.assertGreater(peak, 0)
        if current is not None:
            self.assertGreater(current, 0)
            self.assertGreaterEqual(peak, current)

    def test_rss_peak_never_below_current(self):
        """Linux ru_maxrss 更新滞后时，当前值可能略高于内核高水位，峰值需取两者较大值。"""
        clamp = self.bench._clamp_rss_peak
        self.assertEqual(clamp(100, 120), 120)
        self.assertEqual(clamp(130, 120), 130)
        self.assertEqual(clamp(None, 120), 120)
        self.assertEqual(clamp(100, None), None)
        self.assertEqual(clamp(None, None), None)

    def test_format_helpers(self):
        b = self.bench
        self.assertEqual(b._fmt_mb(None), "—")
        self.assertEqual(b._fmt_mb(1048576), "1.0")
        fake = [
            {"case": "pipeline_batch", "resolution": "64x64", "dtype": "fp32",
             "device": "cpu", "peak_bytes": 10 * 1048576,
             "delta_bytes": 8 * 1048576, "elapsed_s": 1.0, "peak_source": "rss"},
            {"case": "pipeline_list", "resolution": "64x64", "dtype": "fp32",
             "device": "cpu", "peak_bytes": 6 * 1048576,
             "delta_bytes": 4 * 1048576, "elapsed_s": 1.5, "peak_source": "rss"},
        ]
        lines = b.format_comparisons(fake)
        self.assertEqual(len(lines), 1)
        self.assertIn("峰值降低 4.0 MB (40.0%)", lines[0])
        self.assertIn("+0.500 s", lines[0])
        table = b.format_table(fake)
        self.assertIn("| pipeline_batch | 64x64 | fp32 | cpu | 10.0 | 8.0 | 1.000 | rss |", table)
        self.assertIn("| pipeline_list | 64x64 | fp32 | cpu | 6.0 | 4.0 | 1.500 | rss |", table)

    def test_worker_subprocess_returns_json(self):
        cmd = [
            sys.executable, SCRIPT, "--worker",
            "--case", "merge_list", "--width", "192", "--height", "192",
            "--dtype", "fp32", "--device", "cpu", "--repeats", "1",
            "--base-tile", "128", "--base-overlap", "16", "--max-tiles", "2",
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        result = json.loads(lines[-1])
        self.assertEqual(result["case"], "merge_list")
        self.assertEqual(result["resolution"], "192x192")
        self.assertEqual(result["device"], "cpu")
        self.assertGreater(result["elapsed_s"], 0.0)
        self.assertIn(result["peak_source"], ("rss", "unavailable"))

    def test_main_outputs_table_json_and_comparisons(self):
        b = self.bench
        with tempfile.TemporaryDirectory() as tmp:
            json_path = os.path.join(tmp, "bench.json")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = b.main([
                    "--resolutions", "192x192",
                    "--dtypes", "fp32",
                    "--cases", "merge_batch,merge_list",
                    "--device", "cpu",
                    "--repeats", "1",
                    "--base-tile", "128", "--base-overlap", "16", "--max-tiles", "2",
                    "--json", json_path,
                ])
            self.assertEqual(code, 0)
            text = out.getvalue()
            self.assertIn("| 用例 | 分辨率 | dtype | 设备 | 峰值 (MB) | 相对基线 (MB) | 耗时 (s) | 来源 |", text)
            self.assertIn("merge_batch", text)
            self.assertIn("merge_list", text)
            self.assertIn("## List vs Batch", text)
            self.assertIn("merge_batch → merge_list", text)
            with open(json_path, encoding="utf-8") as f:
                payload = json.load(f)
            self.assertEqual(payload["meta"]["resolutions"], ["192x192"])
            self.assertEqual(payload["meta"]["device"], "cpu")
            self.assertEqual(payload["meta"]["cases"], ["merge_batch", "merge_list"])
            self.assertEqual(
                [r["case"] for r in payload["results"]], ["merge_batch", "merge_list"]
            )
            for result in payload["results"]:
                self.assertIn("peak_bytes", result)
                self.assertIn("elapsed_s", result)

    def test_cli_rejects_bad_arguments(self):
        b = self.bench
        self.assertEqual(b._parse_resolutions("1024x1024, 192x192"), [(1024, 1024), (192, 192)])
        with self.assertRaises(ValueError):
            b._parse_resolutions("1024")
        with self.assertRaises(ValueError):
            b._parse_resolutions("0x100")
        for argv in (
            ["--dtypes", "fp64", "--cases", "merge_batch"],
            ["--cases", "nope"],
            ["--repeats", "0"],
            ["--suite", "nope"],
            ["--suite", "sequence", "--seq-repeats", "0"],
            ["--suite", "sequence", "--seq-scenarios", "nope"],
            ["--suite", "sequence", "--seq-compress-levels", "10"],
        ):
            with self.subTest(argv=argv):
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    with self.assertRaises(SystemExit):
                        b.main(argv)
                self.assertTrue(stderr.getvalue().strip())


@unittest.skipIf(_SEQ_SKIP_REASON is not None, _SEQ_SKIP_REASON or "")
class TestBenchmarkSequenceSuite(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.bench = BENCH

    def test_sequence_parsers(self):
        b = self.bench
        self.assertIsNone(b._sequence_dependency_problem())
        scenarios = b._parse_sequence_scenarios("all")
        self.assertEqual(
            [item["label"] for item in scenarios],
            ["seq_9x1024_rgb", "seq_9x4096_rgba", "seq_60x2048_rgb", "seq_300x1080p_rgb"],
        )
        self.assertEqual(scenarios[1]["channels"], 4)
        self.assertEqual(scenarios[3]["frames"], 300)
        preset = b._parse_sequence_scenarios("seq_60x2048_rgb")
        self.assertEqual(preset[0]["width"], 2048)
        self.assertEqual(preset[0]["frames"], 60)
        custom = b._parse_sequence_scenarios("32x32x3x2, 64x32x4x5")
        self.assertEqual(custom[0], {
            "label": "seq_2x32x32_c3",
            "width": 32,
            "height": 32,
            "channels": 3,
            "frames": 2,
            "fps": 24,
        })
        self.assertEqual(custom[1]["label"], "seq_5x64x32_c4")
        for bad in ("nope", "32x32x5x2", "0x32x3x2", "32x32x3x0"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    b._parse_sequence_scenarios(bad)
        self.assertEqual(b._parse_sequence_compress_levels(None, 4), [4])
        self.assertEqual(b._parse_sequence_compress_levels("1, 4,6,9"), [1, 4, 6, 9])
        for bad in ("x", "10", "-1", "1.5"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    b._parse_sequence_compress_levels(bad)
        with mock.patch("importlib.util.find_spec", return_value=None):
            reason = b._sequence_dependency_problem()
        self.assertIsNotNone(reason)
        self.assertIn("缺少依赖", reason)

    def test_sequence_case_tiny_scenario(self):
        b = self.bench
        with tempfile.TemporaryDirectory() as tmp:
            result = b.run_sequence_case(
                "tiny", 32, 32,
                channels=3, frames=2, fps=24,
                compress_level=4, repeats=2, temp_dir=tmp,
            )
            self.assertEqual(os.listdir(tmp), [])
        self.assertTrue(result["ok"])
        self.assertEqual(result["label"], "tiny")
        for field in (
            "frames", "width", "height", "channels", "compress_level",
            "seconds", "bytes", "mib", "peak_rss_mib", "per_frame_ms",
        ):
            self.assertIn(field, result)
        self.assertEqual(result["frames"], 2)
        self.assertEqual(result["width"], 32)
        self.assertEqual(result["channels"], 3)
        self.assertEqual(result["compress_level"], 4)
        self.assertGreater(result["seconds"], 0.0)
        self.assertGreater(result["bytes"], 0)
        self.assertEqual(result["files"], 2)
        self.assertGreater(result["per_frame_ms"], 0.0)
        self.assertEqual(result["repeats"], 2)
        self.assertTrue(result["frames_shared"])
        self.assertGreater(result["size_vs_raw"], 0)
        with self.assertRaises(ValueError):
            b.run_sequence_case("bad", 32, 32, channels=5, frames=2)

    def test_sequence_worker_subprocess_returns_json(self):
        cmd = [
            sys.executable, SCRIPT, "--seq-worker",
            "--seq-label", "tiny-worker",
            "--seq-width", "32", "--seq-height", "32",
            "--seq-channels", "3", "--seq-frames", "2", "--seq-fps", "24",
            "--seq-compress-level", "6", "--seq-repeats", "1",
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        result = json.loads(lines[-1])
        self.assertTrue(result["ok"])
        self.assertEqual(result["label"], "tiny-worker")
        self.assertEqual(result["compress_level"], 6)
        self.assertEqual(result["frames"], 2)
        self.assertEqual(result["files"], 2)
        self.assertGreater(result["bytes"], 0)
        self.assertGreater(result["seconds"], 0.0)

    def test_sequence_suite_main_outputs_table_and_json(self):
        b = self.bench
        with tempfile.TemporaryDirectory() as tmp:
            temp_root = os.path.join(tmp, "seqtmp")
            json_path = os.path.join(tmp, "seq.json")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = b.main([
                    "--suite", "sequence",
                    "--seq-scenarios", "32x32x3x2",
                    "--seq-compress-levels", "1,9",
                    "--seq-repeats", "1",
                    "--seq-temp-dir", temp_root,
                    "--json", json_path,
                ])
            self.assertEqual(code, 0)
            text = out.getvalue()
            self.assertIn("## PNG 序列基准", text)
            self.assertIn(
                "| 场景 | 帧数 | 尺寸 | 通道 | compress_level | 耗时 (s) | 字节数 | 大小 (MiB) | 峰值 RSS (MiB) | 每帧 (ms) |",
                text,
            )
            self.assertIn("seq_2x32x32_c3", text)
            self.assertEqual(os.listdir(temp_root), [])
            with open(json_path, encoding="utf-8") as f:
                payload = json.load(f)
            self.assertEqual(payload["meta"]["suite"], "sequence")
            self.assertFalse(payload["meta"]["skipped"])
            self.assertEqual(payload["meta"]["compress_levels"], [1, 9])
            self.assertEqual(len(payload["meta"]["scenarios"]), 1)
            self.assertEqual(len(payload["results"]), 2)
            self.assertEqual([r["compress_level"] for r in payload["results"]], [1, 9])
            for result in payload["results"]:
                self.assertTrue(result["ok"])
                for field in (
                    "frames", "width", "height", "channels", "compress_level",
                    "seconds", "bytes", "mib", "peak_rss_mib", "per_frame_ms",
                ):
                    self.assertIn(field, result)
                self.assertGreater(result["bytes"], 0)
                self.assertEqual(result["files"], 2)

    def test_sequence_missing_dependency_skips_suite(self):
        b = self.bench
        reason = "缺少依赖 Pillow（PIL），跳过 PNG 序列套件。"
        with tempfile.TemporaryDirectory() as tmp:
            json_path = os.path.join(tmp, "seq_skip.json")
            out = io.StringIO()
            with mock.patch.object(b, "_sequence_dependency_problem", return_value=reason), \
                    mock.patch.object(
                        b, "_run_sequence_suite", side_effect=AssertionError("不应运行"),
                    ):
                with contextlib.redirect_stdout(out):
                    code = b.main([
                        "--suite", "sequence",
                        "--seq-scenarios", "32x32x3x2",
                        "--json", json_path,
                    ])
            self.assertEqual(code, 0)
            self.assertIn("跳过：缺少依赖 Pillow", out.getvalue())
            with open(json_path, encoding="utf-8") as f:
                payload = json.load(f)
            self.assertTrue(payload["meta"]["skipped"])
            self.assertEqual(payload["meta"]["skip_reason"], reason)
            self.assertEqual(payload["results"], [])

    def test_suite_all_json_contains_both_suites(self):
        if torch is None:
            self.skipTest("suite all 的 merge 校验需要 torch")
        b = self.bench
        fake_merge = [
            {"case": "merge_batch", "resolution": "64x64", "dtype": "fp32",
             "device": "cpu", "peak_bytes": 10 * 1048576, "delta_bytes": 8 * 1048576,
             "elapsed_s": 1.0, "peak_source": "rss"},
            {"case": "merge_list", "resolution": "64x64", "dtype": "fp32",
             "device": "cpu", "peak_bytes": 6 * 1048576, "delta_bytes": 4 * 1048576,
             "elapsed_s": 1.5, "peak_source": "rss"},
        ]
        fake_seq = [{
            "label": "tiny", "ok": True, "frames": 2, "width": 32, "height": 32,
            "channels": 3, "compress_level": 4, "seconds": 0.01, "bytes": 100,
            "mib": 0.0, "peak_rss_mib": 40.0, "per_frame_ms": 1.0,
        }]
        with tempfile.TemporaryDirectory() as tmp:
            json_path = os.path.join(tmp, "all.json")
            out = io.StringIO()
            with mock.patch.object(b, "_run_merge_suite", return_value=fake_merge) as merge_run, \
                    mock.patch.object(b, "_run_sequence_suite", return_value=fake_seq) as seq_run:
                with contextlib.redirect_stdout(out):
                    code = b.main([
                        "--suite", "all",
                        "--resolutions", "64x64", "--dtypes", "fp32",
                        "--cases", "merge_batch", "--device", "cpu",
                        "--seq-scenarios", "32x32x3x2", "--seq-compress-levels", "4",
                        "--json", json_path,
                    ])
            self.assertEqual(code, 0)
            self.assertEqual(merge_run.call_count, 1)
            self.assertEqual(seq_run.call_count, 1)
            text = out.getvalue()
            self.assertIn("## List vs Batch", text)
            self.assertIn("## PNG 序列基准", text)
            self.assertIn("tiny", text)
            with open(json_path, encoding="utf-8") as f:
                payload = json.load(f)
            self.assertEqual(payload["meta"]["suite"], "all")
            self.assertEqual(
                [r["case"] for r in payload["results"]], ["merge_batch", "merge_list"]
            )
            self.assertEqual(payload["sequence"]["meta"]["suite"], "sequence")
            self.assertEqual(payload["sequence"]["results"][0]["label"], "tiny")


if __name__ == "__main__":
    unittest.main(verbosity=2)
