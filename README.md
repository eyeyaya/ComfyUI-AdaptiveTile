# ComfyUI-AdaptiveTile

从分块放大工作流中提取出来的自适应分块插件。输入一张图，自动推算分块网格、重叠与块尺寸，按原始几何切出真实切片送模型；模型输出后由统一的 `AdaptiveTileMerge`（同时接收 Batch 与 List 输入）按统一几何与 Region 级羽化重建整图。

> Adaptive image tiling for ComfyUI: automatic grid/overlap calculation, pure tile slicing, unified geometry with scalar scaling, sine-feathered region reconstruction, a single Merge node for both batch and low-VRAM list inputs, tile / single-image color matching, an in-node A/B image compare viewer for batch and tile-list inputs with lossless original-resolution PNG frame-sequence preview (L / LA / RGB / RGBA, 1:1 source-pixel mode, per-side LRU cache), and a dedicated native VIDEO compare viewer with streaming per-side source-fps preview (source resolution, no whole-window budget), diagnostics and original VIDEO pass-through (audio preserved).

> 详细操作说明（Alt+滚轮缩放、左键平移、复位判定、2.4 视频预览与播放器、2.4.2 媒体边界与稳健性修正、2.5 对比查看器界面交互与逐帧定位升级、2.5.1 帧号越界切起点 / 侧别徽标 / 编码进度 / 界面标签 A·B 简化、2.6 原生 VIDEO 对比节点与共享播放器、2.7 VIDEO 预览逐帧流式解码与源分辨率保留、2.8 IMAGE 原始素材 PNG 帧序列与 1:1 源像素模式、2.8.1 评审批次 A 修复（重跑帧同步 / 预取缓存 / 增益补偿 / 生命周期）、2.9.1 测试与 CI 补丁（守卫路径测试注入方式与 CI 失败注解）、2.9.0 批次 B（大图参考匹配切片、PNG 序列容量治理与压缩级别、VIDEO seek 硬化、前端纯逻辑模块与 Node 测试、末帧暂停与舞台尺寸联动、PNG 序列基准合入）、2.3.1 预览生命周期与界面修正、颜色匹配选型、2.3 ColorMatch 统一入口、2.2 对比节点列表支持与 2.2.1 界面优化、2.1 升级、2.0 迁移与 FAQ）见 **[docs/USAGE.md](docs/USAGE.md)**。

[![ComfyUI Registry](https://img.shields.io/badge/Registry-eyeya--adaptive--tile-2f6fed)](https://registry.comfy.org/nodes/eyeya-adaptive-tile)
[![License](https://img.shields.io/badge/License-GPL--3.0-blue)](LICENSE)
[![Version](https://img.shields.io/badge/Version-2.9.1-2f6fed)](https://github.com/eyeyaya/ComfyUI-AdaptiveTile/releases)

## 更新日志

### v2.9.1（当前版本）

2.9.0 的**测试与 CI 补丁**：运行时文件（节点、后端、前端资源与 payload 契约）与 2.9.0 完全相同，不改变任何行为与接口；不改写已发布的 `v2.9.0` 标签（该标签仍指向 `1eb738f`，其 `unittest` 作业因下述测试写法在 Linux 失败）。

- **守卫路径测试修正（`tests/test_media_preview.py`）**：`TestEnforceSequenceCapacity.test_guard_paths_never_raise` 原先把 `os.path.normcase` 全局替换为抛 `RuntimeError("boom")` 的 mock 来注入内部异常；CPython `logging.findCaller()` 的 `_is_internal_frame` 也调用 `os.path.normcase()`，导致异常处理里的 `logger.warning(...)` 再次抛错逸出。改为 patch 模块内部的 `mp._capacity_limit` 注入异常，守卫路径与「内部异常后节流状态不被污染」的真实行为得以验证；创建目录符号链接无权限的环境只跳过该条链接断言而非整例跳过（Windows 本地也会执行后续断言）。本地 `release_check.py` 全 PASS：`478 OK (skipped=2)`、UI 冒烟 zh / en 各 **145 / 145**、Node 逻辑测试 25 项；带 `PYTHONPATH=D:/workspaced/ComfyUI` 的 `test_video_compare.py` 95 项全过。
- **CI 失败可诊断性（`.github/workflows/test.yml`）**：`unittest` 作业改为 `set +e` 后取 `PIPESTATUS`；测试失败时把 `FAIL:` / `ERROR:` / `AssertionError` / `Ran` / `FAILED` 行输出为 `::error::` 工作流注解；出现 `skipped=` 时把跳过行与原因同样输出为注解（跳过门禁不变）；`node --check` 与 Node 逻辑测试仍为独立步骤。
- **CI 结果**：`Tests` run `52896242579`（修复提交 `fe9f40b`，`origin/main`）的三个作业（`Unit and pixel regression tests`、`Real ComfyUI contract tests`、`Compare viewer UI smoke (headless Chrome)`）全部 `success`，单测 478 项无跳过。
- **测试计数**：全量 478 项不变；Windows 本机固定跳过由 3 项降为 2 项（`test_guard_paths_never_raise` 不再整例跳过），带 `PYTHONPATH` 时为 `skipped=2`、不带时为 `skipped=7`。

### v2.9.0

2.8.1 评审后续的批次 B（`tile_color_match.py`、`tile_geometry.py`、`adaptive_tile.py`、`image_color_match.py`、`media_preview.py`、`video_preview.py`、`web/compare_viewer.js`、新增 `web/compare_logic.js`、`scripts/benchmark.py`、测试、UI 冒烟、CI 与文档；**节点接口、payload v3 字段、1:1 交互语义与 VIDEO 链路不变**；不改写 `v2.8.0` / `v2.8.1` 标签）：

- **大图参考匹配不整图缩放（P1-3）**：`tile_color_match.py` 的 `reference` 分支不再把参考图整图放大到输出画布（4K × 4× `auto` 旧路径会分配 16K² FP32 整图），改为按输出 / 源 / 输出画布三档逆映射到参考图矩形后逐块切片、仅尺寸不符时缩放；4096² / 4× 参考准备阶段峰值增量 **3132.01 → 60.01 MiB**（旧路径整图 3.00 GiB）、耗时 0.1528 → 0.0954 s；与 v2.8.1 输出 mean|Δ| ≤ 0.0006/255、p99 ≤ 0.0034/255、块均值差 ≤ 6.08e-6（T1 逐元素一致）。
- **颜色匹配与几何打磨（P1-2 打磨 / P3-12 / P2-8）**：overlap 增益限幅判断前移、仅对限幅块计算均值并按块均值补偿偏置、限幅提示去重、`gain/bias` 中间量提升到 float32；`resolve_output_geometry` / `_grid_boundary_overlaps` / `actual_overlap_stats` 新增 `validate` 关键字复用已校验元数据（Merge 单次 `validate` 4 → 1、边界重叠 2 → 1），删除 `_check_coverage` 不可达断言，大图有限性校验改为 256 行分块（错误文案 / 计数 / 包围盒与旧实现逐字一致）；直方图匹配对平坦区（同值 tie）按组取均值（无 tie 快速路径与旧实现逐位一致；4096² 连续输入耗时比 1.009，全同值图输出 std 0.289 → 0.0）。
- **PNG 序列容量治理与压缩级别（P2-5）**：`media_preview.py` 新增 `enforce_sequence_capacity()`（按 12 位 `run_id` 整组淘汰、`SEQUENCE_MAX_TOTAL_BYTES = 2 GiB`、`SEQUENCE_MAX_RUN_GROUPS = 16`、60 s 独立节流、60 s 新组保护、`keep_run_id` 与最新组软上限保护、只动顶层普通文件且不跟随符号链接、失败仅 warning、环境变量 `ADAPTIVE_TILE_SEQUENCE_MAX_BYTES` / `_MAX_GROUPS` 覆盖），`compare_viewer` 与 `video_compare_viewer` 运行后调用；`compress_level` 四档基准（目录见工作区证据）结论 L1 耗时降 13.7–17.8% 但体积增 58.1–59.4%、L6 体积降约 0%、L9 省 7–8% 体积但耗时约 2.3×，默认维持 `SEQUENCE_PNG_COMPRESS_LEVEL = 4`。
- **VIDEO 解码 `seek` 硬化（P2-10）**：`video_preview.py` 在 PTS `seek` 后调用解码器 `flush_buffers()`；`seek` / `flush_buffers` 抛错时关闭旧容器（`BytesIO` 先 `seek(0)`）重开并从头顺序解码，重算 `start_pts/end_pts`，仅记录一次 warning；回退重开或回退后解码失败报 `decode_failed` + `details.reason = "seek_fallback_failed"`；无起点偏移、合成时间轴与既有帧过滤语义不变。
- **前端纯逻辑模块与 Node 行为测试（B8）**：新增 `web/compare_logic.js`（UMD 单文件，导出 `sequenceFrameIndex`、`loopWrapTime`、`sequenceEvictionKeys`、`pixelViewMetrics`、`clampPan`；`clampPan` 将 `-0` 归一化为 `0`），`web/compare_viewer.js` 的序列帧索引 / 循环回绕 / 1:1 几何与平移夹取 / 缓存淘汰键委托该模块（淘汰键以 `-|index − targetIndex|` 传入，保持既有「距目标最远优先」语义）；新增 `tests/test_compare_logic.js` 25 项 Node 测试；`scripts/release_check.py` 新增前端逻辑测试步骤，CI `unittest` 作业执行两文件 `node --check` 与 Node 逻辑测试，`scripts/ui_smoke/run.py` 增加 `/web/compare_logic.js` 路由。
- **交互修复（B7）**：`finishScrub()` 在 `loop=false` 播放中把时间轴拖到末帧松手后保持暂停在末帧（不再被 `playAll()` 当作重播起点回到第 1 帧）；新增 `ResizeObserver` 观察舞台尺寸，用 rAF 合并后重新 `clampView()` + `renderImages()`（Vue Nodes 侧边栏折叠等纯 CSS 布局变化同步 1:1 平移夹取与元素位置），`dispose()` 断开观察并取消挂起 rAF；`ui_smoke` 新增对应可执行行为用例（中英文各 141 → 145）。
- **PNG 序列基准合入（B9）**：`scripts/benchmark.py` 新增 `--suite {merge,sequence,all}`（默认 `merge` 输出不变）、`--seq-scenarios`（`all` / 预设场景 / 自定义 `WxHxCxF`）、`--seq-compress-levels`、`--seq-repeats`、`--seq-temp-dir`；`sequence` 套件覆盖 9×1024² RGB、9×4096² RGBA、60×2048² RGB、300×1080p RGB，每场景独立子进程统计耗时 / 字节数 / 峰值 RSS / 每帧耗时并支持 JSON，torch 与 ComfyUI 缩放函数改为按需加载（`sequence` 套件不依赖 torch / ComfyUI，缺少 numpy / Pillow 时明确跳过且不影响 `merge`）；实测 0.873 s / 15.09 MiB、18.55 s / 317.34 MiB、23.59 s / 393.88 MiB、58.23 s / 982.18 MiB（与阶段 3 基线一致）。
- **文档与口径（B10）**：`docs/USAGE.md` 新增 §7.20 并写明 P2-9 量化口径（§7.20.4：IMAGE `frame_to_uint8` 为 `clip(x, 0, 1) → floor(x × 255)` 截断、`uint8` 输入亦按 `[0,1]` 约定乘 255 需先 `/255`，VIDEO `_component_to_uint8` 为 `rint(x × 255)` 四舍五入，两者不统一是 2.8.0 冻结口径）、下载命名（§7.20.3：IMAGE 多帧 `image-a_01.png` 保持 2 位、VIDEO 4 位）与 2.9.0 各项要点；`video_preview.py` / `media_preview.py` 中「2.7.0 流式…」统一为「VIDEO 流式…（2.7.0 起）」；`docs/RELEASE.md` 同步 2.9.0 检查项、计数与 Node 逻辑测试步骤。
- **测试与验证**：全量 **478 项**（`tests/test_benchmark.py` 16、`tests/test_compare_viewer.py` 60、`tests/test_media_preview.py` 87、`tests/test_video_compare.py` 95（含 5 项真实 ComfyUI 契约）、`tests/test_color_match.py` 55、`tests/test_image_color_match.py` 19、`tests/test_tile_geometry.py` 53、`tests/test_pixel_regression.py` 40，其余不变）；Node 前端逻辑测试 25 项；`release_check.py` 全 PASS（478 项 OK skipped=3、UI 冒烟中英文各 **145/145**、`node --check` 两文件与逻辑测试）；带 `PYTHONPATH=D:/workspaced/ComfyUI` 的 `test_video_compare.py` 95 项全过；基准数据归档于工作区 `artifacts/2.9.0_bench/`。

### v2.8.1

针对 2.8.0 独立代码评审的批次 A 修复（`web/compare_viewer.js`、`tile_color_match.py`、`image_color_match.py`、`media_preview.py`、`video_preview.py`、`video_compare_viewer.py`、测试、UI 冒烟与文档；**节点接口、payload v3 字段、1:1 交互语义与 VIDEO 链路不变**；不改写 `v2.8.0` 标签）：

- **序列时钟与保留帧同步（P1-1）**：`setPayload()` 在重跑保留当前帧（帧数与起点均未变）时，按「主控侧当前帧 / `timelineFps()`」同步 `clockTime / anchorTime / anchorWall`（在 payload 替换与 `rebuildAdapters()` 之后计算，`fps` 变化时用新帧率），修复重跑后角标 `5/10`、播放条却显示 `1/10` 并在播放 / 步进时跳回开头的问题；`preview_start` 变化（`startChanged` 覆盖 a / b 两侧）强制索引与时钟归零。`ui_smoke` 新增 3 项可执行行为用例（重跑保留第 5 帧 + fps 24→12、`preview_start` 1→101、预取失败不占缓存）。
- **颜色匹配限幅补偿（P1-2）**：`tile_color_match.py` 的 overlap 解在 `gain` 被钳到 `[1/1.6, 1.6]` 时保留原始解，按参与校正块均值补偿偏置 `bias_adj = (gain_raw − gain_clamped) × tile_mu + bias_raw` 再按 `strength` 混合，使块均值与未钳制解一致（此前「高增益 + 负偏置」被钳后会整块变暗甚至截黑），info 增加「增益已限幅并按块均值补偿偏置」提示。
- **前端生命周期竞态（P1-4）**：`onNodeCreated / onConfigure` 的初始化定时器保存为节点句柄（`__atcCreateTimer / __atcConfigureTimer`），`onExecuted` 取消待执行的 `restoreFromProperties` 定时器（避免预览先于配置恢复到达时 payload 被清空），`onRemoved` 置 `__atcRemoved` 并清两个句柄，`onNodeCreated` 复位标志以兼容撤销删除后复用节点对象。
- **预取失败不占缓存槽（P2-6）**：预取 `onerror` 只从 `loader.prefetch` 移除请求，不再写入 `cache` 的 `failed` 占位（避免临时抖动让有效容量从 4 降到 3）；前台加载失败仍按 `stale` 处理。
- **显示提交只动活动布局（P2-7）**：`commitDisplay()` 复用 `applySequenceDisplay()` 判定当前布局，仅更新正在显示的 `<img>`，不再同时改写隐藏容器。
- **NaN / 非法强度拦截（P2-8）**：`image_color_match.py` 复用 `node_utils.validate_unit_interval()` 校验 `strength`（拒绝 NaN / inf / bool / 越界，此前 `min(1.0, nan)` 会静默变成 1.0）；未知 `method` 回退 `mean_std` 契约不变。
- **List 截断只作用于已校正块（P2-11）**：`tile_color_match.py` 记录 `modified_flags`，List 分支的 `aminmax` 与 `clamp(0, 1)` 只覆盖实际校正过的块，跳过块继续复用原视图且不再被裁掉合法值（Batch 分支 `out_tiles` 仍整体分配）。
- **媒体与 VIDEO 边界（P2-10 / P3-14）**：`media_preview.validate_preview_start()` 增加 `MAX_PREVIEW_START = 1000000` 上界；`encode_rgb24_sequence()` 在 `close()` 前先摘除容器句柄，`close()` 抛错时外层清理不再重复关闭；`video_preview.py` 的 `_read_trim_window` 拒绝 `bool`，`_OrientationReader` 增加 `close()` 并在 `metadata()` / `_generate_frames()` 的 `finally` 中释放 FFmpeg 滤镜 / 编码器上下文；「2.7.0 仅支持…」旧版本文案改为「当前仅支持…」。
- **清理节流与覆盖范围（P2-5）**：`cleanup_expired_sequences()` 的节流时间改为按 `temp_dir` 记录，且仅在 `scandir` 成功完成后写入（瞬时 I/O 异常不再让该目录一小时跳过清理）；`_LEGACY_MP4_FILENAME_PATTERN` 重命名为 `_VIDEO_MP4_FILENAME_PATTERN`（保留旧名别名，注释更正为覆盖当前 VIDEO 预览 MP4）；`video_compare_viewer.py` 运行后也调用一次轻量清理（`keep_run_id=None`）。
- **文档 / 测试细节（P3-15）**：单测注释「7 个节点」→ 8 个、`comfyui_smoke_test.py` 标签「2.3 节点接口」→「2.8 节点接口」、MP4 顶层 box 解析、`test_media_preview.py` 统一模块名。
- **测试与验证**：全量 **426 项**（`tests/test_compare_viewer.py` 57、`tests/test_media_preview.py` 75、`tests/test_video_compare.py` 86、`tests/test_color_match.py` 46、`tests/test_image_color_match.py` 13），`release_check.py` 全 PASS（426 项 OK skipped=7、UI 冒烟中英文各 **141/141**）；带 `PYTHONPATH=D:/workspaced/ComfyUI` 的 `test_video_compare.py` 86 项全过；真实 ComfyUI 0.50.0 冒烟 12/12、`stage2_smoke.py` 15/15、`check_comfyui_extra.py` 2/2；真实浏览器 E2E `real_ui_e2e_2_8_0.py` 40/40、VIDEO 4K 回归 `real_ui_e2e_2_7_0.py` 32/32；证据归档于工作区 `artifacts/2.8.1_bench/`。
- **文档**：`docs/USAGE.md` 新增 §7.19；`docs/RELEASE.md` 同步 2.8.1 检查项与计数。

### v2.8.0

图像对比节点 `AdaptiveTileCompare` 的 IMAGE 预览从「缩到长边 2048 后编码 H.264 MP4」改为**原始分辨率无损 PNG 帧序列 + 1:1 源像素模式**（`media_preview.py`、`compare_viewer.py`、`video_compare_viewer.py`、`web/compare_viewer.js`、测试、UI 冒烟与冒烟脚本、`README.md`、`docs/USAGE.md`；VIDEO 节点 `AdaptiveTileVideoCompare` 保持 2.7.1 的逐帧流式 MP4 预览，节点接口 / 透传语义不变；不改写 `v2.7.0` / `v2.7.1` 标签）：

- **IMAGE 预览改为 PNG 帧序列（payload v3）**：每侧按 `preview_start` 取窗口后逐帧以原始分辨率无损写出 `adaptive_compare_<run_id>_<side>_<frame:04d>.png`（1/2/3/4 通道分别为 L / LA / RGB / RGBA，保留 Alpha、不黑底合成、不缩放、不裁切、不补画布）；信封 `{version: 3, run_id, a, b}`，两侧共用同一 `run_id`，每侧 `kind:"image", format:"png_sequence", images:[{filename, subfolder, type, index, width, height}], width, height, frame_count, fps, duration, start, total, truncated, mixed_sizes, run_id, fallback:null`。混合尺寸帧各自保持原尺寸（`mixed_sizes=true`，不再统一到最大画布）；VIDEO 侧字段保持 2.7.1 不变（仅外层 `version` 统一为 3）。删除旧 IMAGE MP4 编码 / 2048 缩放 / 降级 PNG 链路与旧 `build_window_media`。
- **临时文件生命周期**：序列 PNG 仍在 ComfyUI `temp` 目录，按 `run_id` + 帧号命名便于整组清理；`cleanup_expired_sequences()` 清理超过 `SEQUENCE_TTL_SECONDS = 86400`（24 小时）的旧序列文件（每进程最多每 `SEQUENCE_CLEANUP_INTERVAL_SECONDS = 3600` 秒扫描一次，只删顶层普通文件、完整正则匹配、不跟随符号链接，保留本次运行 `keep_run_id`）；单侧写出失败时回滚该组该侧已写 PNG 并返回 `preview_write_failed`。
- **错误语义**：单侧帧通道数非法（0 或 >4）或数据非法 → `preview_frame_invalid`；写出失败 → `preview_write_failed`；其余 → `preview_failed`；A / B 两侧写出与错误隔离，一侧失败不影响另一侧；前端某侧帧加载失败（如 temp 文件被清理 / 404）→ 该侧 `stale` 失效提示并禁用下载，另一侧继续工作。
- **前端序列适配与按需加载**：`normalizeSide` 支持 v3 `png_sequence`（兼容旧版 legacy 图像与 VIDEO）；每侧独立序列加载器——`targetIndex / targetGeneration / nextRequestId`、前台请求最多 1 个（`foreground`）、预取最多 2 个（`prefetch`，播放时预取下两帧、暂停时预取前后各一帧）、当前 payload 缓存最多 4 帧（`SEQUENCE_CACHE_LIMIT = 4`，跨代次复用，淘汰排除当前目标帧与显示帧，被淘汰的显示帧先切换显示再释放）；取消过期前台 / 预取并丢弃迟到结果；预取只入缓存不碰 DOM 与加载态；300 帧序列也不会一次性加载整窗。
- **序列时钟与播放条**：PNG 序列使用基于 `performance.now()` 的独立时钟（`anchorTime + elapsed × speed`，播放速度 `0.25× / 0.5× / 1× / 2× / 4×`、循环开关、逐帧步进、时间轴拖动、帧号输入与键盘快捷键与旧视频播放器一致；帧号取 `floor(t × fps)` 并夹在 `[0, frame_count-1]`）；短侧停在末帧；循环开启时从末帧重播会同步回绕第 1 帧；页面不可见时重新锚定时钟；联动态两侧共享时钟、独立态播放条只控制主控侧。
- **1:1 源像素模式（仅 `AdaptiveTileCompare`）**：工具栏新增「适应 / 1:1」（Fit / 1:1）分段按钮，`scaleMode` 默认 `fit` 并持久化到节点 properties；1:1 模式下元素内联尺寸 = 源尺寸 × `zoom`（两侧同一倍率 `s_A = s_B = zoom`，CSS 像素 / 源像素，与 DPR 无关）、`object-fit: fill`、中心位于所在视口中心 + 共享 `pan`（`translate(-50%, -50%) translate3d(panX, panY, 0)`）；Alt+滚轮缩放范围 `[0.25×, 16×]`（`PIXEL_ZOOM_MIN = 0.25`），锚点换算 `pan' = center × (1 − ratio) + pan × ratio` 保持指针下源坐标不漂移；平移范围按 `extent = max(源尺寸 × zoom)` 与各 pane 最小视口（`range = max(0, (extent − V) / 2)`）约束，任一轴可平移即可拖动；左右 / 上下模式各侧中心对齐各自 pane 视口中心；混合尺寸切帧时保持 `zoom`、`pan` 归零并重算尺寸；切回「适应」恢复 contain 并清除内联宽高。VIDEO 节点仅保留 fit。
- **画布缩放换算**：ComfyUI 前端把节点 DOM 挂在按画布缩放（祖先 `transform: scale(k)`）的容器里，屏幕像素与本地 CSS 像素不一致；新增 `clientScale()`（舞台屏幕宽 / 布局宽），锚点、拖拽平移与平移范围统一换算（无缩放环境 k = 1 行为不变），1:1 模式下图像 1:1 跟随指针、锚点不漂移。
- **下载语义**：IMAGE 侧下载直接 `fetch` 原始 PNG（无 Canvas 重编码 / 无 `toBlob`）：单帧 `image-a.png`，多帧 `image-a_01.png`（按窗口内序号补零两位）；VIDEO 侧保持 `image-a_frame_0001.png`（Canvas 导出）；下载提示与角标统一为「原始分辨率」；失效侧禁用下载。
- **文案与提示**：角标显示原始尺寸与帧数（截断 / `preview_start` 区间 / 混合尺寸 hover 说明）；进度上报 IMAGE 为 `生成 A 侧预览：x/y 帧`（VIDEO 保持 `编码 A 侧：x/y 帧`）；新增序列加载中、帧失效、错误码映射（`preview_frame_invalid` / `preview_write_failed` / `preview_failed`）与中英文文案；删除旧「视频预览不可用 / 已缩小到 2048」等 IMAGE 文案。
- **测试与验证**：全量 **420 项**（`tests/test_compare_viewer.py` 56 项、`tests/test_media_preview.py` 74 项、`tests/test_video_compare.py` 85 项，其中 5 项真实 ComfyUI 契约需 `PYTHONPATH`）；`release_check.py` 全 PASS（`node --check`、420 项单测、UI 冒烟中英文各 **138/138**，覆盖 v3 序列、慢帧 / 缺帧 / 混合尺寸 / RGBA / 大尺寸 / 缓存跨代次命中 / 错误码 / 1:1 尺寸测量与 VIDEO 隐藏 1:1 控件）；带 `PYTHONPATH=D:/workspaced/ComfyUI` 的 `test_video_compare.py` 85 项全过。
- **真实环境与性能（Phase 4）**：ComfyUI 0.50.0 重启同步插件后 `comfyui_smoke_test.py` **12/12**（IMAGE 断言改 v3 PNG 序列）、`stage2_smoke.py` **15/15**、`check_comfyui_extra.py` **2/2**；真实浏览器 E2E（`scripts/real_ui_e2e_2_8_0.py`，无头 Chrome）**40/40**（9 帧 1024² + 9 帧 4096²、RGBA 保留 Alpha、混合尺寸 300×200 / 128×64、失效重跑、300 帧序列拖动 / 连续播放，1:1 切换 / 缩放锚点 / 拖动平移 / 复位，下载 PNG 像素校验）；VIDEO 4K 回归（`scripts/real_ui_e2e_2_7_0.py`）**32/32**；`artifacts/2.8.0_bench/` 实测：9 帧 4096² RGBA 写出 17.1 s / 317.3 MiB（2.7.1 MP4 预览 11.0 s / 0.38 MiB，缩到 2048 有损编码），9 帧 1024² RGB 0.85 s / 15.1 MiB，60 帧 2048² 22.4 s / 393.9 MiB，300 帧 1080p 58.1 s / 982.2 MiB；浏览器 300 帧序列跳帧平均 9.1 ms、缓存驻留 ≤ 4、播放 1.6 s 仅请求 37 张 PNG、JS 堆增长 0.23 MiB。
- **文档**：`docs/USAGE.md` §1.1 / §1.7 / §1.8 / §1.9 / §1.10 / §2.3 与新增 §7.18；`docs/RELEASE.md` 补 2.8.0 检查项；新增 `docs/design/ComfyUI-AdaptiveTile-2.8.0-IMAGE对比原始素材预览规格.md`（正式冻结版 v1.2.2）与阶段 1 交付 / 阶段 2 迁移清单。

### v2.7.1

修复 2.7.0 独立代码评审指出的问题（REV-1–REV-5 必改、REV-6–REV-11 与 REV-13 建议；`video_preview.py`、`media_preview.py`、`.github/workflows/test.yml`、测试与文档；**前端 `web/compare_viewer.js` 无改动**，节点接口 / payload v2 既有字段 / 透传语义不变，`AdaptiveTileCompare` 不变；不改写 `v2.7.0` 标签）：

- **有效窗口与精确换算**：`trim_duration > 0` 时计数与 `iter_frames` 共用同一有效窗口（trim 终点为独占上界），`start_pts` / `end_pts` 改为 `Fraction` 精确 `fraction_ceil` 向上取整（替代 `int()` 截断）；带 trim 的 MKV / 无时长容器不再把窗口外帧计入或产出。
- **计数规则**：删除包计数兼容分支 `_count_packets_compat`，改为三级优先级——① `mov` 家族无 trim 且容器帧数可用 → 精确；② 源时长（`source_duration`）× 声明帧率估算（`total_frames_exact=false`，MKV/WebM 用容器时长，VFR 估算可能偏离，如 30 帧样本估算 49）；③ 帧解码流式计数（raw H.264 等无源时长流；带 trim 时按合成时间轴过滤，`trim=(0,1.0)` → `total=25`、`exact=true`）。奇数 MKV 估算 6 帧（旧包计数 7）。
- **时间轴与 `VideoFrame.time`**：时间轴模式由流起点首个解码帧固定——无 pts 流使用合成时间轴 `k / 帧率`（`pts` / `time` 为 `None`，trim 与 `preview_start` 对 raw 流生效）；PTS 流中途缺失 pts 报 `decode_failed`（`details.reason="missing_pts_mid_stream"`），计数回退路径为 `metadata_failed(stream_count_failed)`。`time = float(pts × time_base) − trim_start` 公式不变，语义明确为「源时间轴时间戳 − trim 起点，不保证未 trim 首帧为 0」，仅作诊断用途。
- **资源生命周期与异常**：编码失败 / 降级 PNG 前显式关闭帧迭代器（清理异常仅 warning，不覆盖原错误）；PNG 半成品清理，清理失败记 warning；生成器跨 `yield` 释放上一帧引用；`ComponentsAdapter` 不再长期持有输入张量、删除未使用字段、`close()` 清空引用；已关闭 `BytesIO` 归 `metadata_failed`（`unsupported_stream_source`）。
- **CI**：`Tests` 新增独立 `comfy-contract` 作业（检出 `Comfy-Org/ComfyUI` 固定提交，`PYTHONPATH` 指向其根目录，只运行 5 项真实 ComfyUI 契约测试，要求 `Ran 5 tests` 且无 `skipped=`）；`unittest` 作业同样检出该 ComfyUI，运行全部 84 项视频测试并保持零跳过；`ui-smoke` 不变；三个作业全部成功方可发布（见 `docs/RELEASE.md` §2.4）。
- **测试与验证**：全量 **417 项**（`tests/test_video_compare.py` 84 项，其中 5 项真实 ComfyUI 契约需 `PYTHONPATH`；`tests/test_media_preview.py` 88 项，含 6 项 2.7.1 生命周期用例）；`release_check.py` 全 PASS（`node --check`、417 项单测、UI 冒烟中英文各 57/57）；真实 ComfyUI 0.50.0 冒烟 12/12、阶段二专项 15/15、`check_comfyui_extra.py` 2/2；真实浏览器 E2E 32/32（双路 4K 121 / 4K 300 / 损坏隔离 / `VideoFromList`）；4K 基准与 2.7.0 持平（4K 121 帧解码 2.04 s / +480.6 MiB、完整编码 7.77 s / +1093.7 MiB；4K 300 帧解码 4.25 s / +480.9 MiB、完整编码 17.76 s / +1094.2 MiB）。
- **文档**：`docs/USAGE.md` §2.2 与 §7.17 同步计数规则、时间语义与错误码（新增 `missing_pts_mid_stream`）；2.7.0 变更说明与阶段 2.4 验收报告加修订注（保留 2.7.0 当时基线）；`scripts/stage2_smoke.py`（WebM 估算计数 6 帧）与 `scripts/bench_2_7_0/check_comfyui_extra.py` 断言对齐。

### v2.7.0

> **2.7.1 修订注**：以下 v2.7.0 条目为 2.7.0 发布基线（计数规则、VFR 估算值、`total_frames_exact` 语义与帧定位已由 2.7.1 修订，见 `docs/USAGE.md` §2.2 / §7.17）。

`AdaptiveTileVideoCompare` 的 VIDEO 预览链路改为**逐帧流式解码 + uint8 持续编码**，取消整窗帧缓存与 768 MiB 整窗预算，保留源有效分辨率（`video_preview.py`、`media_preview.py`、`video_compare_viewer.py`、`tests/`、`docs/`、`scripts/comfyui_smoke_test.py`；**前端 `web/compare_viewer.js` 无改动**，`AdaptiveTileCompare` 与 `AdaptiveTileVideoCompare` 的节点接口 / payload v2 字段 / 透传语义不变）：

- **逐帧流式 + 源分辨率**：每侧只读元数据后按 `min(剩余帧数, 300, floor(30 × 源帧率))` 逐帧解码，单编码器持续写入 H.264 / `yuv420p` / `+faststart` MP4（1 帧仍为 PNG）；不物化整窗帧缓存、不再缩到长边 2048，`downscaled` 恒 `false`、`width/height` 为源有效尺寸（旋转 + 裁剪后）。4K 121 / 300 帧与 1080p 均可完整预览，不再被 768 MiB 整窗预算截短。
- **有效视频 Adapter 层**：`VideoFromFile`（`Load Video`）直接读取有界流，支持 trim / crop / 90° 步进旋转与镜像（按容器方向合成后作用于像素）、ProRes 4444 等 Alpha（整数黑底合成）；`VideoFromComponents`（`Create Video` 默认 `codec="none"`）直接按帧切片 `images`（float32 / float64 / uint8、非连续张量、独立 Alpha 或第四通道），不再整段序列化，960×540×121 实测 1.56 s / 峰值增量 77.6 MiB（探测旧路径 3.69 s / 1488 MiB）；`VideoFromList` 及其他未注册 VIDEO 类型返回 `streaming_unavailable`（提示改用默认 `codec="none"` 或落盘后 `Load Video`），不静默回退整段解码。
- **窗口与单帧资源预检**：窗口不再按整窗预算收紧；解码前按旋转后、裁剪前的单帧像素与估算工作集预检，超限报 `preview_resource_limit` 且不解码。阈值已按 2.4 的 4K / 8K 实测定稿：`MAX_FRAME_PIXELS = 33,177,600`、`MAX_FRAME_WORKING_SET_BYTES = 512 MiB`（4K 含 Alpha 与 7680×4320 通过，超过 8K 的源如 8000×6000 拒绝）；该预检是分辨率门槛而非 RSS 上限（4K 完整编码峰值增量约 1.07–1.09 GiB、8K 约 1.2–1.3 GiB，主要来自 FFmpeg / libx264 内部缓冲）。
- **帧定位与诊断**：从起点按 0 起索引逐帧读取，达到计划帧数或 EOF 即停（`trimmed_tail_frames` 恒 0，不再使用时间终点裁剪）；新增 `total_frames_exact`（仅 `mov` 家族无 trim 且容器帧数可用、`VideoFromComponents`、流式计数正常 EOF 为 `true`）；`decoded_frame_count` 为实际读取并进入合成的帧数（编码降级时不改为 1）；编码降级（`fallback.code` 为 `encoder_missing` / `encode_failed`）与错误 payload 不写 `shortfall_reason`；`truncated` 保留 2.6.0 兼容语义（基于 metadata `total`，VFR 估算多 1 帧时 `true` 不代表仍有未预览帧）。
- **错误与降级边界**：`VideoFromFile` 缺少 `get_stream_source()` / `get_active_trim_window()` / `get_active_crop_rect()` 或其返回值非法时返回 `metadata_failed`（`details.reason` 指明 `unsupported_stream_source` / `missing_trim_api` / `missing_crop_api` / `invalid_trim_window` / `invalid_crop_rect`），不再静默按无 trim / crop 处理；帧源解码异常原样传播为该侧 `decode_failed` 错误、不再被 PNG 降级掩盖；清理异常不覆盖原始错误；2.6.0 的 `trim_unavailable` / `trim_failed` / `frame_position_uncertain` 不再产生。
- **验收数据（16 GB 内存 / 无头 Chrome）**：4K 121 帧解码 2.08 s / +480.4 MiB、完整编码 8.20 s / +1091.9 MiB；4K 300 帧解码 4.69 s / +481.1 MiB、完整编码 19.91 s / +1093.8 MiB（Python 侧 `tracemalloc` 当前分配 23.75 → 23.80 MiB，无按帧数累积）；双路 4K 顺序峰值不累加（+1092.9 MiB）；8K 4 帧解码 +1224.9 MiB、编码 +1313.7 MiB；10-bit 样本正常解码 / 编码无崩溃；真实浏览器双路 4K 121 帧全交互 + 损坏隔离 + `VideoFromList` + 4K 300 帧 + 重跑 3 次堆增长 0.9 MiB，32/32 通过。
- **测试**：全量 **402 项**（`tests/test_video_compare.py` 75 项，其中 5 项真实 ComfyUI 契约需 `PYTHONPATH` 含 ComfyUI 根目录；`tests/test_media_preview.py` 82 项，新增 33 项流式编码用例）；`node --check` 通过；无头 Chrome 界面冒烟中英文各 **57/57**；真实 ComfyUI 0.50.0 冒烟 12/12 与阶段二专项 15/15；真实浏览器端到端 32/32、`check_comfyui_extra.py` 2/2。

### v2.6.0

新增原生 VIDEO 对比查看节点 `AdaptiveTileVideoCompare`（`video_compare_viewer.py`、`video_preview.py`、`media_preview.py`、`web/compare_viewer.js`、`__init__.py`；`AdaptiveTileCompare` 接口与行为不变）：

- **新节点 `AdaptiveTileVideoCompare`**（显示名「视频对比查看 (Video Compare)」）：可选输入 `video_a` / `video_b`（`VIDEO`，每侧单个对象）与 `preview_start`，输出同名 `video_a` / `video_b` 原样透传原始 `VIDEO` 对象（不重新封装、不重编码、不复制，音频完整保留）；`INPUT_IS_LIST = True`、`OUTPUT_IS_LIST = (True, True)`、`OUTPUT_NODE = True`，未连接侧为 `[None]`；节点没有 `fps` 控件，预览按每侧源视频帧率编码。
- **每侧独立预览窗口与诊断**：`preview_start` 按 A / B 各自源视频帧序号定位（越界夹到末帧），只影响预览；只通过 `as_trimmed()` 解码窗口，不整段解码；窗口上限 `min(剩余帧数, 300, floor(30 × 源帧率))` 并按单侧解码内存预算 `768 MiB ÷ (W × H × 3 × 4)` 收紧（1080p 32 帧、720p 72 帧、4K 8 帧，A / B 独立计算）；起点精确帧边界、终点 1/4 帧容差最多多带 1 帧尾部帧并裁掉；少帧不补帧，payload 记录 `source_fps`（有理数 + 兼容浮点 `fps`）及 `expected_frame_count` / `decoded_frame_count` / `trimmed_tail_frames` / `shortfall_frames` / `shortfall_reason` 等诊断字段；VFR 视频按平均帧率近似定位，不承诺帧级精确。
- **Alpha 与单侧失败隔离**：带 Alpha 的视频（如 ProRes 4444）逐帧按黑底预乘合成；元数据失败（`metadata_failed`）、不支持 `as_trimmed()`（`trim_unavailable`）、裁剪调用失败（`trim_failed`）、无法确认首帧位置（`frame_position_uncertain`）、超预算（`preview_resource_limit`）等按侧隔离为 `{kind:"error", code, message}`，另一侧预览与两侧透传不受影响；编码器缺失 / 编码失败降级为窗口首帧 PNG。
- **前端共享化**：`web/compare_viewer.js` 改为节点配置表 `COMPARE_NODE_CONFIGS` + 单一扩展 `AdaptiveTile.CompareViewers`，两个节点共享查看器 / 播放器，但时间语义分离——图像节点继续使用 `fps` 控件与「两侧较长一侧」时间轴；视频节点隐藏 `fps` 控件，时间轴 / 时长 / 最大帧数只跟随主控侧（联动态 A，独立态 `masterSide`），A 播完即结束不让另一侧接管；两侧时长不一致提示「两侧时长不一致，时间轴以主控侧为准」；单侧预览失败在角标显示「预览失败」、提示条显示「A 侧：预览失败：<原因>」，两侧都失败时由空态正文显示；VIDEO 运行失败提示指向 `Load Video`；每节点独立 DOM widget 与状态持久化键（`adaptive_video_compare_state_v1`）；下载文件名保持 `image-a` / `image-b` 前缀。
- 示例新增 `examples/07_video_compare.json`（两个 `Load Video` → `AdaptiveTileVideoCompare`）。
- 测试更新到 **325 项**（新增 `tests/test_video_compare.py` 31 项；`tests/test_compare_viewer.py` 40 项，其中 VIDEO 前端契约 3 项）；前端 `node --check` 通过；无头 Chrome 界面冒烟中英文各 **57/57** 通过（新增 20 项 VIDEO 节点检查，覆盖共享配置、主控侧时间轴、独立态切换、fps 隐藏、错误 payload 隔离等）；真实 ComfyUI 0.50.0 冒烟 12/12 项通过（含 VIDEO 预览 / 透传 / 单侧失败隔离），真实无头 Chrome 打开本机 ComfyUI 加载示例 07 端到端 20/20 项通过（每侧源帧率、主控侧时间轴、独立态切换、状态隔离、损坏视频错误提示与另一侧可操作）。

### v2.5.1

对比查看节点 `AdaptiveTileCompare` 的交互增强与界面标识简化（`web/compare_viewer.js`、`compare_viewer.py`、`media_preview.py`）：

- **帧号越界直接切起点**：点击帧号输入框输入当前预览窗口之外的全局帧号时，播放条上方即时提示「第 N 帧不在当前预览窗口（第 A–B 帧），回车将起点设为 N 并重新运行」；按 Enter 写回 `preview_start` 并调用 `app.queuePrompt(0, 1)` 重新运行工作流，失焦 / Esc 不改变起点、不自动重跑。
- **独立态播放条侧别徽标**：联动关闭且两侧都是视频时，播放条显示可点击的 `A` / `B` 徽标，标明播放条当前控制的一侧；点击在 A / B 间切换主控侧，帧号、时间轴范围、悬停与逐帧步进随之切换，选择保存到节点 properties 的 `masterSide`（默认 A）。
- **编码进度提示**：多帧视频编码时通过节点 `hidden.unique_id` 向 ComfyUI 节点进度区上报 `编码 A 侧：x/y 帧` / `编码 B 侧：x/y 帧`（0.1s 节流，首帧与末帧必发）；不改变编码结果与 payload。
- **界面标识简化为 `A` / `B`**：角标名称、空态与提示条文案、下载按钮提示、图片 `alt` 与节点输入 / 输出 socket 显示名统一由 `image-a` / `image-b` 改为 `A` / `B`；输入 / 输出 API 名（`image_a` / `image_b`）、状态字段与**下载文件名**（`image-a.png`、`image-a_frame_0001.png` 等）保持不变。
- 测试更新到 **291 项**（`tests/test_compare_viewer.py` 37 项、`tests/test_media_preview.py` 49 项）；前端 `node --check` 通过；无头 Chrome 实测交互 39/39 通过（帧号越界提示 / 失焦不生效 / Enter 切起点并重跑、独立态 A↔B 主控切换与帧偏移保持、重新联动与恢复），界面标签中英文各 14/14 通过（socket 标签、空态、角标、下载按钮与提示均显示 `A` / `B`，下载文件名保持 `image-a` / `image-b`）。

### v2.5.0

对比查看节点 `AdaptiveTileCompare` 的界面交互与逐帧定位升级（`compare_viewer.py`、`media_preview.py`、`web/compare_viewer.js`；分块几何、拼图与颜色匹配算法不变）。

- **预览起点参数 `preview_start`**：`INT`（默认 1，范围 1–1000000），从该帧起截取预览窗口，只影响预览、不改变透传输出；原生参数行隐藏，由工具栏紧凑「起点」输入框编辑（仅在预览被截断或起点非 1 时显示）。payload v2 每侧新增 `start` 字段，角标 / 提示条按全局帧号标注预览区间（如 `第 301–600 帧（共 720 帧）`）。示例 `04` / `06` 已补控件默认值 1。
- **全局帧号**：播放条帧号、角标翻页器、时间轴悬停提示、帧号输入跳转与下载文件名统一使用全局帧号（`start + 本地索引 + 1`）；点击帧号可直接输入全局帧号跳转，超出当前预览区间时夹到区间边界。
- **修复「下一帧帧号变了画面没变」**：逐帧 / 时间轴 / 角标 / 同步校正统一改用帧中点定位 `(帧号 + 0.5) / fps`，避免 Chromium 对精确帧边界 seek 吸附到上一帧；`seeked` 后刷新播放条状态。
- **联动开关恢复为纯图标并覆盖视频侧**：两侧都至少 2 帧（视频或 v1 PNG 序列）时显示 `24×24` 链条图标开关；角标恢复 `‹ k/N ›` 翻页器（视频侧显示全局帧号），联动时同步切换、独立时各侧单独定位且播放不做强制同步，重新联动时按主帧对齐两侧。
- **独立态控件归属统一**：联动关闭时，播放条（上一帧 / 下一帧、时间轴、帧号输入、`←/→`、`Home/End`）只作用于播放条显示的主时钟侧（`image-a` 优先），不再把两侧重新对齐；角标翻页器各自操作本侧。播放条帧号、时间轴范围、悬停与置灰条件在独立态按主侧自己的帧数计算；独立态播放时两侧从各自当前位置同时播放、保持偏移，已到末帧的一侧再按播放从 0 重播；联动开关与时间轴提示文案同步更新。
- **播放条精简**：移除时间码与轨道刻度线（及窄宽度容器查询），帧号放大到 `12px`、最小宽度 `7.5ch`；保留按帧吸附、悬停全局帧号提示与帧号输入跳转。
- **输出端保持列表容器**：`OUTPUT_IS_LIST = (True, True)` 为静态声明，不随单图输入动态切换；单图输入仍以 `[batch]` 透传同一张量对象，下游普通节点只执行 1 次。
- 测试更新到 **285 项**（`tests/test_compare_viewer.py` 33 项、`tests/test_media_preview.py` 47 项）；前端 `node --check` 通过；无头 Chrome 实测 28/28 通过（真实 6 帧 MP4 解码校验画面帧：联动态同步、独立态播放条 / 时间轴 / 帧号 / 键盘只动 A、B 角标只动 B、重新联动对齐、独立播放保持偏移）。

### v2.4.2 及更早版本

见 [docs/CHANGELOG.md](docs/CHANGELOG.md)（保留 v2.4.2 – v1.0.0 完整更新日志）。

## 安装

已发布到 ComfyUI Registry，节点 ID：`eyeya-adaptive-tile`。

**方式一：ComfyUI-Manager**
打开 ComfyUI-Manager → Custom Nodes Manager，搜索 `eyeya-adaptive-tile` 或 `Adaptive Tile`，点击安装后重启 ComfyUI；也可在 Manager 中通过节点包 ID 安装。

**方式二：comfy-cli**

```bash
comfy node install eyeya-adaptive-tile
```

**方式三：手动安装**

请把目录命名为 Registry 节点 ID `eyeya-adaptive-tile`（与 ComfyUI-Manager 的安装目录一致），避免两种安装方式并存时在 `custom_nodes/` 下出现两个不同名称的同名节点目录：

```bash
cd ComfyUI/custom_nodes
git clone https://github.com/eyeyaya/ComfyUI-AdaptiveTile eyeya-adaptive-tile
```

也可以下载仓库压缩包，解压后把文件夹重命名为 `eyeya-adaptive-tile`，再放进 `ComfyUI/custom_nodes/`。

> 请勿同时使用 Manager 安装和手动 clone：Manager 安装目录是 `eyeya-adaptive-tile`，直接 `git clone` 的默认目录名是仓库名 `ComfyUI-AdaptiveTile`，混装会让 ComfyUI 同时加载两份同名节点。切换安装方式前请先移除旧目录。

重启 ComfyUI。无需额外安装依赖（使用 ComfyUI 自带的 torch / numpy / Pillow 与 `common_upscale`）。

**关于 ComfyUI-Manager 识别**：本插件已发布到 ComfyUI Registry（`https://registry.comfy.org/nodes/eyeya-adaptive-tile`），Manager 可直接搜索安装并支持工作流缺失节点自动补装。仓库已配置 `PublisherId`、`Repository` 与 GitHub Actions 自动发布流程：更新代码后把 `pyproject.toml` 的 `version` 升级再推送，即会自动发布新版本。

节点位于 `Adaptive Tile` 分类下，共 8 个：

| 节点 | 显示名 | 作用 |
|---|---|---|
| `AdaptiveTileParams` | 自适应分块参数 | 只算几何参数（网格、块尺寸、重叠、坐标摘要），不接触图像 |
| `AdaptiveTileSplit` | 自适应分块切图 | batch 纯切片，块一次性输出（不缩放、不对齐） |
| `AdaptiveTileSplitList` | 自适应分块切图-逐块省显存 | list 纯切片（原图切片视图），下游逐块推理 |
| `AdaptiveTileMerge` | 自适应分块拼图 | 统一入口（`INPUT_IS_LIST`），同时按 `tile_info` 重建 batch / list 链路结果 |
| `AdaptiveTileColorMatch` | 分块颜色匹配 | 统一入口（`INPUT_IS_LIST`），拼图前逐块校正色差（参考图对齐 / 重叠区自洽），同时接收 batch 与逐块 list |
| `AdaptiveTileImageColorMatch` | 图像颜色匹配 | 单张 / 批量整图向参考图调色（不经过分块），支持均值/标准差与直方图匹配 |
| `AdaptiveTileCompare` | 图像对比查看 | 在节点内对比 A / B 两侧图像（支持单图、批次与逐块列表），支持下载当前帧，并原样透传输出 |
| `AdaptiveTileVideoCompare` | 视频对比查看 | 在节点内对比 A / B 两侧原生 `VIDEO`（每侧使用源视频帧率），支持下载当前帧，并原样透传两侧 `VIDEO`（含音频） |

## 快速上手（Batch 链路，5 步）

1. 添加 `Load Image` 和 `AdaptiveTileSplit`，把 `Load Image` 的 `IMAGE` 接到 `AdaptiveTileSplit` 的 `image`。
2. `AdaptiveTileSplit` 的 3 个输出按顺序是 `tiles / tile_info / info`：
   - `tiles` → 模型链（VAE Encode / 采样器 / 放大模型等）；若模型要求固定输入尺寸或块边长对齐，在 `tiles` 后接外部适配器（Resize / Pad 等）
   - `tile_info` 先留着，第 4 步接给拼图节点（`TILE_INFO` 是专用类型，不会误连到 IMAGE）
   - `info` 可接 `Preview Any`（或任意文本显示节点）查看参数摘要
3. 接模型链，例如 `VAE Encode → KSampler（或带 ControlNet 的采样链）→ VAE Decode`。
4. 添加 `AdaptiveTileMerge`：
   - `tiles` ← 模型链输出（若模型改变了块分辨率，按需选择 `output_scale` 与 `resample_method`）
   - `tile_info` ← 第 1 步那个 `AdaptiveTileSplit` 的 `tile_info`
   - `blend_mode`、`feather_strength` 保持默认（`sine` / `1.0`）；`output_scale` 默认 `split`（输出原图分辨率）；`resample_method` 默认 `lanczos`
5. `AdaptiveTileMerge` 的 `image` → `Save Image` / `Preview Image`。

> **2.0 注意**：Split 不再做对齐 / 缩放。如果下游 VAE 或模型要求块边长为 8 的倍数、固定分辨率（如 Qwen / 放大模型），请在 Split 与模型之间插入外部适配器；并确保模型输出恢复到与原始块几何对应的尺寸再接入 Merge（详见下文「配合放大模型」）。

**原图细节/颜色融合**：2.0 起不再输出 `scaled_image`。直接把 `Load Image` 的 `IMAGE`（或 Split 输入端分支的原图）接到 `ImageBlend` 或 `ColorMatch` 的 `reference` 即可。`output_scale=split` 时拼图结果与原图同尺寸，可直接混合；`auto` 模式下 `ColorMatch` 会按统一几何把参考图缩放到映射后的画布尺寸后裁切。

**低显存链路**只换切图节点：`AdaptiveTileSplit` → `AdaptiveTileSplitList`；拼图继续用同一个 `AdaptiveTileMerge`（同时接收 Batch 与 List 输入），参数完全相同。List 模式降低的是**推理阶段**的峰值显存，拼图阶段仍需整图画布，详见下文 List 节点说明。

## 分块颜色匹配（AdaptiveTileColorMatch）

分块采样 + 拼图时每块由模型独立处理，块与块之间可能出现轻微的亮度 / 偏色 / 对比度差异，即使有 sine 羽化也会在接缝处留下色带。`AdaptiveTileColorMatch` 放在**采样之后、拼图之前**，对每块做逐通道仿射校正（`y = gain·x + bias`），把色差消除在拼合之前（拼完后再调只能改整体色调，救不回接缝）。

> 选型建议、参数调法、保护机制与 `info` 提示解读见 [docs/USAGE.md §3](docs/USAGE.md#3-分块颜色匹配adaptivetilecolormatch)。

**接入位置**

```text
AdaptiveTileSplit ─ tiles ─→ 模型链 ─→ AdaptiveTileColorMatch ─ tiles ─→ AdaptiveTileMerge
        ├─ tile_info ──────────────────────────→ tile_info ────────────────↗
        └─（原图分支）Load Image ──────→ reference（可选，img2img 时推荐接上）
```

List 链路同理：`AdaptiveTileSplitList → 模型链 → AdaptiveTileColorMatch → AdaptiveTileMerge`——同一个 `AdaptiveTileColorMatch` 直接接收逐块 list，按块视图处理并输出逐块 list，统一 Merge 拼接。

**输入 / 输出**

- 输入：`tiles`（来自模型链的 IMAGE，Batch 上游为 `[batch_tensor]`、List 上游为 `[tile1, tile2, ...]`）、`tile_info`（来自同一次 split）、`reference`（可选 IMAGE，可直接接 `Load Image` 原图；Split 2.0 不再输出 `scaled_image`）。节点声明 `INPUT_IS_LIST = True`、`OUTPUT_IS_LIST = (True, False)`：Batch 输入按整批计算并返回 `[整批张量]`（下游普通节点仍只执行 1 次），List 输入按块视图计算并返回逐块 list（不 `cat` 整批）；直接 Python 调用裸张量进 → 张量出、list 进 → list 出。`reference` 在列表链路只接受单张 / 单批参考图（普通 IMAGE 输出或只含 1 个元素的列表），接多元素 List 会报错并提示接法。
- 参数：`method`（`auto` / `reference` / `overlap`，默认 `auto`）、`strength`（0–1，默认 1.0，0 即关闭）、`output_scale`（`split` / `auto`，默认 `split`）、`resample_method`（`nearest-exact` / `bilinear` / `area` / `bicubic` / `lanczos`，默认 `lanczos`）。
- 输出：`tiles`（与输入同结构、同数量的块）与 `info`（方法、增益 / 偏置范围、是否跳过等摘要）。
- 颜色匹配的输出块尺寸**恒等于输入块尺寸**，不缩放归位；几何解析与 Merge 共用 `tile_geometry.resolve_output_geometry()`，保证两者对倍率、画布、坐标、Region 的理解完全一致。

**两种校正方式**

| 方法 | 原理 | 适用场景 |
|---|---|---|
| `reference` 参考图对齐 | 按 `tile_info` 的 `coords`（`auto` 下为映射后的坐标）在参考图上裁出对应 Region（自动缩放到目标尺寸），逐通道做均值 / 标准差匹配（Reinhard 式仿射） | 有原图 / 低降噪 img2img 放大时最稳，不受邻块影响、无累积误差 |
| `overlap` 重叠区自洽 | 用已知 `coords` / `overlap` 找相邻块重叠区，约束「校正后重叠区均值与标准差一致」，再以「整体均值 / 对比度不漂移」定标，全局最小二乘一次解出每块的 gain / bias | 没有参考图（纯 txt2img 或只有采样结果）时使用；与块顺序无关，3×3 及以上网格稳定 |

- `auto`：接入 `reference` 时用参考图对齐，否则用重叠区自洽。`method=reference` 但未接参考图时会自动回退到 `overlap` 并在 `info` 说明。
- 保护范围：增益限制在 `1/1.6–1.6`；纯色块只调偏置不加增益；`overlap` 单块或无有效重叠时原样输出并在 `info` 说明；校正后数值截断到 `[0,1]`（发生截断时 `info` 会提示）。
- `strength` 线性混合：`0` 原样输出，`0.5` 取一半校正量，可通过 `info` 里的增益 / 偏置范围判断是否需要调低。
- 参考图 batch 为 1 时自动广播到所有 batch；batch 不一致（既不是 1 也不等于分块 batch）时按序号循环取参考帧并在 `info` 说明。
- `output_scale`：与 Merge 的统一几何一致。`split`（默认）按原图分辨率裁切参考图；`auto` 根据输入块尺寸与原始块尺寸求统一标量倍率，把参考图缩放到映射后的画布尺寸并按映射后的 Region 裁切，保留放大模型的块尺寸。
- `resample_method`：参考图缩放与 Region target 尺寸适配（target 尺寸与输入块尺寸不一致时）使用的插值方法，默认 `lanczos`。

## 图像颜色匹配（AdaptiveTileImageColorMatch）

适用于**普通单图 / 单帧链路**（不经过 Split / Merge、没有 `tile_info`）的整体调色：输入一张源图和一张参考图，把源图的整体色调、亮度与对比度向参考图对齐。分块链路的块间色差校正请继续用上面的 `AdaptiveTileColorMatch`。

> 两种方法（`mean_std` / `histogram`）的效果差异、耗时与选型建议见 [docs/USAGE.md §4](docs/USAGE.md#4-图像颜色匹配adaptivetileimagecolormatch)。

**接入位置**

```text
Load Image（源图）────────→ image    ┐
Load Image（参考图）──────→ reference ├─→ AdaptiveTileImageColorMatch ─ image ─→ Save Image
```

**输入 / 输出**

- 输入：`image`（源图，支持 batch）、`reference`（参考图，必填）。
- 参数：`method`（`mean_std` / `histogram`，默认 `mean_std`）、`strength`（0–1，默认 1.0，0 即关闭）。
- 输出：`image`（与源图同形状）与 `info`（方法、参考图尺寸、增益/偏置范围或缩放/回退提示）。
- 不依赖 `tile_info`，输出尺寸、通道数与输入完全一致；可串在任意单图工作流中间，也可 bypass 对比效果。

**两种匹配方式**

| 方法 | 原理 | 适用场景 |
|---|---|---|
| `mean_std` 均值/标准差（默认） | 逐通道匹配均值与标准差（Reinhard 式仿射 `y = gain·x + bias`），增益限幅 `1/1.6–1.6`，纯色图只调偏置 | 整体偏色、偏亮 / 偏暗、对比度漂移；保结构，最稳 |
| `histogram` 直方图匹配 | 逐通道按分位（CDF）把源图像素映射到参考图同分位处的亮度值 | 希望结果色彩分布更贴近参考图（如风格 / 色调迁移）；局部反差可能改变，耗时高于 `mean_std` |

- 参考图尺寸与源图不同会自动缩放到源图尺寸，缩放后在 `info` 提示；参考图单帧自动广播到整个 batch，多帧按序号匹配，数量不一致时循环取帧并提示。
- 参考图与源图通道数不一致时只匹配公共通道，多余通道（如 RGBA 的 alpha）保持原值。
- `strength` 线性混合：`0` 原样输出，`0.5` 取一半校正量；结果超出 `[0,1]` 时截断并在 `info` 提示。

## 图像对比查看（AdaptiveTileCompare）

`AdaptiveTileCompare` 是插件附带的查看器节点：把补边前后的图、采样前后的图或任意两张图放进同一个节点里对比；**2.8.0 起**多帧输入（批次 / 逐块列表 / 多帧文件）预览为**原始分辨率无损 PNG 帧序列**（按需加载 + 每侧 4 帧缓存，带序列播放器），单帧为静态 PNG，另提供 **1:1 源像素模式**查看真实像素；两侧都可下载当前预览帧的原图 PNG。

> 缩放（Alt+滚轮）、左键平移、复位按钮点亮条件、播放器控制、错误状态与状态恢复等完整说明见 [docs/USAGE.md §1](docs/USAGE.md#1-图像对比查看adaptivetilecompare交互说明)。

**输入 / 输出**

- 输入（图像侧可选的类型只接受 `IMAGE`）：API 名为 `image_a`、`image_b`，节点 socket 上显示为 **`A`** / **`B`**（2.5.1 起由 `image-a` / `image-b` 简化，API 名不变）。两侧都支持**单图、批次（`[B,H,W,C]`）与 List 链路的逐块列表**，列表项可以尺寸不同或自带多帧；两侧长度不必相同。预览时展平为帧序列（列表按输入顺序展平，混合尺寸帧各自保留原尺寸）：每帧以原始分辨率无损写成一张 PNG（1/2/3/4 通道分别为 L / LA / RGB / RGBA），从 `preview_start` 指定帧起最多预览 `min(剩余帧数, 300, floor(30 × fps))` 帧；单帧侧只显示该帧。
- 参数：`fps`（`INT`，默认 24，范围 1–60）——多帧序列（IMAGE 序列时钟 / VIDEO 预览）的播放帧率与时间轴换算，只影响预览播放时间与窗口上限（`floor(30 × fps)`），不改变透传输出与原始帧率语义。节点中该参数的原生行已隐藏，改由工具栏右侧的紧凑 `fps` 输入框编辑（仅存在多帧序列 / 可播放视频时显示，单张预览时自动隐藏）；值仍随工作流保存并进入 API prompt，修改后需重新运行工作流生效。
- 参数：`preview_start`（`INT`，默认 1，范围 1–1000000）——预览起始帧（从 1 开始），多帧序列从该帧起截取预览窗口，**只影响预览，不改变透传输出**，修改后需重新运行工作流生效。起点超出总帧数时夹到最后一帧；窗口只剩 1 帧（如起点在末帧）时按单帧显示。帧号、角标与提示条按全局序号显示（如 `301/720`、`第 301–600 帧（共 720 帧）`）。该参数的原生行同样隐藏，**仅在预览被截断（序列超过 300 帧 / 时长上限）或起点非 1 时**工具栏才出现紧凑的「起点」输入框，短序列保持工具栏干净。它和帧号跳转互补：帧号跳转只能在当前预览窗口内定位，序列超过 300 帧时需要用「起点」切换窗口。
- 输出：API 名为 `image_a`、`image_b`，socket 显示名同样统一为 **`A`** / **`B`**；内容就是两个输入的原始张量，**不做缩放、裁剪或复制**，可以继续接 `Merge`、`Save Image`、`ImageBlend` 等下游节点。预览写出失败或降级都不影响透传输出。
  - 节点声明 `INPUT_IS_LIST = True` 与 `OUTPUT_IS_LIST = (True, True)`：Batch 上游以 `[batch_tensor]` 进入，透传后下游普通节点仍只执行 1 次；List 上游以 `[tile1, tile2, ...]` 进入，透传后仍以列表交给下游按块执行（不 `cat`、不 `clone`）。
  - 输出端始终是列表容器（UI 显示列表图标），单图输入也会以 `[batch]` 透传（元素仍是同一张量对象，下游普通节点只会执行 1 次）。`OUTPUT_IS_LIST` 是 ComfyUI 节点类的静态声明，无法按单次输入在「单图 / 列表」之间动态切换；保持列表输出是同时兼容 Batch 与 List 链路的前提。
  - 只接一侧时，未连接一侧没有预览；按列表输出约定，该侧输出容器为 `[None]`，请不要把该侧接到下游节点。两侧都未连接时返回 `([None], [None])`；空列表原样透传。
- 节点同时是 `OUTPUT_NODE`：即使两个输出都不接线，运行工作流也会执行并刷新节点内预览（与原生 `Save Image` 同时带输出槽的行为一致）。

**预览生成规则（2.8.0 起：IMAGE 原始分辨率 PNG 帧序列）**

| 项目 | 规则 |
|---|---|
| 帧文件 | 每侧逐帧写出 `adaptive_compare_<run_id>_<side>_<frame:04d>.png`（`frame` 为窗口内 1 起序号）到 ComfyUI `temp` 目录；两侧共用同一 12 位小写十六进制 `run_id` |
| 分辨率与通道 | 原始分辨率无损 PNG，不缩放、不采样、不裁剪、不补画布；1/2/3/4 通道分别存为 `L` / `LA` / `RGB` / `RGBA`（保留 Alpha，不做黑底合成）；0 通道或 >4 通道报 `preview_frame_invalid` |
| 像素口径 | NaN → 0、+inf → 1、−inf → 0，clip 到 `[0,1]` 后 ×255 取 uint8 |
| 混合尺寸 | 帧尺寸不一致时每帧各自保持原尺寸并记录 `mixed_sizes=true`（不再统一到最大画布）；角标按当前帧尺寸刷新，悬停提示「帧尺寸不一致」 |
| 窗口与截断 | 从 `preview_start` 起取 `min(剩余帧数, 300, floor(30 × fps))` 帧；`truncated=true` 表示起点非 0 或未覆盖到末尾 |
| payload v3 | UI 消息 `ui.adaptive_compare` 为信封 `{version: 3, run_id, a, b}`；每侧 `kind:"image", format:"png_sequence", images:[{filename, subfolder:"", type:"temp", index, width, height}], filename(首帧), width, height, frame_count, fps, duration, start, total, truncated, mixed_sizes, run_id, fallback:null`；VIDEO 侧字段保持 2.7.1（仅外层 `version` 统一为 3） |
| 错误与隔离 | 单侧帧错误 → `{kind:"error", code:"preview_frame_invalid", message, start, total, frame_count:0, truncated:true, run_id}`；写出失败 → `preview_write_failed`（回滚该组该侧已写 PNG）；其余 → `preview_failed`；两侧独立，一侧失败不影响另一侧 |
| 临时文件清理 | 超过 `SEQUENCE_TTL_SECONDS = 86400`（24 小时）的旧序列 PNG / 旧 MP4 按组清理，每进程最多每 `SEQUENCE_CLEANUP_INTERVAL_SECONDS = 3600` 秒扫描一次（仅顶层普通文件、完整正则匹配、不跟随符号链接、保留本次 `run_id`） |
| 前端缓存 | 每侧独立加载器：前台请求 ≤ 1、预取 ≤ 2（播放时预取后两帧，暂停时前后各一帧）、当前 payload 缓存 ≤ 4 帧（`SEQUENCE_CACHE_LIMIT = 4`，跨代次复用，淘汰排除当前目标帧与显示帧）；300 帧序列只按需加载 |
| 不存在的能力 | 不再把 IMAGE 缩到长边 2048、不再为 IMAGE 编码 MP4、没有编码降级 PNG；VIDEO 的流式 MP4 与黑底 Alpha 合成保持不变（见下文 VIDEO 规则表） |

**界面与交互**

| 功能 | 说明 |
|---|---|
| 对比模式 | **滑动**（rgthree 风格：移动鼠标即跟随分割，细白差值混合线）、**左右**（固定双拼）、**上下**（固定双拼）三段式分段控件；**复位**是分段控件右侧独立的 24×24 图标按钮（`↺`），与模式按钮等高，只有存在缩放 / 平移或滑动分割线偏离中点时才点亮，点击恢复当前模式初始状态 |
| 显示倍率（2.8.0） | 工具栏「适应 / 1:1」（Fit / 1:1）分段按钮（仅 `AdaptiveTileCompare` 显示，VIDEO 节点隐藏）：`适应` 为 `object-fit: contain` 适配视口（缩放 1×–16×）；`1:1` 为源像素模式——元素尺寸 = 源尺寸 × `zoom`（两侧同一倍率 `s_A = s_B = zoom`，1 CSS px / 源像素，与设备 DPR 无关）、`object-fit: fill`、中心位于所在视口中心 + 共享平移量，Alt+滚轮范围 `0.25×–16×`，缩放锚点保持指针下源坐标不漂移，平移范围按 `extent = max(源尺寸 × zoom)` 与各 pane 最小视口约束（任一轴超出即可拖动）；混合尺寸切帧保持 `zoom`、平移归零并刷新尺寸；`scaleMode` 保存在节点 properties |
| 图像标识 | 角标显示 `A` / `B`、尺寸与帧数：图像为 `1238 × 1664`，多帧 PNG 序列为 `1024 × 1024 · 9 帧`（截断时 `300 帧（共 860）`；`preview_start` 非 1 时显示 `第 301–600 帧（共 860 帧）`，混合尺寸悬停提示「帧尺寸不一致」）；尚未运行但已接线时显示 `已连接` |
| 帧率控件 | 工具栏右侧紧凑 `fps` 输入框（1–60，默认 24；回车或失焦生效，非法值自动还原），仅存在多帧序列 / 可播放视频时显示，影响序列播放速度与窗口上限；原生 `fps` 参数行隐藏 |
| 起点控件 | 工具栏紧凑「起点」输入框（对应 `preview_start`，1–1000000，1 起），仅在预览被截断（超出 300 帧 / 时长上限）或起点非 1 时显示，短序列隐藏；原生 `preview_start` 参数行隐藏；修改后需重新运行工作流；在帧号输入框输入窗口外帧号后按 Enter 也会自动切换到该起点并重新运行 |
| 写出进度 | IMAGE 序列写出时在 ComfyUI 节点进度区显示 `生成 A 侧预览：x/y 帧` / `生成 B 侧预览：x/y 帧`（VIDEO 保持 `编码 A 侧：x/y 帧`，0.1s 节流，首帧 / 末帧必发）；不影响写出结果与透传输出 |
| 联动与翻页 | 两侧都至少有 2 帧（PNG 序列或 VIDEO 预览）时，工具栏显示纯图标联动开关（默认开启，高亮表示联动）。**联动开启**：播放条与两侧角标翻页都按共享帧号同步切换两侧。**联动关闭（独立态）**：播放条（上一帧 / 下一帧、时间轴、帧号输入、`←/→`、`Home/End`）只控制播放条显示的当前主控侧（默认 A），不改变另一侧当前帧，帧号与时间轴范围按主控侧自己的帧数计算；角标 `‹ k/N ›` 翻页器各自操作本侧；播放时两侧按各自时钟从各自位置同时推进、不做强制同步，已到末帧的一侧再按播放从 0 重播；重新联动时以当前主帧对齐两侧 |
| 界面配色 | 工具栏、预览区与播放条背景透明，直接透出节点底色，设置节点颜色后与光海节点一样自然融合；按钮使用中性半透明高光，不使用蓝色主色 |
| 画布滚轮 | 鼠标悬停在节点上时普通滚轮转发给画布，正常缩放 / 平移画布 |
| 图像缩放 / 平移 | **Alt + 滚轮**以指针为锚点只缩放图像显示窗口（适应 1×–16×，1:1 模式 0.25×–16×），画布不缩放；可平移时（适应模式放大后 / 1:1 模式图像任一轴超出视口）**按住左键拖动**同步平移两侧图像（图像、PNG 序列与视频均适用），图像按画布缩放换算后 1:1 跟随指针，不移动画布；滑动、左右、上下模式均支持 |
| 播放控制条 | 至少一侧为多帧（PNG 序列或 VIDEO 预览）时显示在预览区下方：播放 / 暂停、上一帧 / 下一帧（按整帧步进，VIDEO 内部定位到帧中点 `(frame + 0.5) / fps`，PNG 序列按序列时钟整数帧推进）、按帧吸附的时间轴（不显示时间码与刻度线，悬停显示目标帧号）、独立态 `A` / `B` 主控侧徽标（仅两侧都是 VIDEO 时显示，点击切换）、可点击的帧序号（全局帧号 / 总帧数，如 `13/24` 或 `301/720`；点击后变输入框，支持 `20`、`301` 或 `13/24`，回车 / 失焦在窗口内跳转、Esc 取消；输入窗口外的全局帧号时播放条上方即时提示，按 Enter 写回 `preview_start` 并重新运行工作流，失焦不生效）、速度 `0.25× / 0.5× / 1× / 2× / 4×`、循环开关（默认开启）；不自动播放，两侧默认静音；**左键单击预览区（有多帧时可播放时）可切换播放 / 暂停**（位移超过 4px 的拖动不会误触）；帧号标签使用等宽数字并固定最小宽度 `7.5ch`，不会随位数变化跳动 |
| 播放同步 | IMAGE PNG 序列：两侧共用序列时钟（联动态），按 `performance.now()` 推进 `anchorTime + elapsed × speed`、帧号取 `floor(t × fps)` 并夹在 `[0, frame_count-1]`，短侧停在末帧、循环开启时回绕；独立态两侧各按自己的时钟从当前位置播放；页面不可见时重新锚定，避免切回后跳帧。VIDEO 保持 2.7.x 的 A 主时钟 + 每 150ms 偏差校正（超过 `0.5 / fps` 才 seek），缩短侧停在末帧、时长不一致提示「时长不一致」，时间轴取较长 / 主控侧 |
| 当前帧下载 | 两个独立按钮（提示与 tooltip 显示为 `A` / `B`）分别下载 A / B 当前预览帧，格式固定为 PNG，**文件名沿用 `image-a` / `image-b` 前缀**：IMAGE 侧直接 `fetch` 原始 PNG 文件（无 Canvas 重编码，保留 Alpha 与原分辨率）——单帧命名 `image-a.png`（全局总帧数大于 1 的单帧侧此前为 `image-a_10.png` 等旧命名，2.8.0 起统一 `image-a_01.png` / 多帧窗口内序号）、多帧命名 `image-a_01.png`（窗口内序号补零两位）；VIDEO 侧从当前播放画面导出 PNG，命名 `image-a_frame_0001.png`（按**全局帧号**补零四位，来自视频预览，并非无损原始帧）；该侧失效（`stale`）时下载按钮禁用 |
| 内容提示条 | 预览区下方以单行小字提示（超出省略，悬停 `title` 看全文）：混合尺寸帧（`含不同尺寸帧` / `帧尺寸不一致`）、窗口截断帧数（`仅预览前 N/M 帧`；起点非 1 时为 `仅预览第 A–B 帧（共 M 帧）`）、两侧时长不一致（VIDEO）、`mediaError`（文件存在但浏览器无法解码 / 播放）、序列帧失效提示；多条同时出现时折叠为「首条 +（另有 N 条，点击展开）」，点击或回车 / 空格展开 / 收起 |
| 自动中英文 | 优先读取 ComfyUI 设置 `Comfy.Locale`，否则回退到浏览器语言；`zh*` 显示中文，其余显示英文，切换语言设置后实时更新 |
| 状态恢复 | 模式、滑动分割线位置、联动开关、独立态主控侧（`masterSide`）与显示倍率（`scaleMode`：`fit` / `pixel`）保存在节点 properties 中，重新打开工作流即可恢复；所有预览媒体（PNG 序列 / MP4）仅在当前会话有效，不随工作流保存 |

**数据与临时文件**

- 预览写入 ComfyUI `temp` 目录（与原生 `Preview Image` 相同位置），不会写入 `output`：IMAGE 侧每帧一张 `adaptive_compare_<run_id>_<side>_<frame>.png`（同一 `run_id` 成组，便于 TTL 清理与单侧回滚）；VIDEO 侧保持每侧一个 `adaptive_compare_<side>_<token>.mp4`（`+faststart`，配合 `/view` 的 HTTP Range 支持时间轴拖动）。
- 媒体规则：IMAGE —— 原始分辨率无损 PNG 帧序列（通道 1/2/3/4 → `L` / `LA` / `RGB` / `RGBA`，保留 Alpha，不黑底合成、不缩放），混合尺寸每帧各自保持原尺寸（`mixed_sizes=true`），不依赖编码器；VIDEO —— 1 帧 PNG、2 帧及以上流式 H.264 / `yuv420p` MP4，带 Alpha 的帧黑底合成，奇数尺寸仅编码侧补 1px 偶边，不缩放（`downscaled=false`，见 VIDEO 规则表）。
- **临时文件生命周期（2.8.0）**：IMAGE 序列 PNG 超过 24 小时（`SEQUENCE_TTL_SECONDS = 86400`）后由 `cleanup_expired_sequences()` 清理（每进程最多每小时扫描一次，只删顶层普通文件且完整匹配 `adaptive_compare_<12hex>_<a|b>_<4+位>.png` 或旧版 MP4 / PNG 命名，不跟随符号链接，保留本次运行的 `run_id`）；导出 / 长序列场景可据此估算磁盘占用（实测见 `artifacts/2.8.0_bench/`：300 帧 1080p RGB 约 982 MiB / 侧、9 帧 4096² RGBA 约 317 MiB / 侧）。
- **错误状态分层**：`stale`（该侧预览失效，如重启后 temp 被清理 / 帧 404）、`runFailed`（上游执行失败且本节点未产出预览）、`mediaError`（仅 VIDEO：文件仍存在但浏览器无法解码或播放）、VIDEO 编码降级（`fallback`）互相独立；任一侧加载失败只丢弃该侧，不遮挡另一侧。IMAGE 侧的写出错误码为 `preview_frame_invalid`（通道数非法 / 帧数据非法）、`preview_write_failed`（PNG 写出失败，已回滚该侧本组 PNG）、`preview_failed`（其他异常）；前端某帧加载失败时该侧清空为 `stale` 并显示「预览已失效，请重新运行工作流。」。
- 不再把预览 payload 写入节点 properties：每次运行使用带随机 `run_id` / token 的临时文件，重新执行且预览变化时停止播放并从起点开始；上游重新执行时预览自动刷新；打开旧工作流会自动清除历史遗留的 `adaptive_compare_payload_v1` 属性。
- 滑动模式下 A 在左半、B 在右半，分割线随鼠标移动；左右 / 上下模式各自完整显示一张图，适应模式按 `object-fit: contain` 不拉伸，1:1 模式按源尺寸 × `zoom` 计算尺寸并各侧居中于所在 pane。缩放与平移对两侧同步生效，滑动模式下分割线始终固定在视口内。
- 键盘：焦点在预览区且处于滑动对比模式时，`←` / `→` 微调分割线 2%，按住 `Shift` 调整 10%，`Home` / `End` 跳到两端；焦点在预览区（非滑动对比模式）或播放条时，`Space` 播放 / 暂停，`←` / `→` 逐帧，`Shift + ←/→` 步进 10 帧，`Home` / `End` 首末帧（滑动模式下播放条聚焦时方向键仍逐帧）；帧号输入框回车确认、Esc 取消；多条提示可聚焦后回车 / 空格展开。

**FAQ（2.8.0 常见疑问）**

- **为什么 4K 图像对比不再显示「缩小到 2048」？** 2.8.0 起 IMAGE 预览就是原始分辨率 PNG 帧序列，不再缩到 2048、也不再编码 MP4；角标与下载都是原始尺寸。长边 2048 的缩小规则只保留在 VIDEO 预览早期版本中，2.7.0 起 VIDEO 也不再缩小。
- **透明背景会变黑吗？** 不会。IMAGE 侧 4 通道存为 `RGBA`、2 通道存为 `LA`，浏览器、下载与 `1:1` 模式都保留 Alpha；只有 VIDEO 侧（H.264 预览）仍按黑底预乘合成。
- **还能看到「视频预览」吗？** IMAGE 侧不再有视频预览（没有 MP4、没有编码降级 PNG），只有 PNG 帧序列 + 序列播放器；VIDEO 对比节点 `AdaptiveTileVideoCompare` 仍是流式 MP4 预览。
- **下载的是原始帧吗？** IMAGE 侧是：下载直接取后端写出的无损 PNG（当前帧原图，单帧 `image-a.png`，多帧 `image-a_01.png` 等）；VIDEO 侧的 `image-a_frame_0001.png` 仍是播放画面截图。
- **300 帧序列会不会一次加载 300 张图？** 不会。每侧只保留 ≤ 4 帧缓存（当前帧 + 预取前后 / 后两帧 + 最近访问），预取 ≤ 2，其余帧按需 `fetch`；拖动时间轴或连续播放时旧请求失效、迟到结果丢弃。
- **1:1 模式和 Alt+滚轮是什么关系？** 「适应」模式先 contain 再缩放（1×–16×）；「1:1」模式直接按源像素显示（`zoom=1` 即 1 CSS px = 1 源像素），可缩小到 0.25×、放大到 16×，两侧始终使用同一倍率，平移 / 缩放锚点在两侧共享。

**推荐接法**

```text
LoadImage A ─┬─→ AdaptiveTileCompare.image_a ──→ image_a（可继续接下游）
LoadImage B ─┴─→ AdaptiveTileCompare.image_b ──→ image_b（可继续接下游）
```

典型场景：把补边前后、缩放前后、采样前后或原图与拼图结果接到两侧；运行后直接在节点内对比，不需要额外的 `Preview Image`。也可以把输出继续接给 `Save Image`，对比器作为一个带预览的透传节点使用。

低显存 List 链路同样可以直接把 Compare 串在模型 / 颜色匹配与统一 Merge 之间，边看块边拼图：

```text
AdaptiveTileSplitList ─ tiles ─→ 模型链 ─→ AdaptiveTileCompare.image_a ──→ AdaptiveTileMerge.tiles
Load Image（原图）──────────────→ AdaptiveTileCompare.image_b              （image_b 可留空或接原图）
```

## 视频对比查看（AdaptiveTileVideoCompare）

`AdaptiveTileVideoCompare` 是 2.6.0 新增的原生 `VIDEO` 对比节点：把两段视频（如两个 `Load Video` 的输出）放进同一节点对比，节点内直接预览并播放，同时把两侧 `VIDEO` 对象原样透传给下游。它与 `AdaptiveTileCompare` **共享同一套查看器与播放器界面**（滑动 / 左右 / 上下、Alt+滚轮缩放、左键平移、播放条、联动 / 独立切换、下载当前帧），但**时间语义分离**：视频节点没有 `fps` 控件，预览使用每侧源视频帧率与实际预览窗口时长，时间轴只跟随主控侧。

> 完整交互、预览窗口 / 诊断字段、错误码与时间语义差异见 [docs/USAGE.md §2](docs/USAGE.md#2-视频对比查看adaptivetilevideocompare交互说明)。

**输入 / 输出**

- 输入（可选，类型只接受 `VIDEO`）：API 名为 `video_a`、`video_b`，节点 socket 显示为 **`A`** / **`B`**；每侧只支持**单个原生 `VIDEO` 对象**（例如 `Load Video` 的输出）。`[None]`、多元素列表（多 `VIDEO` 或混合类型）或非 `VIDEO` 输入会明确报错；未连接侧保持空态。
- 参数：`preview_start`（`INT`，默认 1，范围 1–1000000）——预览起始帧，A / B 两侧分别按各自源视频帧序号定位（越界夹到最后一帧）；只影响预览，不改变透传输出。原生参数行隐藏，由工具栏「起点」输入框编辑（仅预览被截断或起点非 1 时显示）。节点**没有 `fps` 控件**：预览视频按每侧源视频帧率编码，A / B 可以是不同帧率、不同分辨率、不同时长的视频。
- 输出：API 名为 `video_a`、`video_b`，socket 显示为 **`A`** / **`B`**；原样透传两侧的原始 `VIDEO` 对象（不重新封装、不重编码、不复制，音频等轨道完整保留），可继续接 `Save Video`、`Get Video Components` 等下游节点。与图像对比节点一致声明 `INPUT_IS_LIST = True`、`OUTPUT_IS_LIST = (True, True)`：输出端始终是列表容器（单侧输入也以 `[video]` 透传，元素仍是同一 `VIDEO` 对象），未连接侧为 `[None]`（不要接到下游）；节点为 `OUTPUT_NODE`，两个输出都不接线时运行工作流也会刷新预览。
- 预览解码 / 编码失败、单侧失败隔离与降级都不影响透传输出；预览临时媒体写入 ComfyUI `temp` 目录，不随工作流保存。

**预览生成规则（2.7.0 起：逐帧流式解码 + uint8 持续编码，保留源有效分辨率）**

| 项目 | 规则 |
|---|---|
| 逐侧独立解码 | A / B 各自读取元数据、规划窗口并逐帧解码/编码，互不影响；1 帧 → PNG，2 帧及以上 → 单编码器持续写入 H.264 / `yuv420p` / `+faststart` MP4；不物化整窗帧缓存、不缩放（`downscaled=false`） |
| 预览来源（Adapter） | `Load Video`（`VideoFromFile`）直接读取有界流；`Create Video` 默认 `codec="none"` 的 `VideoFromComponents` 直接按帧切片（保留 Alpha）；`VideoFromList` 及其他未注册类型返回 `streaming_unavailable`，不静默回退整段解码 |
| 窗口上限 | 仅 `min(剩余帧数, 300, floor(30 × 源帧率))`，不再按 768 MiB 整窗预算收紧（1080p / 4K 均可完整 300 帧）；解码前按旋转后、裁剪前的**单帧**像素做资源预检，超限报 `preview_resource_limit`（不进行解码；阈值 `MAX_FRAME_PIXELS = 33,177,600` / `MAX_FRAME_WORKING_SET_BYTES = 512 MiB` 已按 2.4 的 4K / 8K 实测定稿：4K（含 Alpha）与 8K 通过，超过 8K 的源（如 8000×6000）直接拒绝；该预检是分辨率门槛而非 RSS 上限，实测峰值见 `docs/USAGE.md`） |
| 有效尺寸与方向 | 旋转（90° 步进）与镜像按容器方向合成后变换像素，再应用 trim / crop；`width/height` 为旋转 + 裁剪后的有效显示尺寸；奇数尺寸只在编码侧补 1px 偶边，可见尺寸与降级 PNG 不变 |
| 有效窗口与帧定位（2.7.1 起） | 统一按有效 trim 窗口过滤：`trim_duration > 0` 时终点为**独占上界**（`pts >= end_pts` 停止且不产出），起点 / 终点均用 `Fraction` 精确换算并向上取整（`fraction_ceil`，避免 tick 边界选错帧）；计数与解码共用同一有效窗口逻辑。从起点按 0 起索引逐帧读取，达到计划帧数、trim 终点或 EOF 即停（`trimmed_tail_frames` 恒 0）；实际少帧不补帧，记录 `shortfall_frames` / `shortfall_reason`（`end_of_stream` 表示遍历完有效窗口仍少于 metadata 估算，含 VFR 声明帧率估算偏差；`decode_shortfall` 表示未到窗口末尾却少帧） |
| 计数与时长（2.7.1 起） | 三级优先级：① 无 trim 且容器帧数可用（`stream.frames > 0`，仅 `mov` 家族标 `exact=true`）→ ② 元数据可观测的**源时长**（`stream.duration` 优先，缺失时单视频流取 `container.duration`）与声明帧率估算（`exact=false`，不解码；MKV / WebM 走此级，VFR 声明帧率偏离时 `total` 可能明显偏离，**不按包计数**）→ ③ 帧解码流式计数（仅 ①② 均不可用，如 raw H.264；正常遍历完有效窗口才 `exact=true`，异常报 `metadata_failed` / `stream_count_failed`，不返回部分计数）。仅由 `trim_duration` 得到的有效时长不触发 ②；`metadata.duration` 为有效视频时长。无 pts 流按合成时间轴 `k / fps` 过滤（`pts` / `time` 为 `None`，不使用 seek）；有 pts 流中途出现缺失 PTS 时不切换时间轴，报 `decode_failed`（`missing_pts_mid_stream`） |
| 诊断字段 | payload 每侧带 `source_fps: {numerator, denominator}`、兼容浮点 `fps`、`expected_frame_count`、`decoded_frame_count`（实际读取并进入合成的帧数，编码降级时也不改为 1）、`trimmed_tail_frames`、`shortfall_frames`、`shortfall_reason`（仅正常完成且少帧时写入；编码降级/错误 payload 不写，避免误标 `end_of_stream`）、`total_frames_exact`（已知 metadata 的 payload 含降级 PNG 与 error 均带；仅 metadata 阶段失败无此字段）、`truncated` 等 |
| `truncated` 兼容语义 | 保留 2.6.0 公式 `start > 0 or start + frame_count < total`（基于 metadata `total`）；当 `total_frames_exact=false` 且 `shortfall_reason="end_of_stream"`（如 MKV VFR 30 帧样本估算 49 帧、实际 30 帧）时 `truncated=true` 只表示实际产出少于估算总数，**不代表仍有未预览帧**；判断是否仍有未预览内容须结合 `frame_count` / `expected_frame_count` / `shortfall_*` |
| `total_frames_exact` | 仅 `mov` 家族容器（含 `mov,mp4,m4a,3gp,3g2,mj2` 别名串）无 trim 且容器帧数可用时为 `true`；MKV/VFR、带 trim、时长估算为 `false`；`VideoFromComponents` 恒 `true`；步骤 ③ 流式计数在正常遍历完有效窗口（到达 trim 终点或 EOF）时为 `true` |
| 接口与错误 | `VideoFromFile` 缺少 `get_stream_source()` / `get_active_trim_window()` / `get_active_crop_rect()` 或其返回值非法时报 `metadata_failed`（`details.reason` 指明缺失项），不再静默按无 trim/crop 处理；容器/元数据读取失败报 `metadata_failed`，损坏或空视频等报 `invalid_video` / `decode_failed`；PTS 流中途缺失 PTS 报 `decode_failed`（`details.reason="missing_pts_mid_stream"`） |
| Alpha | 带 Alpha 的视频（如 ProRes 4444）与 `VideoFromComponents` 的独立 Alpha 逐帧按整数公式 `(rgb × alpha + 127) // 255` 黑底合成（全透明 → 黑，半透明按比例变暗）；单帧 PNG 或降级 PNG 同样按黑底合成；VP9 Alpha WebM 不被 ComfyUI `VideoFromFile` 返回 Alpha 时按不透明显示 |
| 编码降级 | 仅编码侧问题（缺少 PyAV / `libx264` 或编码失败）才降级为窗口首帧 PNG 并提示（`fallback.code` 为 `encoder_missing` / `encode_failed`）；帧源解码异常原样传播为该侧 `decode_failed` 错误，不再被 PNG 降级掩盖；清理异常不覆盖原始异常 |
| VFR | 起点按平均帧率近似定位、按有效窗口过滤（不承诺帧级精确定位）；metadata 估算总帧数来自容器时长 × 声明平均帧率，声明帧率偏离实际时 `total` 可能明显偏离（MKV VFR 30 帧样本估算 49 帧，`total_frames_exact=false`）；联动播放按预览窗口相对时间同步 |

**界面与时间语义**

| 功能 | 说明 |
|---|---|
| 共享查看器 | 三种对比模式、复位、Alt+滚轮缩放、左键平移、播放控制条、速度 / 循环、点击预览区切换播放、联动开关、独立态侧别徽标、提示条折叠、中英文切换、键盘快捷键与图像节点完全一致（见上文与 [§1](docs/USAGE.md#1-图像对比查看adaptivetilecompare交互说明)）；2.8.0 起新增的「适应 / 1:1」显示倍率按钮与 `scaleMode` 持久化**仅图像节点显示**，VIDEO 节点保持 fit 并隐藏该控件（保持 2.7.1 行为） |
| 帧率控件 | **不显示 fps 控件**（节点没有该参数）；预览按每侧源视频帧率播放与定位 |
| 时间轴与时长 | 联动态以 A 为主控侧：时间轴时长、最大帧数、当前时间只跟随主控侧，A 播完即结束，不取两侧最大帧数，也不让另一侧接管时间轴；独立态（联动关闭）跟随 `masterSide`（可点击 `A` / `B` 徽标切换）；两侧时长不一致时提示「两侧时长不一致，时间轴以主控侧为准」 |
| 单侧失败 | 该侧角标显示「预览失败」（悬停看具体原因），另一侧可用时提示条显示「A 侧：预览失败：<原因>」；两侧都失败时由空态正文显示；另一侧仍可播放、定位与透传 |
| 运行失败提示 | 当前运行未产出预览时提示检查上游节点（如 `Load Video`） |
| 状态恢复 | 模式、滑动分割线、联动开关与 `masterSide` 保存在节点 properties；状态键为 `adaptive_video_compare_state_v1`，与图像节点互不干扰；预览媒体仅在当前会话有效 |
| 下载当前帧 | 与图像节点一致，两个按钮分别下载 A / B 当前预览帧 PNG，文件名沿用 `image-a_frame_0001.png` / `image-b_frame_0001.png`（按源视频全局帧号补零四位，来自预览画面，非无损源帧） |

**推荐接法**

```text
Load Video A ─┬─→ AdaptiveTileVideoCompare.video_a ──→ video_a（可继续接 Save Video 等下游节点）
Load Video B ─┴─→ AdaptiveTileVideoCompare.video_b ──→ video_b
```

需要查看两段视频的差异时可直接各接一个 `Load Video`；要把视频解码为帧图像后按图像节点对比（使用节点 `fps` 与图像级时间轴），先用原生 `Get Video Components` 取出 `images` 再接入 `AdaptiveTileCompare`。

## 示例工作流

`examples/` 目录提供 7 个可直接拖入 ComfyUI 的工作流：

| 文件 | 链路 | 说明 |
|---|---|---|
| `01_split_merge_roundtrip.json` | LoadImage → AdaptiveTileSplit → AdaptiveTileMerge → SaveImage | 不加载模型，直接验证切块/拼接几何，输出与输入同尺寸、逐像素一致 |
| `02_tiling_img2img.json` | LoadImage → AdaptiveTileSplit → VAEEncode → KSampler → VAEDecode → AdaptiveTileMerge → SaveImage | 图生图分块放大（batch 链路） |
| `03_tiling_img2img_lowvram.json` | 同 02，切图换成 AdaptiveTileSplitList（拼图仍用统一的 AdaptiveTileMerge） | 逐块推理省显存链路 |
| `04_image_compare.json` | 两张 LoadImage → AdaptiveTileCompare | 直接体验图像对比查看、三种对比模式、图像缩放/平移与当前帧下载（把两张图换成自己的即可） |
| `05_tile_color_match.json` | LoadImage → AdaptiveTileSplit → VAEEncode → KSampler → VAEDecode → **AdaptiveTileColorMatch**（`reference` 接 LoadImage 原图）→ AdaptiveTileMerge → SaveImage | 分块图生图 + 拼前色差校正；默认 `method=auto` 走参考图对齐，断开 `reference` 并改 `overlap` 可体验无参考图自洽校正 |
| `06_image_color_match.json` | 两张 LoadImage → **AdaptiveTileImageColorMatch** → SaveImage，结果与参考图同时接 AdaptiveTileCompare | 单图整体调色；默认 `mean_std`，改 `histogram` 可对比直方图匹配效果 |
| `07_video_compare.json` | 两个 LoadVideo → AdaptiveTileVideoCompare | 原生 VIDEO 对比查看（每侧源帧率、主控侧时间轴、三模式与缩放 / 平移；把两段视频换成自己的即可） |

使用前只需：

1. 把 `Load Image` / `Load Video` 里的占位文件名（`example.png`、`example_a.png` / `example_b.png`、`source.png` / `reference.png`、`example_a.mp4` / `example_b.mp4`）换成自己的图片 / 视频；
2. 把 `CheckpointLoaderSimple` 里的模型名换成你机器上任意带 VAE 的 SD / SDXL 模型（示例 01 / 04 / 06 / 07 不需要模型）；
3. 图生图建议 `denoise` 保持 0.25–0.45：太低细节不变，太高会改变画面内容；提示词按需要修改。

示例的详细说明、2.2 对比节点列表支持、2.1 升级、2.0 迁移要点与颜色匹配参数调法见 [docs/USAGE.md §5](docs/USAGE.md#5-示例工作流说明) 与 [§7](docs/USAGE.md#7-20-迁移指南)。

## 核心概念：原始块几何、统一倍率与 Region

2.0 移除了「处理块（proc）」概念，所有节点只围绕一个统一的几何体系工作：

- **原始块几何** `tile_width × tile_height`：按目标图宽高反推，恰好 `actual_cols × actual_rows` 个位置盖满整图。Split 切出的每个 tile 就是原图对应坐标区域的**真实切片**，与原图逐像素一致；Merge 用同一份几何重建。
- **`tile_info` v2**：只保存纯几何信息，字段白名单为 `version`（=2）、`source_width`、`source_height`、`tile_width`、`tile_height`、`overlap`、`batch_size`、`actual_cols`、`actual_rows`、`tile_count`（单图位置数；总块数 = `batch_size × tile_count`）、`coords`（行优先 `[x0, y0, x1, y1]`）。
  - **结构校验**：字段齐全且类型 / 范围合法；`x1 - x0 == tile_width`、`y1 - y0 == tile_height`；坐标唯一、行优先；网格完整（`tile_count == actual_cols × actual_rows == len(coords)`，无缺格）。
  - **覆盖校验**：逐行按 `x0` 排序扫描、逐列按 `y0` 排序扫描，要求从 `0` 到 `source` 无空洞。
  - 不要求实际重叠与名义 `overlap` 完全相等（贴边回退会让实际重叠略有差异）；v1 元数据直接拒绝并提示重新运行 Split。
- **统一输出几何**（`output_scale`）：
  - `split`（默认）：`scale = 1`，输出画布 `source_width × source_height`，使用原始 `coords`。若模型链改变了块分辨率，每块按自己的 Region 尺寸缩放（`resample_method`）后再拼接。
  - `auto`：由输入块尺寸 `(in_w, in_h)` 与原始块尺寸 `(tile_w, tile_h)` 用最小二乘求**统一标量倍率** `S = (Wt·Wo + Ht·Ho) / (Wt² + Ht²)`；用全局唯一的 half-up `map_coord(v, S) = floor(v·S + 0.5)` 映射所有坐标，输出画布 `map(source_w, S) × map(source_h, S)`。要求 `|Wo - map(Wt, S)| ≤ 2px` 且 `|Ho - map(Ht, S)| ≤ 2px`，否则报错（含期望 / 实际输出尺寸、推导倍率、宽高误差与容差）。
  - 映射后每个 Region 的尺寸可能因取整相差 1px：每块按自己的 Region 尺寸缩放，消除「先缩到统一块尺寸再裁剪」造成的 1px 空隙。
- **外部适配器职责**：模型要求固定输入分辨率 / 对齐时在 Split 后做输入适配（Resize / Pad）；模型输出后恢复到「每块尺寸 = 原始块尺寸 × 统一倍率」的几何对应关系再接入 Merge / ColorMatch。Merge 与 ColorMatch 都通过 `tile_geometry.resolve_output_geometry()` 解释几何，不允许非等比缩放、不允许混合块尺寸。

推导公式（与参考工作流一致）：

```text
step        = max(1, base_tile - base_overlap)
cols        = min(max_tiles, ceil((W - base_overlap) / step))
rows        = min(max_tiles, ceil((H - base_overlap) / step))
overlap     = max((W // cols) // overlap_div_x, (H // rows) // overlap_div_y)
overlap     = min(overlap, min(W, H) - 1)          # 防止极端宽高比越界
tile_width  = ceil((W + overlap * (cols - 1)) / cols)
tile_height = ceil((H + overlap * (rows - 1)) / rows)
```

## 通用参数

`AdaptiveTileParams`、`AdaptiveTileSplit`、`AdaptiveTileSplitList` 共有以下 5 个几何参数（`AdaptiveTileParams` 另需 `width` / `height`）：

| 参数 | 默认值（范围） | 说明 |
|---|---|---|
| `base_tile` | 1024（64–8192） | 只用于估算网格数，不决定最终块大小。步长 = `base_tile - base_overlap` |
| `base_overlap` | 128（0–4096） | 同上，只参与估算。调大 → 网格数变少 |
| `max_tiles` | 3（1–16） | 单边最大块数，是 `cols`/`rows` 的上限。3 表示最多 3×3=9 块 |
| `overlap_div_x` | 8（2–64） | 决定横向重叠：`overlap = (W//cols)//div_x`。8 ≈ 12.5% 重叠；显存吃紧改 12 ≈ 8.3% |
| `overlap_div_y` | 8（2–64） | 同上，纵向。注意 overlap 取横纵两者的 **max**，是共用值 |

### 典型尺寸参考（默认参数）

| 输入尺寸 | 实际网格 | 原始块（切片尺寸） | 重叠 | 位置数（单图） |
|---|---|---|---|---|
| 512×512 | 1×1 | 512×512 | 64 | 1（不切） |
| 1024×1024 | 1×1 | 1024×1024 | 128 | 1（不切） |
| 1280×720 | 2×1 | 685×720 | 90 | 2 |
| 2048×2048 | 3×3 | 740×740 | 85 | 9 |
| 3840×2160 | 3×3 | 1387×827 | 160 | 9 |
| 4096×4096 | 3×3 | 1479×1479 | 170 | 9 |
| 7000×5000 | 3×3 | 2528×1861 | 291 | 9 |

7000×5000 调参对比：

| 改动 | 网格 | 原始块 | 位置数 |
|---|---|---|---|
| 默认 | 3×3 | 2528×1861 | 9 |
| `max_tiles=4` | 4×4 | 1914×1414 | 16 |
| `max_tiles=5` | 5×5 | 1540×1140 | 25 |
| `overlap_div_x/y=12` | 3×3 | 2463×1796 | 9 |
| `overlap_div_x/y=6` | 3×3 | 2592×1926 | 9 |

调参速查：

- 单块太大 / 显存不够 → 提高 `max_tiles`（最直接），或把 `base_tile` 改小让估算网格变多。
- `base_tile` / `base_overlap` 只影响网格估算；若网格数已被 `max_tiles` 封顶，再改可能看不到变化（例如 7000×5000、`max_tiles=3` 时 `base_tile=1536` 与默认结果相同）。
- 想降显存又不动块数 → `overlap_div` 8→12（重叠变小，接缝风险略增）。
- 接缝明显 → `overlap_div` 改小（6 或 4），并保持 `blend_mode=sine`、`feather_strength=1.0`。
- 图很大但想先缩到较小控制底图再切 → 在 `AdaptiveTileSplit` 之前接原生 `ImageScale` / `ResizeImageMaskNode` 缩放输入图（Split 只按输入图切片）；要还原原图尺寸，在拼图后再缩放回去。

拼图节点（`AdaptiveTileMerge`）的参数：

| 参数 | 默认值（范围） | 说明 |
|---|---|---|
| `blend_mode` | sine | `sine`（正弦羽化）或 `none`（直接平均） |
| `feather_strength` | 1.0（0–1） | 羽化强度插值。1=完整正弦权重，0=平坦平均（等效 none） |
| `output_scale` | split | `split`=输出原图分辨率（块缩回原始块尺寸）；`auto`=从输入块尺寸与原始块尺寸推导统一标量倍率，输出放大后的分辨率 |
| `resample_method` | lanczos | 块尺寸与 Region 尺寸不一致时的重采样方法：`nearest-exact / bilinear / area / bicubic / lanczos` |

### 配合放大模型（Kandinsky ImageSR2 / VOSR2 等）

2.0 把「模型输入适配」交给外部适配器，把「输出几何重建」交给 Merge 的统一几何。放大模型链路的完整流程：

1. **输入适配（外部）**：Split 输出的是原图真实切片（例如 2048×2048 → 3×3 块 740×740），可能不满足放大模型要求的固定输入分辨率（ImageSR2 常用 768、VOSR2 常用 1024）或对齐要求。在 Split 与放大模型之间接 Resize / Pad 适配器，把每块调整为模型要求的输入尺寸。请保持等比缩放或 pad，不要非等比拉伸单块。
2. **模型输出几何恢复（外部）**：模型输出后，用适配器把结果恢复到与原始块几何对应的尺寸。要求**每块输出尺寸 = 原始块尺寸 × 统一放大倍率**：例如原始块 740、2× 放大的目标几何就是每块 1480×1480；若模型内部以 768 输入产出 1536，适配器需要把它恢复到 1480×1480（或裁切 / 缩放到该尺寸）。
3. **Merge 端**：
   - `output_scale=auto`（推荐，保留放大分辨率）：Merge 以「输入块尺寸 ÷ 原始块尺寸」推导统一标量倍率 `S`，重建放大后的画布、坐标与 Region，输出放大后的分辨率（如 2048 → 4096）。`auto` 要求横纵倍率一致（允许取整 2px 误差），且所有输入块尺寸一致；否则明确报错。
   - `output_scale=split`（默认）：把每块按自己的 Region 尺寸缩放回原始块尺寸后拼回原图分辨率；若模型放大了块，相当于丢弃放大后的分辨率。适合「模型只做中间处理、最终仍要原尺寸」的场景。
   - 块尺寸与 Region 不一致时使用节点的 `resample_method`（默认 `lanczos`）重采样。
4. **颜色匹配端（可选）**：若在放大模型之后还要做分块颜色匹配（消除块间色差），把颜色匹配节点的 `output_scale` 也设为 `auto`。它与 Merge 共用同一几何入口，会保留放大后的块尺寸，把参考图缩放到映射后的画布尺寸并按映射后的 Region 裁切；`resample_method` 控制参考图缩放与 Region target 适配的插值方法。

示例：2048×2048 原图 → Split 3×3 块 740×740 → 外部适配器送入放大模型并恢复每块为 1480×1480 → ColorMatch(`output_scale=auto`) 保持 1480 块 → Merge(`output_scale=auto`) 输出 4096×4096。

> 如果模型输出没有恢复几何（例如仍为 1536×1536），`auto` 会按 1536/740 ≈ 2.076× 推导并输出对应尺寸（≈4250×4250），而不是 2×。请务必用适配器恢复几何；`split` 模式下未恢复则会被整体缩回 740×740，导致内容被压缩。

拼接在 FP32（至少）精度下生成 Region 权重并累加画布，最后再转回输入 dtype（FP16 / BF16 输入也会得到 FP32 的融合结果再转回）；多个 batch 帧逐帧独立写入画布，互不影响。

## 节点详解

### AdaptiveTileParams

纯计算，**不接触图像**，用于预先看参数或接回原生节点。

输入：`width`、`height` + 5 个通用几何参数。

输出 10 个槽位（顺序与 1.x 完全一致，旧工作流连线不会错位）：

| 输出 | 说明 |
|---|---|
| `tile_width` / `tile_height` | 原始块（切片）尺寸 |
| `overlap` | 名义重叠像素（已钳制到短边以内） |
| `deprecated_proc_width` / `deprecated_proc_height` | 2.0 保留的弃用占位（原 `proc_width` / `proc_height`），恒返回 0；模型输入尺寸适配改在外部完成 |
| `cols` / `rows` | **实际**网格行列数 |
| `tile_count` | 单图位置数 = `len(coords)`（总块数 = batch × tile_count） |
| `planned_grid_cells` | 规划网格数 `cols × rows`，可能因边缘贴边回退而与 `tile_count` 不同 |
| `info` | 可读摘要：目标尺寸、规划 / 实际网格、实际块、重叠、规划步长、总块数及各类提示 |

### AdaptiveTileSplit

输入：`image` + 5 个通用几何参数（不再有 `align` / `min_tile_size` / `target_tile` / `target_megapixels` / `upscale_method`）。

输出 3 个：

- `tiles`：`[N,H,W,C]` batch 张量，N 块一起输出；每块是原图对应坐标区域的**真实切片**，与原图逐像素一致
- `tile_info`：`tile_info` v2 元数据字典（字段见「核心概念」），**必须传给对应的 Merge / ColorMatch 节点**；节点会严格校验结构与覆盖，缺字段、类型错误、坐标越界、网格不完整都会报错并指出字段名；v1 元数据会被拒绝并提示重新运行 Split
- `info`：参数摘要

Split 不做任何对齐、缩放或整图预处理，也不再输出 `scaled_image`；原图可直接从 `Load Image`（或 Split 输入端分支）取用。

### AdaptiveTileSplitList

输入参数与 `AdaptiveTileSplit` 完全相同，唯一区别是 `tiles` 输出为 **Image List**（N 个 `[1,H,W,C]`）。下游 VAE Encode / Sampler / VAE Decode 会被 ComfyUI 逐块自动迭代，**推理阶段**的显存峰值只取决于单块大小。

分块列表本身仍要占内存：各块是原图的切片视图，不额外分配（Batch 版会 `torch.cat` 成整批）。其余两个输出 `tile_info`、`info` 对下游仍是单个值。**拼图直接接统一的 `AdaptiveTileMerge`**（同时接收 Batch 与 List 输入），原因见下方「不要接原生节点」。

### AdaptiveTileMerge

统一拼图入口（`INPUT_IS_LIST = True`），同时接收两种 `tiles` 形态：

- Batch 链路：`[batch_tensor]`（`AdaptiveTileSplit` 或模型链输出）；
- List 链路：`[tile1, tile2, ...]`（`AdaptiveTileSplitList` 或统一 `AdaptiveTileColorMatch` 的 List 输出）。

输入：`tiles`、`tile_info`（同一次 split 的输出）、`blend_mode`、`feather_strength`、`output_scale`、`resample_method`。

输出：`image`（拼好的**单张**图，非 list）、`info`（摘要）。

`INPUT_IS_LIST` 下 ComfyUI 会把字面量 / widget 单值输入包成单元素 list，节点入口用 `node_utils.unwrap_single_input()` 严格解包：`[v]` → `v`、`[]` → 默认值、多元素 list 报错（`tile_info` 空 list 报错）；`tiles` 保留完整 list，由输入解释逻辑统一为逐帧视图，因此 Batch 与 List 两种形态数值等价，输出始终是单个 `IMAGE`。

内部处理：

- 校验块数量（应为 `batch_size × tile_count`），不符时明确报错。
- 调用 `tile_geometry.resolve_output_geometry()` 得到 `mode / scale / out_w / out_h / out_coords / regions / has_actual_overlap`。
- Batch 张量按帧切片、List 输入按块视图展开后逐块处理，**不会先把整批块 `cat` 成一个大张量**；需要缩放时逐块缩放，画布外只多一块临时张量。批量张量与逐块 list 都支持多 batch。
- 按每块自己的 Region 尺寸缩放（仅当输入块尺寸与 Region 不一致时，使用 `resample_method`），再逐块累加到各自帧的画布槽位。
- **Region 级 Mask**：只为实际邻接（有正面积重叠）的边生成羽化权重；图像外边界权重恒为 1；实际重叠宽度 / 高度小于 2px 的边界不羽化（权重 1），避免 1px 重叠时正弦两端权重为 0 导致该像素无有效权重。双边邻接沿用 `sin(π·t)`，单边邻接使用 `sin(π/2·t)` 或其反向；权重在 float64 下计算后转累加精度，Mask 按 `(region_h, region_w, 四边邻接标记, blend_mode, feather_strength, device, dtype)` 缓存复用。
- **网格邻接重叠统计**：水平邻接只统计 X 重叠、垂直邻接只统计 Y 重叠（按 `tile_info` 行列网格判断邻接，不依赖 `regions.neighbors`），与羽化边判定共用同一数据源；`info` 据此提示映射后无实际重叠或实际重叠不足 2px。
- **严格结果校验**：FP32 累加后逐像素检查权重严格 `> 0` 且有限、累加结果有限；失败时统计无效像素数与包围盒并抛 `ValueError`，不再用 `weights == 0 → 1` 掩盖问题。
- 多 batch 时各帧独立写入各自槽位，不会串帧。拼图阶段仍需要整图画布（FP32，含 1 通道权重画布）。

`output_scale` / `resample_method` 见上文「配合放大模型」一节。

## 推荐接法

```text
常规 / 吞吐优先:
  LoadImage → AdaptiveTileSplit → [外部输入适配器（可选）] → VAE Encode → Sampler → VAE Decode
            → [外部几何恢复适配器（可选）] → AdaptiveTileMerge → Save Image
  如需保留原图色彩: LoadImage IMAGE → ImageBlend（与拼图结果混合）
  如需拼前色差校正: LoadImage IMAGE → AdaptiveTileColorMatch.reference

超大图 / 显存紧张:
  LoadImage → AdaptiveTileSplitList → [外部适配器] → 模型链 → AdaptiveTileMerge → Save Image
```

**在已有工作流里替换**：从原工作流中删掉那一长串 MathExpression / GetNode / SetNode、原生 `SplitImageToTileList` 和 `ImageMergeTileList`，在同样的位置换成 `AdaptiveTileSplit`（原图进来）与 `AdaptiveTileMerge`（模型输出出去）。`tile_info` 必须和 `tiles` 来自同一次 split。原来的 `scaled_image` 用途（原图融合 / 颜色匹配参考）改为直接接 `LoadImage` 原图。若模型需要固定输入尺寸或对齐，在 Split 后、模型前插入外部适配器，并在模型后恢复几何。

**查看 `info`**：`info` 是 STRING，接 ComfyUI 的 `Preview Any`（或任意文本显示节点）即可在运行后看到摘要、实际块数和各类提示。

## 不要接原生 ImageMergeTileList

原生 `ImageMergeTileList` 从**第一块的实际尺寸**反推坐标网格，无法获知 `tile_info` 里记录的真实几何。当前版本中在以下情况会直接错位：

- 模型链改变了块分辨率（split 模式需要按 Region 缩放回原始块尺寸）；
- `output_scale=auto` 需要把原始 coords 按统一倍率映射并重建放大后的画布；
- 网格存在贴边回退（实际 `coords` 与按第一块反推的规则网格不一致）。

请始终使用配套的统一 `AdaptiveTileMerge`（同时接收 Batch 与 List 输入）。

## 常见提示的含义

`info` 输出里可能出现以下提示，均为预期行为；违规输入会在校验阶段直接报错。

Split / Params：

- `overlap=0，羽化已禁用`：图像短边为 1 或 overlap 除数极大，没有重叠区域，直接平均。
- `重叠区域较窄（Npx），接缝羽化可能受限。建议增大 base_overlap，或减小 overlap_div_x / overlap_div_y。`：名义 `0 < overlap < 4px`，正弦羽化可用过渡宽度很窄；可增大 `base_overlap` 或减小 `overlap_div_x` / `overlap_div_y` 增加重叠。
- `宽高比极端，实际网格 AxB 偏离规划`：极端宽高比下 overlap 溢出到短轴，实际网格数远超规划，建议调整 `max_tiles` 或 `base_tile`。

Merge：

- `已按统一倍率 Nx 输出 WxH，保留放大模型分辨率`：`output_scale=auto` 按统一倍率映射并输出了放大后的画布。
- `输入块 AxB 已缩放回 CxD（模型链改变了块分辨率，K/N 块重采样 X）`：`split` 模式下输入块尺寸与原始块不符，已用 `resample_method` 缩放回对应 Region 尺寸后拼接；输出尺寸为原图分辨率；`K/N` 为实际发生缩放的块数 / 总块数。
- `输入块 AxB 已按 Region 尺寸缩放（auto 取整对齐，K/N 块重采样 X）`：`auto` 模式下映射取整使部分 Region 与输入块相差 1px（自动倍率对齐），已逐块缩放到各自 Region 尺寸；`K/N` 可区分只有部分块受影响的情况。
- `映射后无实际重叠，接缝羽化未生效`：名义 `overlap>0`，但按网格邻接映射后的 Region 之间没有正面积重叠（例如倍率很小导致取整后首尾相接），直接平均处理。
- `映射后实际重叠不足 2px，接缝羽化已退化为均值融合`：映射后网格边界存在 1px 重叠（小于羽化所需 2px），该边界不启用正弦羽化，退化为均值融合；需更宽过渡请增大 `overlap`。
- `合并失败：K 个输出像素权重无效（<= 0 或非有限值）或结果非有限，包围盒 x=[..)、y=[..)`：严格校验发现无效权重或非有限结果，报错并给出像素数与包围盒；请检查 `tile_info` 块几何与 `output_scale` / `resample_method`。
- `overlap=0，无羽化`：名义无重叠，直接加权平均。

ColorMatch：

- `已按统一倍率 Nx 保留放大模型块尺寸`：`output_scale=auto` 下参考图按映射后的画布 / 坐标处理，输出块尺寸保持输入块尺寸。
- `未接入 reference，已回退到 overlap`：`method=reference` 或 `auto` 未接参考图。
- `没有可用的重叠区域（overlap=0 或单块），未做校正；可接入 reference 使用参考图对齐`：`overlap` 方法没有可用约束。
- `重叠区线性求解失败，已回退为恒等变换`：重叠区方程组奇异或结果非有限，本批块保持原值（不中断工作流）。
- `超出 [0,1] 的数值已截断`、`参考图 batch N 与分块 batch M 不一致，按序号循环取参考帧`、`跳过 K 块（无重叠约束）` 等。

## 易踩的坑

- **split 与 merge 必须成对**：`tile_info` 必须来自产生 `tiles` 的那次 split，采样不能改变 batch 大小，否则报错。
- **`tile_info` 升到 v2**：`tile_info` 只含几何白名单字段，拼图与颜色匹配共用同一套两层校验（结构 + 逐行逐列覆盖）；缺少必填字段、类型不对、坐标超出、网格不完整或 `version` 高于当前支持版本时直接报错并指出具体字段。**2.0 不再兼容 v1 元数据**，请重新运行 Split 生成新 `tile_info`。
- **颜色匹配要接在采样链与拼图之间**：`tile_info` 同样要来自同一次 split；接在拼图之后再调色只能改变整体色调，无法消除接缝色差。List 链路同样用 `AdaptiveTileColorMatch`（自动接收逐块 list），拼图统一接 `AdaptiveTileMerge`。
- **统一 Merge 的输入形态**：`AdaptiveTileMerge` 同时支持 Batch 张量与逐块 List，不要手工把不同尺寸 / dtype / 设备的块混在同一个 list 里（会直接报错）；`tile_info` 必须与 `tiles` 来自同一次 split。
- **单值输入严格解包**：`INPUT_IS_LIST` 节点收到多元素 list 的单值参数（如 `blend_mode=["sine","none"]`）会报错而不是静默取第一个；UI 工作流由 ComfyUI 自动包装单个值，不受影响。
- **外部适配器必须恢复几何**：模型链改变块分辨率或做放大时，输入块尺寸应满足「每块 = 原始块尺寸 × 统一倍率」（`auto` 会校验统一倍率与 2px 取整容差、并拒绝非等比缩放 / 混合块尺寸）；否则要么 `auto` 报错，要么 `split` 下内容被缩放变形。
- **旧工作流升级 2.0**：`scaled_image` 输出已删除，原连线改接原图；`align` / `min_tile_size` / `target_tile` / `target_megapixels` / `upscale_method` 已删除，旧 UI 工作流里被删除的控件都在尾部、保留控件位置不变；新增的 `resample_method` 在 Merge / ColorMatch 参数末尾（默认 `lanczos`）。API 格式旧 prompt 需补上新必填控件。
- **旧工作流升级 2.1**：`AdaptiveTileMergeList` 已删除，把该节点替换为 `AdaptiveTileMerge` 并重连相同端口即可（统一入口同时接收 List 与 Batch，输出仍是单张图）；Split / ColorMatch 控件未变。
- **Compare 接入 List 链路（2.2）**：`AdaptiveTileCompare` 现在可以直接接逐块列表并原样透传给统一 Merge；未连接侧输出容器为 `[None]`，不要接到下游。既有的 Batch 对比工作流不受影响。
- **Compare 预览升级 2.8.0**：IMAGE 侧预览从 MP4 改为原始分辨率无损 PNG 帧序列（每侧每帧一张临时 PNG，payload v3 `png_sequence`）；旧工作流无需改动即可打开，但请留意 temp 目录占用（24 小时 TTL 自动清理，长序列约 1 GiB / 300 帧 1080p / 侧）；旧 IMAGE 下载名 `image-a_02.png` 现统一为窗口内序号 `image-a_01.png`，VIDEO 下载名 `image-a_frame_0001.png` 不变。1:1 模式下 `zoom=1` 即 1 CSS px = 1 源像素；ComfyUI 画布被缩放时查看器按舞台缩放系数换算，图像仍与指针 1:1 跟随。
- **Split 切片不再对齐**：块尺寸可能不是 8 的倍数或模型要求的固定尺寸；若 VAE / 模型要求对齐，请在 Split 后接 Resize / Pad 适配器，并在模型输出后恢复几何。
- **1px 实际重叠不羽化**：映射取整后相邻 Region 实际重叠仅 1px 时，该边权重恒为 1（避免两端为 0 的正弦衰减），Merge `info` 会提示「映射后实际重叠不足 2px，接缝羽化已退化为均值融合」；需要平滑过渡请保证 overlap 不小于 2px。
- **`overlap_div` 调太大**（如 64）重叠接近 0，接缝可能可见。

## 测试

全部测试文件统一放在 `tests/` 目录下，可单独运行，也可一次跑完：

```bash
python tests/test_adaptive_tile.py
python tests/test_tile_geometry.py
python tests/test_node_utils.py
python tests/test_media_preview.py
python tests/test_compare_viewer.py
python tests/test_video_compare.py
python tests/test_color_match.py
python tests/test_image_color_match.py
python tests/test_pixel_regression.py
python tests/test_comfy_integration.py
python tests/test_benchmark.py

# 或在一个进程里跑完全部测试（CI 使用此方式）
python -m unittest discover -s tests -p "test_*.py" -v

# 前端纯逻辑 Node 单测（需 Node 18+）
node --check web/compare_viewer.js && node --check web/compare_logic.js
node tests/test_compare_logic.js
```

`tests/test_compare_logic.js`（Node，25 项）：`web/compare_logic.js` 导出结构；`sequenceFrameIndex`（整帧边界、浮点 `1e-6` 容差、越界夹取、`count <= 0 / 1`、分数 fps）；`loopWrapTime`（首圈不变、跨周期、负时间、倍速多圈）；`sequenceEvictionKeys`（空结果 / 最旧优先 / 同值保序 / 保护键数组与 Set / `limit` 0 与 1 / 共享显示引用切换）；`pixelViewMetrics`（典型 / 共享倍率 / 混合尺寸 / 小于视口 / 单侧 `zoom > 1` / 缺失维度）；`clampPan`（范围内外 / 不足视口归零 / 锚点超界夹取）。

### 界面冒烟与发布检查

- 无头 Chrome 界面冒烟：`python scripts/ui_smoke/run.py`（中英文各一遍；自带最小 app/api 模拟与支持 Range 的本地 HTTP 服务，现场生成真实素材，同时覆盖 `AdaptiveTileCompare`（IMAGE，v3 PNG 序列）与 `AdaptiveTileVideoCompare`（VIDEO）两个节点：A/B 标签、联动态同步逐帧、独立态主控侧切换、帧号越界切起点并重跑、下载命名与 PNG 像素校验、v3 序列按需加载 / 慢帧 / 缺帧 stale / 混合尺寸 / RGBA / 大尺寸单帧 / 5 vs 9 缓存跨代次命中 / 三错误码文案、1:1 源像素模式尺寸与锚点 / 平移 / 复位 / 混合尺寸切帧用例、2.8.1 重跑保留帧时钟同步与 `preview_start` 归零 / 预取失败不占缓存槽、2.9.0 `loop=false` 播放中拖到末帧暂停在末帧 / 1:1 舞台宿主尺寸变化后平移夹取与元素位置刷新、VIDEO 主控侧时间轴 / fps 隐藏 / 隐藏 1:1 控件 / 错误隔离等；CI `ui-smoke` 作业同样执行）。
- 前端逻辑单测（Node）：`node --check web/compare_viewer.js && node --check web/compare_logic.js && node tests/test_compare_logic.js`（`web/compare_logic.js` 的帧索引 / 循环回绕 / 缓存淘汰键 / 1:1 几何与平移夹取 25 项纯逻辑断言）。
- 发布前一键检查：`python scripts/release_check.py`（两文件 `node --check` + Node 前端逻辑测试 + 全量单测 + 界面冒烟）。
- 发布流程与“固定版本”约定见 [docs/RELEASE.md](docs/RELEASE.md)；更早版本日志见 [docs/CHANGELOG.md](docs/CHANGELOG.md)。

当前全量 **478 项**（默认 `unittest discover` 跳过 7 项：5 项需本机 `comfy_api` 的真实 ComfyUI 契约 / 集成用例 + 2 项 Windows 无符号链接权限的清理 / 守卫用例；带 `PYTHONPATH` 指向 ComfyUI 根目录运行时仅跳过 2 项 Windows 权限用例，`tests/test_video_compare.py` 95 项全部执行；CI 的 `unittest` 与独立 `comfy-contract` 作业均会检出固定版本 ComfyUI 强制执行这 5 项）：

- `tests/test_adaptive_tile.py`（30 项）：用 stub 模拟 torch / ComfyUI，验证公式、坐标、Params 输出槽位与弃用占位、Split / SplitList 纯切片与 v2 `tile_info`、统一 Merge 的 `INPUT_IS_LIST` 与严格解包、接口校验与参数报错等，无需安装 ComfyUI。
- `tests/test_tile_geometry.py`（53 项）：纯 Python 验证 `map_coord` half-up、`resolve_uniform_scale` 最小二乘与 2px 容差、画布尺寸、`build_tile_info` / `validate_tile_info` 的结构与覆盖两层校验、`resolve_output_geometry` 的 split / auto / 取整 Region / 邻接标记 / 零尺寸与越界拒绝，以及 `actual_overlap_stats` 网格邻接重叠统计（含零重叠、1px / 2px、映射后无重叠、单块与数量不匹配）；2.9.0 起覆盖 `validate` 关键字复用已校验元数据（公共入口仍校验、内部 `validate=False` 跳过重复校验）与分块有限性校验与旧全量掩码实现逐字一致（8 种 `chunk_rows`）。
- `tests/test_node_utils.py`（11 项）：严格单值解包边界（单元素、空 list 默认 / 报错、多元素报错、`hint` 追加提示、原值透传）与共享校验 `validate_option` / `validate_unit_interval`（含 bool、非数、NaN、inf、越界）。
- `tests/test_media_preview.py`（87 项）：**2.8.0 IMAGE PNG 帧序列**（新增）：`frame_to_uint8` 通道规则（1/2/3/4 → L / LA / RGB / RGBA，0 或 >4 通道 `preview_frame_invalid`、NaN → 0 / +inf → 1 / clip 像素口径）、`build_image_sequence`（原始分辨率不缩放不裁切、v3 payload 字段、文件名 `adaptive_compare_<run_id>_<side>_<frame:04d>.png`、同一 run_id、`preview_start` 偏移与窗口截断、混合尺寸每帧保持原尺寸 `mixed_sizes=true`、单帧与空输入、`progress` 回调、写出失败回滚该组该侧 PNG 并返回 `preview_write_failed`、帧错误 `preview_frame_invalid` 回滚、`preview_failed` 兜底）；`cleanup_expired_sequences`（TTL 24h、每目录 1h 节流、保留本次 `run_id`、只删顶层普通文件且完整正则匹配、不跟随符号链接、旧 MP4 / PNG 命名兼容、异常不抛出；2.8.1 起节流按 `temp_dir` 记录且仅在 `scandir` 成功后写入、瞬时扫描失败不占节流）；`validate_preview_start` 1–1000000 上界；`encode_rgb24_sequence` 关闭失败不重复 `close()`；payload v3 信封与 VIDEO 侧字段保持；**VIDEO 流式编码回归保持**：`encode_rgb24_sequence`（严格 uint8 契约、单编码器、失败清理）、`build_window_media_stream`（单帧直出 PNG、编码降级 PNG、`encoder_missing` / `encode_failed`）、2.7.1 生命周期（降级 PNG 前关闭帧迭代器、半成品清理、删除失败仅 warning）；缺少 numpy / Pillow / PyAV 时跳过对应用例；**2.9.0 容量治理**：`enforce_sequence_capacity`（字节 / 组数上限整组淘汰且保留最新组、组数 0/1 关闭、`keep_run_id` 与 60 s 新组保护、软上限不删当前组仅 warning、非候选 / 目录 / 符号链接不误删、删除失败 warning 继续、独立节流窗口与 `reset`、`scandir` 失败不写节流、环境变量覆盖与显式参数优先 / 非法值 warning 一次、守卫路径与内部异常永不抛出（2.9.1 起改为 patch `mp._capacity_limit` 注入异常，无符号链接权限时只跳过链接断言）、`compress_level` 常量被 `_save_sequence_frame` 与 `_save_png` 读取）。
- `tests/test_compare_viewer.py`（60 项）：`AdaptiveTileCompare` 后端——节点接口与列表声明（`INPUT_IS_LIST` / `OUTPUT_IS_LIST`）、`hidden.unique_id`、`fps` 与 `preview_start` 控件及非法参数、窗口偏移 / 截断 / 越界夹到末帧、Batch / List 透传与未连接侧 `[None]`、嵌套 list 与 None 跳过、空列表与非法秩、0 帧批次、v3 信封 `{version:3, run_id, a, b}` 与两侧共用 12 位 `run_id`、A / B 独立错误隔离（`preview_frame_invalid` / `preview_write_failed` 单侧失败不影响另一侧与透传）、进度文案 `生成 A 侧预览：x/y 帧`（VIDEO 仍 `编码 A 侧：x/y 帧`）、注册信息；**前端契约**——payload 不持久化、断线清理、运行失败提示、序列适配器 `png_sequence` / `legacy_image` / `empty` / `error` 分支与 `normalizeSide` / `normalizePayload`、单侧序列加载器（前台 ≤ 1、预取 ≤ 2、缓存 ≤ 4 `SEQUENCE_CACHE_LIMIT`、跨代次命中不发起前台请求、取消到期请求与迟到结果丢弃、淘汰排除当前目标 / 显示帧、预取不触碰 DOM 与加载态）、序列时钟（`performance.now()` 锚定、整数帧 `floor(t × fps)`、短侧停末帧、循环回绕、独立态只控主侧、`visibilitychange` 重锚）、下载语义（IMAGE `fetch` 原 PNG 无 Canvas、单帧 `image-a.png` / 多帧 `image-a_01.png` / VIDEO `image-a_frame_0001.png`）、文案（原始分辨率、加载中、三错误码、混合尺寸 `mixedTitle`）、原生 `fps` / `preview_start` 行隐藏与工具栏控件、帧号越界切起点并重跑、独立态主控侧、界面标签 `A` / `B`；**1:1 源像素模式契约**（`pixelScale` 仅图像节点启用、`PIXEL_ZOOM_MIN = 0.25`、`clientScale` 画布缩放换算、元素内联尺寸 = 源尺寸 × `zoom`、`translate(-50%, -50%)`、平移范围 `extent / V` 公式、锚点 `pan' = center × (1 − ratio) + pan × ratio`、拖拽位移除以缩放系数、混合尺寸切帧保持 zoom 重置 pan、`scaleMode` 持久化、`devicePixelRatio` 不参与计算）；**2.8.1 生命周期与时钟契约**（`onNodeCreated / onConfigure / onExecuted / onRemoved` 定时器句柄与 `__atcRemoved` 标志、`startChanged` 覆盖两侧、时钟在 `rebuildAdapters()` 后按新 `fps` 重算、预取失败不写缓存、`commitDisplay` 复用活动布局判定）；**2.9.0 纯逻辑模块与舞台尺寸契约**（`web/compare_logic.js` UMD 头与 5 个导出函数、公式委托调用、`finishScrub` 末帧暂停判断、`ResizeObserver` 创建 / rAF 合并 / `dispose` 断开与取消 rAF）；缺少 numpy / Pillow 时跳过依赖图像库的用例。
- `tests/test_video_compare.py`（95 项；其中 5 项真实 ComfyUI 契约 / 集成用例需 `PYTHONPATH` 含 ComfyUI 根目录，否则跳过；CI 两个作业均强制执行）：`AdaptiveTileVideoCompare` 后端与 2.7.0/2.7.1 流式 VIDEO 预览链路——节点接口 / 注册（无 `fps` 控件、`unique_id` 进度上报、流式描述）、输入解包与严格报错（`[None]` / 多元素 / 非 VIDEO）、VIDEO 透传身份 / 音频保留 / 未连接 `[None]`、`preview_start` 偏移与越界夹到末帧、计划窗口（300 帧 / 30 秒、4K / 1080p 不再受整窗预算收紧、`preview_resource_limit` 单帧资源预检与 details）、有效视频 Adapter（精确类型注册表与 `streaming_unavailable`、`is_exact_frame_count_container` 逗号别名、`VideoFromFile` trim / crop / 旋转与镜像按最终像素比对、**统一有效窗口与 `fraction_ceil` 精确换算（整数 tick / 起点在两 tick 间 / 终点在两 tick 间三类边界 + 16000 组 Fraction 抽样）**、**VFR 估算计数 49/实际 30 与 trim 窗口回归（`trim=(0,1.0)` 14 帧、`trim=(0.25,0.25)` 4 帧；`preview_start=5/15/30` → 29/22/12 帧）**、**奇数 MKV 估算 6/实际 6（不再包计数多估 1 帧）**、**raw H.264 无 pts 合成时间轴 `k/fps` 与 trim=(0,1.0)→25 帧 `exact=true`**、**PTS 流中途缺失 `decode_failed(missing_pts_mid_stream)` 不切换时间轴**、非零 PTS `VideoFrame.time`（源时间轴时间戳 − trim 起点，R22）、ProRes 4444 / WebM Alpha、接口缺失 / 非法 `metadata_failed`+`details.reason`、`BytesIO` 所有权与 30 次解码句柄稳定、**已关闭 `BytesIO` → `metadata_failed`**、**生成器跨 `yield` 释放上一帧缓冲（含 `array` / `raw_frame` 与 `composited_frames`）**、fMP4；`VideoFromComponents` float32 / float64 / uint8 / 非连续 / 独立与第四通道 Alpha / 形状与 dtype 校验 / 零 `get_stream_source` / **不长期持有输入张量且 `close()` 清空引用** / 帧对象生命周期与 360 帧子进程 RSS 两层验收）、`build_video_side_preview` 新链路（诊断字段与实际产出一致、`total_frames_exact`、VFR `truncated=true` 兼容语义、逐帧流式不物化整窗、编码降级 PNG 保留可见尺寸且 `decoded_frame_count` 不改 1 / 不误写 `shortfall_reason`、error payload 少帧不误写 `shortfall_reason` 且保留 `total_frames_exact` / 日志按原因措辞、帧源异常原样传播不降级 PNG 且无残留、A/B 两侧清理顺序、旧整窗链路 / 旧错误码 / `memory_budget_bytes` 参数已移除）、单帧 / 多帧 / 编码降级 / 单侧失败隔离、真实 `VideoFromFile`（含 trim）/ `VideoFromList` 端到端；2.8.0 起 payload 信封 `version=3` 兼容（VIDEO 侧字段保持 2.7.1 不变）；2.8.1 起 `get_active_trim_window()` 拒绝 `bool`、`_OrientationReader` 显式 `close()` 释放；2.9.0 起新增 `seek` 硬化 7 项（seek 后 `flush_buffers` 各一次与 `codec_context=None` 判空、seek 失败 / `flush_buffers` 失败回退顺序解码且帧与参考一致与回退 warning 一次、`BytesIO` 外部位移后回退前 `seek(0)`、回退重开 / 回退后解码失败 `decode_failed` + `seek_fallback_failed` 且新旧容器均关闭、无起点偏移不 seek/flush、合成时间轴不 seek/flush）与容量清理 2 项（`video_compare_viewer` 调用 `enforce_sequence_capacity(temp_dir, keep_run_id=None)`、异常不影响结果）。
- `tests/test_color_match.py`（55 项）：参考图对齐、重叠区自洽、强度混合、增益限幅（含 2.8.1「高增益 + 负偏置被钳制后按块均值补偿偏置、均值保持」用例）、单块 / 无重叠跳过、多 batch 与参考图广播、统一入口 Batch / List 等价（含 ComfyUI `[batch_tensor]` 形态、`strength=0` 容器保持）、重叠求解异常 / 非有限结果 / 转低精度 dtype 溢出回退恒等变换（Batch 与 List 链路、多 batch 单批失败仅透传失败批、全失败透传且提示只出现一次）、同批块尺寸与数量一致性校验、`resample_method` 校验与透传、与 Merge 共用同一几何入口的跨节点一致性、严格解包与 reference 多元素提示、List 截断仅作用于已校正块（跳过块复用原视图且不被裁）、v1 元数据拒绝、非法参数报错与注册信息；**2.9.0**：`reference` 三档逆映射矩形（T1 输出画布 / T2 `meta.coords` / T3 整数 floor-ceil）稠密扫描、T1 与 v2.8.1 逐元素一致、T2 无整图缩放 + 容差、T3 非等比 + 容差；P1-2 打磨（限幅内移混合均值、下界 + 正 / 负偏置补偿、`batch_size=2` 提示去重、float16 有限性、未限幅不调用 `_region_mean` 且部分限幅只算限幅块）。
- `tests/test_image_color_match.py`（19 项）：单图均值/标准差匹配、直方图分布匹配、参考图缩放、batch 广播与循环取帧、通道保持、强度线性混合、`strength` 非法值（NaN / inf / bool / 越界）拒绝、未知 `method` 回退、缺少参考图报错及注册信息；2.9.0 起覆盖直方图平坦区去噪（常值源单值化、全 0 源、无 tie 与旧实现 `torch.equal`、混合平坦背景无噪点且分布贴近、`strength=0.5` 线性、单像素 / 空通道）。
- `tests/test_pixel_regression.py`（40 项）：Split 纯切片与原图逐像素一致、Split → Merge 像素级往返、多 batch、极端宽高比、overlap=0 与混合模式、Batch / List 逐元素一致、Region 级 Mask（只羽化邻接边 / 1px 重叠安全 / 缓存）、映射后重叠提示（无实际重叠 / 不足 2px）、模型改变块分辨率后的 `resample_method` 缩放、无效权重 / NaN 结果报错与包围盒统计、v2 元数据校验报错、fp32 / fp16 / bf16 行为以及 List 链路不做整批 `cat` 等内存特性；2.9.0 起覆盖 Merge 校验复用（`validate_tile_info` 与 `_grid_boundary_overlaps` 调用次数 spy、公共入口仍校验、分块有限性校验与旧实现 8 种 `chunk_rows` 逐字一致）。
- `tests/test_comfy_integration.py`（12 项）：用模拟 ComfyUI `map_node_over_list` / `merge_result_data` 规则的轻量执行器导入插件真实 `__init__.py`，验证 8 个节点注册、统一 Merge / 统一 ColorMatch 的 List 声明、`AdaptiveTileMergeList` 与 `AdaptiveTileColorMatchList` 已移除、Batch / List 完整工作流逐像素一致、2x 放大链路 auto / split 重采样、旧工作流槽位与控件顺序兼容、基线示例仅 `scaled_image` 断链，以及 7 个示例工作流的节点、端口与控件数量一致性。
- `tests/test_benchmark.py`（16 项）：基准脚本用例成对、12 个用例真实张量跑通、子进程 worker JSON、`main()` 表格与 Batch/List 对比、非法参数报错及内存读取 / 格式化辅助函数；2.9.0 起覆盖 `--suite sequence` 场景 / `compress_level` 解析、小场景真实写出（重复次数、临时目录清理、指标字段）、序列 worker 子进程 JSON、`--suite sequence` 表格与 JSON 输出、缺少 Pillow 时跳过套件（`meta.skipped`）以及 `--suite all` 的 JSON 结构。

### 基准测试脚本（`scripts/benchmark.py`）

量化不同分辨率、精度下各阶段的显存峰值与耗时。每个用例在独立子进程中运行（避免进程常驻集高水位被前一个用例垫高）；CUDA 用 `torch.cuda.max_memory_allocated()` 取峰值，CPU 用进程常驻集高水位（Windows `PeakWorkingSetSize` / Linux `ru_maxrss`），输出 Markdown 表格、Batch → List 对比以及可选 JSON。脚本不随 Registry 包发布（`.comfyignore` 排除 `scripts/`）。2.9.0 起新增 `--suite sequence` PNG 帧序列写出基准（`torch` 与 ComfyUI 缩放函数改为按需加载，`sequence` 套件不依赖 torch / ComfyUI，仅需 `numpy` + `Pillow`，缺少时明确跳过且不影响 `merge` 套件）。

```bash
python scripts/benchmark.py                                     # 默认 2048x2048，fp32 + fp16，全部 12 个 merge 用例
python scripts/benchmark.py --resolutions 1024x1024,2048x2048,4096x4096
python scripts/benchmark.py --dtypes fp32,fp16,bf16 --repeats 3 --device cuda
python scripts/benchmark.py --cases infer_batch,infer_list --json bench.json
python scripts/benchmark.py --suite sequence                    # PNG 序列 4 个预设场景（compress_level=4）
python scripts/benchmark.py --suite sequence --seq-compress-levels 1,4,6,9
python scripts/benchmark.py --suite sequence --seq-scenarios seq_9x1024_rgb,64x64x3x3
python scripts/benchmark.py --suite all --json bench.json       # merge + sequence
```

- 用例：`split_*`（只切块）、`infer_*`（切块 + 用 2× 块大小的临时工作区模拟模型前向，Batch 整批持有、List 逐块持有）、`merge_*`（切块 + 拼图）、`color_reference_*` / `color_overlap_*`（切块 + 偏色 + 颜色匹配）、`pipeline_*`（完整链路）。`*_batch` 与 `*_list` 成对，脚本会自动输出 List 相对 Batch 的峰值与耗时变化。
- `--suite sequence` 场景（2.8.0 规格 §10.4 口径，去掉旧 MP4 对照）：`seq_9x1024_rgb`、`seq_9x4096_rgba`、`seq_60x2048_rgb`、`seq_300x1080p_rgb`；合成帧为 24×32 低分辨率随机图双三次放大 + 细噪声，场景内所有帧共享同一份帧数据；每场景独立子进程输出 `frames / width / height / channels / compress_level / seconds / bytes / mib / peak_rss_mib / per_frame_ms` 等指标；`--seq-scenarios` 支持 `all`、预设标签或自定义 `宽x高x通道x帧数`（通道 3 或 4，帧数 1–300），`--seq-compress-levels` 覆盖 `media_preview.SEQUENCE_PNG_COMPRESS_LEVEL`，`--seq-repeats` 重复取最快一次，`--seq-temp-dir` 指定临时工作目录（运行后清理）。
- 2.9.0 实测（RTX 5060 Ti 8GB 主机 CPU，compress_level=4，与阶段 3 基线一致）：9×1024² RGB 0.873 s / 15,819,264 B (15.09 MiB) / 峰值 RSS 90.9 MiB；9×4096² RGBA 18.547 s / 332,756,550 B (317.34 MiB) / 1067.9 MiB；60×2048² RGB 23.587 s / 413,014,740 B (393.88 MiB) / 234.7 MiB；300×1080p RGB 58.232 s / 1,029,895,800 B (982.18 MiB) / 138.1 MiB；证据归档于工作区 `artifacts/2.9.0_bench/benchmark_sequence.json` / `.log`（阶段 3 的 `compress_level` 四档对比见 `bench_sequence_compress.*`）。
- 没有 ComfyUI 环境时，缩放用 `F.interpolate` 替身（`lanczos` 映射为 `bicubic`），输出会注明，数值仅作近似参考；在 ComfyUI 的 Python 环境中运行则使用真实的 `comfy.utils.common_upscale`。
- 2.1 实测参考（RTX 5060 Ti 8GB，真实 `comfy.utils.common_upscale`，2.1.0 重跑结果与 2.0.0 一致）：
  - 4096×4096 fp16：`split` 208.6 → 96.0 MB（List −54.0%）、`infer` 546.6 → 233.7 MB（−57.2%）、`merge` 916.8 → 807.0 MB（−12.0%）、`color_reference` 496.5 → 358.9 MB（−27.7%）、`pipeline` 1142.1 → 1034.3 MB（−9.4%）。
  - 2048×2048 fp16：`infer` 136.8 → 59.1 MB、`merge` 229.3 → 201.1 MB、`color_reference` 124.6 → 90.5 MB、`pipeline` 285.7 → 259.3 MB。List 峰值始终不高于 Batch，无显存回归。

可选的真实 ComfyUI 冒烟测试（不参与 CI）：启动 ComfyUI 后运行 `python scripts/comfyui_smoke_test.py --url http://127.0.0.1:8188`。脚本会自动生成并上传测试图与测试视频，验证 2.6/2.4/2.3/2.2 节点接口（`/object_info`）、8 个节点注册、统一 `AdaptiveTileMerge` / 统一 `AdaptiveTileColorMatch` 的 `INPUT_IS_LIST`（ColorMatch 另有 `OUTPUT_IS_LIST=(True, False)`）且 `AdaptiveTileMergeList` / `AdaptiveTileColorMatchList` 已不再注册、`AdaptiveTileCompare` 的列表输入输出声明与 `fps` 配置、`AdaptiveTileVideoCompare` 的 `VIDEO` 输入输出 / `INPUT_IS_LIST` / `OUTPUT_IS_LIST=(True, True)` / 无 `fps` 控件 / `preview_start` 配置、Batch/List 链路（同一 Merge 节点）在 auto + 参考图与 overlap 模式下逐像素一致、`Split → ColorMatch(auto+参考图) → Compare(透传) → Merge` 的 Batch / List 双链路与基线逐像素一致且 Compare UI payload v3 信封 `{version:3, run_id, a, b}` 为 A 侧 PNG 帧序列（`kind:"image", format:"png_sequence"`，各帧为原始分辨率临时 PNG，`/view` 读回首末帧并与源像素比对一致，单侧帧通道非法 / 写出失败时另一侧与透传不受影响）、VIDEO 段保留 `/view` 对 MP4 返回 206 Range 且 `moov` 前置的断言、Split → 2x 放大 → ColorMatch(auto) → Merge(auto) 保留 2 倍分辨率且逐像素一致、`LoadVideo → AdaptiveTileVideoCompare(preview_start=2) → SaveVideo` 的每侧源帧率 preview payload（3 帧窗口）与 4 帧透传、损坏视频单侧预览失败时另一侧仍正常预览与透传、旧 1.x 多余输入参数被忽略、旧 `scaled_image` 槽位 3 连线被校验拒绝，以及无缩放 Split → Merge 往返还原。

GitHub Actions 的 `Tests` 工作流会在 push 到 `main`、PR 时运行三个作业，**全部通过才算通过**：`unittest` 检出固定提交的 ComfyUI 并加入 `PYTHONPATH` 后安装 CPU 版 torch、numpy / Pillow / SciPy 与 PyAV（预编译轮子内置 `libx264`），确认 `libx264` 可用后运行前端检查（`node --check web/compare_viewer.js`、`node --check web/compare_logic.js`、`node tests/test_compare_logic.js`）并用单进程 `unittest discover` 跑完全部 478 项测试（含 5 项真实 ComfyUI 契约测试，`test_video_compare.py` 95 项全部真实执行），任何用例被跳过即失败（2.9.1 起测试失败或出现跳过时，工作流会把失败用例名 / 断言摘要与跳过原因输出为 `::error::` 注解）；`comfy-contract` 只运行 5 项真实 ComfyUI 契约测试，要求 `Ran 5 tests` 且无任何跳过；`ui-smoke` 运行无头 Chrome 界面冒烟（中英文各 145/145）。

## 作者与许可

- **作者**：eyeya（GitHub: [@eyeyaya](https://github.com/eyeyaya)）
- **仓库**：https://github.com/eyeyaya/ComfyUI-AdaptiveTile
- **Registry**：https://registry.comfy.org/nodes/eyeya-adaptive-tile
- **许可**：[GNU General Public License v3.0](LICENSE)

本插件的分块公式、切块坐标与正弦羽化融合逻辑提取并复刻自 ComfyUI 原生 `SplitImageToTileList` / `ImageMergeTileList` 的行为，因此采用与 ComfyUI 一致的 GPL-3.0 许可证。感谢原工作流作者与 ComfyUI 社区的分享。
