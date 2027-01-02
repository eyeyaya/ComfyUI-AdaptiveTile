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

1. `node --check web/compare_viewer.js` 与 `node --check web/compare_logic.js`（前端语法）
2. `node tests/test_compare_logic.js`（前端纯逻辑 Node 行为测试，2.9.0 起；缺失 node 时记 FAIL）
3. `python -m unittest discover -s tests -p "test_*.py"`（全量单元测试）
4. `python scripts/ui_smoke/run.py`（无头 Chrome 界面冒烟，中英文各一遍）

可选参数：`--skip-node`、`--skip-ui`、`--ui-locale zh|en`、`--verbose`。

> 2.9.0 起 `tests/test_compare_logic.js` 与 `scripts/ui_smoke/run.py` 的 `/web/compare_logic.js` 路由是前端改动的前置：`compare_viewer.js` 顶部 `import "./compare_logic.js"`，缺少该模块会在浏览器加载时报 404。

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
- 2.9.0 批次 B（`reference` 三档逆映射切片与容差、`overlap` 限幅补偿打磨、`validate=False` 校验复用与分块有限性校验、直方图 tie 去噪、PNG 序列容量治理与 `compress_level` 定稿 4、VIDEO seek + `flush_buffers` 与顺序回退、`finishScrub` 末帧暂停与 `ResizeObserver`、`web/compare_logic.js` + Node 测试）由单测 478 项、Node 逻辑测试 25 项与 `ui_smoke` 145 项覆盖；发布前重点复核：
  - 基准：`scripts/bench_2_9_0/bench_reference_slice.py`（4096² / 4× 参考准备峰值对比）、`scripts/bench_2_9_0/bench_histogram_tie.py`（连续输入耗时比值 ≤ 1.50 与 no-tie 逐位一致）、`scripts/bench_2_9_0/bench_sequence_compress.py`（`compress_level` 1 / 4 / 6 / 9 四档）、`scripts/benchmark.py --suite sequence`（4 个预设场景，默认 `merge` 套件输出不变），数据归档工作区 `artifacts/2.9.0_bench/`；
  - 常量：`SEQUENCE_PNG_COMPRESS_LEVEL = 4`、`SEQUENCE_MAX_TOTAL_BYTES = 2 GiB`、`SEQUENCE_MAX_RUN_GROUPS = 16`、`SEQUENCE_CAPACITY_MIN_GROUP_AGE_SECONDS = 60`、`SEQUENCE_CAPACITY_INTERVAL_SECONDS = 60`、`_FINITE_CHECK_ROWS = 256`、`PIXEL_ZOOM_MIN = 0.25` 等实测后复核；环境变量 `ADAPTIVE_TILE_SEQUENCE_MAX_BYTES` / `ADAPTIVE_TILE_SEQUENCE_MAX_GROUPS` 非法值只 warning 一次并回落常量；
  - 行为变化：直方图匹配 tie 区（纯黑背景 / 过曝高光）输出由颗粒噪点变为常值，属预期修复；IMAGE 与 VIDEO 量化口径（截断 vs `rint`）与 IMAGE 多帧 `image-a_01.png` 两位命名保持 2.8.0 / 2.7.1 契约不变（见 `docs/USAGE.md` §7.20.3 / §7.20.4）；
  - 未做项：`padStart(2)` → `4`、量化口径统一、`_reference` 跳过逐块放大的直接统计均不纳入 2.9.0（见 2.9.0 规格 §1.2）；
- 2.9.1 为 2.9.0 的测试与 CI 补丁（`tests/test_media_preview.py` 守卫路径测试改为 patch `mp._capacity_limit` 注入异常；`.github/workflows/test.yml` 增加失败 / 跳过注解），运行时代码与 2.9.0 完全相同，不新增行为项；发布前只需重跑 `python scripts/release_check.py`（478 项、本机 `skipped=2`、UI 冒烟 zh / en 各 145 项、Node 逻辑测试 25 项）与带 `PYTHONPATH` 的 `test_video_compare.py`（95 项），真实 ComfyUI 冒烟、基准与 E2E 沿用 2.9.0 数据（`artifacts/2.9.0_bench/`）。
- 2.9.2 评审批次 R1（临时目录 `_validate_temp_dir` 统一校验与回滚拒绝目录符号链接、容量治理 active / recent（4 组 / 600 s）保护与 VIDEO 共享执行组 `run_id`、`protect_sequence_run` / `note_issued_sequence_group` 无空窗交接、IMAGE 嵌套循环 / 深度 64 与临时目录失败 / 顶层 dtype / 零尺寸帧 / 伪 Tensor 错误边界、`_axis_blend_weights` CPU `float64` 与 `_validate_accum_dtype` / 直方图 MPS CPU 回退、Merge 原地 `div_` 归一化、颜色匹配未知 `method` 回退与越界裁剪偶数对齐注释）由单测 **517 项**（较 2.9.1 新增 39 项：`test_media_preview.py` 104、`test_compare_viewer.py` 67、`test_video_compare.py` 101、`test_image_color_match.py` 24、`test_pixel_regression.py` 44）、Node 逻辑测试 25 项与 `ui_smoke` 145 项覆盖（R1 不改前端）；发布前重点复核：
  - 生命周期规格：`docs/design/ComfyUI-AdaptiveTile-2.9.2-评审整改规格.md`（run_id 唯一性契约、锁快照非原子屏障、active / recent、TTL 不看 recent、多进程已知限制、MPS 验收口径）；本机带 `PYTHONPATH` 时 `517 OK (skipped=3)`（3 项 Windows 无符号链接权限用例），不带时 `skipped=8`；
  - 基准：`scripts/bench_2_9_2/bench_r1_5_6.py`（权重曲线旧 / 新路径数值一致性（目标 float32 / float64）与开销、真实 Merge 调用次数与占比、Merge 归一化前后 CUDA 峰值显存），数据归档工作区 `artifacts/2.9.2_bench/axis_blend_weights_and_merge_memory.json`；
  - 常量与行为：`SEQUENCE_PROTECT_RECENT_GROUPS = 4`、`SEQUENCE_RECENT_PROTECT_SECONDS = 600` 实测后复核；VIDEO 两侧预览文件共用执行级 `run_id`、`cleanup_expired_sequences` / `enforce_sequence_capacity` 对 VIDEO 传 `keep_run_id=run_id`（替代 2.9.1 的 `None`），VIDEO payload v3 结构不变；节点接口、payload v3 与前端交互不变；
  - 已知限制：active / recent 保护仅进程内有效；MPS 仅 CPU 模拟分支验证，**未在真实 MPS 硬件验证**；受保护组叠加可能暂时超过容量软上限（仅 warning，TTL 兜底）。
- 单帧资源预检常量（`MAX_FRAME_PIXELS` / `MAX_FRAME_WORKING_SET_BYTES`）的阈值调整必须附 4K 与 8K 实测数据，并在 README / `docs/USAGE.md` 中说明其为解码前预检门槛而非 RSS 上限。

### 2.4 CI

`Tests` 工作流包含三个作业，**三者全部通过才允许发布**：

- `unittest` 作业：同样检出上述固定提交的 ComfyUI 并加入 `PYTHONPATH`，运行全量单测（2.9.2 起 **517 项**，含 5 项真实 ComfyUI 契约测试，共 101 项 `test_video_compare.py` 全部真实执行）+ 前端语法与纯逻辑检查（`node --check web/compare_viewer.js && node --check web/compare_logic.js && node tests/test_compare_logic.js`，2.9.0 起合并为一步）；任何用例被跳过（输出含 `skipped=`）即失败。2.9.1 起该作业的测试步骤以 `set +e` 捕获退出码后再判断，失败时把 `FAIL:` / `ERROR:` / `AssertionError` / `Ran` / `FAILED` 行输出为 `::error::` 工作流注解，出现 `skipped=` 时把跳过行与原因同样输出为注解。
- `comfy-contract` 作业：只运行真实 ComfyUI 契约测试（`TestPhase21RealComfyContract` 3 项 + `TestPhase23RealComfyBackend` 2 项，共 5 项）；要求输出为 `Ran 5 tests` 且不含 `skipped=`，跳过任何一项或选择性收集失效即失败。该作业不改变普通单测的零跳过门禁。
- `ui-smoke` 作业：无头 Chrome 界面冒烟（`scripts/ui_smoke/`，中英文各一遍；2.9.0 起各 145 项检查，fixtures 为 v3 PNG 序列 + 1:1 契约 + 2.8.1 重跑时钟同步 / `preview_start` 归零 / 预取失败不占缓存行为用例 + 2.9.0 `loop=false` 拖到末帧暂停 / 1:1 `ResizeObserver` 重夹取行为用例）。

本地没有 ComfyUI 时，`unittest discover` 中这 5 项真实契约测试会显示为跳过（`skipped=5`，属本地无 ComfyUI 环境的预期；另有 3 项 Windows 无符号链接权限用例固定跳过（2.8.1 起守卫路径用例只跳过链接断言、2.9.2 新增回滚拒绝目录符号链接用例同样只在无权限时跳过链接断言），故本机为 `skipped=8`、带 `PYTHONPATH` 时为 `skipped=3`）；发布前请用 `PYTHONPATH=<ComfyUI 根目录> python -m unittest discover -s tests -p "test_video_compare.py"` 确认它们真实执行，CI 的两个作业会强制覆盖。

## 3. 版本发布步骤

1. **版本号**：更新 `pyproject.toml` 的 `version`、README 徽章与更新日志（未发布段落改为 `### vX.Y.Z（当前版本）` 并移除旧版本的“当前版本”字样）、`docs/USAGE.md` 的适用版本与对应说明（含新节点章节、章节交叉引用与迁移说明；2.9.0 起新增 §7.20 及 §7.20.3 下载命名 / §7.20.4 量化口径小节；2.9.2 起新增 §7.21 与 `docs/design/ComfyUI-AdaptiveTile-2.9.2-评审整改规格.md`）、`docs/RELEASE.md` 的检查项与计数。
2. **检查**：运行 `python scripts/release_check.py`（2.9.0 起含 `node tests/test_compare_logic.js`）；如有真实 ComfyUI 环境，再运行 `python scripts/comfyui_smoke_test.py --url ...`；推送后确认 GitHub Actions `Tests` 的 `unittest`、`comfy-contract`、`ui-smoke` 三个作业全部成功（任一失败或跳过均不得发布）。
3. **同步本机插件目录**（维护者环境）：把改动文件复制到 ComfyUI 的 `custom_nodes/eyeya-adaptive-tile/`，逐文件核对 md5 一致（含 `web/compare_logic.js`）。
4. **提交与标签**：
   ```bash
   git add -A
   git commit -m "feat(...): ... (X.Y.Z)"
   git push origin main
   git tag -a vX.Y.Z -m "vX.Y.Z: ..."
   git push origin vX.Y.Z
   ```
5. **产出文档**（维护者环境）：在工作区根目录导出 `ComfyUI-AdaptiveTile-变更说明-X.Y.Z.md`、`ComfyUI-AdaptiveTile-X.Y.Z-源码审阅.md` 与 `ComfyUI-AdaptiveTile-X.Y.Z-复验报告.md`（2.8.0 起复验报告并入工作区文档）。
6. **记录**：在工作区 `.workbuddy/memory/` 日志中记录版本、提交、标签、测试计数与同步状态。

## 4. 界面冒烟脚本说明

`scripts/ui_smoke/` 不依赖 ComfyUI 实例：

- `harness.html` + `scripts/app.js` + `scripts/api.js`：最小 app/api 模拟，直接加载真实的 `web/compare_viewer.js`（2.9.0 起同时经 `import "./compare_logic.js"` 加载 `web/compare_logic.js`，故 `run.py` 的静态服务新增 `/web/compare_logic.js` 路由）；
- `run.py`：2.8.0 起现场生成 v3 PNG 帧序列 fixtures（含慢帧、缺帧 stale、混合尺寸、RGBA、1024² / 4096² 大尺寸、5 vs 9 帧）与视频（仅测试 VIDEO 序列的 MP4 用 `encode_rgb24_sequence` 生成），启动本地 HTTP 服务（支持 Range 请求以便视频定位），驱动无头 Chrome 执行检查并汇总结果；
- 覆盖（中英文各 145 项）：`AdaptiveTileCompare`（IMAGE）v3 PNG 序列适配器与缓存（慢帧加载态、旧前台取消、迟到结果丢弃、缓存跨代命中、预取不触 DOM、stale 清缓存、2.8.1 重跑保留帧时钟同步 / `preview_start` 变化归零 / 预取失败不占缓存槽、2.9.0 `loop=false` 播放中把时间轴拖到末帧后停在末帧不重播）、序列时钟、播放 / 逐帧 / 时间轴 / 帧号 / 速度 / 循环、A/B 标签与下载命名（单帧 `image-a.png` / 多帧 `image-a_01.png`，下载原始 PNG `fetch`）、三后端错误码文案与单侧失败隔离、1:1 源像素模式（尺寸、zoom 锚点、复位、平移约束、混合尺寸切帧、VIDEO 隐藏按钮、2.9.0 改变 stage 容器尺寸后 `ResizeObserver` 重夹取平移并按新视口重渲染）与 `scaleMode` 持久化；`AdaptiveTileVideoCompare`（VIDEO）配置表 / 独立 DOM widget 与状态键、A/B socket 标签、隐藏 fps 控件、时间轴与时长只跟随主控侧（联动态 A / 独立态 `masterSide`）、独立态只动主控侧、单侧 error payload（角标「预览失败」+ 提示条原因）且另一侧可继续操作。

前端纯逻辑（`sequenceFrameIndex`、`loopWrapTime`、`sequenceEvictionKeys`、`pixelViewMetrics`、`clampPan`）由 `tests/test_compare_logic.js`（25 项 Node 断言，`node tests/test_compare_logic.js`）覆盖，不依赖浏览器。

需要本机有 Chrome / Chromium（自动探测，或 `--chrome` / `CHROME_PATH` 指定）与 `numpy`、`pillow`、`av`。
