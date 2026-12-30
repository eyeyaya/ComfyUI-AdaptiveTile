# 发布流程与固定版本约定

本文档记录 AdaptiveTile 的发布前检查、提交打标签与“固定版本”约定，避免每次发布靠记忆临时拼检查步骤。

## 1. 已发布版本不可变（固定版本）

- 每个版本通过 **附注标签**（`git tag -a vX.Y.Z -m ...`）固定到具体提交；标签一旦推送不再移动或重建。
- 已发布版本（例如 `v2.5.1` → `4a082d0`）不再改代码、不改标签；需要修正时发新版本号。
- 标签之后的纯工程/文档提交（CI、测试脚本、文档整理）进入 `main`，**不回写旧标签**，也不改动运行时行为与 `pyproject.toml` 版本号，直到下一个版本发布。
- 需要对外“固定”某个版本时，以该版本的 tag 与 `main` 上的文档为准；GitHub Releases 页面可由维护者按 tag 补充发布说明（不会改变 tag 指向）。

## 2. 发布前检查

### 2.1 本地一键检查

```bash
python scripts/release_check.py
```

依次执行：

1. `node --check web/compare_viewer.js`（前端语法）
2. `python -m unittest discover -s tests -p "test_*.py"`（全量单元测试）
3. `python scripts/ui_smoke/run.py`（无头 Chrome 界面冒烟，中英文各一遍）

可选参数：`--skip-node`、`--skip-ui`、`--ui-locale zh|en`、`--verbose`。

### 2.2 真实 ComfyUI 冒烟（发布前建议执行）

```bash
python scripts/comfyui_smoke_test.py --url http://127.0.0.1:8188
```

ComfyUI 需正在运行并已加载本插件目录。脚本会检查节点注册、接口、列表透传、Compare 预览、VIDEO Compare 预览 / 透传 / 单侧失败隔离与 legacy 兼容等；会向 `ComfyUI/output` 写入 `adaptive_smoke` 前缀 PNG / MP4、向 `ComfyUI/input` 上传 `adaptive_smoke_*` 测试素材（不自动清理）。

### 2.3 真实浏览器端到端与资源基准（2.7.0 起涉及媒体预览改动时执行）

- 真实浏览器：用无头 Chrome（或手工打开本机 ComfyUI）加载 `examples/07_video_compare.json` 与高分辨率 / 长帧数工作流，验证双路 4K 预览全交互（播放同步、逐帧步进、时间轴、缩放 / 平移 / 重置、下载命名）、单侧损坏隔离、不支持类型（`VideoFromList`）提示文案、长视频（300 帧）与重复运行后的内存观察；
- 2.8.0 起图像节点新增真实浏览器 E2E：`scripts/real_ui_e2e_2_8_0.py`（工作区，工作流为 9 帧 1024² + 9 帧 4096² PNG 序列、6 帧 512² 失效重跑、RGBA 半透明、混合尺寸、300 帧 320×180 长序列），覆盖预览尺寸与 1:1 源像素切换 / 缩放锚点 / 拖拽 / 复位（含 ComfyUI 画布缩放 `k` 换算）、播放 / 逐帧 / 短侧停末帧、下载 PNG 尺寸与像素 / Alpha 校验、失效重跑、缓存驻留 ≤ 4 与预取 ≤ 2；`scripts/real_ui_e2e_2_7_0.py`（VIDEO 4K 回归 32 项）需保持通过；
- 资源基准：在独立子进程中记录解码 / 编码耗时、RSS 与子进程峰值工作集、`tracemalloc`、临时文件大小与清理，验收数据与报告放入工作区 `docs/reports/` 与 `artifacts/`（不进入仓库）；2.8.0 图像 PNG 序列基准脚本 `scripts/bench_2_8_0/bench_image_sequence.py`（9×1024² RGB、9×4096² RGBA、60×2048² RGB、300×1080p RGB，与 `v2.7.1` 旧 MP4 路径同机对照，输出写入 `artifacts/2.8.0_bench/`）；
- 2.8.0 临时常量（`SEQUENCE_TTL_SECONDS` / `SEQUENCE_CLEANUP_INTERVAL_SECONDS` / `SEQUENCE_CACHE_LIMIT` / `SEQUENCE_PREFETCH_LIMIT` / `PIXEL_ZOOM_MIN`）在阶段 4 实测后复核；调整时只改常量与对应测试，不改接口与 payload 契约；
- 2.8.1 补丁项（重跑保留帧时钟同步、预取失败不占缓存、`commitDisplay` 活动布局、生命周期定时器句柄与 `__atcRemoved`、overlap 增益限幅补偿偏置、`strength` NaN 拦截、List 截断仅校正块、`preview_start` 上界、清理按目录节流、`close()` 单次关闭、`_read_trim_window` 拒 bool、`_OrientationReader.close()`）由单测与 `ui_smoke` 141 项覆盖；发布前仍须重跑 `real_ui_e2e_2_8_0.py`（40 项）与 `real_ui_e2e_2_7_0.py`（VIDEO 4K 回归 32 项）；
- 单帧资源预检常量（`MAX_FRAME_PIXELS` / `MAX_FRAME_WORKING_SET_BYTES`）的阈值调整必须附 4K 与 8K 实测数据，并在 README / `docs/USAGE.md` 中说明其为解码前预检门槛而非 RSS 上限。

### 2.4 CI

`Tests` 工作流包含三个作业，**三者全部通过才允许发布**：

- `unittest` 作业：同样检出上述固定提交的 ComfyUI 并加入 `PYTHONPATH`，运行全量单测（2.8.1 起 **426 项**，含 5 项真实 ComfyUI 契约测试，共 86 项 `test_video_compare.py` 全部真实执行）+ 前端语法检查；任何用例被跳过（输出含 `skipped=`）即失败。
- `comfy-contract` 作业：只运行真实 ComfyUI 契约测试（`TestPhase21RealComfyContract` 3 项 + `TestPhase23RealComfyBackend` 2 项，共 5 项）；要求输出为 `Ran 5 tests` 且不含 `skipped=`，跳过任何一项或选择性收集失效即失败。该作业不改变普通单测的零跳过门禁。
- `ui-smoke` 作业：无头 Chrome 界面冒烟（`scripts/ui_smoke/`，中英文各一遍；2.8.1 起各 141 项检查，fixtures 为 v3 PNG 序列 + 1:1 契约 + 2.8.1 重跑时钟同步 / `preview_start` 归零 / 预取失败不占缓存行为用例）。

本地没有 ComfyUI 时，`unittest discover` 中这 5 项真实契约测试会显示为跳过（`skipped=5`，属本地无 ComfyUI 环境的预期）；发布前请用 `PYTHONPATH=<ComfyUI 根目录> python -m unittest discover -s tests -p "test_video_compare.py"` 确认它们真实执行，CI 的两个作业会强制覆盖。

## 3. 版本发布步骤

1. **版本号**：更新 `pyproject.toml` 的 `version`、README 徽章与更新日志（未发布段落改为 `### vX.Y.Z（当前版本）` 并移除旧版本的“当前版本”字样）、`docs/USAGE.md` 的适用版本与对应说明（含新节点章节、章节交叉引用与迁移说明）。
2. **检查**：运行 `python scripts/release_check.py`；如有真实 ComfyUI 环境，再运行 `python scripts/comfyui_smoke_test.py --url ...`；推送后确认 GitHub Actions `Tests` 的 `unittest`、`comfy-contract`、`ui-smoke` 三个作业全部成功（任一失败或跳过均不得发布）。
3. **同步本机插件目录**（维护者环境）：把改动文件复制到 ComfyUI 的 `custom_nodes/eyeya-adaptive-tile/`，逐文件核对 md5 一致。
4. **提交与标签**：
   ```bash
   git add -A
   git commit -m "feat(...): ... (X.Y.Z)"
   git push origin main
   git tag -a vX.Y.Z -m "vX.Y.Z: ..."
   git push origin vX.Y.Z
   ```
5. **产出文档**（维护者环境）：在工作区根目录导出 `ComfyUI-AdaptiveTile-变更说明-X.Y.Z.md` 与 `ComfyUI-AdaptiveTile-X.Y.Z-源码审阅.md`。
6. **记录**：在工作区 `.workbuddy/memory/` 日志中记录版本、提交、标签、测试计数与同步状态。

## 4. 界面冒烟脚本说明

`scripts/ui_smoke/` 不依赖 ComfyUI 实例：

- `harness.html` + `scripts/app.js` + `scripts/api.js`：最小 app/api 模拟，直接加载真实的 `web/compare_viewer.js`；
- `run.py`：2.8.0 起现场生成 v3 PNG 帧序列 fixtures（含慢帧、缺帧 stale、混合尺寸、RGBA、1024² / 4096² 大尺寸、5 vs 9 帧）与视频（仅测试 VIDEO 序列的 MP4 用 `encode_rgb24_sequence` 生成），启动本地 HTTP 服务（支持 Range 请求以便视频定位），驱动无头 Chrome 执行检查并汇总结果；
- 覆盖（中英文各 141 项）：`AdaptiveTileCompare`（IMAGE）v3 PNG 序列适配器与缓存（慢帧加载态、旧前台取消、迟到结果丢弃、缓存跨代命中、预取不触 DOM、stale 清缓存、2.8.1 重跑保留帧时钟同步 / `preview_start` 变化归零 / 预取失败不占缓存槽）、序列时钟、播放 / 逐帧 / 时间轴 / 帧号 / 速度 / 循环、A/B 标签与下载命名（单帧 `image-a.png` / 多帧 `image-a_01.png`，下载原始 PNG `fetch`）、三后端错误码文案与单侧失败隔离、1:1 源像素模式（尺寸、zoom 锚点、复位、平移约束、混合尺寸切帧、VIDEO 隐藏按钮）与 `scaleMode` 持久化；`AdaptiveTileVideoCompare`（VIDEO）配置表 / 独立 DOM widget 与状态键、A/B socket 标签、隐藏 fps 控件、时间轴与时长只跟随主控侧（联动态 A / 独立态 `masterSide`）、独立态只动主控侧、单侧 error payload（角标「预览失败」+ 提示条原因）且另一侧可继续操作。

需要本机有 Chrome / Chromium（自动探测，或 `--chrome` / `CHROME_PATH` 指定）与 `numpy`、`pillow`、`av`。
