# AdaptiveTile 2.9.2 评审整改规格（R1：容量治理生命周期与运行时边界）

本文档冻结 2.9.2（R1）中与**临时目录边界、容量治理生命周期、run_id 分组与保护交接、错误边界与数值不变量**相关的语义，作为实现、测试与 USAGE 说明的共同依据。节点接口（`INPUT_TYPES` / `RETURN_TYPES` / `INPUT_IS_LIST` / `OUTPUT_IS_LIST`）、payload v3 字段与信封、透传语义、前端交互、`fps` / `preview_start` 参数语义**均不变**；不改写已发布标签（`v2.9.0` / `v2.9.1`）。执行计划与逐项验收见工作区 `docs/design/ComfyUI-AdaptiveTile-2.9.2-评审C与G整改实施方案.md`（v0.3 冻结版）。

## 1. 常量与适用范围

| 常量 | 值 | 适用 |
|---|---|---|
| `SEQUENCE_TTL_SECONDS` | `86400`（24 h） | TTL 兜底清理 |
| `SEQUENCE_CLEANUP_INTERVAL_SECONDS` | `3600` | TTL 清理每目录节流 |
| `SEQUENCE_MAX_TOTAL_BYTES` | `2 GiB` | 容量治理总字节上限（`0` 关闭；环境变量 `ADAPTIVE_TILE_SEQUENCE_MAX_BYTES` 覆盖） |
| `SEQUENCE_MAX_RUN_GROUPS` | `16` | 容量治理组数上限（`0` 关闭；环境变量 `ADAPTIVE_TILE_SEQUENCE_MAX_GROUPS` 覆盖） |
| `SEQUENCE_CAPACITY_MIN_GROUP_AGE_SECONDS` | `60` | 容量治理新组年龄缓冲（最新组与 mtime 距今 `< 60 s` 的组不淘汰） |
| `SEQUENCE_CAPACITY_INTERVAL_SECONDS` | `60` | 容量治理每目录节流（独立节流表） |
| `SEQUENCE_PROTECT_RECENT_GROUPS` | `4` | recent 保护组数上限 |
| `SEQUENCE_RECENT_PROTECT_SECONDS` | `600` | recent 保护时间窗口（秒） |

适用文件：`media_preview.py`（保护登记、临时目录校验、TTL 清理、容量治理、公共构建入口）、`compare_viewer.py`（IMAGE 执行接入）、`video_compare_viewer.py` / `video_preview.py`（VIDEO 执行接入与 run_id 透传）。

## 2. 临时目录校验（`_validate_temp_dir`）

- 签名 `_validate_temp_dir(temp_dir) -> str | None`，任何失败返回 `None`，**永不抛出**。
- 入参只接受 `str` 或 `os.PathLike`；`os.fspath()` 返回 `bytes`、空串 / 空路径、`None`、类型错误均返回 `None`。
- 用 `os.lstat` 检查**最终分量**：路径不存在、无权限、普通文件、目录符号链接（`lstat` 得到的是链接自身而非目录）均返回 `None`。成功返回 `os.path.abspath(path)`（**不解析** symlink、不做 `realpath`）。
- 只检查最终分量：祖先目录可以是符号链接（如 macOS `/var` → `/private/var`），只要 `temp_dir` 自身是真实目录就放行。
- 三个清理 / 回滚入口统一使用返回值：`cleanup_expired_sequences()`、`enforce_sequence_capacity()`、`_cleanup_sequence_group()`；`_cleanup_sequence_group()` 校验失败时记 `logger.warning` 并直接返回，不删除、不抛出、不覆盖原始失败原因。
- 保留「只扫顶层、`is_file(follow_symlinks=False)`、文件名完整锚定匹配」规则。
- **威胁模型**：防误配置与普通目录符号链接被跟随造成的越界删除；不承诺抵御同机恶意进程在 `lstat` 与 `scandir` 之间替换目录的 TOCTOU，不引入目录 FD 级原子操作。

## 3. run_id 唯一性契约

- 每次**独立执行**（节点一次 `compare()` 运行）必须使用全新的 `uuid.uuid4().hex[:12]`（12 位小写十六进制）。
- 同一执行的 A / B 两侧、嵌套构建（节点外层 → 公共构建入口）只复用该执行的 ID；**禁止**把历史执行的 `run_id` 用作新执行的 ID。
- 公共构建入口 `build_image_sequence()` 与 `build_window_media_stream()` 只校验 `^[0-9a-f]{12}$` 格式（`build_window_media_stream()` 同时校验 `side in ("a", "b")`，非法值抛 `ValueError` 且不消费帧迭代器），不检测历史复用；直接调用方的 ID 唯一性由调用方负责。
- VIDEO 执行在 `AdaptiveTileVideoCompare.compare()` 生成一次执行级 `run_id`，A / B 两侧的 MP4 与降级 PNG 文件名共用该 ID（同一组）；**不改变 VIDEO payload v3 结构**（信封仍 `{version, a, b}`，不新增 `run_id` 字段），仅在内部以 `keep_run_id` 与保护登记使用。
- IMAGE 执行在 `compare()` 完成 A 类校验后生成 `run_id`（早于临时目录获取），该 ID 进入信封、每侧 payload、文件名、清理 `keep_run_id` 与保护登记；临时目录获取失败时非空侧的 `preview_write_failed` payload 仍带该 `run_id`。

## 4. 容量治理生命周期

### 4.1 三种保护状态

- **active run（生成中）**：进程内已登记且尚未退出的执行组（IMAGE 为本次 `run_id`，VIDEO 为本次共享执行组 ID）。**TTL 清理与容量治理都不得删除 active run 的文件**；保护期内不因时间长短失效（进程崩溃则登记随进程消失，不落盘）。由 `protect_sequence_run(group_id)` 上下文管理器维护，计数式可重入：嵌套进入只加计数，退出减计数、归零释放、异常路径同样释放；非法 ID 直接透传不登记。
- **recent preview（最近发出）**：进程内最近 **4 组**且发出时间在 **600 秒**内的已发出预览组。**仅容量治理跳过**；超过数量或时间窗口即回到普通候选。
  - 由 `note_issued_sequence_group(group_id, *, now=None)` 登记；重复登记刷新位置与时间（等价 `move_to_end`）；超过 4 组时从最旧淘汰；登记时清理 `age < 0`（时钟回拨，视为不受保护）或 `age > 600` 的过期项；边界 `age == 600` 仍受保护。
  - **TTL 清理完全不看 recent 身份**：recent 组在 TTL 判定中与普通组相同（仍受 active 与 `keep_run_id` 保护）。因此不存在「recent 让文件超过 24 h 仍不被回收」。
  - 公共构建入口直接调用时不登记 recent（底层不知道是否已向前端发出）；`note_issued_sequence_group()` 只由节点在 payload 组装完成后调用。
- **普通候选**：未被上述任一状态、`keep_run_id`、最新组或 60 s 年龄缓冲保护的组。

### 4.2 TTL 清理（`cleanup_expired_sequences`）

- 删除条件：顶层普通文件、文件名完整匹配三类候选（新 PNG 序列 `adaptive_compare_<run_id>_<a|b>_<4+ 位序号>.png`、VIDEO MP4、遗留 PNG）、`mtime < now - ttl_seconds`，且不属于 active run、不匹配 `keep_run_id`（`_sequence_file_run_id(name) == keep` 精确组匹配）。
- **不检查 recent**；入口顺带清理过期 recent 登记。
- 每 `temp_dir` 目录最多每 `SEQUENCE_CLEANUP_INTERVAL_SECONDS`（3600 s）扫描一次；仅在 `scandir` 成功完成后记录节流时间；`reset_sequence_cleanup_throttle()` 重置（清空节流表与 recent 登记，不清 active）。
- 永不抛出；单个文件失败仅 warning 继续。

### 4.3 容量治理（`enforce_sequence_capacity`）

- 分组：从文件名解析 12 位十六进制 `run_id` 作为组键，同组包含 A / B 两侧、全部帧以及同 `run_id` 的 MP4 / 降级 PNG。
- 触发：组总字节超过 `max_total_bytes`（默认 2 GiB）或组数超过 `max_run_groups`（默认 16）；任一为 `0` 即关闭该维度。环境变量非法值 warning 一次后回落常量。
- 淘汰顺序：按组最新 `mtime` 从旧到新整组删除，直到满足上限或无组可删。
- **可淘汰条件**（全部满足）：非 active、非窗口内 recent、非 `keep_run_id`、非最新组、组最新 `mtime` 距今 ≥ 60 s。
- **保护交接无空窗**：IMAGE 与 VIDEO 都在 `with protect_sequence_run(run_id):` 退出**之前**调用 `note_issued_sequence_group(run_id)`，保证 active 释放后立即由 recent 接续保护（顺序由单测断言：note 调用时该组处于 active，退出后进入 recent）。
- **节点接入顺序**：A 类校验 → 生成 `run_id` → 获取临时目录（失败不抛，`temp_dir = None`）→ 进入 `protect_sequence_run(run_id)` → 两侧构建（公共构建入口内部再次计数式进入保护）→ 清理 / 容量治理（包 try，仅 warning）→ 组装 payload → `note_issued_sequence_group(run_id)` → 退出保护。`temp_dir is None` 时跳过清理 / 容量调用。
- **软上限**：全部可删组删完后仍超限时只 `logger.warning`，不删除受保护组，由 24 h TTL 兜底。
- **部分删除失败**：best-effort；失败文件仅 warning，下一次清理重新扫描补删；不抛出、不影响节点结果。
- **前端边界**：预览文件被提前回收时前端按既有约定置该侧 `stale` 并禁用下载（2.8.0 已实现），不新增前端协议。

### 4.4 并发边界（锁快照非原子屏障）

- 保护状态由 `_SEQUENCE_PROTECT_LOCK` 保护；`_sequence_protection_snapshot(current, *, include_recent)` 在锁内一次性拷贝 active / recent 集合并清理过期 recent 登记，**随后释放锁**；`scandir`、`stat`、`os.remove` 均在锁外执行，I/O 期间不持锁。
- 快照与删除**不是原子屏障**：快照之后其他线程新登记的 active / recent 不影响本次扫描结果。该窗口由「每次独立执行使用全新 `run_id`、不复用历史 ID」契约与 60 s mtime 缓冲兜底（新 ID 尚无旧文件，刚落盘文件受 60 s 年龄缓冲保护），不宣称消除所有竞态。

### 4.5 多进程已知限制

- active / recent 均为**进程内内存状态**。多个 ComfyUI 进程共享同一临时目录时，进程 B 看不到进程 A 的 active 登记；若进程 A 生成预览超过 60 s 且其文件满足其他淘汰条件，进程 B 的容量治理仍可能删除它。
- **60 s mtime 只是时间缓冲，不是跨进程 active 保护**；不引入跨进程锁或共享登记文件。USAGE 按此措辞写明。

## 5. IMAGE 错误边界（摘要）

- 校验优先级固定：① 标量参数（`fps` / `preview_start`）→ ② 顶层容器与 dtype 校验 → ③ 生成 `run_id` → ④ 获取临时目录（失败不抛）→ ⑤ 单侧规范化与构建。A 类契约错误一定先于预览基础设施错误抛出。
- 嵌套深度：根容器深度 0，每进入一层 list / tuple +1；**64 允许、65 拒绝**；活动路径 `id()` 集合检测循环（非循环 DAG 复用同一子容器允许）；`RecursionError` 统一转换为 `ValueError`。循环 / 过深映射单侧 `preview_failed`，固定文案分别含「存在循环引用」「过深（上限 64 层）」；其他 `ValueError` 不冒充循环 / 过深，payload 消息为「预览输入解析失败：…」并写日志。
- 顶层 dtype：shape 为 3 / 4 维且带 `.dtype.kind` 时要求 `kind in ("b","i","u","f")`（`torch.dtype` 无 `.kind` 不误伤）；不满足为 A 类 `ValueError`。list 内非法帧与伪 Tensor 转换异常由 `frame_to_uint8()` 包装为 `PreviewFrameError`，映射单侧 `preview_frame_invalid`。
- 零尺寸帧（`height <= 0` 或 `width <= 0`）在写出前拒绝为 `preview_frame_invalid`；空 batch 保持 0 帧语义。
- `temp_dir is None`：空侧 `empty`，非空侧 `preview_write_failed`（通用消息「无法获取临时目录，无法写出预览文件」，不含异常路径，仍带 `run_id`），不调用 `build_image_sequence`、不调用清理 / 容量、不登记 recent。

## 6. 数值与显存不变量（摘要）

- `_axis_blend_weights()` 始终在 CPU 以 `torch.float64` 计算一维曲线后 `.to(device=device, dtype=dtype)`；无邻接边恒 `1`。
- `accum_dtype = torch.promote_types(input_dtype, torch.float32)`，只可能为 `float32` / `float64`；`_validate_accum_dtype(device, accum_dtype)` 拒绝 `(mps, float64)` 抛 `ValueError`，其余组合放行。
- Merge 归一化不变量：`canvas.dtype == weights.dtype == accum_dtype`；`canvas.div_(weights)` 后 `merged = canvas if canvas.dtype == dtype else canvas.to(dtype)`，消除一份整画布等大临时张量；测试参考值来自独立张量 `(canvas_ref / weights_ref).to(dtype)`。
- `_histogram_match_frame()` 仅在设备类型为 `mps`（`_needs_cpu_float64`，测试可 patch）时对分位索引生成、全同值均值与 tie 分组走 CPU `float64` 回退，结果搬回源设备与目标 dtype；CPU / CUDA 路径不变。
- **验收口径**：MPS 仅以 CPU 模拟分支验证逻辑与数值路径，**未在真实 MPS 硬件验证**；不表述为「MPS 验证通过」。

## 7. 测试映射（摘要）

| 规格点 | 测试 |
|---|---|
| 临时目录校验、目录符号链接回滚拒绝、无效路径 warning | `tests/test_media_preview.py::TestTempDirBoundary` |
| active / recent、嵌套计数、TTL 不看 recent、600 s 窗口、时钟回拨、reset、keep 精确匹配、VIDEO 共享组、多线程 | `tests/test_media_preview.py::TestSequenceProtection` |
| 伪 Tensor 转换、零尺寸帧 | `tests/test_media_preview.py::TestFrameConversionHardening` |
| 循环 / DAG / 深度 63/64/65、`RecursionError` 分类、临时目录失败、A 类优先、顶层 dtype、note 在 active 内 | `tests/test_compare_viewer.py::TestCompareViewerErrorBoundaries` |
| VIDEO 共享 run_id 透传、命名、非法参数、单帧 / 降级 PNG、`compare()` 调用契约 | `tests/test_video_compare.py::TestVideoSharedRunIdContract` 等 |
| MPS 分支与常规路径逐位一致 | `tests/test_image_color_match.py::TestMpsCpuFloat64Fallback` |
| CPU float64 权重曲线、`_validate_accum_dtype`、原地归一化独立参考、输出 dtype | `tests/test_pixel_regression.py::TestMergeDtypeAndWeightsCompat` |
| 基准（权重曲线数值 / 开销、Merge 显存前后） | 工作区 `scripts/bench_2_9_2/bench_r1_5_6.py` → `artifacts/2.9.2_bench/axis_blend_weights_and_merge_memory.json` |
