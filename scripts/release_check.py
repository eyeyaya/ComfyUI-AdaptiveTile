#!/usr/bin/env python3
"""发布前本地检查：前端语法 → 全量单元测试 → 无头 Chrome 界面冒烟。

用法：
    python scripts/release_check.py                 # 跑全部检查
    python scripts/release_check.py --skip-ui       # 只跑语法与单测
    python scripts/release_check.py --skip-node     # 跳过 node --check
    python scripts/release_check.py --ui-locale en  # 只跑英文界面冒烟

退出码：0 全部通过；非 0 表示有检查失败（或缺少依赖）。
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _run(name: str, command: list[str], cwd: Path = ROOT) -> bool:
    print(f"\n=== {name} ===")
    print("$ " + " ".join(str(part) for part in command))
    completed = subprocess.run(command, cwd=str(cwd))
    ok = completed.returncode == 0
    print(f"--- {name}: {'PASS' if ok else 'FAIL'} (exit {completed.returncode})")
    return ok


def main() -> int:
    parser = argparse.ArgumentParser(description="AdaptiveTile 发布前检查")
    parser.add_argument("--skip-node", action="store_true", help="跳过 node --check")
    parser.add_argument("--skip-ui", action="store_true", help="跳过无头 Chrome 界面冒烟")
    parser.add_argument("--ui-locale", choices=("both", "zh", "en"), default="both")
    parser.add_argument("--verbose", action="store_true", help="打印界面冒烟每一项检查")
    args = parser.parse_args()

    results: list[tuple[str, bool]] = []

    if not args.skip_node:
        node = shutil.which("node")
        if not node:
            print("未找到 node，无法执行 node --check / Node 逻辑测试（可用 --skip-node 跳过）。")
            results.append(("frontend syntax", False))
            results.append(("frontend logic tests", False))
        else:
            viewer_ok = _run("frontend syntax", [node, "--check", "web/compare_viewer.js"])
            logic_ok = _run("frontend syntax (logic)", [node, "--check", "web/compare_logic.js"])
            results.append(("frontend syntax", viewer_ok and logic_ok))
            results.append((
                "frontend logic tests",
                _run("frontend logic tests", [node, "tests/test_compare_logic.js"]),
            ))

    results.append((
        "unit tests",
        _run(
            "unit tests",
            [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py"],
        ),
    ))

    if not args.skip_ui:
        ui_command = [
            sys.executable,
            str(ROOT / "scripts" / "ui_smoke" / "run.py"),
            "--locale",
            args.ui_locale,
        ]
        if args.verbose:
            ui_command.append("-v")
        results.append(("ui smoke", _run("ui smoke", ui_command)))

    print("\n=== 发布前检查汇总 ===")
    for name, ok in results:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    all_ok = all(ok for _, ok in results)
    print(f"结果：{'全部通过' if all_ok else '存在失败'}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
