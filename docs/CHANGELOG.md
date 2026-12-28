# 更新日志（归档：v2.4.2 及更早版本）

当前版本的更新日志见 [README.md](../README.md#更新日志)；本文件保留 v2.4.2 – v1.0.0 的历史记录。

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
