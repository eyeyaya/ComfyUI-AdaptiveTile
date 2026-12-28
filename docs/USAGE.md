# Adaptive Tile 使用说明与交互细节

本文档补充 [README](../README.md) 里没有展开的操作细节，重点说明**图像对比查看器的手势 / 快捷键与列表支持**、**2.4 多帧视频预览与同步播放器**、**两种颜色匹配节点的适用场景与参数含义**、**2.0 迁移指南、2.1 升级、2.2 对比节点列表支持、2.2.1 界面优化、2.3 颜色匹配统一入口、2.3.1 预览生命周期修正与 2.4.2 媒体边界修正**，以及常见问题的排查方式。适用于插件 2.4.2（各版本变更见 [README 更新日志](../README.md#更新日志)，接口与工作流迁移见 [§6](#6-20-迁移指南)）。

## 目录

- [1. 图像对比查看（AdaptiveTileCompare）交互说明](#1-图像对比查看adaptivetilecompare交互说明)
- [2. 分块颜色匹配（AdaptiveTileColorMatch）](#2-分块颜色匹配adaptivetilecolormatch)
- [3. 图像颜色匹配（AdaptiveTileImageColorMatch）](#3-图像颜色匹配adaptivetileimagecolormatch)
- [4. 示例工作流说明](#4-示例工作流说明)
- [5. 常见问题（FAQ）](#5-常见问题faq)
- [6. 迁移指南：2.0 迁移、2.1 升级、2.2 对比节点列表、2.3 颜色匹配统一与 2.4 视频预览](#6-20-迁移指南)

## 1. 图像对比查看（AdaptiveTileCompare）交互说明

`AdaptiveTileCompare` 是一个带预览的输出节点：把两侧 `IMAGE` 输入保存为临时 PNG（单帧）或 MP4（多帧序列）并显示在节点内，同时把输入原样透传给 `image_a` / `image_b` 输出槽。它不改变图像内容，只负责对比与查看。2.2 起两侧输入同时支持单图、Batch 批次与 List 链路的逐块列表（`INPUT_IS_LIST = True`），输出按 `OUTPUT_IS_LIST = (True, True)` 原样透传，可直接串接统一 Merge 等下游节点。2.4 起多帧输入改为视频预览（参数 `fps` 仅影响预览播放速度），单帧仍为静态 PNG。

### 1.1 预览何时出现

- 至少连接一侧并**运行工作流**后才会显示图像；只接线未运行时，图像下方显示「已连接 / Connected」，预览区显示提示文字「已接线，运行工作流后显示预览。」
- 两侧都未连接时显示空状态提示；只连接一侧时只显示该侧，未连接侧输出容器为 `[None]`（按列表输出约定包装，不要接到下游）。
- 预览媒体存放在 ComfyUI `temp` 目录（单帧 PNG / 多帧 MP4），因此**预览只在当前会话有效，不随工作流保存**：重启 ComfyUI 或重新打开工作流后回到空态/待运行提示，运行工作流后重新生成预览。打开 2.3.0 及更早保存的工作流时，会自动清除旧版写入的预览元数据（`adaptive_compare_payload_v1`），不会再出现假帧数、可点下载或 404 破图。
- 连接状态变化（接线或断开）会立即清空对应侧的旧预览；断开后回到空态。若预览临时文件在会话内失效，该侧会丢弃元数据并提示「预览已失效，请重新运行工作流。」，不影响另一侧正常图像/视频。
- 若本轮运行失败且本节点未产出预览，空态会提示「上次运行未生成预览，请检查上游节点（如 Load Image）。」，下一次运行开始或成功后自动清除。
- **媒体类型规则（2.4 起）**：某一侧展平后 1 帧 → 临时 PNG 静态预览；2 帧及以上 → 按 `fps` 编码为 H.264 临时 MP4（`yuv420p`、CRF 15、`+faststart`）并显示播放器；最多预览 `min(总帧数, 300, floor(30 × fps))` 帧，超出时截断并在提示条与角标标注「仅预览前 N/M 帧」。编码器不可用或编码失败时降级为首帧 PNG 并提示「视频预览不可用，已显示首帧（共 N 帧）」，不影响透传输出。带 Alpha 的帧（RGBA 或灰度 + Alpha）在视频预览中按黑底预乘合成（全透明 → 黑，半透明按比例变暗），单帧 PNG 与降级 PNG 保留原始 Alpha（2 通道存为 `LA`、4 通道为 `RGBA`）。
- **混合尺寸与超大画布**：同一侧帧尺寸不一致时统一到最大画布（黑色背景、整数像素居中，不缩放不裁切），提示条与角标会标注；源画布长边超过 2048 时仅在视频预览链路按长边等比缩小（如 `3700 × 4832 → 1568 × 2048`），透传输出、单帧 PNG 与降级 PNG 保持原始分辨率。奇数画布在编码侧最多补 1px 偶数边（边缘复制），元数据、角标与缩放 / 平移仍按可见尺寸计算；常规尺寸（约 400px 以上）下补边引起的宽高比相对误差 < 0.2%，实际不可察觉。

### 1.2 三种对比模式

工具栏第一行是「滑动 / 左右 / 上下」三个模式按钮，当前模式高亮显示；右侧依次为联动开关（仅两侧都有多帧时出现）、紧凑的 `fps` 输入框（1–60，默认 24，回车或失焦生效，非法值自动还原；仅影响多帧视频预览，修改后需重新运行工作流）与复位按钮。原生 `fps` 参数行已隐藏，值仍随工作流保存并进入 API prompt。

| 模式 | 显示方式 | 鼠标行为 |
|---|---|---|
| 滑动（默认） | 两张图叠在同一区域，`image-a` 在左、`image-b` 在右，中间一条 1px 差值混合分割线 | **鼠标在预览区内移动，分割线即实时跟随**（不需要按住左键）；按住左键拖动也可以；移出预览区后分割线停在当前位置 |
| 左右 | `image-a` 在左半、`image-b` 在右半，各自完整显示（`contain`，不拉伸） | 无分割线，移动鼠标不改变对比位置 |
| 上下 | `image-a` 在上半、`image-b` 在下半，各自完整显示 | 无分割线，移动鼠标不改变对比位置 |

补充说明：

- 三种模式各自独立记录**缩放与平移**状态。本次会话内切换模式后再切回来，之前的缩放 / 平移还在；点击「复位」只复位**当前模式**。
- 预览区存在可播放视频时，**左键单击预览区**可切换播放 / 暂停（按下与抬起位移不超过 4px 才算点击，拖动平移或拖动分割线不会误触）；点击角标内的下载、翻页按钮不会触发播放切换。
- 滑动模式下，分割线固定在预览视口的坐标上，缩放或平移图像时分割线不会跟着漂移。
- 预览区没有圆角边框或底板：1× 与 Alt+滚轮放大后，图像都按矩形预览区裁剪，不会出现圆角方框；左右 / 上下模式的分隔线为 1px 细线。
- 如果之前保存过旧版的 `hover` 模式，加载时会自动当作 `slide` 处理。

**标识与下载入口（2.2.1 起）**

- 两侧都有图时，标识统一为「名称 + 尺寸 + 翻页器 + 下载图标」一体的紧凑毛玻璃胶囊，直接叠在各自图片角落，不随缩放 / 平移移动：**滑动模式** A 左上、B 右上；**左右模式** A 左上、B 右上；**上下模式** A、B 各自左上。仅单侧有图或空状态仍使用底部说明栏。
- 滑动模式下被完全遮住的一侧，其角标随露出面积渐隐（完全遮住时最低 65% 明度），但翻页与下载仍可点击。
- 下载按钮已并入角标（原先独立的双按钮行已删除）；左右 / 上下模式两图之间只有 1px 分隔线，没有额外灰带或底板。

### 1.3 缩放图像：Alt + 滚轮

这是查看器里最容易被忽略的操作，注意它和普通滚轮的区别：

| 操作 | 效果 |
|---|---|
| **Alt + 滚轮**（鼠标指针在预览区内） | 只缩放**节点内的图像显示窗口**，以指针所在位置为锚点放大 / 缩小，范围 1×–16×；向上滚放大、向下滚缩小 |
| 普通滚轮（不按 Alt） | 转发给 ComfyUI 画布，正常缩放 / 平移整个工作流画布 |

细节：

- **指针位置**：Alt + 滚轮只在鼠标位于图像预览区内时生效；指针在工具栏、节点标题或节点外时不会拦截。
- **不需要先点击**：只要预览区已有图像、指针在预览区内，按住 Alt 滚动即可；如果系统或浏览器把 Alt 组合键拦截了，先点击一下预览区再试一次。
- **不改原图**：缩放只影响显示，不会改变保存、下载、透传输出的图像数据。
- **回到 1×**：缩小到 1× 时平移会自动归零；也可以直接点「复位」。
- 鼠标在节点上时**普通滚轮会被转发给画布**，这是为了不阻挡画布缩放而做的设计；要缩放图像请使用 Alt + 滚轮。

### 1.4 平移图像：放大后按住左键拖动

- **仅在放大后（zoom > 1×）生效**：按住鼠标左键在预览区内拖动，两侧图像会**同步平移**，滑动模式下分割线保持在原视口位置不动。
- 光标会从 `grab` 变为 `grabbing`；平移范围被限制在图像边界内，不会把图像拖出空白区域。
- 未放大时（1×）在滑动模式按住左键拖动的是**分割线**，不是图像平移。
- 平移不会移动 ComfyUI 画布，也不会拖动节点本身。

### 1.5 复位按钮（↺）

- 位置：模式分段控件右侧的独立 24×24 图标按钮，与三个模式按钮等高，不在分段控件内部。
- 点亮条件（有可复位改动时才可点击）：
  - 当前模式图像被放大（zoom > 1）或存在平移；
  - 滑动模式下，已记录的分割线位置偏离中点 50%（鼠标仅在画面内悬停移动时不会立刻点亮；拖动中或移出预览区后位置被确认，偏离中点时点亮）。
- 初始状态或刚复位后，按钮为半透明 `idle` 状态，点击不产生效果。
- 点击后的效果：当前模式缩放恢复 1×、平移归零；滑动模式分割线回到 50%。**其他模式的缩放 / 平移状态不受影响**。
- 提示文字：中文为「恢复当前模式的初始状态（缩放、平移与分割线）」，英文环境自动切换。

### 1.6 键盘微调分割线

焦点位于预览区时（点击一下预览区即可），**滑动模式**支持：

| 按键 | 效果 |
|---|---|
| `←` / `→` | 分割线左 / 右移动 2% |
| `Shift + ←` / `Shift + →` | 分割线左 / 右移动 10% |
| `Home` / `End` | 分割线跳到最左（0%）/ 最右（100%） |

左右 / 上下模式没有分割线，不响应这些按键。

### 1.7 多帧序列、视频播放与下载当前帧

**媒体类型与翻页器**

- 某一侧输入是多帧 batch 或逐块列表（列表项可尺寸不同、也可自带多帧）时，该侧会按帧展平：**1 帧生成 PNG 静态预览，2 帧及以上生成 MP4 视频预览**，不要求两侧帧数相同。
- 2.4 起不再逐帧生成 PNG 翻页：多帧视频侧没有 `‹ 1/4 ›` 翻页器，改用预览区下方的播放控制条；单帧侧或旧版 v1 payload（多帧 PNG）仍可能显示 `‹ 1/4 ›` 翻页器与「链条图标 + 联动 / 独立」开关（该开关现在只影响翻页型（图像侧或 v1 兼容）预览，视频侧由播放器按时间同步）。
- 视频帧率由工具栏 `fps` 输入框决定（默认 24，范围 1–60，仅影响预览视频的播放速度与时间轴，不改变透传输出）；只连接了上游而未运行、或 `fps` 改变后，需要重新运行工作流生成新预览。
- 编码上限：每侧最多预览 `min(总帧数, 300, floor(30 × fps))` 帧（如 `fps=24` 或 `fps=10` 时最多 300 帧，`fps=5` 时最多 150 帧，`fps=1` 时最多 30 帧）。超出时截断，提示条显示「image-a 仅预览前 N/M 帧」，角标显示 `N/M`，悬停可看 `仅预览前 N/M 帧`。

**播放控制条（2.4 新增）**

至少一侧为视频预览时，预览区下方出现一条播放控制条；不自动播放，两侧视频默认静音，不阻塞浏览器自动播放策略。**循环开关默认开启**（播到末尾自动回绕）；**左键单击预览区（视频画面）可切换播放 / 暂停**，按下到抬起位移超过 4px 的拖动（平移或拖动分割线）不会误触；时间 / 帧号标签使用等宽数字并固定最小宽度，播放中不会因位数变化左右跳动。

| 控件 | 行为 |
|---|---|
| 播放 / 暂停（`▶` / `⏸`） | 播放或暂停全部视频侧。全部播到末尾时再点播放会从头开始；处在末帧的较短侧不会重复从末帧重播 |
| 上一帧 / 下一帧（`‹` / `›`） | 暂停状态下按当前主时钟侧的 `1/fps` 步进，范围限制在 `0 … 预览帧数-1`（与时间轴同步） |
| 时间轴（range） | 拖动时同步定位所有视频侧并暂停，松手后按拖动前是否正在播放恢复；时间轴总时长取较长一侧 |
| 时间码 | 显示 `m:ss.cc / m:ss.cc`（当前时间 / 总时长） |
| 帧序号 | 显示当前帧 / 预览总帧数，如 `25/48` |
| 速度按钮 | 在 `0.5× / 1× / 2×` 间循环切换，同时应用到所有视频侧 |
| 循环开关 | 默认开启；开启后播到末尾自动回绕到开头继续播放；关闭时停在末帧 |

**同步规则**

- 两侧同时为视频时，以 **A 侧为主时钟**；A 播完而 B 还没播完时改由 B 推进。每 150ms 检查一次 B 与主时钟的时间偏差，只有超过半帧阈值（`0.5 / min(两侧 fps)`）才 seek 校正，避免频繁跳帧。
- 两侧时长不一致时，时间轴与当前时间以较长一侧为准，较短一侧停在末帧等待；提示条显示「两侧时长不一致，时间轴以较长一侧为准」。
- 只有一侧为视频、另一侧为静态图时，播放条只控制视频侧，静态图保持显示；切换滑动 / 左右 / 上下模式、Alt+滚轮缩放或左键平移时视频画面同步变换（复用同一个 `<video>`，不会重复解码）。

**内容提示条**

预览区下方以单行小字提示以下状态（可能同时出现多条，按侧标注）：

| 提示 | 触发条件 |
|---|---|
| `视频预览不可用，已显示首帧（共 N 帧）` | 缺少 PyAV / `libx264` 或编码失败，后端降级为首帧 PNG |
| `image-x 视频预览已缩小：源宽 × 源高 → 预览宽 × 预览高` | 源画布长边超过 2048，仅视频预览等比缩小 |
| `image-x 含不同尺寸帧，已按黑底居中` | 同一侧帧尺寸不一致，后端统一到最大画布 |
| `image-x 仅预览前 N/M 帧` | 超过帧数或时长上限被截断 |
| `两侧时长不一致，时间轴以较长一侧为准` | 两侧视频时长不同 |
| `视频预览无法解码或播放，请重新运行工作流。` | 文件仍存在但浏览器无法解码 / 播放（`mediaError`）；若探测发现文件已不存在则按「预览已失效」处理 |

**错误分层**

- `stale`（预览文件失效，如重启后 temp 被清理 / 404）：该侧丢弃元数据并提示「预览已失效，请重新运行工作流。」；
- `runFailed`（上游执行失败且本节点未产出预览）：空态提示检查上游节点；
- `mediaError`（文件存在但浏览器无法解码或播放）：只有错误侧时在空态正文显示「视频预览无法解码或播放，请重新运行工作流。」，另一侧正常显示且不重复提示；
- 编码降级（`fallback`）：属于提示而非错误，画面显示降级首帧 PNG，同时显示提示条。

三种错误状态与编码降级互相独立；任一侧失败只丢弃该侧，不遮挡另一侧。

**下载当前帧**

- 每侧的下载图标内联在各自角标末尾，下载的是**当前预览帧**的 PNG：图像侧下载原始分辨率 PNG（不是缩放后的预览截图）；视频侧把当前播放画面绘制到 canvas 导出 PNG（来自视频预览，分辨率同预览画布，并非无损原始帧）。
- 文件命名：
  - 单帧图像：`image-a.png` / `image-b.png`
  - 视频侧当前帧：`image-a_frame_0001.png`（按帧序号补零四位，`image-b` 同理）
  - 旧版 v1 多帧 PNG 序列：`image-a_01.png`、`image-a_02.png`……

### 1.8 界面与语言

- 节点背景透明，设置节点 `bgcolor` / `color` 后会自动切换浅色文字与半透明高光，配色保持中性，不引入蓝色主色。
- 界面语言自动跟随：优先读取 ComfyUI 设置 `Comfy.Locale`，否则回退浏览器语言；`zh*` 显示中文，其余显示英文，修改语言设置后实时刷新，无需刷新页面。
- 预览临时媒体（PNG / MP4）保存在 ComfyUI `temp` 目录，不写入 `output`，也不写入工作流的 prompt 元数据。

### 1.9 状态恢复范围

| 状态 | 是否持久化 | 说明 |
|---|---|---|
| 对比模式（滑动 / 左右 / 上下） | 是，保存在节点 properties | 重新打开工作流后恢复 |
| 滑动分割线位置 | 是，保存在节点 properties | 重新打开工作流后恢复；左右 / 上下模式无分割线 |
| 上次运行的预览媒体引用 | 否 | 预览只在当前会话有效，不写入节点 properties；重启/重新打开工作流后需重新运行，旧版遗留的 `adaptive_compare_payload_v1` 会在打开时清除 |
| 缩放与平移 | 否 | 仅为当前页面会话内的临时状态，重新加载页面后回到 1× / 居中 |
| 当前播放位置 / 播放状态 | 否 | 不自动播放；页面重新加载、断线或重新运行后回到起点。同一会话内调参重跑且该侧视频文件未变时保留当前播放器状态；视频文件变化时停止播放并从头开始 |
| 播放速度 / 循环开关 | 否 | 播放速度为当前页面会话内的临时状态，重新加载页面后回到 `1×`；循环开关默认开启，重新加载页面或重新载入工作流后恢复开启 |
| 当前批次索引（仅图像翻页型 / v1 兼容） | 否 | 重新加载页面后回到第 1 帧；同一会话内调参重跑且该侧帧数未变时保留当前帧（联动状态下任一侧帧数变化则两侧归 0） |
| 联动 / 独立开关（`linked`，仅图像翻页型 / v1 兼容） | 是，保存在节点 properties | 默认开启，重新打开工作流后恢复 |
| 节点参数 `fps` | 是，保存在工作流节点控件 | 默认 24；原生 `fps` 参数行已隐藏，由工具栏紧凑 `fps` 输入框编辑，修改后需重新运行工作流生效 |

## 2. 分块颜色匹配（AdaptiveTileColorMatch）

用于**分块采样 + 拼图链路**：每块被模型独立处理后可能出现亮度、偏色、对比度不一致，即使有 sine 羽化也会在接缝处留下色带。颜色匹配必须放在**采样之后、拼图之前**，拼完后再调只能改整体色调，无法消除接缝。

> 2.3.0 起统一为单节点：`AdaptiveTileColorMatch` 同时接收 Batch 与逐块 List 输入（`INPUT_IS_LIST = True`、`OUTPUT_IS_LIST = (True, False)`），原来单独的 `AdaptiveTileColorMatchList` 已删除。Batch / List 两种链路都用同一个节点，参数完全相同，无需按链路选节点。

```text
AdaptiveTileSplit ─ tiles ─→ 模型链 ─→ AdaptiveTileColorMatch ─ tiles ─→ AdaptiveTileMerge
        ├─ tile_info ──────────────────────────→ tile_info ────────────────↗
        └─（原图分支）Load Image ──────→ reference（可选，img2img 推荐接上）
```

> 2.0 起 Split 只做纯切片，不再输出 `scaled_image`；参考图请直接接 Split 输入端的原图（`Load Image` 输出）。

### 2.1 两种校正方式

| 方法 | 原理 | 什么时候用 |
|---|---|---|
| `reference` 参考图对齐 | 按 `tile_info.coords`（`auto` 下为映射后的坐标）在参考图上裁出与每块对应的 Region（尺寸不同自动缩放），逐通道匹配均值与标准差（Reinhard 式仿射） | 有原图或低降噪 img2img 的原图分支时**首选**；不受邻块影响、无累积误差 |
| `overlap` 重叠区自洽 | 用相邻块的重叠区域建立「均值一致 + 相对标准差一致」的约束，同时锚定「整体均值 / 对比度不漂移」，全局最小二乘解出每块 gain / bias | 没有参考图（纯 txt2img、或参考图已丢弃）时使用；不依赖块的顺序，3×3 及以上网格稳定 |
| `auto`（默认） | 接入 `reference` 就走参考图对齐，否则走重叠区自洽；`method=reference` 但没接参考图时自动回退 `overlap` 并在 `info` 提示 | 大多数场景保持默认即可 |

### 2.2 参数与输出

- `method`：`auto` / `reference` / `overlap`，默认 `auto`；传入其他值会直接报错（不再静默回退）。
- `strength`：0–1，默认 1.0；线性混合校正量。超出 `[0,1]` 或不是数字会报错。觉得校正过头（画面变灰、反差被抹平）可以降到 0.3–0.7 再看效果。
- `reference`（可选）：参考图，可直接接 `Load Image` 原图（Split 2.0 不再提供 `scaled_image`）；单帧参考图自动广播到整个 batch，batch 不一致时按序号循环取帧并在 `info` 提示。统一节点声明 `INPUT_IS_LIST = True`，`reference` 只接受单张 / 单批参考图（普通 IMAGE 输出，或只含 1 个元素的列表）；若接入多元素列表（如 `AdaptiveTileSplitList` 的 `tiles`）会直接报错并在报错信息中给出接法提示，不会静默取第一张。
- `output_scale`：`split`（默认）/ `auto`。颜色匹配与 Merge 共用同一几何入口（`tile_geometry.resolve_output_geometry`）：`split` 按原图分辨率裁切参考图；`auto` 根据输入块尺寸与原始块尺寸求统一标量倍率，把参考图缩放到映射后的画布尺寸并按映射后的 Region 裁切，保留放大模型放大后的块尺寸。颜色匹配始终「输出尺寸 = 输入块尺寸」，不做缩放归位，归位交给拼图节点。
- `resample_method`：`nearest-exact` / `bilinear` / `area` / `bicubic` / `lanczos`，默认 `lanczos`；用于参考图缩放与 Region target 尺寸适配（target 与输入块尺寸不一致时）的插值方法。
- 输出：`tiles`（与输入同数量、同尺寸，直接接 `AdaptiveTileMerge`）与 `info` 摘要。Batch 上游（`[batch_tensor]`）按整批计算并返回 `[整批张量]`（下游普通节点仍只执行 1 次），List 上游（`[tile1, tile2, ...]`）按块视图计算并返回逐块 list（不 `cat` 整批）；`info` 始终是单个字符串。
- 几何一致性：`output_scale=auto` 时颜色匹配与 Merge 使用同一套统一倍率、坐标映射（half-up）与 Region；只要两边 `output_scale` 一致，裁切参考图所用的坐标就与最终拼接坐标一致。

### 2.3 保护机制与 `info` 提示

- 增益限制在 `1/1.6–1.6`，防止极端色块过曝或压黑；纯色块（标准差低于阈值）只调偏置不加增益。
- 只校正公共通道；参考图多出来的通道会被忽略，输入多出来的通道（如 alpha）保持原值。
- 结果超出 `[0,1]` 时截断并在 `info` 提示「超出 [0,1] 的数值已截断」。
- 单块或 `overlap=0` 时 `overlap` 方法没有可用约束，会原样输出并在 `info` 提示「没有可用的重叠区域」，此时可接入 `reference` 使用参考图对齐。
- `info` 里的「增益 / 偏置范围」可用于判断校正是否过猛：增益明显偏离 1 或偏置绝对值较大时，可以适当降低 `strength`。
- `auto` 且倍率不为 1 时，`info` 会追加「已按统一倍率 …x 保留放大模型块尺寸」。

### 2.4 使用建议

- 块数、顺序、尺寸保持不变；模型链改变了块分辨率也能按块实际尺寸输出（输出块尺寸恒等于输入块尺寸）。
- `tile_info` 必须来自产生这批 `tiles` 的同一次 split，且中间不能改变 batch 数量，否则报错。2.0 的 `tile_info` 为 v2 纯几何白名单：拼图与颜色匹配共用两层校验（结构字段 / 类型 / 范围 / 坐标唯一 / 行优先 / 网格完整，以及逐行逐列从 0 到 source 无空洞的覆盖扫描）；v1 元数据会被直接拒绝并提示重新运行 Split。
- 显存紧张请走 List 链路：`AdaptiveTileSplitList → … → AdaptiveTileColorMatch`（统一节点自动接收逐块 list，参数不变），拼图统一接 `AdaptiveTileMerge`（同一个节点同时接收 Batch 与 List 输入）。List 降低的是**推理阶段**的峰值显存（下游逐块执行）；颜色匹配 / 拼图阶段仍需整批块与整图画布。List 输入按块视图处理：颜色匹配只给实际校正过的块分配新张量、跳过的块复用原视图，拼图逐块累加进画布，不再先把整批块 `cat` 成一个大张量。
- 想让接缝几乎不可见，优先顺序：`overlap_div` 调小（6 或 4）+ `blend_mode=sine` + 接入 `reference` + 必要时再用颜色匹配。
- 配合放大模型时，`output_scale` 必须与 Merge 保持一致（都设为 `auto`），并确保外部适配器已把模型输出几何恢复为「原始块尺寸 × 统一倍率」（详见 [§6.4](#64-配合放大模型的分块链路)）。

## 3. 图像颜色匹配（AdaptiveTileImageColorMatch）

用于**普通单图 / 单帧链路**的整体调色：不需要 Split / Merge，也没有 `tile_info`。把一张源图和一张参考图接入即可，节点输出与源图同尺寸、同通道数的调色结果。

```text
Load Image（源图）────────→ image    ┐
Load Image（参考图）──────→ reference ├─→ AdaptiveTileImageColorMatch ─ image ─→ Save Image
```

### 3.1 两种匹配方式

| 方法 | 原理 | 优点 | 代价 / 适用场景 |
|---|---|---|---|
| `mean_std`（默认） | 逐通道匹配均值与标准差，仿射 `y = gain·x + bias`；增益限幅 `1/1.6–1.6`，纯色图只调偏置 | 只改整体色调、亮度、对比度，尽量保持画面结构；速度很快 | 整体偏色、偏亮 / 偏暗、反差漂移的首选；不同场景的参考图也能用，但分布形状不会完全一致 |
| `histogram` | 逐通道按分位（CDF）把源图像素映射到参考图同分位处的值 | 输出各通道色彩分布更贴近参考图 | 局部反差可能变化、逐通道独立映射可能带来轻微色偏；大图较慢（2048×2048 约 2–3 秒，`mean_std` 约 0.2 秒） |

选择建议：**先用 `mean_std`**，如果只是整体色偏一般已经足够；需要更强的「向参考图色调分布靠拢」效果再切到 `histogram`，并配合 `strength`（建议从 0.6–0.8 起试）控制强度。两者都不会改变图像内容结构，不能修复局部（例如只有某个物体）偏色。

### 3.2 参数与行为

- `image`：源图，支持 batch（逐帧处理）。
- `reference`：参考图，**必填**；尺寸与源图不同会自动锁定比例缩放到源图尺寸，并在 `info` 提示「参考图已缩放到 WxH」。
- `method`：`mean_std` / `histogram`，默认 `mean_std`；传入未知值时回退到 `mean_std` 并提示。
- `strength`：0–1，默认 1.0，0 即关闭；线性混合原始图与匹配结果。
- 输出：`image`（与输入同形状）与 `info`（方法、强度、图像张数、参考图尺寸、均值/标准差方式的增益/偏置范围，以及缩放、参考图 batch 不一致、截断等说明）。
- batch 对应关系：参考图只有 1 帧时广播到所有源图帧；帧数相同则逐帧对应；既不是 1 也不相等时按序号循环取参考帧并提示。
- 通道不一致：只匹配公共通道；例如源图 RGBA、参考图 RGB 时，alpha 通道原样保留。参考图单通道（灰度）会被当作首个通道处理，建议先转成与源图相同的通道数。
- 结果超出 `[0,1]` 时截断并在 `info` 提示。

## 4. 示例工作流说明

`examples/` 目录下的 JSON 可直接拖入 ComfyUI 画布（文件 → 打开或直接拖放）。

| 文件 | 链路 | 说明 |
|---|---|---|
| `01_split_merge_roundtrip.json` | LoadImage → AdaptiveTileSplit → AdaptiveTileMerge → SaveImage | 不加载模型，验证切块 / 拼接几何，输出与输入同尺寸 |
| `02_tiling_img2img.json` | LoadImage → AdaptiveTileSplit → VAEEncode → KSampler → VAEDecode → AdaptiveTileMerge → SaveImage | 图生图分块放大（batch 链路） |
| `03_tiling_img2img_lowvram.json` | 同 02，切图换成 AdaptiveTileSplitList（拼图仍用统一的 AdaptiveTileMerge） | 逐块推理省显存链路 |
| `04_image_compare.json` | 两张 LoadImage → AdaptiveTileCompare | 体验图像对比查看、三种模式、Alt+滚轮缩放、左键拖动平移与下载 |
| `05_tile_color_match.json` | 在 02 基础上，于 VAEDecode 与 AdaptiveTileMerge 之间加入 AdaptiveTileColorMatch，并把 LoadImage 原图接到 `reference`（2.0 起 Split 不再输出 `scaled_image`） | 图生图分块放大 + 拼前色差校正；默认 `method=auto`（有参考图时走参考图对齐）。可断开 `reference` 并把 `method` 改成 `overlap` 体验无参考图自洽校正 |
| `06_image_color_match.json` | 两张 LoadImage → AdaptiveTileImageColorMatch → SaveImage，同时把结果与参考图接 AdaptiveTileCompare | 单图整体调色示例；默认 `mean_std`，把 `method` 改成 `histogram` 可对比直方图匹配效果 |

使用前需替换的内容：

1. `Load Image` 里的占位文件名：`example.png`、`example_a.png` / `example_b.png`、`source.png` / `reference.png`，换成自己的图片；
2. 示例 02 / 03 / 05 的 `CheckpointLoaderSimple` 里的 `sd_xl_base_1.0.safetensors` 换成机器上任意带 VAE 的 SD / SDXL 模型；
3. 图生图 `denoise` 建议保持 0.25–0.45；提示词按需修改。

示例 05 / 06 中的颜色匹配节点不依赖额外模型，单独运行也不会下载任何文件。

## 5. 常见问题（FAQ）

**Q：Alt + 滚轮没有缩放图像，反而缩放了画布？**
A：确认鼠标指针在**图像预览区内**（不是工具栏或节点标题栏），并已运行工作流显示图像；再确认按住了 Alt（macOS 为 Option）。如果 Alt 被浏览器或系统快捷键占用，先点击一下预览区再试。普通滚轮（不按 Alt）按设计是转发给画布缩放画布的。

**Q：为什么放大后左键拖动不能平移？**
A：平移只在 `zoom > 1×` 时生效；1× 状态下在滑动模式按住左键拖动的是分割线。请先用 Alt + 滚轮放大，再按住左键拖动。

**Q：复位按钮点不动？**
A：复位按钮只在当前模式存在可复位改动时点亮（缩放 / 平移，或滑动分割线偏离 50%）。初始状态为半透明 idle，属正常现象。

**Q：`AdaptiveTileColorMatch` 的 `overlap` 没有效果？**
A：检查 `info` 是否提示「没有可用的重叠区域（overlap=0 或单块）」。此时没有重叠约束可解，需要接 `reference` 用参考图对齐，或调小 `overlap_div` 产生重叠。

**Q：颜色匹配后画面反而变灰 / 色彩变淡？**
A：降低 `strength`（如 0.3–0.6）；或对分块链路确认 `reference` 接的是正确的原图（`Load Image` 输出 / Split 输入端分支），而不是已经被模型改色的结果。

**Q：报错 `reference 只接受单个输入值，但收到 N 个元素`？**
A：`reference` 表示**一张（或一批）参考图**。列表链路（`INPUT_IS_LIST` 节点）会把所有输入包成列表：接普通 IMAGE 输出（`Load Image` 原图、上游整图、Split 输入端分支）时收到的是单元素列表 `[tensor]`，正常解包；若接到输出多元素列表的节点（例如 `AdaptiveTileSplitList` 的 `tiles`，或透传列表的 Compare 输出），无法判断该取哪一张，就会报这个错，并在报错信息末尾附带接法提示。处理方式：把 `reference` 改接原图 / `Load Image` 等 IMAGE 输出；如果手里只有逐块列表，先经 `AdaptiveTileMerge`（带对应 `tile_info`）拼回整图，再接到 `reference`。不建议用"取第一块"或"把分块拼成 batch"的方式凑参考图，结果没有意义。

**Q：单图颜色匹配用 `histogram` 很慢，或结果颜色有点怪？**
A：`histogram` 需对每个通道排序，耗时高于 `mean_std`，且逐通道独立映射可能改变色相；一般建议先用 `mean_std`。必须用直方图时从较低 `strength` 试起，或先把参考图调整到与源图相近的场景光照。

**Q：图像颜色匹配和分块颜色匹配可以互相替代吗？**
A：不能。分块链路的接缝色差必须在拼图前逐块校正，用统一的 `AdaptiveTileColorMatch`（Batch 与 List 链路共用）；普通单图整体调色用 `AdaptiveTileImageColorMatch`。两者都不改变图像分辨率。

**Q：报错 `tile_info` 缺少字段 / 字段不合法 / 版本不支持？**
A：确认 `tile_info` 接的是产生这批 `tiles` 的同一次 split 输出，没有经过会改写它的中间节点。报错信息会指出具体字段名。2.0 的 `tile_info` 为 **v2 纯几何白名单**（字段见 [§6.2](#62-tile_info-v2)），拼图与颜色匹配共用两层校验：结构校验（字段 / 类型 / 范围、坐标唯一、行优先、网格完整 `tile_count == actual_cols × actual_rows == len(coords)`）与覆盖校验（逐行逐列扫描，要求从 0 到 `source` 无空洞）。如果提示版本高于当前插件支持的版本，请升级插件；如果拿到的是 v1 旧元数据（`version=1` 或没有 `version`），2.0 会直接拒绝并提示重新运行 Split，重新切一次即可。

**Q：报错 `IMAGE 必须是浮点张量` 或提示块尺寸 / dtype 不一致？**
A：插件只接受 ComfyUI 常规的 `[B,H,W,C]` 浮点图像张量（FP32 / FP16 / BF16 均可）。请检查中间是否接了输出整型张量（如 uint8）的自定义节点，或 List 链路中混入了不同尺寸 / dtype 的块。

**Q：List（逐块省显存）链路是不是全程只占单块显存？**
A：不是。它的收益主要在模型推理阶段：VAE Encode / Sampler / VAE Decode 会被 ComfyUI 逐块执行，峰值显存只取决于单块。Split 输出的分块列表、ColorMatch 的统计与 Merge 的整图画布仍占内存；不过统一 ColorMatch / 统一 Merge（接收逐块 list 时）已改为按块视图处理、逐块累加（FP32），不再 `cat` 或 `clone` 整批块，比 Batch 链路少一份整容量的峰值副本。

**Q：分块接放大模型（Kandinsky ImageSR2 / VOSR2 等）后，输出分辨率反而没放大？**
A：最可能的原因是合并节点仍使用默认的 `output_scale=split`：它会把每块缩放回原始块尺寸并输出原图分辨率。2.0 把「模型输入尺寸适配」交给外部适配器，处理步骤：
1. **Split 后接输入适配器**：Split 只输出原图真实切片（例如 2048×2048 → 3×3 块 740×740），不保证满足模型输入要求（ImageSR2 常用 768、VOSR2 常用 1024）。用 Resize / Pad 外部节点把每块调整为模型要求尺寸，保持等比缩放或 pad，不要非等比拉伸。
2. **模型输出后接几何恢复适配器**：把模型输出恢复为「每块尺寸 = 原始块尺寸 × 统一放大倍率」。例如原块 740、模型内部 768×2=1536，适配器需恢复到 1480×1480（2× 原始块）。
3. **Merge 设 `output_scale=auto`**（推荐）：以「输入块尺寸 ÷ 原始块尺寸」求统一标量倍率并重建画布 / 坐标，输出放大后的分辨率；若横纵倍率不一致超过 2px 会报错（拒绝非等比拉伸 / 混合块尺寸）。若只需保持原图分辨率，保留 `output_scale=split`，Merge 会用 `resample_method`（默认 `lanczos`）把块缩回 Region 尺寸。
4. **ColorMatch（可选）**：若放大模型之后还要做分块颜色匹配，把颜色匹配节点的 `output_scale` 也设为 `auto`，它会保留放大后的块尺寸并按映射后的几何裁切参考图；否则会按原图坐标裁切参考图。颜色匹配始终输出与输入同尺寸的块，不负责缩回。

这样合并输出就是放大模型的真实分辨率，例如 2048×2048 原图、模型 2× 放大并恢复几何后输出 4096×4096（详见 [§6.4](#64-配合放大模型的分块链路)）。

**Q：List 链路的块接进 `AdaptiveTileCompare` 只显示第一块 / 想看逐块对比？**
A：2.2.0 起 `AdaptiveTileCompare` 声明 `INPUT_IS_LIST = True` 与 `OUTPUT_IS_LIST = (True, True)`：List 上游的逐块列表会按帧展平，逐块对比由对比节点内预览完成；2.4 起 2 帧及以上不再逐帧 PNG 翻页，而是按 `fps` 编码为视频预览（最多 `min(总帧数, 300, floor(30 × fps))` 帧），单帧仍为静态 PNG。输出仍以原列表透传给下游（可直接接 `AdaptiveTileMerge`）。如果仍只看到第一块，请确认本机 ComfyUI 已重启并加载 2.4.0。

**Q：`AdaptiveTileCompare` 的预览变成视频了，想逐帧看 / 导出某一帧怎么办？**
A：用预览区下方播放条的 `‹` / `›` 按 `1/fps` 逐帧步进，或拖动时间轴定位后点击该侧角标的下载按钮导出当前帧 PNG（视频侧导出的是视频预览画面，分辨率同预览画布，非无损原始帧）。需要无损原始帧时，请把下游 `Save Image` 接在 `AdaptiveTileCompare` 的透传输出或上游节点上。

**Q：`AdaptiveTileCompare` 提示「视频预览不可用，已显示首帧」？**
A：运行环境缺少 PyAV 或 `libx264` 编码器，或编码过程失败，节点已自动降级为首帧 PNG 预览并保留完整透传输出。安装 `av`（带 `libx264` 的 PyAV 构建）后重启 ComfyUI 再运行即可恢复视频预览；单帧输入不需要编码器。

**Q：`AdaptiveTileCompare` 提示「视频预览无法解码或播放」？**
A：说明预览文件仍在 temp 目录，但浏览器无法解码或播放该视频（如浏览器不支持 H.264 解码、文件损坏）。可先重新运行工作流重新生成；若仍失败，检查浏览器是否支持 H.264 / MP4 播放。若文件已不存在（如重启后 temp 被清理），会显示「预览已失效，请重新运行工作流。」，属于正常现象。

**Q：透明背景的 RGBA / 灰度 + Alpha 多帧序列，视频预览背景为什么是黑色？**
A：H.264 / `yuv420p` 预览视频没有 Alpha 通道。2.4.2 起带 Alpha 的帧在视频预览链路按黑底预乘合成（全透明 → 黑，半透明按比例变暗），与混合尺寸画布的黑底保持一致；单帧 PNG 与编码降级首帧仍保留原始 Alpha（4 通道 `RGBA`、2 通道 `LA`），3 通道与不透明像素不变。需要透明通道请使用单帧输入，或从透传输出 / 上游保存原始帧。

**Q：超大图或多帧序列预览很慢 / 视频被缩小了？**
A：源画布长边超过 2048 时，仅视频预览会按长边等比缩小（如 `3700 × 4832 → 1568 × 2048`），并在提示条与角标悬停中标注「原始画布 W × H」；透传输出、单帧 PNG 与降级 PNG 保持原始分辨率。多帧序列最多编码 `min(总帧数, 300, floor(30 × fps))` 帧，超出部分不参与预览；调低 `fps` 会同时缩短编码上限与预览时长。

**Q：`AdaptiveTileCompare` 未连接一侧的输出为什么是 `[None]` 而不是 `None`？**
A：`OUTPUT_IS_LIST = (True, True)` 时输出必须是可迭代的列表容器，ComfyUI 会把 `None` 直接 extend 而报错；因此未连接侧返回 `[None]`，两侧都未连接返回 `([None], [None])`，空列表输入则原样返回 `[]`。请不要把未连接侧接到下游节点。

**Q：升级 2.1 后旧工作流里的 `AdaptiveTileMergeList` 不见了 / 节点报缺失？**
A：2.1.0 把 Merge 收敛为单节点 `AdaptiveTileMerge`（声明 `INPUT_IS_LIST = True`，同时接收 Batch 与 List 输入，输出始终是单张图），并删除了 `AdaptiveTileMergeList`，不提供旧节点别名或迁移脚本。把旧工作流里的 `AdaptiveTileMergeList` 节点替换成 `AdaptiveTileMerge`，按相同端口重连 `tiles` / `tile_info` / 参数即可，数值结果不变。

**Q：升级 2.3 后旧工作流里的 `AdaptiveTileColorMatchList` 不见了 / 节点报缺失？**
A：2.3.0 把分块颜色匹配收敛为单节点 `AdaptiveTileColorMatch`（声明 `INPUT_IS_LIST = True`、`OUTPUT_IS_LIST = (True, False)`，同时接收 Batch 与逐块 List，参数不变），并删除了 `AdaptiveTileColorMatchList`，不提供旧节点别名。把旧工作流里的 `AdaptiveTileColorMatchList` 替换成 `AdaptiveTileColorMatch`，按相同端口重连 `tiles` / `tile_info` / `reference` 与参数即可：Batch 链路输出仍以 `[整批张量]` 传给下游普通节点（只执行 1 次），List 链路仍输出逐块 list 交给统一 `AdaptiveTileMerge`，数值结果不变。

**Q：`info` 提示「重叠区域较窄」或「映射后实际重叠不足 2px」？**
A：Split 的名义 `overlap` 为 1–3px 时提示重叠区域较窄，正弦羽化可用过渡宽度很小；Merge 会在映射后按 `tile_info` 网格邻接统计实际重叠，首尾相接时提示「映射后无实际重叠，接缝羽化未生效」，仅剩 1px 时提示「映射后实际重叠不足 2px，接缝羽化已退化为均值融合」。需要平滑过渡时增大 `base_overlap`，或减小 `overlap_div_x` / `overlap_div_y` 增加重叠（也可检查 `output_scale` 是否把重叠取整掉了）。

**Q：升级 2.0 后打开旧工作流，Split 少了输出 / 连线报错 / 参数不见了？**
A：2.0 删除了一些接口，按 [§6 迁移指南](#6-20-迁移指南) 处理即可：`scaled_image` 输出改接 `LoadImage` 原图；`align` / `min_tile_size` / `target_tile` / `target_megapixels` / `upscale_method` 已移除，需要对齐 / 缩放时在 Split 与模型之间接外部适配器；`Params` 的 3/4 号输出改为恒为 0 的弃用占位，`cols` / `rows` 等后续槽位不变；`tile_info` 请重新运行 Split 生成 v2。旧 API prompt 缺少新增必填控件 `resample_method` 时报 `required_input_missing`，补上即可（UI 工作流由前端补默认值）。

**Q：Split 输出的块尺寸不是 8 的倍数 / VAE 或模型报尺寸错误？**
A：2.0 的 Split 是纯切片，不再按 `align` / `min_tile_size` 对齐，块尺寸直接由原图几何决定（如 740×740、1387×827）。如果下游 VAE / 模型要求块边长为 8 的倍数或固定分辨率，请在 Split 之后接外部适配器（如原生 `ImageScale` 或 `Pad` 节点）调整到合规尺寸，并在模型输出后恢复几何（每块 = 原始块尺寸 × 统一倍率）再接入 Merge / ColorMatch；`output_scale=split` 时 Merge 会按 `resample_method` 把块缩回各自 Region 尺寸，输出仍为原图分辨率。

**Q：Merge 报「统一倍率不一致」/「权重无效」/ 结果尺寸不对？**
A：`output_scale=auto` 要求所有输入块尺寸一致，且横纵放大比例与某个统一标量倍率相差不超过 2px；报错说明模型输出宽高比被改变或适配器未完成几何恢复。请检查适配器是否等比、是否所有块都恢复到相同尺寸。若报「合并失败：K 个输出像素权重无效（<= 0 或非有限值）或结果非有限，包围盒…」，说明几何或输入内容异常（如 tile_info 被改写、块几何与输出倍率不匹配、输入含 NaN / Inf）；插件的 Region 级 Mask 已保证外边界权重为 1、1px 重叠边界不羽化，正常几何下不会出现零权重。

## 6. 2.0 迁移指南

2.0 的职责边界：**AdaptiveTile 只负责分块几何、`tile_info` 元数据与图像重建**；模型输入尺寸适配（Resize / Pad / 模型要求的固定分辨率）与模型输出几何恢复由外部适配器负责。Split 只做纯切片，Merge 只做几何重建。

### 6.1 节点接口变化

| 节点 | 2.0 输入 | 2.0 输出 | 主要变化 |
|---|---|---|---|
| `AdaptiveTileParams` | `width`、`height` + 5 个几何参数（`base_tile`、`base_overlap`、`max_tiles`、`overlap_div_x`、`overlap_div_y`） | 仍为 10 槽：`tile_width`、`tile_height`、`overlap`、`deprecated_proc_width`、`deprecated_proc_height`、`cols`、`rows`、`tile_count`、`planned_grid_cells`、`info` | 删除 `align` / `min_tile_size`；槽 3/4 改名占位并恒返回 0；5–9 槽位与顺序不变 |
| `AdaptiveTileSplit` | `image` + 5 个几何参数 | `tiles`、`tile_info`、`info`（3 槽） | 纯切片，不再对齐 / 缩放；删除 `align`、`min_tile_size`、`target_tile`、`target_megapixels`、`upscale_method` 与 `scaled_image` 输出；输出 `tile_info` v2 |
| `AdaptiveTileSplitList` | 同 Split | 同 Split，`tiles` 为 Image List | 同上；`tile_info` / `info` 仍为单值输出，`OUTPUT_IS_LIST = (True, False, False)` |
| `AdaptiveTileMerge` | `tiles`、`tile_info`、`blend_mode`、`feather_strength`、`output_scale`、`resample_method` | `image`、`info` | 新增 `resample_method`（末尾，默认 `lanczos`）；按 Region 独立缩放与 Mask；统一几何；2.1 起 `INPUT_IS_LIST = True`，同时接收 Batch / List 输入，输出单张 `image` |
| `AdaptiveTileColorMatch` | `tiles`、`tile_info`、`method`、`strength`、`output_scale`、`resample_method`（`reference` 可选） | `tiles`、`info` | 新增 `resample_method`；与 Merge 共用几何入口；输出块尺寸恒等于输入块尺寸；2.3 起统一入口（`INPUT_IS_LIST = True`、`OUTPUT_IS_LIST = (True, False)`），同时接收 Batch / List |
| `AdaptiveTileColorMatchList` | — | — | 2.3.0 起已删除，合并进统一的 `AdaptiveTileColorMatch`（详见 [§6.9](#69-23-升级说明)） |
| `AdaptiveTileImageColorMatch` / `AdaptiveTileCompare` | 无变化 | 无变化 | 不依赖 `tile_info` / 分块几何，2.0 无需迁移 |

控件位置兼容性：删除的控件都在尾部，保留的旧控件位置不变（Split 前 5 项、Params 前 7 项）；`resample_method` 追加在 Merge / ColorMatch 参数末尾（默认 `lanczos`）。2.1.0 未改动任何控件，仅删除 `AdaptiveTileMergeList`（节点数 9 → 8）并把 `AdaptiveTileMerge` 统一为 Batch / List 共用入口，详见 [§6.6](#66-21-升级说明)。2.3.0 未改动任何控件，删除 `AdaptiveTileColorMatchList`（节点数 8 → 7）并把 `AdaptiveTileColorMatch` 统一为 Batch / List 共用入口，详见 [§6.9](#69-23-升级说明)。

### 6.2 `tile_info` v2

2.0 的 `tile_info` 只包含几何白名单字段：

| 字段 | 说明 |
|---|---|
| `version` | 固定为 `2`；v1 或缺少 `version` 的旧字典直接拒绝并提示重新运行 Split |
| `source_width` / `source_height` | 原图尺寸 |
| `tile_width` / `tile_height` | 原始块（真实切片）尺寸 |
| `overlap` | 名义重叠像素 |
| `batch_size` | 原图 batch 大小 |
| `actual_cols` / `actual_rows` | 实际网格行列数 |
| `tile_count` | 单图位置数（总块数 = `batch_size × tile_count`） |
| `coords` | 行优先的坐标列表，每项 `[x0, y0, x1, y1]` |

校验分两层，Merge 与 ColorMatch 共用：

1. **结构校验**：字段齐全且类型 / 范围合法；`x1 - x0 == tile_width`、`y1 - y0 == tile_height`；坐标唯一且行优先；网格完整（`tile_count == actual_cols × actual_rows == len(coords)`，无缺格）。
2. **覆盖校验**：逐行按 `x0` 排序扫描、逐列按 `y0` 排序扫描，要求从 `0` 到 `source` 无空洞。

校验不要求「实际重叠」严格等于名义 `overlap`（贴边回退会让实际重叠略有差异）。`tile_info` 不再保存 `proc_*`、`target_tile`、`upscale_method`、`target_megapixels`、`original_final_size` 等字段，模型处理尺寸与重采样方法由节点参数（`output_scale` / `resample_method`）与外部适配器决定。

### 6.3 旧工作流改法

1. **`scaled_image` 连线（Split 旧槽 3）**
   - 旧工作流里 `scaled_image → ColorMatch.reference` 或 `scaled_image → ImageBlend`：改接 `Load Image` 原图输出（或 Split 输入端分支的原图）。示例 `05_tile_color_match.json` 已按此改写。
   - 旧版用 `target_megapixels>0` 先缩放整图的场景：把缩放步骤移到 Split **之前**（原生 `ImageScale` / `ResizeImageMaskNode` 等），Split 对该缩放后的图切片，Merge 的输出尺寸会与该输入同尺寸；需要最终原尺寸时，在 Merge 之后再缩放回原尺寸。原图融合 / 颜色匹配参考也同样接缩放后的输入图（与拼图结果同分辨率）。
   - 注意：旧工作流如果还有连线指向 Split 槽位 3，ComfyUI 校验会以 `HTTP 400` 拒绝（`RETURN_TYPES[3]` 越界），不会静默错接。
2. **`align` / `min_tile_size`（Split / Params 旧控件）**
   - 2.0 Split 输出的块尺寸不再对齐（例如 740×740 而非 736×736）。若下游 VAE / 模型要求 8 的倍数、最小边长或固定输入尺寸，在 Split 之后接外部适配器（如 `ImageScale` / `Pad`）把每块调整为合规尺寸。
   - 若适配器只是 pad / resize 且没有在模型后还原几何：`output_scale=split` 会把整块（含 pad）缩回原文 Region 尺寸，可能引入比例误差或黑边，建议在模型输出后先裁掉 pad / 恢复几何再接入 Merge（见 §6.4）。
3. **`target_tile` / `target_megapixels` / `upscale_method`（已删除）**
   - `target_tile` 的「缩放到模型固定输入」改由 Split 与模型之间的外部适配器完成；`target_megapixels` 改为 Split 之前缩放整图；`upscale_method` 改由 Merge / ColorMatch 的 `resample_method` 控制。
   - 2.0 不再内置把块拉伸成正方形的行为；外部适配器可按需选择等比缩放或 pad，避免非等比拉伸。
4. **`Params` 槽位 3/4**
   - 旧 `proc_width` / `proc_height` 现在改名为 `deprecated_proc_width` / `deprecated_proc_height` 并恒返回 0；`cols` / `rows` / `tile_count` / `planned_grid_cells` / `info` 仍位于槽 5–9。若旧工作流用到了 `proc_*` 驱动下游，请改为由外部适配器提供对应尺寸。
5. **`tile_info` v1**
   - 重新运行一次 `AdaptiveTileSplit` / `AdaptiveTileSplitList`，把新的 `tile_info`（v2）接到 Merge / ColorMatch；不要手工修改字段或复用旧缓存。
6. **新增 `resample_method`**
   - Python 直接调用与节点内部默认值均为 `lanczos`；UI 旧工作流由前端为尾部新控件补默认值；**API 格式旧 prompt** 需补上 `resample_method`（以及旧版可能缺少的 `output_scale`），否则 ComfyUI 报 `required_input_missing`。
   - 仅改变模型链块分辨率（非放大）且希望保留原分辨率时，保持 `output_scale=split` 即可，Merge 会用 `resample_method` 逐块缩回 Region 尺寸。
7. **示例**
   - `examples/01/02/03/05` 已更新为 2.0 控件值（Split 5 项；Merge / ColorMatch 末尾补 `lanczos`），`05` 的 reference 改接 `LoadImage`。旧 1.3.1 示例工作流除 `scaled_image` 外其余端口仍可直接运行。

### 6.4 配合放大模型的分块链路

```text
LoadImage
  → AdaptiveTileSplit
  → 输入适配器（Resize / Pad 到模型要求的固定尺寸，等比或 pad）
  → 放大模型（如 Kandinsky ImageSR2 / VOSR2）
  → 几何恢复适配器（把每块恢复为：原始块尺寸 × 统一放大倍率）
  → AdaptiveTileColorMatch（output_scale=auto，可选）
  → AdaptiveTileMerge（output_scale=auto）
  → SaveImage
```

要点：

- Split 只输出原图真实切片（2048×2048 → 3×3 块 740×740），不保证满足模型输入要求。
- 输入适配器把每块调到模型要求（ImageSR2 常用 768、VOSR2 常用 1024 等），保持等比缩放或 pad，不要非等比拉伸。
- 模型输出后的几何恢复适配器要把尺寸恢复到「每块 = 原始块尺寸 × 统一放大倍率」。例如原块 740、模型内部 768×2=1536，应恢复为 1480×1480（2× 原始块），而不是保留 1536×1536。
- Merge `output_scale=auto`：以输入块尺寸 ÷ 原始块尺寸求统一标量倍率 `S`（最小二乘 + 2px 取整容差）；所有坐标按全局唯一 half-up `map_coord(v, S) = floor(v·S + 0.5)` 映射；输出画布为 `map(source_w, S) × map(source_h, S)`，每块缩放到自己的 Region 尺寸（取整后相邻 Region 可能差 1px）。横纵倍率不一致超差、非等比或混合块尺寸都会明确报错。
- Merge `output_scale=split`（默认）：每块按 `resample_method` 缩回各自 Region 尺寸，输出原图分辨率；适合模型只是中间处理、最终仍需原尺寸的场景。
- ColorMatch（可选）：`output_scale=auto` 与 Merge 共用几何，保留放大后的块尺寸，把参考图缩放到映射后的画布并按映射后的 Region 裁切；`resample_method` 同时用于参考图缩放与 Region target 尺寸适配。两边 `output_scale` 需一致。
- 若模型输出未恢复几何（仍为 1536×1536），`auto` 会按 1536/740 ≈ 2.076× 推导并输出约 4250×4250，而不是 4096×4096；`split` 则会把 1536 整块压缩回 740，内容会被压扁。请确保适配器恢复几何。

数值示例（2048×2048、2× 放大）：

| 阶段 | 尺寸 |
|---|---|
| LoadImage | 2048×2048 |
| Split（3×3） | 9 × 740×740（重叠 85） |
| 输入适配（模型要求 768） | 9 × 768×768 |
| 放大模型 2× | 9 × 1536×1536 |
| 几何恢复 | 9 × 1480×1480（740×2） |
| Merge（auto） | 4096×4096 |

### 6.5 精度与显存

- Merge 的 Region Mask 与画布累加至少用 FP32，最后转回输入 dtype；多 batch 逐帧独立写入，互不影响。
- Mask 只为实际邻接边羽化（外边界权重 1），实际重叠 < 2px 的边界不羽化以避免两端为 0；生成后按 Region 尺寸 / 邻接标记 / 混合参数缓存复用。
- 累加后严格检查权重 `> 0` 且有限、结果有限，失败时报错并给出无效像素数与包围盒。
- List 链路按块视图处理、不整批 `cat`，峰值不高于 Batch 链路（2.1.0 在 RTX 5060 Ti 上重跑，结果与 2.0 一致：4096×4096 fp16 pipeline 1142.1 → 1034.3 MB，merge 916.8 → 807.0 MB，infer 546.6 → 233.7 MB；2.2.0 未改动分块 / 拼图 / 颜色匹配算法与显存路径，数值沿用）。

### 6.6 2.1 升级说明

2.1.0 不改变几何算法、羽化数学与 ColorMatch 输出语义，只做接口收敛、严格解包与提示增强。

1. **Merge 统一入口**：删除 `AdaptiveTileMergeList`；`AdaptiveTileMerge` 声明 `INPUT_IS_LIST = True`，同时接收 Batch（`[batch_tensor]`）与 List（`[tile1, tile2, ...]`）输入，数值等价，输出始终是单个 `IMAGE`（非 list）。
   - 旧工作流把 `AdaptiveTileMergeList` 节点直接替换成 `AdaptiveTileMerge` 并重连相同端口即可；不提供旧节点别名或迁移脚本。
   - 示例 `03_tiling_img2img_lowvram.json` 已改为 `AdaptiveTileSplitList → … → AdaptiveTileMerge`。
2. **单值输入严格解包**（`node_utils.unwrap_single_input`）：统一 Merge 与 `AdaptiveTileColorMatchList` 的 `tile_info`、`blend_mode`、`feather_strength`、`output_scale`、`resample_method`（以及 ColorMatchList 的 `method`、`strength`、`reference`；2.3 起统一到 `AdaptiveTileColorMatch`）。
   - `[v]` → `v`；`[]` → 默认值（`tile_info` 空 list 报错，`reference` 空 list 视为未接入）；多元素 list 直接报错，不再静默取第一个；非 list 原值透传；
   - `tiles` 保留完整 list，由输入解释逻辑区分 Batch 张量与逐块 list；
   - UI 工作流由 ComfyUI 正常包装为单元素 list，无需改动；只有直接 Python 调用传入多元素 list 时会由「取第一个」变为报错。
3. **提示增强**：
   - Split 名义 `0 < overlap < 4px` 时 `info` 提示「重叠区域较窄（Npx），接缝羽化可能受限。建议增大 base_overlap，或减小 overlap_div_x / overlap_div_y。」；
   - Merge 基于 `tile_info` 网格邻接统计映射后实际重叠（水平边界统计 X 重叠、垂直边界统计 Y 重叠），`info` 提示「映射后无实际重叠，接缝羽化未生效」或「映射后实际重叠不足 2px，接缝羽化已退化为均值融合」；
   - 羽化边判定与提示共用同一网格邻接重叠数据源。
4. **共享参数校验**：Merge 与 ColorMatch 共用 `validate_option` / `validate_unit_interval`，非法 `blend_mode` / `method` / `strength` / `feather_strength` / `output_scale` / `resample_method` 的判定与报错一致（含拒绝 bool、NaN、inf 与越界值）。
5. **兼容性**：Split / Params / ColorMatch / 单图颜色匹配 / 对比查看节点的接口与控件不变；`tile_info` 仍为 v2；旧 1.x 工作流的 2.0 迁移步骤见 §6.1–§6.5。

### 6.7 2.2 升级说明

2.2.0 只扩展 `AdaptiveTileCompare` 的列表能力，不改分块几何、拼图与颜色匹配算法，也不新增节点。

1. **输入**：`AdaptiveTileCompare` 新增 `INPUT_IS_LIST = True`。`image_a` / `image_b` 均可接单图、Batch 或 List 逐块列表；两侧独立展平预览，各自切换帧，不要求配对；列表项可以尺寸不同或自带多帧。
2. **输出**：新增 `OUTPUT_IS_LIST = (True, True)`，直接透传输入容器：Batch 仍是单批张量（下游普通节点只执行 1 次）、List 仍是原列表（下游按块执行），不 `cat` / 不 `clone`。未连接侧返回 `[None]`，两侧都未连接返回 `([None], [None])`，空列表原样透传。
3. **UI**：节点 payload 结构与前端 `web/compare_viewer.js` 均未改动，旧工作流和已有预览状态可直接沿用。
4. **兼容性**：现有 Batch 工作流与直接 Python 调用语义不变；只有直接 Python 调用 `compare()` 时返回值容器按 `OUTPUT_IS_LIST` 形态返回（此前未连接侧为 `None`，现为 `[None]`）。

### 6.8 2.2.1 界面优化说明

2.2.1 仅调整前端 `web/compare_viewer.js` 的交互与视觉，不改 Python 接口、payload 结构、分块 / 拼图 / 颜色匹配算法与工作流格式。

1. **联动翻页与开关**：两侧均为多帧列表时默认联动，工具条新增「联动 / 独立」开关（仅两侧都 >1 帧时显示），采用共享逻辑游标保证帧数不等时回翻可逆；状态持久化到节点属性 `adaptive_compare_state_v1.linked`。
2. **角标统一**：双图模式（滑动 / 左右 / 上下）统一使用带下载图标的紧凑毛玻璃胶囊角标，左右模式 B 角标位于右上；滑动模式被遮挡侧角标渐隐下限为 65%。
3. **布局整理**：移除独立下载按钮行与角落下载按钮，下载入口并入角标；翻页器联动 / 独立两态样式统一；左右 / 上下模式移除整块浅色底板，改用 1px 分割线。
4. **兼容性**：旧工作流属性缺少 `linked` 时默认按联动处理；其余状态恢复逻辑不变。

### 6.9 2.3 升级说明

2.3.0 把分块颜色匹配的两个节点合并为一个 `AdaptiveTileColorMatch`，不改颜色匹配算法、几何与输出数值；节点总数 8 → 7。

1. **删除 `AdaptiveTileColorMatchList`**：旧工作流中的该节点会显示为缺失，替换为统一的 `AdaptiveTileColorMatch` 并按相同端口重连即可（不提供旧节点别名或迁移脚本）；控件未变。
2. **统一入口**：`AdaptiveTileColorMatch` 声明 `INPUT_IS_LIST = True`、`OUTPUT_IS_LIST = (True, False)`，与统一 `AdaptiveTileMerge` 保持一致：
   - Batch 链路（`AdaptiveTileSplit` 输出 `[batch_tensor]`）：按整批计算并返回 `[校正后整批张量]`；下游普通节点（Save Image / Preview Image / ImageInvert 等）仍只执行 1 次，接 `AdaptiveTileMerge` 结果不变。
   - List 链路（`AdaptiveTileSplitList` 输出 `[tile1, tile2, ...]`）：按块视图计算（不 `cat` 整批），返回逐块 list 供 `AdaptiveTileMerge` 拼接，保留低峰值显存路径。
   - 单块 List（`[tensor]`）与 Batch 不可区分，两者数值结果一致，统一按 Batch 处理。
3. **直接 Python 调用**：裸张量进 → 张量出（保持旧 Batch 调用语义），list 进 → list 出；传入 `[batch_tensor]` 时返回 `[out]`（此前返回张量）。
4. **严格解包与 `reference` 提示**：`tile_info`、`method`、`strength`、`reference`、`output_scale`、`resample_method` 继续用 `node_utils.unwrap_single_input()` 严格解包（`reference` 多元素 List 的报错末尾附带接法提示：接普通 IMAGE 输出，或先经 `AdaptiveTileMerge` 拼回整图）；`node_utils.unwrap_single_input()` 新增可选 `hint` 参数，仅多元素报错时追加提示。
5. **兼容性**：`AdaptiveTileSplit` / `SplitList` / `Merge` / `Compare` / 图像颜色匹配节点的接口、控件与输出容器不变；示例工作流 `05_tile_color_match.json` 原本使用的就是 `AdaptiveTileColorMatch`，无需改动。

### 6.10 2.3.1 预览生命周期与界面修正说明

2.3.1 仅调整前端 `web/compare_viewer.js`，不改 Python 接口、payload 结构、分块 / 拼图 / 颜色匹配算法与工作流格式。

1. **预览不随工作流持久化**：不再写入节点属性 `adaptive_compare_payload_v1`；旧工作流中的该属性在打开时自动删除。重启 ComfyUI 后 temp 目录被清空也不会再渲染失效图片。
2. **断线清理**：`image-a` / `image-b` 连接状态变化时清空对应侧预览与帧索引；只断一侧不影响另一侧。
3. **加载失败降级**：图片加载失败时清空失败侧 payload 并隐藏图片，显示无背景提示「预览已失效，请重新运行工作流。」，不再出现半透明错误遮罩面板。
4. **去除圆角框**：移除 `.atc-stage` 的圆角裁剪与错误遮罩底色，三种模式在放大后都不会出现圆角方框。
5. **运行失败提示**：空态待运行文案改为「已接线，运行工作流后显示预览。」；运行失败且无预览时显示上游节点检查提示，下一次运行开始或成功后清除。

### 6.11 2.4 视频预览与播放器说明

2.4.0 为 `AdaptiveTileCompare` 增加多帧视频预览与同步播放器，仍只扩展 `IMAGE` 序列（节点输入 `image_a` / `image_b`、输出透传语义与 `INPUT_IS_LIST` / `OUTPUT_IS_LIST` 均不变；原生 `VIDEO` 对比留待后续版本），不改分块几何、拼图与颜色匹配算法，也不新增 / 删除节点。

1. **媒体预览层独立**：新增 `media_preview.py` 负责媒体生成——1 帧 → 临时 PNG；2 帧及以上 → H.264 / `yuv420p` / CRF 15 / `+faststart` 的临时 MP4（PyAV `libx264`，`veryfast` 预设），最多 `min(总帧数, 300, floor(30 × fps))` 帧；混合尺寸帧统一到最大画布（黑色背景、整数像素居中、奇数边长补偶）；源画布长边超过 `MAX_PREVIEW_EDGE = 2048` 时仅视频预览按长边等比缩小。相比 2.3.x：不再受 `MAX_BATCH_PREVIEWS = 10` 限制逐帧生成 PNG，也不再使用前端翻页器来切换多帧（旧版 v1 多帧 PNG payload 仍兼容显示）。
2. **新参数 `fps`**：`INT`，默认 24，范围 1–60，仅影响视频预览的帧率与时间轴，不改变透传输出与原始帧率语义；示例 `04_image_compare.json`、`06_image_color_match.json` 已补该控件默认值 24。
3. **UI payload v2**：`adaptive_compare` 的 UI 数据升级为 `{version: 2, a: {...}, b: {...}}`，每侧 `kind` 为 `empty` / `image` / `video` / `error`；video 侧带 `filename, subfolder, type, width, height, source_width, source_height, downscaled, fps, frame_count, duration, total, truncated, mixed_sizes`；image 侧带 `images` 与可选 `fallback:{code, message}`。前端兼容读取 v1 旧 payload（单向兼容，不向 v1 写回）。
4. **降级**：缺少 PyAV / `libx264` 或编码失败时降级为首帧 PNG（`fallback.code` 为 `encoder_missing` / `encode_failed`）并在提示条显示「视频预览不可用，已显示首帧（共 N 帧）」，透传输出不受影响；降级 PNG 不缩小。
5. **前端媒体层与播放器**：每侧复用一个 `<video>` 元素，在滑动 / 左右 / 上下三种模式与 Alt+滚轮缩放、左键平移中复用同一解码画面；播放控制条提供播放 / 暂停、逐帧步进（`1/fps`）、时间轴同步定位、时间码、帧序号、`0.5× / 1× / 2×` 速度与循环开关；两侧同时存在时以 A 为主时钟，每 150ms 检查一次并只在偏差超过半帧（`0.5 / min(两侧 fps)`）时 seek 校正；较短侧停在末帧，时长不一致时提示并以较长一侧为时间轴。
6. **错误分层**：保留 2.3.1 的 `stale`（预览文件失效）与 `runFailed`（上游执行失败），新增 `mediaError`（文件存在但浏览器无法解码 / 播放，通过 `/view` Range 探测区分 404 与文件存在）；编码降级属于提示而非错误。
7. **生命周期**：继承 2.3.1——预览引用不持久化、断线清理对应侧、加载失败只丢弃失败侧；新增停止播放与重置视频状态：断开 / 视频文件变化 / 页面隐藏等会停止播放并回到起点，同一会话内重跑且视频文件未变时保留播放器状态。状态恢复范围见 [§1.9](#19-状态恢复范围)。
8. **当前帧下载**：图像侧仍下载原始分辨率 PNG；视频侧从当前播放画面通过 canvas 导出 PNG，命名 `image-a_frame_0001.png`（四位帧序号）。
9. **2.4.1 界面微调（已合入）**：`fps` 原生控件行隐藏、改由工具栏紧凑 `fps` 输入框编辑（值仍随工作流与 API prompt 保存）；循环播放默认开启；左键单击预览区（非拖动）切换播放 / 暂停；播放条时间 / 帧号标签固定最小宽度并使用等宽数字，避免位数变化引起跳动；视频角标不再显示帧率（仅 `宽 × 高`，截断时追加 `帧数/总数`）。
10. **验证**：`tests/test_media_preview.py`（2.4.0 时 28 项，2.4.2 扩充至 42 项）覆盖媒体生成、截断、混合尺寸、超大画布缩小、编码降级与失败清理；`tests/test_compare_viewer.py`（23 项）覆盖接口、透传与前端契约；真实 ComfyUI 0.50.0 冒烟新增 `/view` 对 MP4 的 Range（206 / `Accept-Ranges: bytes` / `moov` 前置）与 payload v2 校验。

### 6.12 2.4.2 媒体边界与稳健性修正

2.4.2 不改变节点接口、payload v2、前端交互与分块几何，只补齐媒体格式边界与两处稳健性：

1. **RGBA / 灰度 + Alpha 视频预览**：H.264 / `yuv420p` 预览视频没有 Alpha 通道。`media_preview.py` 的视频路径（`_to_rgb`）对 4 通道按 `rgb × alpha` 预乘合成到黑色背景，对 2 通道按 `灰度 × alpha` 同样处理，全透明像素输出黑色、半透明按比例变暗，与混合尺寸画布的黑色背景一致；`frame_to_uint8` 改为保留 2 通道，单帧 PNG 与降级首帧 PNG 仍原样保存 Alpha（`LA` / `RGBA`），3 通道与不透明像素不受影响。
2. **奇数画布显示比例**：编码流仍按 yuv420p 要求补偶（每轴最多 +1px，边缘复制），元数据 `width` / `height` 保持可见尺寸；常规尺寸下宽高比相对误差 < 0.2%（如 `1023 × 1025` 约 0.08%），三种模式下视频与图像共用同一 `.atc-img` 等比 contain 规则，前端缩放 / 平移、角标与下载命名均按可见尺寸计算，因此不追加前端裁剪补偿。若同尺寸的一侧为奇数画布视频、另一侧为单帧 PNG，两者理论差异不超过 1px。
3. **缩小 / 混合尺寸几何回归**：测试锁定缩小后主体中心偏移 ≤ 1px、黑边上下 / 左右差 ≤ 1px、混合尺寸先缩放再黑底居中仍对称、A / B 相同源画布得到完全相同的预览尺寸与 `downscaled` 标记。
4. **Merge 提示**：`info` 中 `split` 回退缩放与 `auto` 取整对齐使用不同措辞，并给出实际重采样块数 `K/N 块`（如 `7/9 块重采样 lanczos`），未发生缩放时不出现缩放提示。
5. **ColorMatch 稳健性**：`_overlap_transform` 增加同批块尺寸一致性与块数量校验（不满足直接报错）；`torch.linalg.solve` 抛出异常（含 `LinAlgError`）、结果含非有限值，或 float64 解在转回输入 dtype（如 `float16`）时溢出为 `inf`，均回退恒等变换，`info` 追加「重叠区线性求解失败，已回退为恒等变换」，透传输入不变、不中断工作流；List 输入仍返回逐块列表，多 batch 仅失败批原样透传（其余批正常校正）、全部失败时整批透传，同一提示只出现一次。
6. **验证**：全量单测 **271 项**通过（`tests/test_media_preview.py` 42 项、`tests/test_color_match.py` 44 项、`tests/test_pixel_regression.py` 36 项）；前端未改动，仍通过 `node --check`；真实 ComfyUI 0.50.0 冒烟 10 项全部通过，并额外做 RGBA 多帧 Compare 视频预览（透明白色区域黑底合成后解码均值 ≈ 0、不透明区正常，MP4 可解码 6 帧 / `yuv420p` / `moov` 前置，B 侧单帧 PNG 保留 `RGBA`）与编码失败注入降级（`fallback.code = encoder_missing`、A 侧降级 PNG 保留 `RGBA`、灰度 + Alpha 单帧 PNG 为 `LA`）。
