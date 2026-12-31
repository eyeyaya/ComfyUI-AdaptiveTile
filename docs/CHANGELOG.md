# 更新日志（归档：v2.9.0 及更早版本）

当前版本的更新日志见 [README.md](../README.md#更新日志)（2.9.1 起 README 仅保留近期版本摘要）；本文件保留 v2.9.0 – v1.0.0 的完整记录。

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

### v2.4.2

媒体格式边界与稳健性修正（`media_preview.py`、`adaptive_tile.py`、`tile_color_match.py` 及测试；前端、payload v2 结构、节点接口与分块几何均不变）。

- **RGBA / 灰度 + Alpha 视频预览**：多帧 MP4 预览把带 Alpha 的帧按黑底预乘合成（全透明 → 黑、半透明按比例变暗），不再直接丢弃 Alpha 导致透明像素显示为原色；单帧 PNG 与降级 PNG 继续保留原始 Alpha（2 通道存为 `LA`、4 通道为 `RGBA`），原 2 通道输入在单帧 PNG 中被误降为不透明灰度的问题一并修正。
- **奇数画布与缩小几何回归**：补充可见像素、补边（≤1px 边缘复制）、主体居中 / 黑边对称与 A / B 同源画布预览尺寸一致性的测试；常规尺寸下奇数补边带来的宽高比相对误差 < 0.2%，前端缩放 / 平移与角标仍按元数据可见尺寸计算。
- **Merge 提示更准确**：`split` 回退缩放与 `auto` 取整对齐分别说明，并附带实际重采样的块数（如 `7/9 块重采样 lanczos`）。
- **ColorMatch 稳健性**：`_overlap_transform` 校验同批块尺寸与数量一致；线性方程组求解异常、返回非有限值，或解在转回输入精度（如 `float16`）时溢出为 `inf`，均回退恒等变换并在 `info` 提示「重叠区线性求解失败，已回退为恒等变换」，不中断工作流；List 链路仍返回列表、多 batch 仅失败批原样透传且提示只出现一次。
- 测试更新到 **271 项**（`tests/test_media_preview.py` 42 项、`tests/test_color_match.py` 44 项，后者含 List / 多 batch 回退与低精度溢出回退 5 项）；真实 ComfyUI 0.50.0 冒烟 10 项全部通过，并额外验证 RGBA 多帧视频预览（透明区黑底合成）与编码失败注入后降级 PNG（`RGBA` / `LA` 保留 Alpha）。

### v2.4.1

对比查看节点 `AdaptiveTileCompare` 的界面与交互微调（仅前端 `web/compare_viewer.js`，Python 接口、payload v2 结构、分块 / 拼图 / 颜色匹配与视频编码均不变）。

- **`fps` 移入工具栏**：隐藏原生 `fps` 参数行，改由工具栏右侧紧凑的 `fps` 输入框编辑（1–60，默认 24；回车或失焦生效，非法值自动还原）；值仍写回节点控件并进入 API prompt，修改后需重新运行工作流生成新预览。
- **循环默认开启**：播放器初始即为循环开启（播到末尾自动回绕），重新载入工作流或刷新页面后恢复开启。
- **点击预览区切换播放**：存在可播放视频时，左键单击预览区（视频画面）切换播放 / 暂停；按下到抬起位移超过 4px 的拖动（平移、拖分割线）不会误触，角标内按钮与播放条控件不触发。
- **播放条不跳动**：时间码与帧号标签使用等宽数字并固定最小宽度（`15ch` / `7.5ch`），播放中帧号位数变化不再撑动时间轴与按钮位置。
- **角标不显示帧率**：视频角标只显示 `宽 × 高`（截断时追加 `帧数/总数`），悬停提示中也移除帧率。
- 测试更新到 **249 项**（`tests/test_compare_viewer.py` 24 项；2.4.2 扩充为 271 项），无头 Chrome 交互验证 20/20 通过（原生 `fps` 行隐藏、输入回写与非法还原、循环默认开启、点击 / 拖动区分、播放条各帧宽度稳定、角标无帧率）。

### v2.4.0

对比查看节点 `AdaptiveTileCompare` 新增**多帧视频预览与同步播放器**（仅扩展 IMAGE 序列，节点输入 / 输出与透传语义不变；原生 `VIDEO` 对比留待后续版本）。

- **单帧 PNG，多帧 MP4**：1 帧仍生成 PNG 静态预览；2 帧及以上按新参数 `fps`（默认 24，范围 1–60，仅影响预览）编码为 H.264 / `yuv420p` / `+faststart` 的临时 MP4，不再使用「最多 10 帧 PNG 逐帧翻页」。
- **预览上限**：最多 `min(总帧数, 300, floor(30 × fps))` 帧；超出时截断并在界面提示「仅预览前 N/M 帧」。
- **混合尺寸与超大画布**：不同尺寸帧统一到最大画布（黑色背景、整数像素居中，不缩放不裁切）；源画布长边超过 `MAX_PREVIEW_EDGE = 2048` 时仅在视频预览链路按长边等比缩小，透传输出、单帧 PNG 与降级 PNG 保持原始分辨率。
- **编码失败降级**：缺少 PyAV / `libx264` 或编码失败时降级为首帧 PNG 并提示「视频预览不可用，已显示首帧」，不影响透传输出。
- **前端媒体层与播放器**：每侧复用一个 `<video>`，复用现有滑动 / 左右 / 上下三种对比模式与 Alt+滚轮缩放、左键平移；支持播放 / 暂停、时间轴同步定位、逐帧步进、0.5× / 1× / 2× 速度、循环开关。两侧同时存在时以 A 为主时钟按时间同步，偏差超过半帧（按各自 fps 计算）才校正；时长不一致时时间轴取较长一侧，较短一侧停在末帧。
- **错误分层与生命周期**：区分 `stale`（预览文件失效）、`runFailed`（上游执行失败）、`mediaError`（文件存在但浏览器无法解码 / 播放）与编码降级提示；继承 2.3.1 的「预览不持久化、断线清理、加载失败丢弃对应侧」。
- **当前帧下载**：图像侧仍下载原始 PNG；视频侧从当前播放画面导出 PNG（来自视频预览，非无损原始帧）。
- payload 升级为 v2（逐侧 `kind`：`empty` / `image` / `video` / `error`），新前端向后兼容 v1 `images` 结构；旧前端不兼容 v2 payload。
- 测试扩充到 **248 项**（新增 `tests/test_media_preview.py` 28 项，重写 `tests/test_compare_viewer.py` 为 23 项）；无头浏览器真实 Chrome 验证 145 项全部通过（含真实 MP4 播放与同步、时间轴拖动、逐帧步进、循环、三模式布局、下载当前帧、断线清理、`stale` / `mediaError` 错误分层）；真实 ComfyUI 0.50.0 冒烟测试 10 项全部通过（含 payload v2 校验、`/view` 返回 206 Range 与 `moov` 前置）。

### v2.3.1

对比查看器 `AdaptiveTileCompare` 的预览生命周期与视觉修正（仅前端 `web/compare_viewer.js`，Python 接口、payload 结构、分块 / 拼图 / 颜色匹配算法均不变）。

- **预览只在当前会话有效**：不再把预览 payload 写入工作流节点 properties；重启 ComfyUI 或重新打开工作流时不再加载已失效的 temp 图片（不再出现假帧数 `1/6`、可点下载与 404 破图）。打开旧工作流时会自动清除历史遗留的 `adaptive_compare_payload_v1` 属性。
- **接线 / 断线即清理**：`image-a` / `image-b` 任一连接状态变化都会清空对应侧预览与帧索引；断开后回到正确的空态，只断一侧时保留另一侧现有预览。
- **图片加载失败降级**：预览临时文件失效时丢弃该侧元数据并隐藏图片，改为无背景的小字提示「预览已失效，请重新运行工作流」；只清失败侧，不遮挡另一侧正常图像，也不再出现半透明错误遮罩面板。
- **去除放大后的圆角框**：`.atc-stage` 移除圆角裁剪，三种模式在 1× 与 Alt+滚轮放大后都不会出现圆角方框或灰色底板。
- **空态文案与运行失败提示**：待运行文案改为「已接线，运行工作流后显示预览。」；监听 `execution_error` / `execution_interrupted` / `execution_start` / `execution_success`，本轮运行失败且本节点未产出预览时，空态提示「上次运行未生成预览，请检查上游节点（如 Load Image）。」，下一次运行开始或成功后清除。
- 测试扩充到 **214 项**（新增对比查看器前端生命周期契约测试 3 项）；无头浏览器静态 UI 验证 69 项全部通过（旧属性清理、断线清理、加载失败侧隔离、执行失败提示、三种模式放大后无圆角）。

### v2.3.0

**分块颜色匹配统一为单节点 `AdaptiveTileColorMatch`**（节点总数 8 → 7）：删除 `AdaptiveTileColorMatchList`，统一节点同时接收 Batch 与逐块 List 输入，不再需要按链路选择两个颜色匹配节点。真实 ComfyUI 探针与冒烟测试已验证 Batch / List 输出形态等价，数值结果与旧两个节点逐像素一致。

**破坏性变更与迁移**

- **删除 `AdaptiveTileColorMatchList`**：旧工作流中的该节点会显示为缺失，请替换为 `AdaptiveTileColorMatch` 并重连端口（与 2.1.0 删除 `AdaptiveTileMergeList` 一致）。
- **`AdaptiveTileColorMatch` 改为统一入口**：声明 `INPUT_IS_LIST = True`、`OUTPUT_IS_LIST = (True, False)`，与统一 `AdaptiveTileMerge` 保持一致：
  - Batch 链路（`AdaptiveTileSplit` 输出 `[batch_tensor]`）：按整批计算，返回 `[校正后整批张量]`；下游普通节点仍只执行 1 次，接 `AdaptiveTileMerge` 结果不变。
  - List 链路（`AdaptiveTileSplitList` 输出 `[tile1, tile2, ...]`）：按块视图计算（不 `cat` 整批），返回逐块 list 供 `AdaptiveTileMerge` 拼接，保留低峰值显存路径。
  - 单块 List（`[tensor]`）与 Batch 无法区分，两者数值结果一致，统一按 Batch 处理。
  - 直接 Python 调用：裸张量进 → 张量出（保持旧 Batch 调用语义），list 进 → list 出；传入 `[batch_tensor]` 时返回 `[out]`。
- **单值输入严格解包**：`tile_info`、`method`、`strength`、`reference`、`output_scale`、`resample_method` 与 Merge 共用 `node_utils.unwrap_single_input()`；`reference` 接入多元素 List（例如 `AdaptiveTileSplitList` 的 `tiles`）时会报错并在信息末尾提示接法（接普通 IMAGE 输出，或先经 `AdaptiveTileMerge` 拼回整图），不会静默取第一张。

**主要改进**

- `node_utils.unwrap_single_input()` 新增可选 `hint` 参数，仅多元素报错时追加字段专属的处理建议。
- 测试扩充到 **211 项**（更新 ColorMatch 严格解包 / Batch-List 等价 / 注册信息测试，新增 ComfyUI Batch 形态 `[tensor]`、`strength=0` 容器保持、裸张量直调与 `node_utils` hint 测试）；真实 ComfyUI 0.49.0 冒烟测试 10 项全部通过（7 个节点，统一 ColorMatch 的 `INPUT_IS_LIST` / `OUTPUT_IS_LIST` 声明与 `AdaptiveTileColorMatchList` 已移除检查，Batch / List 两条链路逐像素一致）。

### v2.2.1

对比查看器 `AdaptiveTileCompare` 的交互与视觉优化（仅前端 `web/compare_viewer.js`，Python 接口、payload 结构、分块 / 拼图 / 颜色匹配算法均不变）。

**主要改进**

- **两侧列表联动翻页**：两侧都是多帧列表时默认「联动」——点任一侧 `‹ ›` 两侧同步翻页；工具条在模式控件与复位按钮之间新增「链条图标 + 联动 / 独立」开关（仅两侧都 >1 帧时显示）。联动采用共享逻辑游标：帧数不等时短边停在末尾不提前后退，回翻完全可逆；关闭联动后两侧独立切换，重新开启时 B 对齐 A 当前帧；切换状态持久化到节点属性。
- **重跑保留当前帧**：执行后若某侧预览帧数未变，保留当前帧不跳回第 1 帧；联动状态下任一侧帧数变化时两侧一起归 0，避免游标错位。
- **角标统一与可读性**：三种双图模式统一使用「名称 + 尺寸 + 翻页器 + 下载图标」一体的紧凑毛玻璃胶囊（半透明深底 `rgba(17,19,24,.72)`、`backdrop-filter` 轻模糊、细描边与阴影），保证在任意亮暗图片上都清晰可读。位置：滑动模式 A 左上 / B 右上，左右模式 A 左上 / B 右上，上下模式两侧左上；滑动模式被遮挡的一侧角标随露出面积渐隐，最低保持 65% 明度且仍可操作。
- **下载与控件整理**：删除独立的双下载按钮行（预览区高度增加 32px），下载图标内联到各自角标末尾；翻页器在联动 / 独立两态几何完全一致，仅以明度区分，切换时不位移。
- **去除分屏灰色底板**：左右 / 上下模式不再用 `.atc-split` 的整块浅色背景充当分隔线，改为 1px `::after` 细线，透明留白区不再出现多余的灰色圆角矩形；上下模式图片之间不再有 caption 灰带。
- 全量测试保持 **208 项**（本次未改 Python 逻辑）。

### v2.2.0

小幅功能更新：**图像对比查看节点 `AdaptiveTileCompare` 同时支持 Batch 批次与 List 逐块列表**，不新增第二套节点，也不改分块几何、拼图与颜色匹配算法。

**主要改进**

- **Compare 支持列表（`INPUT_IS_LIST = True`）**：`image_a` / `image_b` 两侧都可接单图、批次或 List 链路的逐块列表；列表项可以是不同尺寸、也可以自带多帧，预览时按帧展平，仍只转换并保存前 10 帧（`MAX_BATCH_PREVIEWS`），总帧数只按张量 `shape` 统计。两侧各自独立切换帧，不再强制配对。
- **输出保持原样透传（`OUTPUT_IS_LIST = (True, True)`）**：直接返回输入容器，不 `cat`、不 `clone`。Batch 上游仍以单批张量传给下游（普通节点只调用 1 次）；List 上游原样以列表传给下游（下游按块执行）；未连接的一侧返回 `[None]`，两侧都未连接返回 `([None], [None])`；空列表原样透传。
- **前端无改动**：节点内 UI payload 结构保持 `{version: 1, a, b}`，现有对比查看器、帧选择器与下载逻辑直接复用。
- 测试扩充到 **208 项**（`tests/test_compare_viewer.py` 新增 7 项：List 展平与总帧数、Batch / List 预览等价、>10 帧截断与混合尺寸、嵌套 list / None 跳过、空列表与非法秩、输入规范化、0 帧批次）；真实 ComfyUI 0.49.0 冒烟测试 10 项全部通过，新增 `Split → ColorMatch(auto+参考图) → Compare(透传) → Merge` 的 Batch / List 双链路逐像素一致检查（Compare UI payload A 侧帧数等于块数 6、B 侧 1 帧）。

### v2.1.0

在 2.0 统一几何契约上做接口收敛与提示增强，不改几何算法、羽化数学与 ColorMatch 输出语义；**不提供旧节点别名或工作流迁移脚本**。

**破坏性变更**

- **Merge 统一为单节点 `AdaptiveTileMerge`**：删除 `AdaptiveTileMergeList`（节点总数 9 → 8）。`AdaptiveTileMerge` 声明 `INPUT_IS_LIST = True`，同时接收 Batch 链路（`[batch_tensor]`）与 List 链路（`[tile1, tile2, ...]`），数值结果等价，输出始终是单张拼合图（可直接接 `Preview Image` / `Save Image`）。旧工作流中的 `AdaptiveTileMergeList` 请直接替换为 `AdaptiveTileMerge` 并重连端口。
- **单值输入严格解包**：`AdaptiveTileMerge` 与 `AdaptiveTileColorMatchList` 共用 `node_utils.unwrap_single_input()`。`tile_info`、`blend_mode`、`feather_strength`、`output_scale`、`resample_method`（以及 ColorMatchList 的 `method`、`strength`、`reference`）在 `INPUT_IS_LIST` 下会收到 ComfyUI 包装的单元素 list：`[v]` 解包为 `v`、`[]` 使用默认值（`tile_info` 空 list 报错、`reference` 空 list 视为未接入）、多元素 list 直接报错而不再静默取第一个；`tiles` 保留完整 list，由输入解释逻辑区分 Batch 张量与逐块 list。
- **Split 窄重叠提示**：名义 `0 < overlap < 4px` 时，`info` 提示「重叠区域较窄（Npx），接缝羽化可能受限。建议增大 base_overlap，或减小 overlap_div_x / overlap_div_y。」
- **Merge 映射后重叠提示**：按 `tile_info` 的行列网格邻接统计映射后的实际重叠（水平边界只统计 X 重叠、垂直边界只统计 Y 重叠），`info` 区分「映射后无实际重叠，接缝羽化未生效」与「映射后实际重叠不足 2px，接缝羽化已退化为均值融合」。

**主要改进**

- 新增 `node_utils.py`（严格单值解包 + 共享参数校验）与 `tile_geometry.actual_overlap_stats()` / `_grid_boundary_overlaps()`：羽化边判定与 `info` 提示共用同一网格邻接重叠数据源；`validate_option()` / `validate_unit_interval()` 统一 Merge 与 ColorMatch 的非法参数判定与报错。
- `AdaptiveTileColorMatch` / `AdaptiveTileColorMatchList` 保留 Batch / List 双入口与输出语义，仅统一解包与校验实现；List 链路仍按块视图处理。
- 测试扩充到 **201 项**（新增 `tests/test_node_utils.py`，补充重叠统计、提示文案、严格解包与 Batch / List 行为回归）；真实 ComfyUI 0.49.0 冒烟测试 9 项全部通过（含统一 Merge 的 `INPUT_IS_LIST` 与 `AdaptiveTileMergeList` 已移除检查）；CUDA 基准（2048 fp32/fp16、4096 fp16）与 2.0.0 一致，无显存回归。

### v2.0.0

2.0 是一次架构重构：**AdaptiveTile 只负责分块几何、分块元数据（`tile_info`）与图像重建**，不再负责模型输入尺寸适配。Split 只做纯切片，Merge 只根据原始块几何与模型输出尺寸做几何重建；Resize / Pad / 模型 / 几何恢复等「模型适配器」由外部节点负责。

**破坏性变更与迁移**

- **Split / SplitList 改为纯切片**：删除 `align`、`min_tile_size`、`target_tile`、`target_megapixels`、`upscale_method` 与 `scaled_image` 输出。输出固定为 3 个槽位：`tiles`、`tile_info`、`info`。每个切片与原图对应坐标区域逐像素一致，不再对齐、缩放或输出整图。
- **`tile_info` 升级到 v2**：只保留纯几何白名单字段（`version`、`source_width`、`source_height`、`tile_width`、`tile_height`、`overlap`、`batch_size`、`actual_cols`、`actual_rows`、`tile_count`、`coords`）；`proc_*`、`target_tile`、`upscale_method` 等字段移除。旧 v1 元数据会被直接拒绝并提示重新运行 Split。
- **Params 删除 `align` / `min_tile_size`**：输出仍保留 10 个槽位，索引 3/4 改名为 `deprecated_proc_width` / `deprecated_proc_height`（恒返回 0），`cols` / `rows` / `tile_count` / `planned_grid_cells` / `info` 槽位与顺序不变，旧连线不会错位。
- **Merge / MergeList / ColorMatch / ColorMatchList 新增 `resample_method`**（默认 `lanczos`，追加在参数末尾）；`output_scale` 保留 `split` / `auto`，改为共享统一几何入口（`tile_geometry.resolve_output_geometry`）：统一标量倍率、half-up 全局坐标映射、按 Region 独立缩放。
- **旧工作流迁移**：
  - Split 的 `scaled_image` 连线请改接原图（`LoadImage` 输出）；`examples/05` 已改写。
  - 需要对齐 / 缩放 / 固定输入分辨率时，在 Split 与模型之间接外部适配器（如 `ImageScale` / `Pad` / 模型专用适配器），并在模型之后把输出恢复到与原始块几何对应的尺寸再接入 Merge。
  - UI 格式旧工作流的旧控件前缀位置不变，前端会为新增尾部控件补默认值；API 格式旧 prompt 需补上新增的必填控件 `resample_method`（旧版可能也未带 `output_scale`），否则 ComfyUI 在提交阶段报 `required_input_missing`。

**主要改进**

- 新增纯 Python 几何模块 `tile_geometry.py`：`map_coord()` 全局唯一 half-up 取整入口、`resolve_uniform_scale()` 最小二乘统一标量倍率（2px 容差，超差明确报错）、两层 `tile_info` 校验（结构字段 + 逐行逐列覆盖扫描）、`resolve_output_geometry()` 统一输出 `mode / scale / out_w / out_h / out_coords / regions / has_actual_overlap`。
- **Merge 重构**：按每块自己的 Region 尺寸缩放（不再先缩到统一 `out_tile` 再裁剪，消除映射取整造成的 1px 空隙）；Mask 按 Region 生成并缓存，只为**实际邻接**的边羽化（图像外边界权重 1；实际重叠 < 2px 的边界不羽化，避免两端权重为 0 的正弦衰减）；移除 `clamp(min=1e-5)`；FP32 累加后严格检查权重 `> 0` 且有限，失败时报告无效像素数与包围盒并抛 `ValueError`。
- **ColorMatch 重构**：与 Merge 共用同一几何入口，不再自行计算倍率与坐标；输出块尺寸恒等于输入块尺寸；`resample_method` 用于参考图缩放与 Region 目标尺寸适配。
- 测试扩充到 **174 项**（新增 `tests/test_tile_geometry.py` 43 项，重写像素回归与集成测试）；真实 ComfyUI 0.49.0 冒烟测试 9 项全部通过；CUDA 基准覆盖 2048×2048 fp32/fp16 与 4096×4096 fp16。

### v1.3.1

配合放大模型的校验与提示增强：

- **倍率一致性校验**：`output_scale=auto` 要求横纵放大比例一致（允许模型输出取整造成的 2 像素以内误差）；若模型改变了块宽高比，会明确报错，避免静默拼接出非等比拉伸的图像。拼图与分块颜色匹配节点共用该逻辑。
- **非正方形块提示**：设置 `target_tile` 且实际块非正方形时，split 的 `info` 会提示块被拉伸为 `target_tile × target_tile`（可能影响纹理 / 形状），需结合实际图像验证。
- **测试**：新增非等比倍率报错、像素取整容差、非正方形 + `target_tile` 的 auto 回归测试，全量 114 项。

### v1.3.0

配合放大模型保留分辨率（贯穿分块 / 拼图 / 颜色匹配三类节点）：

- **新增 `target_tile` 参数**：切图节点（`AdaptiveTileSplit` / `AdaptiveTileSplitList`）在送入模型前可把每块缩放到指定边长，配合放大模型推理。
- **新增 `output_scale` 参数**：拼图节点（`AdaptiveTileMerge` / `AdaptiveTileMergeList`）与分块颜色匹配节点（`AdaptiveTileColorMatch` / `AdaptiveTileColorMatchList`）新增下拉选项 `split`（默认，保持原行为，输出原始分块尺寸）与 `auto`（推荐，按模型链实际放大比例自动还原，保留放大模型后的分辨率）。
- **颜色匹配适配**：颜色匹配输出尺寸恒等于输入块实际尺寸，`output_scale` 只影响参考图缩放与裁切坐标，配合放大模型后也能正确做颜色匹配。

### v1.2.1

修复、内存优化与校验增强（不改变节点接口与工作流兼容性）：

- **修复**：多 batch 拼图时逐块写入会广播到所有帧（串帧），导致所有帧被同一块内容覆盖；现在每帧独立写入各自的槽位。
- **修复**：FP16 / BF16 下 sine 羽化四角权重可能下溢为 0 产生黑角；画布与权重累加改用 FP32，完成后再转回输入精度。
- **内存优化**：List 链路按逐帧 `[1,H,W,C]` 视图处理，不再整批 `cat`；拼图逐块累加；颜色匹配只为实际校正的块分配新张量、跳过的块复用输入视图；模型链改变块分辨率时逐块缩放。
- **校验增强**：`tile_info` 增加 `version` 字段（当前为 `1`），拼图与颜色匹配共用统一校验（缺字段、类型错误、坐标越界、几何不一致、版本不兼容都会报错并指出字段名）；拒绝非浮点 `IMAGE` 张量；拼图校验 `blend_mode` / `feather_strength` 非法值；分块颜色匹配不再静默回退未知 `method` 或钳制越界 `strength`。
- **测试与 CI**：新增像素级回归测试、ComfyUI 调用规则集成测试与基准脚本测试，全量 104 项；GitHub Actions 自动运行，任何用例被跳过即判失败。
- **基准脚本**：新增 `scripts/benchmark.py`（不随 Registry 包发布），在独立子进程中对比 Batch / List 各阶段峰值显存与耗时。
- **文档**：补充 `docs/USAGE.md`（查看器交互、颜色匹配选型与 FAQ）与基准测试说明。

### v1.2.0

- 新增分块颜色匹配 `AdaptiveTileColorMatch` / `AdaptiveTileColorMatchList`（参考图对齐 `reference` 与重叠区自洽 `overlap`）。
- 新增单图颜色匹配 `AdaptiveTileImageColorMatch`（`mean_std` 均值/标准差与 `histogram` 直方图匹配）。
- 新增示例工作流 `05_tile_color_match.json`、`06_image_color_match.json`，新增 `docs/USAGE.md`。

### v1.1.0

- 新增图像对比查看节点 `AdaptiveTileCompare`：滑动 / 左右 / 上下三种模式、Alt+滚轮缩放、左键拖动平移、当前帧 PNG 下载、批次切换、状态持久化与独立复位按钮。

### v1.0.1

- 补充 README 说明与示例工作流。

### v1.0.0

- 初始版本：自适应分块参数计算、切图 / 拼图（Batch 与低显存 List 链路）、正弦羽化融合。
