#!/usr/bin/env python3
"""无头 Chrome 界面冒烟测试：加载真实 web/compare_viewer.js 跑关键交互检查。

同时覆盖共享查看器的两个节点：
  - AdaptiveTileCompare（IMAGE）：2.8.0 PNG 帧序列（按需加载 / 序列时钟 / 下载 / 加载态 /
    失效隔离）、1:1 源像素模式（适应 / 1:1 切换、共同倍率、缩放锚点、平移约束与分屏对齐）
    与既有交互（联动 / 独立态 / 帧号跳转 / 起点 / 旧 v2 image 兼容）；
  - AdaptiveTileVideoCompare（VIDEO）：无 fps 控件、VIDEO 时间轴按主控侧
    （联动态 A / 独立态 masterSide）实际预览帧数与时长计算、单侧 error 隔离。

脚本自带一个最小 ComfyUI app / api 模拟（scripts/ui_smoke/scripts/），
用 media_preview 生成两段真实 MP4（VIDEO 回归）与多组 PNG 帧序列 / 单图，
启动本地 HTTP 服务后用无头 Chrome 打开 harness.html，由页面把检查结果
POST 回服务端并汇总打印。

用法：
    python scripts/ui_smoke/run.py                # 中英文各跑一遍
    python scripts/ui_smoke/run.py --locale zh
    python scripts/ui_smoke/run.py --chrome "C:/Program Files/Google/Chrome/Application/chrome.exe"
退出码：0 全部通过；1 存在失败项；2 环境缺少浏览器或依赖。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HARNESS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

try:
    import numpy as np
    from PIL import Image
except ModuleNotFoundError as error:  # pragma: no cover
    print(f"缺少依赖：{error}。请先安装 numpy 与 pillow。")
    sys.exit(2)


def _chrome_candidates(explicit: str | None) -> list[str]:
    candidates = []
    if explicit:
        candidates.append(explicit)
    env = os.environ.get("CHROME_PATH")
    if env:
        candidates.append(env)
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "msedge"):
        found = shutil.which(name)
        if found:
            candidates.append(found)
    if sys.platform == "win32":
        roots = [os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"), os.environ.get("LOCALAPPDATA")]
        suffixes = [
            r"Google\Chrome\Application\chrome.exe",
            r"Microsoft\Edge\Application\msedge.exe",
        ]
        for root in roots:
            if not root:
                continue
            for suffix in suffixes:
                candidates.append(os.path.join(root, suffix))
    elif sys.platform == "darwin":
        candidates += [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return [candidate]
    return []


def _make_media(tmp: Path) -> None:
    import media_preview as mp

    def write_video(name: str, levels: list[int], fps: int = 12) -> None:
        frames = [
            np.full((128, 128, 3), level, dtype=np.uint8)
            for level in levels
        ]
        mp.encode_rgb24_sequence(iter(frames), str(tmp / name), fps, 128, 128, crf=10)

    def write_seq(
        run_id: str,
        side: str,
        levels: list[int],
        width: int = 128,
        height: int = 128,
        mode: str = "RGB",
    ) -> None:
        for index, level in enumerate(levels, start=1):
            name = f"adaptive_compare_{run_id}_{side}_{index:04d}.png"
            if mode == "RGBA":
                # 左半透明（Alpha=0）/ 右不透明红色（R=level, Alpha=255）。
                array = np.zeros((height, width, 4), dtype=np.uint8)
                array[:, width // 2:, 0] = level
                array[:, width // 2:, 3] = 255
            else:
                array = np.full((height, width, 3), level, dtype=np.uint8)
            Image.fromarray(array, mode=mode).save(tmp / name)

    # VIDEO 节点回归：两段真实 MP4。
    write_video("A.mp4", [40, 90, 140, 190, 220])
    write_video("B.mp4", [240, 200, 160, 120])

    # 2.8.0 IMAGE 节点：PNG 帧序列（命名 adaptive_compare_<run_id>_<side>_<frame:04d>.png）。
    # 窗口 / 起点 / 截断（A 5 帧 start=2 total=8；B 4 帧 start=0 total=6）。
    write_seq("a1b2c3d4e5f6", "a", [40, 90, 140, 190, 220])
    write_seq("b2c3d4e5f601", "b", [240, 200, 160, 120])
    # 9 帧序列（播放控制）。
    write_seq("111111111111", "a", [20 + 20 * i for i in range(9)])
    write_seq("222222222222", "b", [230 - 15 * i for i in range(9)])
    # 5 帧 vs 9 帧（短侧停末帧 / 循环回绕）。
    write_seq("333333333333", "a", [50, 100, 150, 200, 250])
    write_seq("444444444444", "b", [40 + 20 * i for i in range(9)])
    # 超 2048 原始分辨率单帧（A 2560×1440；B 3000×2000）。
    Image.fromarray(
        np.full((1440, 2560, 3), (128, 64, 32), dtype=np.uint8), "RGB"
    ).save(tmp / "adaptive_compare_555555555555_a_0001.png")
    Image.fromarray(
        np.full((2000, 3000, 3), (32, 64, 128), dtype=np.uint8), "RGB"
    ).save(tmp / "adaptive_compare_666666666666_b_0001.png")
    # RGBA 序列（Alpha 保留）。
    write_seq("777777777777", "a", [200, 220, 240], width=256, height=256, mode="RGBA")
    write_seq("888888888888", "b", [100, 150, 200])
    # 混合尺寸帧（A 第 1 帧 256×128，第 2 帧 128×256）。
    for index, (width, height, level) in enumerate(((256, 128, 80), (128, 256, 180)), start=1):
        Image.fromarray(
            np.full((height, width, 3), level, dtype=np.uint8), "RGB"
        ).save(tmp / f"adaptive_compare_999999999999_a_{index:04d}.png")
    write_seq("aaaaaaaaaaaa", "b", [60, 160], width=64, height=64)
    # 缺失帧（A 第 2 帧不写出）。
    for index, level in ((1, 70), (3, 170)):
        Image.fromarray(
            np.full((128, 128, 3), level, dtype=np.uint8), "RGB"
        ).save(tmp / f"adaptive_compare_bbbbbbbbbbbb_a_{index:04d}.png")
    write_seq("cccccccccccc", "b", [90, 140, 190])
    # 慢帧（调度 / 加载态 / 旧请求取消）：仅 A 第 2 帧延迟响应。
    write_seq("dddddddddddd", "a", [50, 120, 180, 220])
    write_seq("eeeeeeeeeeee", "b", [60, 110, 160, 210])
    # 单帧 PNG。
    write_seq("f0f0f0f0f0f0", "a", [90], width=512, height=512)
    write_seq("0f0f0f0f0f0f", "b", [170], width=320, height=240)
    # 1:1 源像素模式（阶段 3）：A 1024×1024 / B 4096×4096 单帧 PNG 序列。
    write_seq("121212121212", "a", [80], width=1024, height=1024)
    write_seq("131313131313", "b", [160], width=4096, height=4096)
    # 旧 v2 单图 / 多图（legacy_image 兼容）。
    for name, level in (("A1.png", 60), ("A2.png", 120), ("B.png", 180)):
        Image.fromarray(np.full((128, 128, 3), level, dtype=np.uint8), mode="RGB").save(tmp / name)


# 慢响应文件：在 /view 响应前等待 0.5s，用于验证加载态 / 旧前台取消 / 缓存命中调度。
SLOW_FILES = frozenset({
    "adaptive_compare_dddddddddddd_a_0002.png",
})
SLOW_DELAY_SECONDS = 0.5


class _ResultStore:
    def __init__(self, path: Path):
        self.path = path
        self.data: dict | None = None

    def set(self, data: dict) -> None:
        self.data = data
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        temp.replace(self.path)


def _make_handler(tmp: Path, result_path: Path):
    store = _ResultStore(result_path)
    content_types = {
        ".html": "text/html; charset=utf-8",
        ".js": "text/javascript; charset=utf-8",
        ".mp4": "video/mp4",
        ".png": "image/png",
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def _send_bytes(self, body: bytes, content_type: str, status: int = 200, extra_headers: dict | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            for key, value in (extra_headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _send_file(self, target: Path, content_type: str) -> None:
            size = target.stat().st_size
            range_header = self.headers.get("Range")
            if range_header and range_header.startswith("bytes="):
                spec = range_header[len("bytes="):].split(",", 1)[0].strip()
                start_text, _, end_text = spec.partition("-")
                try:
                    if start_text == "":
                        start = max(0, size - int(end_text))
                        end = size - 1
                    else:
                        start = int(start_text)
                        end = int(end_text) if end_text else size - 1
                except ValueError:
                    start, end = 0, size - 1
                if start >= size or start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                end = min(end, size - 1)
                with open(target, "rb") as handle:
                    handle.seek(start)
                    chunk = handle.read(end - start + 1)
                self._send_bytes(chunk, content_type, status=206, extra_headers={
                    "Content-Range": f"bytes {start}-{end}/{size}",
                })
                return
            body = target.read_bytes()
            self._send_bytes(body, content_type)

        def do_GET(self):  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            filename = ""
            if path in ("/", "/index.html"):
                target = HARNESS_DIR / "harness.html"
            elif path == "/scripts/app.js":
                target = HARNESS_DIR / "scripts" / "app.js"
            elif path == "/scripts/api.js":
                target = HARNESS_DIR / "scripts" / "api.js"
            elif path == "/web/compare_viewer.js":
                target = ROOT / "web" / "compare_viewer.js"
            elif path == "/web/compare_logic.js":
                target = ROOT / "web" / "compare_logic.js"
            elif path == "/view":
                query = urllib.parse.parse_qs(parsed.query)
                filename = (query.get("filename") or [""])[0]
                if Path(filename).name != filename:
                    self.send_error(400, "bad filename")
                    return
                target = tmp / filename
            else:
                self.send_error(404, "not found")
                return
            if not target.is_file():
                self.send_error(404, "not found")
                return
            content_type = content_types.get(target.suffix.lower(), "application/octet-stream")
            try:
                if filename in SLOW_FILES:
                    time.sleep(SLOW_DELAY_SECONDS)
                self._send_file(target, content_type)
            except (BrokenPipeError, ConnectionResetError, OSError):
                # 前端取消（img.src = ""）可能提前断开连接。
                pass

        def do_POST(self):  # noqa: N802
            if urllib.parse.urlparse(self.path).path != "/result":
                self.send_error(404, "not found")
                return
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self.send_error(400, "bad json")
                return
            store.set(data)
            self._send_bytes(b"{}", "application/json")

    return Handler, store


def _wait_result(store: _ResultStore, proc: subprocess.Popen, timeout: float) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if store.data is not None:
            return store.data
        if proc.poll() is not None:
            # 进程退出后再给服务端一点时间落盘
            time.sleep(0.2)
            if store.data is not None:
                return store.data
            raise RuntimeError(f"无头 Chrome 提前退出（exit code {proc.returncode}）")
        time.sleep(0.1)
    raise TimeoutError(f"等待界面检查结果超时（{timeout:.0f}s）")


def _stop_process(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def run_locale(chrome: str, locale: str, tmp: Path, verbose: bool, timeout: float) -> tuple[bool, int, int]:
    result_path = tmp / f"result-{locale}.json"
    result_path.unlink(missing_ok=True)
    handler, store = _make_handler(tmp, result_path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    profile = tmp / f"profile-{locale}"
    log_path = tmp / f"chrome-{locale}.log"
    url = f"http://127.0.0.1:{port}/?locale={locale}"
    command = [
        chrome,
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-networking",
        "--autoplay-policy=no-user-gesture-required",
        "--window-size=1200,900",
        f"--user-data-dir={profile}",
        url,
    ]
    proc = None
    log_file = None
    try:
        log_file = open(log_path, "w", encoding="utf-8", errors="replace")
        proc = subprocess.Popen(command, stdout=log_file, stderr=subprocess.STDOUT)
        data = _wait_result(store, proc, timeout)
    except Exception as error:  # noqa: BLE001
        tail = ""
        if log_path.is_file():
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            tail = "\n".join(lines[-15:])
        print(f"[{locale}] 运行失败：{error}")
        if tail:
            print(f"--- chrome log tail ---\n{tail}\n-----------------------")
        return False, 0, 1
    finally:
        if proc is not None:
            _stop_process(proc)
        if log_file is not None:
            log_file.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    checks = data.get("checks") or []
    passed = sum(1 for item in checks if item.get("ok"))
    failed = [item for item in checks if not item.get("ok")]
    if verbose or failed:
        for item in checks:
            mark = "PASS" if item.get("ok") else "FAIL"
            detail = item.get("detail") or ""
            print(f"  {mark} [{locale}] {item.get('name')}" + (f" | {detail}" if detail and (item.get("ok") is False or verbose) else ""))
    print(f"[{locale}] {passed}/{len(checks)} 通过" + (f"，失败 {len(failed)}" if failed else ""))
    if data.get("fatal"):
        print(f"[{locale}] fatal: {data['fatal']}")
    return not failed and bool(checks), passed, len(checks)


def main() -> int:
    parser = argparse.ArgumentParser(description="AdaptiveTileCompare 无头 Chrome 界面冒烟测试")
    parser.add_argument("--locale", choices=("both", "zh", "en"), default="both")
    parser.add_argument("--chrome", default=None, help="Chrome / Chromium 可执行文件路径")
    parser.add_argument("--timeout", type=float, default=90.0, help="每个语言的等待超时秒数")
    parser.add_argument("-v", "--verbose", action="store_true", help="打印每一项检查")
    args = parser.parse_args()

    try:
        import av  # noqa: F401
    except ModuleNotFoundError:
        print("缺少 PyAV（libx264），无法生成测试视频。请安装 av。")
        return 2
    candidates = _chrome_candidates(args.chrome)
    if not candidates:
        print("未找到 Chrome / Chromium 可执行文件；可用 --chrome 或环境变量 CHROME_PATH 指定。")
        return 2
    chrome = candidates[0]
    if args.verbose:
        print(f"Chrome: {chrome}")

    locales = ["zh", "en"] if args.locale == "both" else [args.locale]
    results = []
    with tempfile.TemporaryDirectory(prefix="adaptive-ui-smoke-") as temp_dir:
        tmp = Path(temp_dir)
        try:
            _make_media(tmp)
        except Exception as error:  # noqa: BLE001
            print(f"生成测试媒体失败：{error}")
            return 2
        for locale in locales:
            ok, passed, total = run_locale(chrome, locale, tmp, args.verbose, args.timeout)
            results.append((locale, ok, passed, total))

    all_ok = all(ok for _, ok, _, _ in results)
    summary = "，".join(f"{locale} {passed}/{total}" for locale, _, passed, total in results)
    print(f"UI smoke {'PASS' if all_ok else 'FAIL'}（{summary}）")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
