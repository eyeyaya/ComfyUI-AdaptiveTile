# Adaptive Tile 使用说明与交互细节

本文档补充 [README](../README.md) 里没有展开的操作细节，重点说明**图像对比查看器的手势 / 快捷键与列表支持**、**2.4 多帧视频预览与同步播放器**、**2.6 原生 VIDEO 对比节点（`AdaptiveTileVideoCompare`）与 2.7 逐帧流式 VIDEO 预览（源分辨率、无整窗预算、单帧资源预检）**、**两种颜色匹配节点的适用场景与参数含义**、**2.0 迁移指南、2.1 升级、2.2 对比节点列表支持、2.2.1 界面优化、2.3 颜色匹配统一入口、2.3.1 预览生命周期修正、2.4.2 媒体边界修正与 2.5 对比查看器交互升级**，以及常见问题的排查方式。适用于插件 2.7.1 及后续版本（各版本变更见 [README 更新日志](../README.md#更新日志)，接口与工作流迁移见 [§7](#7-20-迁移指南)）。

## 目录

- [1. 图像对比查看（AdaptiveTileCompare）交互说明](#1-图像对比查看adaptivetilecompare交互说明)
- [2. 视频对比查看（AdaptiveTileVideoCompare）交互说明](#2-视频对比查看adaptivetilevideocompare交互说明)
- [3. 分块颜色匹配（AdaptiveTileColorMatch）](#3-分块颜色匹配adaptivetilecolormatch)
- [4. 图像颜色匹配（AdaptiveTileImageColorMatch）](#4-图像颜色匹配adaptivetileimagecolormatch)
- [5. 示例工作流说明](#5-示例工作流说明)
- [6. 常见问题（FAQ）](#6-常见问题faq)
- [7. 迁移指南：2.0 迁移、2.1 升级、2.2 对比节点列表、2.3 颜色匹配统一、2.4 视频预览、2.6 原生 VIDEO 对比与 2.7 流式预览](#7-20-迁移指南)

## 1. 图像对比查看（AdaptiveTileCompare）交互说明

`AdaptiveTileCompare` 是一个带预览的输出节点：把两侧 `IMAGE` 输入保存为临时 PNG（单帧）或 MP4（多帧序列）并显示在节点内，同时把输入原样透传给 `image_a` / `image_b` 输出槽。它不改变图像内容，只负责对比与查看。2.2 起两侧输入同时支持单图、Batch 批次与 List 链路的逐块列表（`INPUT_IS_LIST = True`），输出按 `OUTPUT_IS_LIST = (True, True)` 原样透传，可直接串接统一 Merge 等下游节点。2.4 起多帧输入改为视频预览（参数 `fps` 仅影响预览播放速度），单帧仍为静态 PNG。

### 1.1 预览何时出现

- 至少连接一侧并**运行工作流**后才会显示图像；只接线未运行时，图像下方显示「已连接 / Connected」，预览区显示提示文字「已接线，运行工作流后显示预览。」
- 两侧都未连接时显示空状态提示；只连接一侧时只显示该侧，未连接侧输出容器为 `[None]`（按列表输出约定包装，不要接到下游）。
- 预览媒体存放在 ComfyUI `temp` 目录（单帧 PNG / 多帧 MP4），因此**预览只在当前会话有效，不随工作流保存**：重启 ComfyUI 或重新打开工作流后回到空态/待运行提示，运行工作流后重新生成预览。打开 2.3.0 及更早保存的工作流时，会自动清除旧版写入的预览元数据（`adaptive_compare_payload_v1`），不会再出现假帧数、可点下载或 404 破图。
- 连接状态变化（接线或断开）会立即清空对应侧的旧预览；断开后回到空态。若预览临时文件在会话内失效，该侧会丢弃元数据并提示「预览已失效，请重新运行工作流。」，不影响另一侧正常图像/视频。
- 若本轮运行失败且本节点未产出预览，空态会提示「上次运行未生成预览，请检查上游节点（如 Load Image）。」，下一次运行开始或成功后自动清除。
- **媒体类型规则（2.4 起）**：某一侧展平后 1 帧 → 临时 PNG 静态预览；2 帧及以上 → 按 `fps` 编码为 H.264 临时 MP4（`yuv420p`、CRF 15、`+faststart`）并显示播放器；从节点参数 `preview_start` 指定帧（1 起，默认 1）开始，最多预览 `min(剩余帧数, 300, floor(30 × fps))` 帧。未从第 1 帧开始或未覆盖到末尾时会在提示条与角标标注预览区间（如 `第 301–600 帧（共 720 帧）`）；起点为 1 且超出上限时仍显示「仅预览前 N/M 帧」与角标 `N 帧（共 M）`。编码器不可用或编码失败时降级为预览窗口首帧 PNG 并提示「视频预览不可用，已显示首帧（共 N 帧）」（起点非 1 时为「已显示第 N 帧」），不影响透传输出。带 Alpha 的帧（RGBA 或灰度 + Alpha）在视频预览中按黑底预乘合成（全透明 → 黑，半透明按比例变暗），单帧 PNG 与降级 PNG 保留原始 Alpha（2 通道存为 `LA`、4 通道为 `RGBA`）。
- **混合尺寸与超大画布**：同一侧帧尺寸不一致时统一到最大画布（黑色背景、整数像素居中，不缩放不裁切），提示条与角标会标注；源画布长边超过 2048 时仅在视频预览链路按长边等比缩小（如 `3700 × 4832 → 1568 × 2048`），透传输出、单帧 PNG 与降级 PNG 保持原始分辨率。奇数画布在编码侧最多补 1px 偶数边（边缘复制），元数据、角标与缩放 / 平移仍按可见尺寸计算；常规尺寸（约 400px 以上）下补边引起的宽高比相对误差 < 0.2%，实际不可察觉。

### 1.2 三种对比模式

工具栏第一行是「滑动 / 左右 / 上下」三个模式按钮，当前模式高亮显示；右侧依次为联动开关（纯图标 `24×24`，仅两侧都至少有 2 帧时出现，高亮表示联动）、紧凑的 `fps` 输入框（1–60，默认 24，回车或失焦生效，非法值自动还原；仅存在可播放视频时显示，单张预览时自动隐藏；仅影响多帧视频预览，修改后需重新运行工作流）、紧凑的「起点」输入框（对应 `preview_start`，1–1000000，仅在预览被截断或起点非 1 时显示，短序列隐藏；修改后需重新运行工作流）与复位按钮。原生 `fps`、`preview_start` 参数行均已隐藏，值仍随工作流保存并进入 API prompt。

| 模式 | 显示方式 | 鼠标行为 |
|---|---|---|
| 滑动（默认） | 两张图叠在同一区域，A 在左、B 在右，中间一条 1px 差值混合分割线 | **鼠标在预览区内移动，分割线即实时跟随**（不需要按住左键）；按住左键拖动也可以；移出预览区后分割线停在当前位置 |
| 左右 | A 在左半、B 在右半，各自完整显示（`contain`，不拉伸） | 无分割线，移动鼠标不改变对比位置 |
| 上下 | A 在上半、B 在下半，各自完整显示 | 无分割线，移动鼠标不改变对比位置 |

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
- 多帧视频侧以预览区下方的播放控制条为主；2.5 起角标内恢复 `‹ k/N ›` 翻页器（视频侧按**全局帧号**显示，如 `301/720`；旧版 v1 多帧 PNG 沿用原序号），与播放条的逐帧按钮共用同一套逐帧定位逻辑，联动 / 独立两态几何一致、仅以明度区分。
- **联动开关（2.5 起恢复为纯图标并覆盖视频侧）**：两侧都至少有 2 帧（视频或旧版 v1 PNG 序列）时，工具栏显示 `24×24` 链条图标开关，默认开启（高亮）；开启时点任一侧角标翻页、播放条逐帧按钮或快捷键，两侧同步切换；关闭后进入独立态：**播放条（上一帧 / 下一帧、时间轴、帧号输入、快捷键）只控制主控侧（默认 A）**，不改变另一侧当前帧，播放条帧号 / 时间轴范围按主控侧自己的帧数计算；两侧都是视频时播放条出现可点击的 `A` / `B` 侧别徽标，点击在 A / B 间切换主控侧并保存到节点 properties 的 `masterSide`；角标翻页只移动被点击的一侧；播放时两侧从各自位置同时播放、不做强制同步，已到末帧的一侧再按播放会从 0 重播；重新开启联动时以当前主帧对齐两侧并重新定位视频。悬停 title 说明当前状态与点击后的动作。
- 视频帧率由工具栏 `fps` 输入框决定（默认 24，范围 1–60，仅影响预览视频的播放速度与时间轴，不改变透传输出）；只连接了上游而未运行、或 `fps` 改变后，需要重新运行工作流生成新预览。
- **预览起点**由节点参数 `preview_start` 决定（`INT`，默认 1，范围 1–1000000）——多帧序列从该帧起截取预览窗口，仅影响预览，不改变透传输出；修改后需重新运行工作流生效。原生 `preview_start` 参数行已隐藏，由工具栏「起点」输入框编辑：仅在预览被截断（超出编码上限）或起点非 1 时显示，短序列不占位置。起点超出总帧数时夹到最后一帧；窗口只剩 1 帧（如起点在末帧）时按单帧 PNG 预览并在角标与提示条标注全局帧号。与帧号跳转的分工：帧号跳转在**当前预览窗口内**定位（超区间夹到区间首 / 末帧），「起点」控件用于切换预览窗口本身（如超过 300 帧的序列跳看后续区间）。
- 编码上限：每侧最多预览 `min(剩余帧数, 300, floor(30 × fps))` 帧（如 `fps=24` 或 `fps=10` 时最多 300 帧，`fps=5` 时最多 150 帧，`fps=1` 时最多 30 帧）。超出时截断，提示条显示「A 侧仅预览前 N/M 帧」，角标显示 `N 帧（共 M）`（未截断时显示 `N 帧`），悬停可看 `仅预览前 N/M 帧`。
- **编码进度**：多帧视频编码时通过节点 `hidden.unique_id` 向 ComfyUI 节点进度区上报 `编码 A 侧：x/y 帧` / `编码 B 侧：x/y 帧`（每 0.1s 最多一次，首帧与末帧必发）；只用于界面提示，编码失败或运行环境没有进度接口时静默跳过，不影响预览生成与透传输出。
- **全局帧号**：播放条帧号、角标翻页器、时间轴悬停提示、帧号输入跳转与下载文件名统一使用**全局帧号**（`起始偏移 + 本地帧索引 + 1`），分母为该侧全局总帧数。例如 720 帧设置 `preview_start = 301` 时，预览窗口为第 301–600 帧：帧号显示 `301/720`，角标显示 `第 301–600 帧（共 720 帧）`，提示条显示「A 侧仅预览第 301–600 帧（共 720 帧）」。联动开启时两侧预览帧数不等时，帧号跟随预览帧数更多的一侧（并列时取 A 侧）；独立态下播放条只控制主时钟侧，帧号、分母与时间轴范围都按主时钟侧自己的帧数计算。

**播放控制条（2.4 新增）**

至少一侧为视频预览时，预览区下方出现一条播放控制条；不自动播放，两侧视频默认静音，不阻塞浏览器自动播放策略。**循环开关默认开启**（播到末尾自动回绕）；**左键单击预览区（视频画面）可切换播放 / 暂停**，按下到抬起位移超过 4px 的拖动（平移或拖动分割线）不会误触；帧号标签使用等宽数字并固定最小宽度 `7.5ch`，播放中不会因位数变化左右跳动。

2.5 起播放条**移除时间码与轨道刻度线**（窄节点下刻度拥挤且与帧不对齐，时间码在播放中变化过快又与帧号信息重复）：逐帧定位以帧号为准，悬停时间轴仍显示目标全局帧号。

| 控件 | 行为 |
|---|---|
| 播放 / 暂停（`▶` / `⏸`） | 播放或暂停全部视频侧。联动开启时全部播到末尾后从头开始，处在末帧的较短侧不会重复从末帧重播；联动关闭（独立态）时两侧从各自当前位置同时播放、保持帧偏移，已到末帧的一侧再按播放会从 0 重播 |
| 上一帧 / 下一帧（`‹` / `›`） | 暂停状态下按当前主控侧的 `1/fps` 整帧步进，范围限制在 `0 … 预览帧数-1`（与时间轴同步）；联动开启时两侧同步步进，联动关闭（独立态）时**只步进主控侧（默认 A，可点击侧别徽标切换）**，另一侧不动。定位到帧中点（`(帧号 + 0.5) / fps`），避免 Chromium 对精确帧边界 seek 吸附到上一帧导致「帧号变了画面没变」（2.5 修复） |
| 主控侧徽标（`A` / `B`） | 仅联动关闭（独立态）且两侧都是视频时显示在时间轴与帧号之间，标明播放条当前控制的一侧（默认 A）；点击在 A / B 间切换主控侧，帧号、时间轴范围、悬停与逐帧步进随之切换，选择保存在节点 properties 的 `masterSide` |
| 时间轴（range） | 按帧吸附：`min=0`、`max=预览帧数-1`、`step=1`，拖动与键盘方向键都以整帧为单位，内部按帧中点 `(帧号 + 0.5) / fps` 定位并暂停，松手后按拖动前是否正在播放恢复；联动开启时定位全部视频侧并取两侧最大帧数 / 较长时长，独立态只定位主控侧、范围与时长取主控侧自己的值。无刻度线，悬停显示将要跳到的帧号（如 `帧 13 / 24`；起点非 1 时显示全局帧号，如 `帧 451 / 720`） |
| 帧序号 | 显示全局帧号 / 全局总帧数（如 `25/48`、`301/720`），字号 `12px`、固定最小宽度 `7.5ch`；**点击后变为输入框**：输入全局帧号（1 起始）或从标签复制的 `301/720`，在窗口内回车或失焦跳转（联动时同步两侧，独立态只定位主控侧）；输入**当前预览窗口之外**的全局帧号时，播放条上方即时提示「第 N 帧不在当前预览窗口（第 A–B 帧），回车将起点设为 N 并重新运行」，按 `Enter` 写回 `preview_start` 并重新运行工作流（显示「已将起点设为第 N 帧，正在重新运行工作流…」；前端缺少 `queuePrompt` 时提示手动运行），失焦不生效、`Esc` 取消；非法输入还原。跳转时如有播放会先暂停。悬停 title 会显示可预览区间（如 `可预览第 301–600 帧，共 720 帧`） |
| 速度按钮 | 在 `0.25× / 0.5× / 1× / 2× / 4×` 间循环切换，同时应用到所有视频侧 |
| 循环开关 | 默认开启；开启后播到末尾自动回绕到开头继续播放；关闭时停在末帧 |

**播放快捷键**

- 焦点在播放条（可 `Tab` 聚焦或点击播放条空白处）时：`Space` 播放 / 暂停，`←` / `→` 逐帧，`Shift + ←/→` 步进 10 帧，`Home` / `End` 跳到首 / 末帧；滑动对比模式下播放条聚焦时方向键仍用于逐帧。联动关闭（独立态）时这些按键只作用于主时钟侧。
- 焦点在预览区（非滑动对比模式，或滑动模式但仅连接一侧）时：快捷键与播放条一致；滑动双图对比模式下舞台的 `←` / `→`（`Shift` 10%）、`Home` / `End` 仍用于调整分割线，`Space` 仍可切换播放 / 暂停。
- 焦点在时间轴滑块上时保留原生行为：方向键按整帧步进，`Home` / `End` 首 / 末帧，`Space` 切换播放 / 暂停。
- 帧号输入框内 `Enter` 确认、`Esc` 取消；多条提示折叠时可聚焦后按 `Enter` / `Space` 展开或收起。

**同步规则**

- 两侧同时为视频时，以 **A 侧为主时钟**；A 播完而 B 还没播完时改由 B 推进。每 150ms 检查一次 B 与主时钟的时间偏差，只有超过半帧阈值（`0.5 / min(两侧 fps)`）才 seek 校正，避免频繁跳帧。
- 两侧时长不一致时，时间轴与当前时间以较长一侧为准，较短一侧停在末帧等待；提示条显示「两侧时长不一致，时间轴以较长一侧为准」。
- 联动关闭（独立态）时不做强制同步：两侧保留各自的帧偏移，播放条（逐帧 / 时间轴 / 帧号 / 快捷键）只控制主控侧（默认 A，可点击 `A` / `B` 徽标切换），不改变另一侧；角标翻页只移动被点击的一侧；播放时两侧从各自位置同时播放，已到末帧的一侧再按播放从 0 重播；重新开启联动时以当前主帧对齐两侧。
- 只有一侧为视频、另一侧为静态图时，播放条只控制视频侧，静态图保持显示；切换滑动 / 左右 / 上下模式、Alt+滚轮缩放或左键平移时视频画面同步变换（复用同一个 `<video>`，不会重复解码）。

**内容提示条**

预览区下方以单行小字提示以下状态（可能同时出现多条，按侧标注）。默认只显示一行摘要（超出省略，悬停 `title` 可看全文）；多条同时出现时折叠为「首条 +（另有 N 条，点击展开）」，点击提示条或聚焦后按 `Enter` / `Space` 展开 / 收起；只有一条时直接显示完整内容、不可点击折叠。

| 提示 | 触发条件 |
|---|---|
| `视频预览不可用，已显示首帧（共 N 帧）`（起点非 1 时为 `已显示第 N 帧`） | 缺少 PyAV / `libx264` 或编码失败，后端降级为预览窗口首帧 PNG |
| `image-x 视频预览已缩小：源宽 × 源高 → 预览宽 × 预览高` | 源画布长边超过 2048，仅视频预览等比缩小 |
| `image-x 含不同尺寸帧，已按黑底居中` | 同一侧帧尺寸不一致，后端统一到最大画布 |
| `image-x 仅预览前 N/M 帧` | 起点为 1，超过帧数或时长上限被截断 |
| `image-x 仅预览第 A–B 帧（共 M 帧）` | 设置了 `preview_start`（起点非 1）或预览窗口只剩 1 帧，按全局帧号标注区间；单帧时为 `仅预览第 A 帧（共 M 帧）` |
| `两侧时长不一致，时间轴以较长一侧为准` | 两侧视频时长不同 |
| `视频预览无法解码或播放，请重新运行工作流。` | 文件仍存在但浏览器无法解码 / 播放（`mediaError`）；若探测发现文件已不存在则按「预览已失效」处理 |

**错误分层**

- `stale`（预览文件失效，如重启后 temp 被清理 / 404）：该侧丢弃元数据并提示「预览已失效，请重新运行工作流。」；
- `runFailed`（上游执行失败且本节点未产出预览）：空态提示检查上游节点；
- `mediaError`（文件存在但浏览器无法解码或播放）：只有错误侧时在空态正文显示「视频预览无法解码或播放，请重新运行工作流。」，另一侧正常显示且不重复提示；
- 编码降级（`fallback`）：属于提示而非错误，画面显示降级首帧 PNG，同时显示提示条。

三种错误状态与编码降级互相独立；任一侧失败只丢弃该侧，不遮挡另一侧。

**下载当前帧**

- 每侧的下载图标内联在各自角标末尾（按钮文字与提示显示为 `A` / `B`），下载的是**当前预览帧**的 PNG：图像侧下载原始分辨率 PNG（不是缩放后的预览截图）；视频侧把当前播放画面绘制到 canvas 导出 PNG（来自视频预览，分辨率同预览画布，并非无损原始帧）。
- 文件命名（2.5.1 起界面标识统一为 `A` / `B`，**文件名仍沿用 `image-a` / `image-b` 前缀**；多帧与视频侧统一按**全局帧号**）：
  - 单帧图像：`image-a.png` / `image-b.png`
  - 视频侧当前帧：`image-a_frame_0001.png`（全局帧号补零四位；设置 `preview_start = 301` 时首帧为 `image-a_frame_0301.png`，`image-b` 同理）
  - 单帧 PNG 但全局总帧数大于 1（如起点落在末帧）：`image-a_10.png`（按全局帧号补零两位）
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
| 播放速度 / 循环开关 | 否 | 播放速度档位为 `0.25× / 0.5× / 1× / 2× / 4×`，是当前页面会话内的临时状态，重新加载页面后回到 `1×`；循环开关默认开启，重新加载页面或重新载入工作流后恢复开启 |
| 当前批次索引（图像翻页型 / v1 兼容） | 否 | 重新加载页面后回到第 1 帧；同一会话内调参重跑且该侧帧数未变时保留当前帧（联动状态下任一侧帧数变化则两侧归 0） |
| 联动 / 独立开关（`linked`） | 是，保存在节点 properties | 默认开启，重新打开工作流后恢复；两侧都至少有 2 帧（视频或 v1 PNG 序列）时生效 |
| 独立态主控侧（`masterSide`） | 是，保存在节点 properties | 默认 A 侧；在独立态点击播放条 `A` / `B` 徽标切换，重新打开工作流后恢复 |
| 节点参数 `fps` | 是，保存在工作流节点控件 | 默认 24；原生 `fps` 参数行已隐藏，由工具栏紧凑 `fps` 输入框编辑，修改后需重新运行工作流生效 |
| 节点参数 `preview_start` | 是，保存在工作流节点控件 | 默认 1（1 起）；多帧预览起始帧，只影响预览窗口、不改变透传输出，修改后需重新运行工作流生效；原生行隐藏，由工具栏「起点」输入框编辑（仅预览截断或起点非 1 时显示） |

## 2. 视频对比查看（AdaptiveTileVideoCompare）交互说明

`AdaptiveTileVideoCompare`（显示名「视频对比查看 (Video Compare)」）是 2.6.0 新增的独立节点，用于在节点内对比两段**原生 `VIDEO`**（如 `Load Video` / `Create Video` 的输出），并把两侧 `VIDEO` 对象原样透传给下游。它与图像对比节点 `AdaptiveTileCompare` **共享同一套查看器与播放器界面**（三种对比模式、Alt+滚轮缩放、左键平移、播放条、联动 / 独立切换、下载等），但**时间语义不共享**：图像节点使用节点 `fps` 控件与「两侧较长一侧」时间轴；视频节点使用每侧源视频帧率与实际预览窗口时长，时间轴 / 时长只跟随主控侧（联动态 A 为主控，独立态 `masterSide`）。音频不进入节点内预览，但随原始 `VIDEO` 对象完整透传。

### 2.1 输入与输出

- **输入**（可选，类型只接受 `VIDEO`）：API 名为 `video_a`、`video_b`，节点 socket 显示为 **`A`** / **`B`**；每侧只支持**单个 `VIDEO` 对象**（ComfyUI 列表包装 `[video]` 或直接调用传入裸 `VIDEO` 均可）。收到 `[None]`、多个元素（多 `VIDEO` 或混合类型）或非 `VIDEO` 输入会明确报错，不静默取第一个；两侧都未连接（省略或 `None` / `[]`）时该侧为空。
- **参数 `preview_start`**（`INT`，默认 1，范围 1–1000000，步长 1）：预览起始帧，A / B 两侧分别按**各自源视频帧序号**定位（从 1 开始）；越界时夹到该侧最后一帧；**只影响预览，不改变透传输出**，修改后需重新运行工作流生效。原生参数行隐藏，由工具栏「起点」输入框编辑（仅在预览被截断或起点非 1 时显示）。起点落在末尾等窗口只剩 1 帧的场景按单帧 PNG 预览。
- **节点没有 `fps` 控件**：预览视频按每侧源视频帧率编码（payload 同时给出有理数 `source_fps: {numerator, denominator}` 与兼容浮点 `fps`）；同一节点内的 A / B 可以是不同帧率、不同分辨率、不同时长的视频，互不影响。
- **输出**：API 名为 `video_a`、`video_b`，socket 显示为 **`A`** / **`B`**；输出就是输入两侧的**原始 `VIDEO` 对象**（不重新封装、不重编码、不复制，音频等轨道完整保留），可继续接 `Save Video`、`Get Video Components` 等下游节点。预览解码 / 编码失败、降级都不影响透传。
  - 节点声明 `INPUT_IS_LIST = True`、`OUTPUT_IS_LIST = (True, True)`、`OUTPUT_NODE = True`：与 `AdaptiveTileCompare` 一致，输出端始终是列表容器（`[video]` 为浅拷贝的新列表，元素仍是同一 `VIDEO` 对象），单侧输入也会以 `[video]` 透传；未连接侧为 `[None]`（请不要接到下游）；即使两个输出都不接线，运行工作流也会执行并刷新节点内预览。
  - 节点不修改输入 `VIDEO` 对象本身；预览失败只记录在界面与日志，工作流仍可成功结束。

### 2.2 预览生成与诊断规则（2.7.0 起：逐帧流式解码 + uint8 持续编码）

- **按侧独立生成**：A / B 各自读取元数据、规划窗口并逐帧解码 / 编码，互不影响；窗口 1 帧生成 PNG，2 帧及以上按该侧源帧率由**单一编码器持续写入** H.264 / `yuv420p` / `+faststart` 临时 MP4（编码参数与图像节点一致）；保留源有效分辨率（不缩放，`downscaled=false`），不物化整窗帧缓存。
- **预览来源（Adapter）**：`VideoFromFile`（`Load Video`）直接读取有界流，支持 trim / crop / 旋转 / 镜像与 Alpha；`VideoFromComponents`（`Create Video` 默认 `codec="none"`）直接按帧读取 `images`（支持 float32 / float64 / uint8、非连续输入与独立 Alpha），不重新序列化整段视频；`VideoFromList` 及其他未注册 VIDEO 类型返回 `streaming_unavailable`，不静默回退整段 `get_components()` / `save_to()`。
- **预览窗口上限**：仅 `min(剩余帧数, 300, floor(30 × 源帧率))`（A / B 两侧独立计算），**不再按 768 MiB 整窗预算缩短窗口**（1080p / 4K 均可完整 300 帧）；解码前按旋转后、裁剪前的解码尺寸做单帧资源预检（`MAX_FRAME_PIXELS = 33,177,600` 像素 / `MAX_FRAME_WORKING_SET_BYTES = 512 MiB` 估算工作集，按 2.4 的 4K / 8K 实测定稿）：4K（含 Alpha）与 8K（7680×4320）通过，超过 8K 像素或估算工作集的源（如 8000×6000、8192×4320）该侧返回 `preview_resource_limit`（details 含 `decoded_width/decoded_height/estimated_frame_bytes/pixel_limit/byte_limit` 等），不进行解码。该预检只是分辨率门槛，不是内存上限：实测（16 GB 内存机器，基线约 680 MiB）4K 121 帧仅解码峰值增量约 480 MiB（300 帧相同，不随帧数累积）、完整编码增量约 1.07–1.09 GiB（121 与 300 帧几乎一致）；8K 4 帧解码增量约 1.2 GiB、编码增量约 1.3 GiB（主要由 FFmpeg 解码线程缓冲与 libx264 内部缓冲贡献）；8K 可通过但不承诺低内存机器。
- **有效尺寸与方向**：旋转（90° 步进）与镜像按容器方向合成后作用于像素，再应用 trim / crop；`width/height` 为旋转 + 裁剪后的有效显示尺寸。奇数边长只在编码侧补 1px 偶边，可见尺寸、payload 与降级 PNG 保持奇数原尺寸。
- **有效窗口与帧定位（2.7.1 起）**：`trim_duration > 0` 时有效窗口终点为**独占上界**（`pts >= end_pts` 停止且不产出），起点 / 终点均用 `Fraction` 精确计算并向上取整（`fraction_ceil`，修复非整数 tick 边界；整数 tick 语义不变）；计数与 `iter_frames` 共用同一有效窗口逻辑。从 0 起起点索引逐帧读取，达到计划帧数、trim 终点或 EOF 即停（`trimmed_tail_frames` 恒 0）。实际解码少于预期时按实际帧数生成预览、**不补帧**，payload 记录 `expected_frame_count`、`decoded_frame_count`（实际读取并进入合成的帧数；编码降级 PNG 时也不改为 1）、`trimmed_tail_frames`、`shortfall_frames`、`shortfall_reason`（仅正常完成且少帧时写入：`end_of_stream` 表示遍历完有效窗口仍少于 metadata 估算，含 VFR 声明帧率估算偏差；`decode_shortfall` 表示未到窗口末尾却少帧；编码降级 `fallback` 与 `error` payload 不写，避免把编码失败误标为 EOF）与 `total_frames_exact`（已知 metadata 的 payload 含降级 PNG 与 `error` 均带；仅 metadata 阶段失败无此字段）。日志按实际原因区分「解码少帧」「编码失败后降级」「错误结束」三种措辞。
- **计数与时长（2.7.1 起）**：三级优先级——① 无 trim 且容器帧数可用（`stream.frames > 0`；仅 `mov` 家族标 `exact=true`）→ ② 元数据可观测的**源时长**（`stream.duration × time_base` 优先，缺失时仅在容器只有一条视频流时取 `container.duration / av.time_base`）与声明帧率（`average_rate`，缺失时可由 `stream.frames / source_duration` 推导）估算 `total = max(1, round(duration × fps))`，`exact=false`、不解码、不整段 demux（MKV / WebM 走此级，VFR 声明帧率偏离实际时 `total` 可能明显偏离，如 30 帧样本估算 49 帧）→ ③ 帧解码流式计数（仅 ①② 均不可用，如 raw H.264；与解码共用有效窗口逻辑，正常遍历完有效窗口——到达 trim 终点或 EOF——才 `exact=true`，异常报 `metadata_failed` `stream_count_failed`，不返回部分计数）。仅由 `trim_duration` 得到的有效时长（`metadata.duration`）不代表源时长可用，不触发步骤 ②；`metadata.duration` 为有效视频时长（源时长可用时按 trim 裁剪，源时长缺失且 `trim_duration > 0` 时取 `trim_duration`，否则计数后取 `total / frame_rate`）。已删除按 packet 计数的兼容分支，不再出现「6 帧 MKV 计 7 帧」。
- **时间轴模式与无 pts 流（2.7.1 起）**：时间轴模式由流起点首个解码帧固定：首帧无 pts（如 raw H.264）→ 整段合成时间轴 `t_k = k / 帧率`，不使用 seek，`VideoFrame.pts` 与 `VideoFrame.time` 为 `None`，trim 起点 / 终点与 `preview_start` 仍生效；首帧有 pts → 整段 PTS 时间轴。PTS 流后续帧（含 seek 后）意外缺失 pts 时不切换时间轴、不跳过该帧，立即报 `decode_failed`（`details.reason="missing_pts_mid_stream"`）；计数回退路径包装为 `metadata_failed`（`stream_count_failed`）。
- **`truncated` 兼容语义**：保留 2.6.0 公式 `start > 0 or start + frame_count < total`（基于 metadata `total`）计算；当 `total_frames_exact=false` 且 `shortfall_reason="end_of_stream"`（如 MKV VFR 30 帧样本估算 49 帧实际 30 帧、带 `trim=(0,1.0)` 估算 24 帧实际 14 帧）时 `truncated=true` 仅表示实际产出少于估算总数，**不代表仍有未预览帧**；是否仍有未预览内容须结合 `frame_count`、`expected_frame_count`、`shortfall_frames`、`shortfall_reason` 判断。前端沿用该字段只做展示，语义未改。
- **`total_frames_exact`**：`mov` 家族容器（含 `mov,mp4,m4a,3gp,3g2,mj2` 别名串）无 trim 且容器帧数可用时为 `true`；MKV / VFR、带 trim、时长估算为 `false`；`VideoFromComponents` 恒 `true`；流式计数回退在正常遍历完有效窗口（到达 trim 终点或 EOF）时标 `true`（计数异常报 `metadata_failed`，不返回部分计数）。
- **Alpha**：带 Alpha 的视频（如 ProRes 4444 `yuva444p12le`）与 `VideoFromComponents` 的独立 Alpha（`alpha` 张量或第四通道）逐帧按整数公式 `(rgb × alpha + 127) // 255` 合成为黑底 RGB，不保留透明通道、不整窗复制；单帧 PNG 或编码降级 PNG 同样按黑底合成。VP9 Alpha 的 WebM 不被 ComfyUI `VideoFromFile` 返回 Alpha 时按不透明视频显示（上游解码能力限制）。
- **编码降级**：仅当编码侧失败（缺少 PyAV / `libx264` → `fallback.code="encoder_missing"`；编码初始化 / 写入 / 关闭失败 → `"encode_failed"`）时，该侧删除半成品并降级为窗口首帧 PNG 并提示，不影响另一侧与透传；**帧源解码异常（`decode_failed` 等）原样传播为该侧错误 payload，不降级 PNG**；清理异常只记日志、不覆盖原始错误。
- **VFR 说明**：VFR 起点按平均帧率近似定位、按有效窗口过滤，不承诺源视频帧级精确定位；metadata 估算总帧数来自容器时长 × 声明平均帧率，声明帧率偏离实际时 `total` 可能明显偏离（`total_frames_exact=false`，如 30 帧样本估算 49 帧）。联动播放按**预览窗口相对时间**同步，不承诺两侧源视频绝对时间一致。
- **`VideoFrame.time` 语义（2.7.1 明确）**：`time = float(pts × time_base) − trim_start`，即「源时间轴时间戳 − 有效视频 trim 起点」，**不保证未 trim 首帧为 0**（非零时间轴容器首帧时间 = 容器起点偏移 − trim_start；R22 实测 pts=1000 / time_base=1/1000 / trim_start=0 → 1.0 s，trim_start=0.5 → 0.5 s）；仅作诊断用途，不参与窗口定位、播放同步或帧定位；无 pts 流为 `None`，`VideoFromComponents` 为 `source_index / fps`。
- **错误码**：`streaming_unavailable`（`VideoFromList` / 未注册 VIDEO 类型；payload 含 `video_type` 与改用 `CreateVideo` 默认 `codec="none"` 或落盘后 `Load Video` 的提示）、`metadata_failed`（容器 / 元数据 / 帧率 / 方向读取失败；缺少 `get_stream_source` / `get_active_trim_window` / `get_active_crop_rect` 或返回值非法，`details.reason` 为 `unsupported_stream_source` / `missing_trim_api` / `missing_crop_api` / `invalid_trim_window` / `invalid_crop_rect`；流式计数失败 `stream_count_failed`；Components 帧率缺失 `frame_rate_unavailable`，已关闭 / 缺少组件读取接口 `components_unavailable`）、`invalid_video`、`invalid_preview_start`、`preview_resource_limit`、`decode_failed`（帧源解码 / 像素转换异常、帧尺寸与 metadata 不一致、PTS 流中途缺失 PTS `details.reason="missing_pts_mid_stream"`、产出 0 帧）、`preview_failed`（节点兜底），编码侧降级以 `kind="image"` + `fallback.code`（`encoder_missing` / `encode_failed`）表示；2.6.0 的 `trim_unavailable` / `trim_failed` / `frame_position_uncertain` 不再产生。单侧失败时该侧 payload 为 `{kind: "error", code, message, ...details}`，另一侧仍正常显示与透传。

### 2.3 界面与时间语义

界面元素（滑动 / 左右 / 上下、复位、Alt+滚轮缩放、左键平移、播放条、速度、循环、点击预览区切换播放、联动开关、独立态侧别徽标、提示条、快捷键、中英文切换、下载按钮与文件名规则）与 [§1](#1-图像对比查看adaptivetilecompare交互说明) 完全一致，下面只列出与图像节点的差异。

| 项目 | 图像对比（`AdaptiveTileCompare`） | 视频对比（`AdaptiveTileVideoCompare`） |
|---|---|---|
| 输入类型 | `IMAGE`（单图 / 批次 / 逐块列表） | `VIDEO`（每侧单个原生 `VIDEO` 对象） |
| 帧率 | 节点 `fps` 控件（默认 24，只影响预览） | 无 `fps` 控件，按每侧源视频帧率 |
| 预览上限 | `min(剩余帧数, 300, floor(30 × fps))` | `min(剩余帧数, 300, floor(30 × 源帧率))`（2.7.0 起不再按 768 MiB 整窗预算收紧；解码前按单帧资源预检上限预检） |
| `preview_start` 语义 | 节点展平后帧序列的全局帧序号 | 每侧源视频各自的帧序号 |
| 联动态时间轴（时长 / 最大帧数） | 两侧较长一侧 / 较大帧数；A 先播完时改由 B 推进 | 只跟随主控侧（A 优先），不取两侧最大；A 播完即结束，另一侧不会接管时间轴 |
| 独立态时间轴 | 跟随 `masterSide`（`A` / `B` 徽标切换） | 同左；两侧都至少 2 帧时显示可点击侧别徽标 |
| 两侧时长不一致提示 | 「两侧时长不一致，时间轴以较长一侧为准」 | 「两侧时长不一致，时间轴以主控侧为准」 |
| 单侧预览失败 | 取决于 payload；该侧丢弃 | 该侧角标显示「预览失败」，悬停看具体 `message`；另一侧可用时提示条显示「A 侧：预览失败：<原因>」；两侧都失败时由空态正文显示 |
| 运行失败提示 | 「请检查上游节点（如 Load Image）」 | 「请检查上游节点（如 Load Video）」 |
| 状态持久化键 | `adaptive_compare_state_v1` | `adaptive_video_compare_state_v1`（与图像节点互不干扰） |

- 联动态两侧时间同步按预览窗口相对时间进行：播放中每 150ms 检查一次时间偏差，超过 `0.5 / min(两侧源帧率)` 才 seek 校正；较短一侧停在末帧；主控侧播完即判定结束（循环开启时回绕）。
- 独立态播放条（逐帧 / 时间轴 / 帧号 / 快捷键）只控制 `masterSide`，角标翻页器各自控制本侧；重新联动时以主控侧当前帧对齐另一侧。
- 节点内预览临时媒体仍写入 ComfyUI `temp` 目录、不随工作流保存；模式、滑动分割线、联动开关与 `masterSide` 保存在节点 properties；旧 `adaptive_video_compare_payload_v1` 属性在打开时清理。
- 当前帧下载仍输出 PNG：视频侧从当前预览画面导出（来自视频预览，分辨率同预览画布，并非无损源帧），文件名沿用 `image-a_frame_0001.png` / `image-b_frame_0001.png`（按源视频全局帧号补零四位；`preview_start` 非 1 时首帧为对应全局帧号）。

**推荐接法**

```text
Load Video A ─→ AdaptiveTileVideoCompare.video_a ──→ video_a（可继续接 Save Video / Get Video Components）
Load Video B ─→ AdaptiveTileVideoCompare.video_b ──→ video_b
```

如果要把视频解码为帧序列后按图像节点对比（使用节点 `fps` 与图像级时间轴），先用原生 `Get Video Components` 取出 `images`，再接入 `AdaptiveTileCompare`。

## 3. 分块颜色匹配（AdaptiveTileColorMatch）

用于**分块采样 + 拼图链路**：每块被模型独立处理后可能出现亮度、偏色、对比度不一致，即使有 sine 羽化也会在接缝处留下色带。颜色匹配必须放在**采样之后、拼图之前**，拼完后再调只能改整体色调，无法消除接缝。

> 2.3.0 起统一为单节点：`AdaptiveTileColorMatch` 同时接收 Batch 与逐块 List 输入（`INPUT_IS_LIST = True`、`OUTPUT_IS_LIST = (True, False)`），原来单独的 `AdaptiveTileColorMatchList` 已删除。Batch / List 两种链路都用同一个节点，参数完全相同，无需按链路选节点。

```text
AdaptiveTileSplit ─ tiles ─→ 模型链 ─→ AdaptiveTileColorMatch ─ tiles ─→ AdaptiveTileMerge
        ├─ tile_info ──────────────────────────→ tile_info ────────────────↗
        └─（原图分支）Load Image ──────→ reference（可选，img2img 推荐接上）
```

> 2.0 起 Split 只做纯切片，不再输出 `scaled_image`；参考图请直接接 Split 输入端的原图（`Load Image` 输出）。

### 3.1 两种校正方式

| 方法 | 原理 | 什么时候用 |
|---|---|---|
| `reference` 参考图对齐 | 按 `tile_info.coords`（`auto` 下为映射后的坐标）在参考图上裁出与每块对应的 Region（尺寸不同自动缩放），逐通道匹配均值与标准差（Reinhard 式仿射） | 有原图或低降噪 img2img 的原图分支时**首选**；不受邻块影响、无累积误差 |
| `overlap` 重叠区自洽 | 用相邻块的重叠区域建立「均值一致 + 相对标准差一致」的约束，同时锚定「整体均值 / 对比度不漂移」，全局最小二乘解出每块 gain / bias | 没有参考图（纯 txt2img、或参考图已丢弃）时使用；不依赖块的顺序，3×3 及以上网格稳定 |
| `auto`（默认） | 接入 `reference` 就走参考图对齐，否则走重叠区自洽；`method=reference` 但没接参考图时自动回退 `overlap` 并在 `info` 提示 | 大多数场景保持默认即可 |

### 3.2 参数与输出

- `method`：`auto` / `reference` / `overlap`，默认 `auto`；传入其他值会直接报错（不再静默回退）。
- `strength`：0–1，默认 1.0；线性混合校正量。超出 `[0,1]` 或不是数字会报错。觉得校正过头（画面变灰、反差被抹平）可以降到 0.3–0.7 再看效果。
- `reference`（可选）：参考图，可直接接 `Load Image` 原图（Split 2.0 不再提供 `scaled_image`）；单帧参考图自动广播到整个 batch，batch 不一致时按序号循环取帧并在 `info` 提示。统一节点声明 `INPUT_IS_LIST = True`，`reference` 只接受单张 / 单批参考图（普通 IMAGE 输出，或只含 1 个元素的列表）；若接入多元素列表（如 `AdaptiveTileSplitList` 的 `tiles`）会直接报错并在报错信息中给出接法提示，不会静默取第一张。
- `output_scale`：`split`（默认）/ `auto`。颜色匹配与 Merge 共用同一几何入口（`tile_geometry.resolve_output_geometry`）：`split` 按原图分辨率裁切参考图；`auto` 根据输入块尺寸与原始块尺寸求统一标量倍率，把参考图缩放到映射后的画布尺寸并按映射后的 Region 裁切，保留放大模型放大后的块尺寸。颜色匹配始终「输出尺寸 = 输入块尺寸」，不做缩放归位，归位交给拼图节点。
- `resample_method`：`nearest-exact` / `bilinear` / `area` / `bicubic` / `lanczos`，默认 `lanczos`；用于参考图缩放与 Region target 尺寸适配（target 与输入块尺寸不一致时）的插值方法。
- 输出：`tiles`（与输入同数量、同尺寸，直接接 `AdaptiveTileMerge`）与 `info` 摘要。Batch 上游（`[batch_tensor]`）按整批计算并返回 `[整批张量]`（下游普通节点仍只执行 1 次），List 上游（`[tile1, tile2, ...]`）按块视图计算并返回逐块 list（不 `cat` 整批）；`info` 始终是单个字符串。
- 几何一致性：`output_scale=auto` 时颜色匹配与 Merge 使用同一套统一倍率、坐标映射（half-up）与 Region；只要两边 `output_scale` 一致，裁切参考图所用的坐标就与最终拼接坐标一致。

### 3.3 保护机制与 `info` 提示

- 增益限制在 `1/1.6–1.6`，防止极端色块过曝或压黑；纯色块（标准差低于阈值）只调偏置不加增益。
- 只校正公共通道；参考图多出来的通道会被忽略，输入多出来的通道（如 alpha）保持原值。
- 结果超出 `[0,1]` 时截断并在 `info` 提示「超出 [0,1] 的数值已截断」。
- 单块或 `overlap=0` 时 `overlap` 方法没有可用约束，会原样输出并在 `info` 提示「没有可用的重叠区域」，此时可接入 `reference` 使用参考图对齐。
- `info` 里的「增益 / 偏置范围」可用于判断校正是否过猛：增益明显偏离 1 或偏置绝对值较大时，可以适当降低 `strength`。
- `auto` 且倍率不为 1 时，`info` 会追加「已按统一倍率 …x 保留放大模型块尺寸」。

### 3.4 使用建议

- 块数、顺序、尺寸保持不变；模型链改变了块分辨率也能按块实际尺寸输出（输出块尺寸恒等于输入块尺寸）。
- `tile_info` 必须来自产生这批 `tiles` 的同一次 split，且中间不能改变 batch 数量，否则报错。2.0 的 `tile_info` 为 v2 纯几何白名单：拼图与颜色匹配共用两层校验（结构字段 / 类型 / 范围 / 坐标唯一 / 行优先 / 网格完整，以及逐行逐列从 0 到 source 无空洞的覆盖扫描）；v1 元数据会被直接拒绝并提示重新运行 Split。
- 显存紧张请走 List 链路：`AdaptiveTileSplitList → … → AdaptiveTileColorMatch`（统一节点自动接收逐块 list，参数不变），拼图统一接 `AdaptiveTileMerge`（同一个节点同时接收 Batch 与 List 输入）。List 降低的是**推理阶段**的峰值显存（下游逐块执行）；颜色匹配 / 拼图阶段仍需整批块与整图画布。List 输入按块视图处理：颜色匹配只给实际校正过的块分配新张量、跳过的块复用原视图，拼图逐块累加进画布，不再先把整批块 `cat` 成一个大张量。
- 想让接缝几乎不可见，优先顺序：`overlap_div` 调小（6 或 4）+ `blend_mode=sine` + 接入 `reference` + 必要时再用颜色匹配。
- 配合放大模型时，`output_scale` 必须与 Merge 保持一致（都设为 `auto`），并确保外部适配器已把模型输出几何恢复为「原始块尺寸 × 统一倍率」（详见 [§7.4](#74-配合放大模型的分块链路)）。

## 4. 图像颜色匹配（AdaptiveTileImageColorMatch）

用于**普通单图 / 单帧链路**的整体调色：不需要 Split / Merge，也没有 `tile_info`。把一张源图和一张参考图接入即可，节点输出与源图同尺寸、同通道数的调色结果。

```text
Load Image（源图）────────→ image    ┐
Load Image（参考图）──────→ reference ├─→ AdaptiveTileImageColorMatch ─ image ─→ Save Image
```

### 4.1 两种匹配方式

| 方法 | 原理 | 优点 | 代价 / 适用场景 |
|---|---|---|---|
| `mean_std`（默认） | 逐通道匹配均值与标准差，仿射 `y = gain·x + bias`；增益限幅 `1/1.6–1.6`，纯色图只调偏置 | 只改整体色调、亮度、对比度，尽量保持画面结构；速度很快 | 整体偏色、偏亮 / 偏暗、反差漂移的首选；不同场景的参考图也能用，但分布形状不会完全一致 |
| `histogram` | 逐通道按分位（CDF）把源图像素映射到参考图同分位处的值 | 输出各通道色彩分布更贴近参考图 | 局部反差可能变化、逐通道独立映射可能带来轻微色偏；大图较慢（2048×2048 约 2–3 秒，`mean_std` 约 0.2 秒） |

选择建议：**先用 `mean_std`**，如果只是整体色偏一般已经足够；需要更强的「向参考图色调分布靠拢」效果再切到 `histogram`，并配合 `strength`（建议从 0.6–0.8 起试）控制强度。两者都不会改变图像内容结构，不能修复局部（例如只有某个物体）偏色。

### 4.2 参数与行为

- `image`：源图，支持 batch（逐帧处理）。
- `reference`：参考图，**必填**；尺寸与源图不同会自动锁定比例缩放到源图尺寸，并在 `info` 提示「参考图已缩放到 WxH」。
- `method`：`mean_std` / `histogram`，默认 `mean_std`；传入未知值时回退到 `mean_std` 并提示。
- `strength`：0–1，默认 1.0，0 即关闭；线性混合原始图与匹配结果。
- 输出：`image`（与输入同形状）与 `info`（方法、强度、图像张数、参考图尺寸、均值/标准差方式的增益/偏置范围，以及缩放、参考图 batch 不一致、截断等说明）。
- batch 对应关系：参考图只有 1 帧时广播到所有源图帧；帧数相同则逐帧对应；既不是 1 也不相等时按序号循环取参考帧并提示。
- 通道不一致：只匹配公共通道；例如源图 RGBA、参考图 RGB 时，alpha 通道原样保留。参考图单通道（灰度）会被当作首个通道处理，建议先转成与源图相同的通道数。
- 结果超出 `[0,1]` 时截断并在 `info` 提示。

## 5. 示例工作流说明

`examples/` 目录下的 JSON 可直接拖入 ComfyUI 画布（文件 → 打开或直接拖放）。

| 文件 | 链路 | 说明 |
|---|---|---|
| `01_split_merge_roundtrip.json` | LoadImage → AdaptiveTileSplit → AdaptiveTileMerge → SaveImage | 不加载模型，验证切块 / 拼接几何，输出与输入同尺寸 |
| `02_tiling_img2img.json` | LoadImage → AdaptiveTileSplit → VAEEncode → KSampler → VAEDecode → AdaptiveTileMerge → SaveImage | 图生图分块放大（batch 链路） |
| `03_tiling_img2img_lowvram.json` | 同 02，切图换成 AdaptiveTileSplitList（拼图仍用统一的 AdaptiveTileMerge） | 逐块推理省显存链路 |
| `04_image_compare.json` | 两张 LoadImage → AdaptiveTileCompare | 体验图像对比查看、三种模式、Alt+滚轮缩放、左键拖动平移与下载 |
| `05_tile_color_match.json` | 在 02 基础上，于 VAEDecode 与 AdaptiveTileMerge 之间加入 AdaptiveTileColorMatch，并把 LoadImage 原图接到 `reference`（2.0 起 Split 不再输出 `scaled_image`） | 图生图分块放大 + 拼前色差校正；默认 `method=auto`（有参考图时走参考图对齐）。可断开 `reference` 并把 `method` 改成 `overlap` 体验无参考图自洽校正 |
| `06_image_color_match.json` | 两张 LoadImage → AdaptiveTileImageColorMatch → SaveImage，同时把结果与参考图接 AdaptiveTileCompare | 单图整体调色示例；默认 `mean_std`，把 `method` 改成 `histogram` 可对比直方图匹配效果 |
| `07_video_compare.json` | 两个 LoadVideo → AdaptiveTileVideoCompare | 原生 VIDEO 对比示例：每侧源帧率、主控侧时间轴、三种模式与缩放 / 平移（把两段视频换成自己的即可） |

使用前需替换的内容：

1. `Load Image` / `Load Video` 里的占位文件名：`example.png`、`example_a.png` / `example_b.png`、`source.png` / `reference.png`、`example_a.mp4` / `example_b.mp4`，换成自己的图片 / 视频；示例 07 需要先在 `Load Video` 中上传或选择两段视频文件；
2. 示例 02 / 03 / 05 的 `CheckpointLoaderSimple` 里的 `sd_xl_base_1.0.safetensors` 换成机器上任意带 VAE 的 SD / SDXL 模型；
3. 图生图 `denoise` 建议保持 0.25–0.45；提示词按需修改。

示例 05 / 06 中的颜色匹配节点与示例 07 的视频对比节点不依赖额外模型，单独运行也不会下载任何文件。

## 6. 常见问题（FAQ）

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
A：确认 `tile_info` 接的是产生这批 `tiles` 的同一次 split 输出，没有经过会改写它的中间节点。报错信息会指出具体字段名。2.0 的 `tile_info` 为 **v2 纯几何白名单**（字段见 [§7.2](#72-tile_info-v2)），拼图与颜色匹配共用两层校验：结构校验（字段 / 类型 / 范围、坐标唯一、行优先、网格完整 `tile_count == actual_cols × actual_rows == len(coords)`）与覆盖校验（逐行逐列扫描，要求从 0 到 `source` 无空洞）。如果提示版本高于当前插件支持的版本，请升级插件；如果拿到的是 v1 旧元数据（`version=1` 或没有 `version`），2.0 会直接拒绝并提示重新运行 Split，重新切一次即可。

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

这样合并输出就是放大模型的真实分辨率，例如 2048×2048 原图、模型 2× 放大并恢复几何后输出 4096×4096（详见 [§7.4](#74-配合放大模型的分块链路)）。

**Q：List 链路的块接进 `AdaptiveTileCompare` 只显示第一块 / 想看逐块对比？**
A：2.2.0 起 `AdaptiveTileCompare` 声明 `INPUT_IS_LIST = True` 与 `OUTPUT_IS_LIST = (True, True)`：List 上游的逐块列表会按帧展平，逐块对比由对比节点内预览完成；2.4 起 2 帧及以上不再逐帧 PNG 翻页，而是按 `fps` 编码为视频预览（最多 `min(总帧数, 300, floor(30 × fps))` 帧），单帧仍为静态 PNG。输出仍以原列表透传给下游（可直接接 `AdaptiveTileMerge`）。如果仍只看到第一块，请确认本机 ComfyUI 已重启并加载 2.4.0。

**Q：`AdaptiveTileCompare` 的预览变成视频了，想逐帧看 / 导出某一帧怎么办？**
A：用预览区下方播放条的 `‹` / `›`、角标内的 `‹ k/N ›` 翻页器或键盘 `←` / `→` 逐帧步进（`Shift + ←/→` 一次 10 帧），也可以点击帧序号直接输入帧号跳转，或拖动按帧吸附的时间轴定位后点击该侧角标的下载按钮导出当前帧 PNG（视频侧导出的是视频预览画面，分辨率同预览画布，非无损原始帧）。两侧都至少有 2 帧时可用工具栏的纯图标联动开关让两侧同步（或各自独立）切换。需要无损原始帧时，请把下游 `Save Image` 接在 `AdaptiveTileCompare` 的透传输出或上游节点上。

**Q：`AdaptiveTileCompare` 帧数超过 300（或想看后面的帧）怎么办？**
A：视频预览每侧最多编码 `min(剩余帧数, 300, floor(30 × fps))` 帧。把节点参数 `preview_start` 设为想看的起始帧（从 1 开始，默认 1）后重新运行工作流即可，例如总共 720 帧想看第 301–600 帧，设 `preview_start = 301`；也可以直接在工具栏的「起点」输入框里改（仅在预览被截断或起点非 1 时显示，原生参数行已隐藏）。更快捷的方式：点击帧序号直接输入想看的全局帧号，若该帧不在当前预览窗口内，播放条上方会实时提示，按 `Enter` 自动把起点设为该帧并重新运行工作流（失焦或 `Esc` 不生效）。播放条帧号、角标与提示条会按全局序号显示（`301/720`、`第 301–600 帧（共 720 帧）`）。该参数只影响预览窗口，透传输出仍是完整帧序列。

**Q：点了「下一帧 / 上一帧」，帧号变了但画面没变？**
A：2.5 已修复。旧实现按 `帧号 / fps` 的精确帧边界 seek，Chromium 在部分编码参数（非关键帧、时间基精度）下会把精确边界吸附到上一帧，导致帧号与时间轴前进但画面停在原帧；2.5 统一改为帧中点定位 `(帧号 + 0.5) / fps`，并在 `seeked` 事件后刷新显示。若更新后仍复现，请确认本机 ComfyUI 已重启且浏览器已强刷（Ctrl+F5）。

**Q：播放条为什么没有时间码和刻度线了？**
A：2.5 起播放条移除时间码与轨道刻度线：时间码在播放中变化过快、与帧号信息重复，刻度线在窄节点下拥挤且难以与帧对齐。现在以帧号（`当前 / 全局总数`）为准，悬停时间轴仍会显示将要跳到的全局帧号；点击帧号可直接输入跳转。

**Q：联动开关为什么有时不显示？关闭联动后两侧不同步？**
A：联动开关（`24×24` 纯图标）仅在两侧都至少有 2 帧时显示（视频侧按 `frame_count`，旧版 v1 PNG 序列按张数），单帧 / 单张对比时隐藏。关闭后进入独立态：播放条（上一帧 / 下一帧、时间轴、帧号输入、快捷键）只控制播放条显示的主控侧（默认 A），不会再把另一侧拉齐；两侧都是视频时播放条出现 `A` / `B` 侧别徽标，点击即可切换播放条控制哪一侧（帧号与时间轴范围随之切换）；角标翻页只移动被点击的一侧；播放时两侧从各自位置同时播放、不做强制同步。重新开启时以当前主帧对齐两侧并重新定位视频。开关与 `masterSide` 都保存在节点 properties 中。

**Q：只输入了一张图片，为什么输出端仍显示图像列表图标？**
A：`OUTPUT_IS_LIST = (True, True)` 是 ComfyUI 节点类的静态声明，不能根据单次输入动态切换（界面据此固定渲染列表图标）。单图 / 单批输入时返回 `[batch]`，列表里仍是同一个张量对象、不复制不改写：下游普通节点（`Save Image` 等）只执行 1 次，接 `INPUT_IS_LIST` 节点（如 `AdaptiveTileMerge`）时按单元素列表解包，行为与旧版一致。请保持输出为列表容器，不要期望它在单图输入时变成非列表。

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
A：2.0 删除了一些接口，按 [§7 迁移指南](#7-20-迁移指南) 处理即可：`scaled_image` 输出改接 `LoadImage` 原图；`align` / `min_tile_size` / `target_tile` / `target_megapixels` / `upscale_method` 已移除，需要对齐 / 缩放时在 Split 与模型之间接外部适配器；`Params` 的 3/4 号输出改为恒为 0 的弃用占位，`cols` / `rows` 等后续槽位不变；`tile_info` 请重新运行 Split 生成 v2。旧 API prompt 缺少新增必填控件 `resample_method` 时报 `required_input_missing`，补上即可（UI 工作流由前端补默认值）。

**Q：Split 输出的块尺寸不是 8 的倍数 / VAE 或模型报尺寸错误？**
A：2.0 的 Split 是纯切片，不再按 `align` / `min_tile_size` 对齐，块尺寸直接由原图几何决定（如 740×740、1387×827）。如果下游 VAE / 模型要求块边长为 8 的倍数或固定分辨率，请在 Split 之后接外部适配器（如原生 `ImageScale` 或 `Pad` 节点）调整到合规尺寸，并在模型输出后恢复几何（每块 = 原始块尺寸 × 统一倍率）再接入 Merge / ColorMatch；`output_scale=split` 时 Merge 会按 `resample_method` 把块缩回各自 Region 尺寸，输出仍为原图分辨率。

**Q：Merge 报「统一倍率不一致」/「权重无效」/ 结果尺寸不对？**
A：`output_scale=auto` 要求所有输入块尺寸一致，且横纵放大比例与某个统一标量倍率相差不超过 2px；报错说明模型输出宽高比被改变或适配器未完成几何恢复。请检查适配器是否等比、是否所有块都恢复到相同尺寸。若报「合并失败：K 个输出像素权重无效（<= 0 或非有限值）或结果非有限，包围盒…」，说明几何或输入内容异常（如 tile_info 被改写、块几何与输出倍率不匹配、输入含 NaN / Inf）；插件的 Region 级 Mask 已保证外边界权重为 1、1px 重叠边界不羽化，正常几何下不会出现零权重。

## 7. 2.0 迁移指南

2.0 的职责边界：**AdaptiveTile 只负责分块几何、`tile_info` 元数据与图像重建**；模型输入尺寸适配（Resize / Pad / 模型要求的固定分辨率）与模型输出几何恢复由外部适配器负责。Split 只做纯切片，Merge 只做几何重建。

### 7.1 节点接口变化

| 节点 | 2.0 输入 | 2.0 输出 | 主要变化 |
|---|---|---|---|
| `AdaptiveTileParams` | `width`、`height` + 5 个几何参数（`base_tile`、`base_overlap`、`max_tiles`、`overlap_div_x`、`overlap_div_y`） | 仍为 10 槽：`tile_width`、`tile_height`、`overlap`、`deprecated_proc_width`、`deprecated_proc_height`、`cols`、`rows`、`tile_count`、`planned_grid_cells`、`info` | 删除 `align` / `min_tile_size`；槽 3/4 改名占位并恒返回 0；5–9 槽位与顺序不变 |
| `AdaptiveTileSplit` | `image` + 5 个几何参数 | `tiles`、`tile_info`、`info`（3 槽） | 纯切片，不再对齐 / 缩放；删除 `align`、`min_tile_size`、`target_tile`、`target_megapixels`、`upscale_method` 与 `scaled_image` 输出；输出 `tile_info` v2 |
| `AdaptiveTileSplitList` | 同 Split | 同 Split，`tiles` 为 Image List | 同上；`tile_info` / `info` 仍为单值输出，`OUTPUT_IS_LIST = (True, False, False)` |
| `AdaptiveTileMerge` | `tiles`、`tile_info`、`blend_mode`、`feather_strength`、`output_scale`、`resample_method` | `image`、`info` | 新增 `resample_method`（末尾，默认 `lanczos`）；按 Region 独立缩放与 Mask；统一几何；2.1 起 `INPUT_IS_LIST = True`，同时接收 Batch / List 输入，输出单张 `image` |
| `AdaptiveTileColorMatch` | `tiles`、`tile_info`、`method`、`strength`、`output_scale`、`resample_method`（`reference` 可选） | `tiles`、`info` | 新增 `resample_method`；与 Merge 共用几何入口；输出块尺寸恒等于输入块尺寸；2.3 起统一入口（`INPUT_IS_LIST = True`、`OUTPUT_IS_LIST = (True, False)`），同时接收 Batch / List |
| `AdaptiveTileColorMatchList` | — | — | 2.3.0 起已删除，合并进统一的 `AdaptiveTileColorMatch`（详见 [§7.9](#79-23-升级说明)） |
| `AdaptiveTileImageColorMatch` / `AdaptiveTileCompare` | 无变化 | 无变化 | 不依赖 `tile_info` / 分块几何，2.0 无需迁移 |

控件位置兼容性：删除的控件都在尾部，保留的旧控件位置不变（Split 前 5 项、Params 前 7 项）；`resample_method` 追加在 Merge / ColorMatch 参数末尾（默认 `lanczos`）。2.1.0 未改动任何控件，仅删除 `AdaptiveTileMergeList`（节点数 9 → 8）并把 `AdaptiveTileMerge` 统一为 Batch / List 共用入口，详见 [§7.6](#76-21-升级说明)。2.3.0 未改动任何控件，删除 `AdaptiveTileColorMatchList`（节点数 8 → 7）并把 `AdaptiveTileColorMatch` 统一为 Batch / List 共用入口，详见 [§7.9](#79-23-升级说明)。

### 7.2 `tile_info` v2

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

### 7.3 旧工作流改法

1. **`scaled_image` 连线（Split 旧槽 3）**
   - 旧工作流里 `scaled_image → ColorMatch.reference` 或 `scaled_image → ImageBlend`：改接 `Load Image` 原图输出（或 Split 输入端分支的原图）。示例 `05_tile_color_match.json` 已按此改写。
   - 旧版用 `target_megapixels>0` 先缩放整图的场景：把缩放步骤移到 Split **之前**（原生 `ImageScale` / `ResizeImageMaskNode` 等），Split 对该缩放后的图切片，Merge 的输出尺寸会与该输入同尺寸；需要最终原尺寸时，在 Merge 之后再缩放回原尺寸。原图融合 / 颜色匹配参考也同样接缩放后的输入图（与拼图结果同分辨率）。
   - 注意：旧工作流如果还有连线指向 Split 槽位 3，ComfyUI 校验会以 `HTTP 400` 拒绝（`RETURN_TYPES[3]` 越界），不会静默错接。
2. **`align` / `min_tile_size`（Split / Params 旧控件）**
   - 2.0 Split 输出的块尺寸不再对齐（例如 740×740 而非 736×736）。若下游 VAE / 模型要求 8 的倍数、最小边长或固定输入尺寸，在 Split 之后接外部适配器（如 `ImageScale` / `Pad`）把每块调整为合规尺寸。
   - 若适配器只是 pad / resize 且没有在模型后还原几何：`output_scale=split` 会把整块（含 pad）缩回原文 Region 尺寸，可能引入比例误差或黑边，建议在模型输出后先裁掉 pad / 恢复几何再接入 Merge（见 §7.4）。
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

### 7.4 配合放大模型的分块链路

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

### 7.5 精度与显存

- Merge 的 Region Mask 与画布累加至少用 FP32，最后转回输入 dtype；多 batch 逐帧独立写入，互不影响。
- Mask 只为实际邻接边羽化（外边界权重 1），实际重叠 < 2px 的边界不羽化以避免两端为 0；生成后按 Region 尺寸 / 邻接标记 / 混合参数缓存复用。
- 累加后严格检查权重 `> 0` 且有限、结果有限，失败时报错并给出无效像素数与包围盒。
- List 链路按块视图处理、不整批 `cat`，峰值不高于 Batch 链路（2.1.0 在 RTX 5060 Ti 上重跑，结果与 2.0 一致：4096×4096 fp16 pipeline 1142.1 → 1034.3 MB，merge 916.8 → 807.0 MB，infer 546.6 → 233.7 MB；2.2.0 未改动分块 / 拼图 / 颜色匹配算法与显存路径，数值沿用）。

### 7.6 2.1 升级说明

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
5. **兼容性**：Split / Params / ColorMatch / 单图颜色匹配 / 对比查看节点的接口与控件不变；`tile_info` 仍为 v2；旧 1.x 工作流的 2.0 迁移步骤见 §7.1–§7.5。

### 7.7 2.2 升级说明

2.2.0 只扩展 `AdaptiveTileCompare` 的列表能力，不改分块几何、拼图与颜色匹配算法，也不新增节点。

1. **输入**：`AdaptiveTileCompare` 新增 `INPUT_IS_LIST = True`。`image_a` / `image_b` 均可接单图、Batch 或 List 逐块列表；两侧独立展平预览，各自切换帧，不要求配对；列表项可以尺寸不同或自带多帧。
2. **输出**：新增 `OUTPUT_IS_LIST = (True, True)`，直接透传输入容器：Batch 仍是单批张量（下游普通节点只执行 1 次）、List 仍是原列表（下游按块执行），不 `cat` / 不 `clone`。未连接侧返回 `[None]`，两侧都未连接返回 `([None], [None])`，空列表原样透传。
3. **UI**：节点 payload 结构与前端 `web/compare_viewer.js` 均未改动，旧工作流和已有预览状态可直接沿用。
4. **兼容性**：现有 Batch 工作流与直接 Python 调用语义不变；只有直接 Python 调用 `compare()` 时返回值容器按 `OUTPUT_IS_LIST` 形态返回（此前未连接侧为 `None`，现为 `[None]`）。

### 7.8 2.2.1 界面优化说明

2.2.1 仅调整前端 `web/compare_viewer.js` 的交互与视觉，不改 Python 接口、payload 结构、分块 / 拼图 / 颜色匹配算法与工作流格式。

1. **联动翻页与开关**：两侧均为多帧列表时默认联动，工具条新增「联动 / 独立」开关（仅两侧都 >1 帧时显示），采用共享逻辑游标保证帧数不等时回翻可逆；状态持久化到节点属性 `adaptive_compare_state_v1.linked`。
2. **角标统一**：双图模式（滑动 / 左右 / 上下）统一使用带下载图标的紧凑毛玻璃胶囊角标，左右模式 B 角标位于右上；滑动模式被遮挡侧角标渐隐下限为 65%。
3. **布局整理**：移除独立下载按钮行与角落下载按钮，下载入口并入角标；翻页器联动 / 独立两态样式统一；左右 / 上下模式移除整块浅色底板，改用 1px 分割线。
4. **兼容性**：旧工作流属性缺少 `linked` 时默认按联动处理；其余状态恢复逻辑不变。

### 7.9 2.3 升级说明

2.3.0 把分块颜色匹配的两个节点合并为一个 `AdaptiveTileColorMatch`，不改颜色匹配算法、几何与输出数值；节点总数 8 → 7。

1. **删除 `AdaptiveTileColorMatchList`**：旧工作流中的该节点会显示为缺失，替换为统一的 `AdaptiveTileColorMatch` 并按相同端口重连即可（不提供旧节点别名或迁移脚本）；控件未变。
2. **统一入口**：`AdaptiveTileColorMatch` 声明 `INPUT_IS_LIST = True`、`OUTPUT_IS_LIST = (True, False)`，与统一 `AdaptiveTileMerge` 保持一致：
   - Batch 链路（`AdaptiveTileSplit` 输出 `[batch_tensor]`）：按整批计算并返回 `[校正后整批张量]`；下游普通节点（Save Image / Preview Image / ImageInvert 等）仍只执行 1 次，接 `AdaptiveTileMerge` 结果不变。
   - List 链路（`AdaptiveTileSplitList` 输出 `[tile1, tile2, ...]`）：按块视图计算（不 `cat` 整批），返回逐块 list 供 `AdaptiveTileMerge` 拼接，保留低峰值显存路径。
   - 单块 List（`[tensor]`）与 Batch 不可区分，两者数值结果一致，统一按 Batch 处理。
3. **直接 Python 调用**：裸张量进 → 张量出（保持旧 Batch 调用语义），list 进 → list 出；传入 `[batch_tensor]` 时返回 `[out]`（此前返回张量）。
4. **严格解包与 `reference` 提示**：`tile_info`、`method`、`strength`、`reference`、`output_scale`、`resample_method` 继续用 `node_utils.unwrap_single_input()` 严格解包（`reference` 多元素 List 的报错末尾附带接法提示：接普通 IMAGE 输出，或先经 `AdaptiveTileMerge` 拼回整图）；`node_utils.unwrap_single_input()` 新增可选 `hint` 参数，仅多元素报错时追加提示。
5. **兼容性**：`AdaptiveTileSplit` / `SplitList` / `Merge` / `Compare` / 图像颜色匹配节点的接口、控件与输出容器不变；示例工作流 `05_tile_color_match.json` 原本使用的就是 `AdaptiveTileColorMatch`，无需改动。

### 7.10 2.3.1 预览生命周期与界面修正说明

2.3.1 仅调整前端 `web/compare_viewer.js`，不改 Python 接口、payload 结构、分块 / 拼图 / 颜色匹配算法与工作流格式。

1. **预览不随工作流持久化**：不再写入节点属性 `adaptive_compare_payload_v1`；旧工作流中的该属性在打开时自动删除。重启 ComfyUI 后 temp 目录被清空也不会再渲染失效图片。
2. **断线清理**：`image-a` / `image-b` 连接状态变化时清空对应侧预览与帧索引；只断一侧不影响另一侧。
3. **加载失败降级**：图片加载失败时清空失败侧 payload 并隐藏图片，显示无背景提示「预览已失效，请重新运行工作流。」，不再出现半透明错误遮罩面板。
4. **去除圆角框**：移除 `.atc-stage` 的圆角裁剪与错误遮罩底色，三种模式在放大后都不会出现圆角方框。
5. **运行失败提示**：空态待运行文案改为「已接线，运行工作流后显示预览。」；运行失败且无预览时显示上游节点检查提示，下一次运行开始或成功后清除。

### 7.11 2.4 视频预览与播放器说明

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

### 7.12 2.4.2 媒体边界与稳健性修正

2.4.2 不改变节点接口、payload v2、前端交互与分块几何，只补齐媒体格式边界与两处稳健性：

1. **RGBA / 灰度 + Alpha 视频预览**：H.264 / `yuv420p` 预览视频没有 Alpha 通道。`media_preview.py` 的视频路径（`_to_rgb`）对 4 通道按 `rgb × alpha` 预乘合成到黑色背景，对 2 通道按 `灰度 × alpha` 同样处理，全透明像素输出黑色、半透明按比例变暗，与混合尺寸画布的黑色背景一致；`frame_to_uint8` 改为保留 2 通道，单帧 PNG 与降级首帧 PNG 仍原样保存 Alpha（`LA` / `RGBA`），3 通道与不透明像素不受影响。
2. **奇数画布显示比例**：编码流仍按 yuv420p 要求补偶（每轴最多 +1px，边缘复制），元数据 `width` / `height` 保持可见尺寸；常规尺寸下宽高比相对误差 < 0.2%（如 `1023 × 1025` 约 0.08%），三种模式下视频与图像共用同一 `.atc-img` 等比 contain 规则，前端缩放 / 平移、角标与下载命名均按可见尺寸计算，因此不追加前端裁剪补偿。若同尺寸的一侧为奇数画布视频、另一侧为单帧 PNG，两者理论差异不超过 1px。
3. **缩小 / 混合尺寸几何回归**：测试锁定缩小后主体中心偏移 ≤ 1px、黑边上下 / 左右差 ≤ 1px、混合尺寸先缩放再黑底居中仍对称、A / B 相同源画布得到完全相同的预览尺寸与 `downscaled` 标记。
4. **Merge 提示**：`info` 中 `split` 回退缩放与 `auto` 取整对齐使用不同措辞，并给出实际重采样块数 `K/N 块`（如 `7/9 块重采样 lanczos`），未发生缩放时不出现缩放提示。
5. **ColorMatch 稳健性**：`_overlap_transform` 增加同批块尺寸一致性与块数量校验（不满足直接报错）；`torch.linalg.solve` 抛出异常（含 `LinAlgError`）、结果含非有限值，或 float64 解在转回输入 dtype（如 `float16`）时溢出为 `inf`，均回退恒等变换，`info` 追加「重叠区线性求解失败，已回退为恒等变换」，透传输入不变、不中断工作流；List 输入仍返回逐块列表，多 batch 仅失败批原样透传（其余批正常校正）、全部失败时整批透传，同一提示只出现一次。
6. **验证**：全量单测 **271 项**通过（`tests/test_media_preview.py` 42 项、`tests/test_color_match.py` 44 项、`tests/test_pixel_regression.py` 36 项）；前端未改动，仍通过 `node --check`；真实 ComfyUI 0.50.0 冒烟 10 项全部通过，并额外做 RGBA 多帧 Compare 视频预览（透明白色区域黑底合成后解码均值 ≈ 0、不透明区正常，MP4 可解码 6 帧 / `yuv420p` / `moov` 前置，B 侧单帧 PNG 保留 `RGBA`）与编码失败注入降级（`fallback.code = encoder_missing`、A 侧降级 PNG 保留 `RGBA`、灰度 + Alpha 单帧 PNG 为 `LA`）。

### 7.13 2.5 对比查看器交互与逐帧定位升级

2.5 为 `AdaptiveTileCompare` 增加预览起点参数与对比查看器交互升级（`compare_viewer.py`、`media_preview.py`、`web/compare_viewer.js`、示例 `04` / `06` 与测试；分块几何、拼图与颜色匹配算法不变）。按 P0（纯前端优化）与 P1（预览起点参数 + 全局帧号）两阶段实施，并吸收实际测试后的五项反馈：

1. **预览起点参数 `preview_start`**：`INT`，默认 1，范围 1–1000000；从该帧起截取预览窗口（最多 `min(剩余帧数, 300, floor(30 × fps))` 帧），只影响预览、不改变透传输出。payload v2 每侧新增 `start` 字段，`truncated` 表示「起点 > 0 或窗口超出编码上限」，角标与提示条按全局帧号标注区间。原生参数行隐藏，由工具栏紧凑「起点」输入框编辑（仅在预览被截断或起点非 1 时显示）。与帧号跳转的分工：帧号跳转在窗口内定位，起点控件切换窗口本身。示例 `04` / `06` 补该控件默认值 1。
2. **全局帧号**：播放条帧号、角标翻页器、时间轴悬停提示、帧号输入跳转与下载文件名统一使用全局帧号（`start + 本地索引 + 1`），分母为全局总帧数；帧号输入框按全局帧号跳转，超出当前预览区间夹到区间首 / 末帧。
3. **逐帧定位修复（帧中点 seek）**：统一使用 `frameSeekTime(frameIndex, fps) = (frame + 0.5) / fps` 定位视频，替代原先的 `frame / fps` 精确帧边界；修复 Chromium 对精确帧边界 seek 吸附到上一帧，导致点「上一帧 / 下一帧」或拖动时间轴后帧号、刻度变化而画面不更新的问题；`seeked` 事件后刷新播放条状态。
4. **联动开关恢复为纯图标并覆盖视频侧**：`canLinkFrames()` 改为两侧预览帧数都 > 1（视频取 `frame_count`，PNG 序列取 `images.length`）；开关去掉文字只保留 `24×24` 图标，title 说明当前状态与点击动作。角标恢复 `‹ k/N ›` 翻页器（视频侧显示全局帧号）；联动时翻页走共享帧步进，独立时视频侧只 seek 该侧、PNG 侧走 `setIndex`；独立态下 `syncVideos` 不强制同步，重新联动时两侧按主帧对齐。
5. **播放条精简**：移除时间码（`atc-pb-time`、`formatTime`）与轨道刻度线（`atc-pb-ticks`、`renderTimelineTicks`、`timelineTickStep`、`TIMELINE_MAX_TICKS`）及窄宽度容器查询（`container-type: inline-size` / `@container atc-playback`）；帧号放大到 `12px`、最小宽度 `7.5ch`；保留按帧吸附、时间轴悬停全局帧号提示与点击帧号输入跳转。
6. **输出端保持列表容器**：`OUTPUT_IS_LIST = (True, True)` 为 ComfyUI 节点类静态声明，不能按单次输入动态切换。单图输入仍返回 `[batch]`（同一张量对象，下游普通节点只执行 1 次）；未连接侧 `[None]`、空列表 `[]` 不变。
7. **独立态控件归属统一（方案 A）**：联动关闭时，播放条的上一帧 / 下一帧、时间轴、帧号输入、`←/→`、`Home/End` 全部只作用于播放条显示的主时钟侧（`image-a` 优先），不再调用 `seekAll` 把两侧重新对齐；角标翻页器各自操作本侧。新增 `independentPlayback` / `sideFrameCount` / `barMaster` / `barFrameCount` / `seekBarFrame` / `seekSideFrame` / `seekSideTime`：独立态播放条帧号、时间轴范围、悬停与置灰条件按主侧自己的 `start / total / frame_count` 计算，`masterTime()` 在独立态固定读主侧时间（不因 A 先播完切到 B）；独立态播放时两侧从各自当前位置同时播放、保持偏移，已到末帧的一侧再按播放从 0 重播；联动开关与时间轴提示文案同步区分两态。
8. **验证**：全量单测 **285 项**通过（`tests/test_compare_viewer.py` 33 项，新增 `test_playback_frames_seek_mid_frame`、`test_link_toggle_and_side_pagers_contract`、`test_independent_playback_scope_contract` 等契约；`tests/test_media_preview.py` 47 项）；前端通过 `node --check`；无头 Chrome 实测 28/28 通过（真实 6 帧 MP4 解码校验画面帧：联动态两侧同步、独立态播放条 / 时间轴 / 帧号输入 / 键盘只动 A、B 角标只动 B、A 角标与播放条一致、重新联动对齐、再次独立保持偏移、独立播放保持偏移且暂停停住；另含前一轮 67/67 界面交互回归）。

### 7.14 2.5.1 交互增强与界面标识简化

针对 2.5.0 使用反馈补齐三处体验并简化界面标识（`web/compare_viewer.js`、`compare_viewer.py`、`media_preview.py`；payload 结构、编码参数与节点输入输出 API 名不变）：

1. **帧号越界 → 切换起点并重跑**：`finishFrameEdit` 解析全局帧号后与当前预览窗口 `[meta.start + 1, meta.start + meta.count]` 比较。在窗口内时仍按原逻辑 `seekToFrame`；在窗口外时，输入过程由 `input` 事件经 `outOfWindowTarget` 实时在播放条上方提示（`atc-pb-hint`：「第 N 帧不在当前预览窗口（第 A–B 帧），回车将起点设为 N 并重新运行」）。仅当显式 `Enter`（`finishFrameEdit(true, true)`）才 `applyStartValue(target)` 写回 `preview_start` 控件、调用 `app.queuePrompt(0, 1)` 重跑工作流并显示「已将起点设为第 N 帧，正在重新运行工作流…」；失焦（`finishFrameEdit(true, false)`）不改起点、不重跑；前端没有 `queuePrompt` 或调用抛错时提示手动运行。
2. **独立态播放条侧别徽标**：新增 `preferredMasterSide(sides)`（独立态优先使用 `state.playback.masterSide`，缺失或该侧不在视频侧中时回退 A 优先）与 `controlSideButton`（`atc-pb-side`，位于时间轴与帧号之间）；仅 `independentPlayback() && videoSides().length > 1` 时显示，文本为 `A` / `B`，title 说明「播放条当前控制 A 侧（点击切换为 B 侧）」。`barMaster` / `masterTime` / `playbackFrameMeta` 统一以主控侧计算；点击徽标切换 `masterSide` 并持久化到 `adaptive_compare_state_v1.masterSide`；联动切换后立即调用 `updatePlaybackUI()` 刷新徽标与作用范围。`playbackFrameMeta` 修复为独立态按主控侧取 `start / total / frame_count`。
3. **编码进度上报**：`media_preview.encode_sequence(..., progress=None)` 每写入一帧回调 `progress(written)`（回调异常被吞掉）；`build_side_media(..., progress=None)` 回调 `progress(written, limit)`。`compare_viewer.AdaptiveTileCompare.INPUT_TYPES` 增加 `"hidden": {"unique_id": "UNIQUE_ID"}`，`compare(..., unique_id=None)` 通过 `_build_progress_reporter` 懒加载 `server.PromptServer.instance.send_progress_text`，按侧发送 `编码 A 侧：x/y 帧` / `编码 B 侧：x/y 帧`（0.1s 节流，首帧 / 末帧必发；`unique_id` 经 `unwrap_single_input` 解包；环境不支持时静默跳过）。
4. **界面标识简化为 `A` / `B`**：角标名称（`.atc-caption-name`）、空态与提示条文案（`A 侧：…` / 独立态 `只控制 A 侧`）、下载按钮文字与 tooltip、图片 `alt` 以及节点输入 / 输出 socket 显示名（`applySocketLabels`）统一改用 `A` / `B`；Python 侧 `image_a` / `image_b` 输入 tooltip 与节点 `DESCRIPTION` 同步改写，`RETURN_NAMES`、API 名、状态字段（`a` / `b`）与**下载文件名**（`image-a.png`、`image-a_frame_0001.png`、`image-a_01.png` 等）保持不变，避免破坏既有工作流接线与文件名约定。中英文文案同步更新（如 `Download A`、`Download the current A frame as PNG`、`A: Video preview unavailable`）。
5. **验证**：全量单测 **291 项**通过（`tests/test_compare_viewer.py` 37 项，新增 `test_progress_reporter_formats_side_text_and_handles_missing_server`、`test_compare_reports_video_encoding_progress_with_unique_id`、`test_start_jump_side_badge_and_progress_contract`、`test_side_labels_use_a_b_and_keep_download_filenames`；`tests/test_media_preview.py` 49 项，新增 `test_build_side_media_reports_encoding_progress`、`test_encode_sequence_reports_progress_per_frame`）；前端通过 `node --check`；无头 Chrome 实测交互 39/39 通过（两段真实 MP4，A 截断窗口 3–7/8、B 窗口 1–4/6：输入 8 实时提示、失焦不改起点不排队、Enter 写回 `preview_start=8` 并调用一次 `queuePrompt(0,1)`、窗口内输入 5 正常跳转；独立态显示 `A` 徽标、点下一帧只动 A 且保留 B 偏移、点击徽标切到 B 后帧号 3/6 且时间轴范围改为 B、再点下一帧只动 B、缓存 `masterSide`、重新联动隐藏徽标范围合并、再次独立恢复 B）；界面标签中英文各 14/14 通过（socket 标签、空态、角标、下载按钮文字 / tooltip、`alt`、降级与截断范围提示均显示 `A` / `B`，查看器内无 `image-a` / `image-b` 文案，下载文件名仍为 `image-a.png` / `image-a_01.png`）。

### 7.15 2.6.0 原生 VIDEO 对比节点与前端共享化

2.6.0 新增独立原生 VIDEO 对比节点 `AdaptiveTileVideoCompare`，并把图像 / 视频两个对比节点的前端共享为同一套查看器（`video_compare_viewer.py`、`video_preview.py`、`media_preview.py`、`compare_viewer.py`、`__init__.py`、`web/compare_viewer.js`、`examples/07_video_compare.json`、测试与冒烟脚本；`AdaptiveTileCompare` 的接口、payload 结构、时间语义与既有工作流保持不变）。按三阶段实施：

1. **新节点与接口（第一阶段）**：节点显示名「视频对比查看 (Video Compare)」，可选输入 `video_a` / `video_b`（`VIDEO`，每侧仅支持单个 `VIDEO` 对象；`[None]` / 多元素 / 非 `VIDEO` 明确报错）与 `preview_start`（`INT`，默认 1，范围 1–1000000，步长 1，按每侧源视频帧序号定位、越界夹到末帧），输出同名 `video_a` / `video_b` 原样透传原始 `VIDEO` 对象（不重封装 / 重编码 / 复制，音频完整保留）；`INPUT_IS_LIST = True`、`OUTPUT_IS_LIST = (True, True)`、`OUTPUT_NODE = True`、`hidden.unique_id`，无 `fps` 控件；未连接侧 `[None]`。预览解码 / 编码失败不影响透传输出。
2. **预览链路（第一阶段）**：每侧只读元数据后规划窗口：起点偏移后剩余帧数取上限 `min(剩余帧数, 300, floor(30 × 源帧率))`，再按单侧「RGB float32 解码张量」预算 `768 MiB ÷ (W × H × 3 × 4)` 收紧（1080p 32 帧、720p 72 帧、4K 8 帧，A / B 独立计算；单帧超预算报 `preview_resource_limit`；`memory_limited` 只进日志不写 payload）。只通过 `as_trimmed()` 解码窗口，不做整段 `get_components()` 兜底：起点精确帧边界（0 容差）、终点 1/4 帧容差最多多带 1 帧尾部帧并裁掉（`trimmed_tail_frames`）；窗口到末尾仍多帧或尾部多出 >1 帧报 `frame_position_uncertain`；少帧按实际帧数生成、不补帧，记录 `expected_frame_count` / `decoded_frame_count` / `trimmed_tail_frames` / `shortfall_frames` / `shortfall_reason`（`end_of_stream` / `decode_shortfall`）；payload 由 `media_preview.build_window_media` 统一生成，带精确有理数 `source_fps: {numerator, denominator}` 与兼容浮点 `fps`、实际编码帧数、`truncated`（起点 > 0 或窗口未覆盖末尾）。带 Alpha 的视频（ProRes 4444 等）经逐帧 `_AlphaCompositedFrames` 按黑底预乘（峰值仅多 1 帧临时内存）；VP9 Alpha WebM 不被 `VideoFromFile` 返回 Alpha 时按不透明显示。第一版以 CFR 为目标，VFR 按平均帧率近似定位、不承诺帧级精确；联动播放按预览窗口相对时间同步。
3. **前端共享化（第三阶段）**：`web/compare_viewer.js` 用节点配置表 `COMPARE_NODE_CONFIGS`（`uiKey / payloadKey / stateKey / viewerKey / domWidgetName / domWidgetType / inputNames / hasFpsWidget / timelineMode / stringOverrides`）驱动单一 `createCompareViewer(node, config)` 与单一扩展 `AdaptiveTile.CompareViewers`，两个节点实例各自持有独立 viewer、state 与持久化键（`adaptive_video_compare_state_v1`，打开时清理 `adaptive_video_compare_payload_v1`）。坚持冻结边界——**共享播放器与交互逻辑，不共享时间语义**：IMAGE 保持 `timelineMode: "longest"`（两侧较长一侧时长 / 最大帧数、A 先播完可改由 B 推进、节点 `fps` 控件）；VIDEO 使用 `timelineMode: "master"`（`playbackDuration` / `masterTime` / `playbackFrameCount` / `playbackFrameMeta` / `tick` 的 `endedAll` 均只跟随主控侧：联动态 A 优先、独立态 `masterSide`，不取两侧最大，A 播完即结束），`hasFpsWidget: false` 强制隐藏 fps 控件，时长不一致提示改为「两侧时长不一致，时间轴以主控侧为准」。新增 `error` payload 的 `message` / `start` / `total` 归一化：单侧失败时角标显示「预览失败」并以 `title` 显示原因、另一侧可用时提示条显示「A 侧：预览失败：<原因>」、两侧都失败时由空态正文显示；VIDEO 的 `runFailed` 通过 `stringOverrides` 指向 `Load Video`。socket 标签按 `config.inputNames` 统一显示 `A` / `B`，下载文件名继续沿用 `image-a` / `image-b` 前缀。新增示例 `examples/07_video_compare.json`。
4. **验证（第四阶段回归）**：全量单测 **325 项**通过（新增 `tests/test_video_compare.py` 31 项；`tests/test_compare_viewer.py` 40 项，新增 `TestVideoCompareFrontendContract` 3 项；`tests/test_comfy_integration.py` 12 项验证 8 个节点与 7 个示例）；`node --check web/compare_viewer.js` 通过；`scripts/ui_smoke/run.py` 无头 Chrome 界面冒烟中英文各 **57/57** 通过（原 36 项 IMAGE 检查 + 新增 20 项 VIDEO 检查：共享配置与独立 DOM widget / 状态键、A/B socket 标签、主控侧时间轴 3/6 而非 B 的 5 帧、隐藏 fps、各自源区间角标、真实视频解码、联动步进双方按主控时间定位、独立态徽标 A→B 切换与只动 B、状态只写 VIDEO 键、单侧 error payload 文案与另一侧可操作）。真实 ComfyUI 0.50.0 冒烟：`scripts/comfyui_smoke_test.py` **12/12** 项通过（新增 VIDEO 预览 / 透传 / 单侧失败隔离 2 项，并修正 `AdaptiveTileCompare` 可选输入检查纳入 `preview_start`）；阶段二专项冒烟脚本 **15/15** 项通过（双侧 9 帧逐帧亮度定位、单侧 / 起点偏移 / 末尾 3 帧 / 单帧 PNG / 越界夹取、A/B 各自源帧率与源帧序号、少帧诊断 `shortfall_frames=1 end_of_stream`、ProRes 4444 Alpha 黑底预乘、1080p 40 帧预算裁到 32 帧并裁尾 1 帧、带音频透传 SaveVideo 保留 AAC 0.362s + GetVideoComponents 9 图 + SaveAudio、单侧损坏隔离、未连接 empty、真实 `VideoFromFile` 对象身份透传）。真实无头 Chrome 打开本机 ComfyUI 加载 `examples/07_video_compare.json` 端到端 **20/20** 项通过（示例可加载与节点 / 标签 / DOM widget / 原生行隐藏、真实 `app.queuePrompt` 运行生成 A 6 帧 12fps / B 4 帧 24fps payload、真实视频元素解码 240×160 时长 0.5s / 0.1667s、角标显示各自帧数、fps 控件隐藏且时间轴按主控 A `max=5`、时长不一致提示、点击逐帧两侧均定位 0.125s、独立态徽标 A→B 后 `max=3` 且只动 B、状态只写 `adaptive_video_compare_state_v1`、损坏 A 角标「预览失败」/ 提示条原因 / B 可播放可逐帧、无页面运行时异常）。

### 7.16 2.7.0 VIDEO 预览逐帧流式解码与源分辨率保留

> **2.7.1 修订注**：本节为 2.7.0 发布基线（计数规则、VFR 估算值、流式计数回退、`VideoFrame.time` 措辞等已由 2.7.1 修订，见 §2.2 与 [§7.17](#717-271-规格一致性修复与复验)；文中测试计数 402 项为 2.7.0 当时值）。

2.7.0 重构 `AdaptiveTileVideoCompare` 的预览生成链路（`video_preview.py`、`media_preview.py`、`video_compare_viewer.py`、测试与文档；**前端 `web/compare_viewer.js` 未改动**，节点接口 / payload v2 字段 / 透传语义不变，`AdaptiveTileCompare` 不变）：

1. **有效视频 Adapter 层（阶段 2.1）**：新增 `VideoMetadata` / `VideoFrame` / `VideoFrameAdapter` / `open_video_adapter` 与**精确类型注册表** `ADAPTER_REGISTRY`（不用 `hasattr` 判定）：`VideoFromFile` → `StreamSourceAdapter`（`get_stream_source()` 有界读取，支持 trim / crop / 90° 步进旋转 / 镜像 / Alpha）；`VideoFromComponents` → `ComponentsAdapter`（直接按帧切片 `images`，支持 float32 / float64 / uint8、非连续张量、独立 Alpha 与第四通道 Alpha，零 `get_stream_source` / `as_trimmed` / `save_to`）；`VideoFromList` 与未注册类型返回 `streaming_unavailable`（提示改用 `CreateVideo` 默认 `codec="none"` 或落盘后 `Load Video`），不静默回退整段解码。`VideoFromFile` 缺少 `get_stream_source()` / `get_active_trim_window()` / `get_active_crop_rect()` 或其返回值非法时报 `metadata_failed`（`details.reason` 为 `unsupported_stream_source` / `missing_trim_api` / `missing_crop_api` / `invalid_trim_window` / `invalid_crop_rect`）；`width/height` 为旋转 + 裁剪后的有效显示尺寸，`decoded_width/height` 为裁剪前；新增 `total_frames_exact`（仅 `mov` 家族无 trim 且容器帧数可用、`VideoFromComponents`、流式计数正常 EOF 为 `true`，带 trim / MKV / VFR / 时长估算为 `false`，计数异常报 `metadata_failed` `stream_count_failed`）；Alpha 合成统一为整数公式 `(rgb × alpha + 127) // 255`；`plan_preview_window` 只按 `min(剩余帧数, 300, floor(30 × 源帧率))` 规划并按单帧资源预检（阈值定稿见 §2.2）。
2. **uint8 流式编码与窗口 payload（阶段 2.2）**：`media_preview.encode_rgb24_sequence`（严格要求每帧 `(height, width, 3)` uint8、不缩放、奇数尺寸只在编码侧补 1px 偶边、单编码器持续写入与 flush / close、进度回调、编码侧异常分包为 `EncodeError` / `EncoderUnavailable`）；`build_window_media_stream`（单帧直接 PNG 不启动编码器；多帧首帧缓存仅在编码期间持有并在成功后释放；仅编码侧失败降级 `encoder_missing` / `encode_failed`，帧源 `VideoPreviewError` 原样传播不降级 PNG；`total<=0` → `empty`、空迭代 → `empty_frames`、PNG 也失败 → error payload；清理异常不覆盖原始错误）。
3. **节点切换与旧链路移除（阶段 2.3）**：`build_video_side_preview` 改用 `build_window_media_stream` + Adapter，A / B 两侧各自清理（生成器、容器、半成品 MP4）后再处理另一侧；删除 `memory_budget_bytes`、768 MiB 整窗预算、整窗物化路径与旧错误码（`trim_unavailable` / `trim_failed` / `frame_position_uncertain`）；`trimmed_tail_frames` 恒 0（按帧计数 / EOF 停止）；编码降级 PNG 保留可见尺寸且 `decoded_frame_count` 不改 1，降级与错误 payload 不写 `shortfall_reason` 但保留 `total_frames_exact`；日志区分「解码少帧」「编码降级」「错误结束」。
4. **真实验收与阈值定稿（阶段 2.4）**：`scripts/release_check.py` 全 PASS（`node --check`；**402 项单测**，其中 `tests/test_video_compare.py` 75 项含 5 项需 `PYTHONPATH` 指向 ComfyUI 根目录的真实契约用例、`tests/test_media_preview.py` 82 项新增 33 项流式编码用例；UI 冒烟中英文各 57/57）；`comfyui_smoke_test.py` 12/12、`stage2_smoke.py` 15/15、`check_comfyui_extra.py` 2/2（`CreateVideo(codec="none")` 4 帧 `total_frames_exact=true`；`codec="h264"` → `streaming_unavailable`）；真实浏览器 E2E 32/32（双路 4K 121 帧全交互与重跑 3 次堆增长 0.9 MiB、损坏 A 侧隔离 `metadata_failed`、`VideoFromList` 空态正文文案、4K 300 帧全交互、页面无运行时异常）。实测（16 GB 内存机器，基线约 680 MiB）：4K 121 帧解码 2.08 s / +480.4 MiB、完整编码 8.20 s / +1091.9 MiB；4K 300 帧解码 4.69 s / +481.1 MiB、完整编码 19.91 s / +1093.8 MiB（`tracemalloc` 当前分配 23.75 → 23.80 MiB，无按帧数累积）；双路 4K 顺序峰值 +1092.9 MiB 不累加；8K 单帧 PNG +232.7 MiB、4 帧解码 +1224.9 MiB、4 帧编码 +1313.7 MiB；10-bit 解码 +68.9 MiB / 编码 +92.2 MiB 无崩溃；Components 960×540×121 1.56 s / +77.6 MiB、360 帧长序列 RSS 增长 ≤2.1 MiB（RSS 口径；子进程峰值工作集增量 2.2 MiB）。单帧资源预检常量定稿为 `MAX_FRAME_PIXELS = 33_177_600` / `MAX_FRAME_WORKING_SET_BYTES = 512 MiB`，定位为解码前分辨率门槛（4K 含 Alpha 与 8K 通过，超过 8K 的源直接拒绝），不是 RSS 上限；8K 可通过但不承诺低内存机器。详见 `docs/reports/ComfyUI-AdaptiveTile-2.7.0-阶段24验收报告.md`。

### 7.17 2.7.1 规格一致性修复与复验

2.7.1 为 `v2.7.0`（提交 `63f7233`，已推送 `origin`）的补丁版本，修复 2.7.0 独立代码评审指出的问题（REV-1–REV-5 必改、REV-6–REV-11 与 REV-13 建议）。**不改写 `v2.7.0` 标签；前端 `web/compare_viewer.js` 无改动**，节点接口 / payload v2 既有字段 / 透传语义不变，`AdaptiveTileCompare` 不变；行为规则见 §2.2，规格基线为 `docs/design/ComfyUI-AdaptiveTile-2.7.0-第二阶段实施规格.md`（v6 r2）。

1. **有效窗口与计数（REV-2 / REV-3 / REV-8）**：`trim_duration > 0` 时计数与 `iter_frames` 共用同一有效窗口（终点为独占上界），修复带 trim 的 MKV / 无时长容器把窗口外帧计入或产出的问题；`start_pts` / `end_pts` 改为 `Fraction` 精确 `fraction_ceil` 向上取整（修复非整数 tick 边界）；删除 `_count_packets_compat` 包计数兼容分支，计数改为三级优先级（`mov` 容器精确帧数 → 源时长 × 声明帧率估算 `exact=false` → 帧解码流式计数）；仅由 `trim_duration` 得到的有效时长不触发估算（raw H.264 带 trim 走步骤 ③：`trim=(0,1.0)` → `total=25`、`exact=true`、25 帧）；无 pts 流使用合成时间轴 `k / 帧率`（`pts` / `time` 为 `None`）；PTS 流中途缺 PTS 报 `decode_failed`（`missing_pts_mid_stream`），不切换时间轴。
2. **时间语义（REV-4）**：保留公式 `time = float(pts × time_base) − trim_start`，明确为「源时间轴时间戳 − trim 起点，不保证未 trim 首帧为 0」，仅作诊断用途；R22 非零 PTS 实测表归档（pts=1000 / tb=1/1000：trim 0 → 1.0 s；trim_start=0.5 → 0.5 s）。
3. **资源生命周期与异常（REV-6 / REV-7 / REV-9 / REV-10 / REV-13）**：编码失败 / 降级 PNG 前先显式关闭帧源迭代器并释放缓存帧；生成器跨 `yield` 释放上一帧全部局部引用（`array` / `raw_frame` 与 `composited_frames`）；`ComponentsAdapter` 不长期持有输入张量、删除未使用字段、`close()` 清空引用；`_save_png` 失败清理半成品、`_remove_quietly` / 清理失败记 warning；已关闭 `BytesIO` 统一归 `metadata_failed`（`unsupported_stream_source`）。
4. **CI 与文档（REV-1 / REV-5 / REV-11）**：`.github/workflows/test.yml` 新增独立 `comfy-contract` 作业（检出 `Comfy-Org/ComfyUI` 固定提交 `cf82f2ac9899a04303c1b7cdbbfb17e5c74d0733`，`PYTHONPATH` 指向其根目录，只运行 5 项真实 ComfyUI 契约测试，要求 `Ran 5 tests` 且无 `skipped=`）；`unittest` 作业同样检出该 ComfyUI 并保持全量零跳过；`ui-smoke` 不变；三个作业全部成功方可发布（见 `docs/RELEASE.md` §2.4）。文档统一 v2.7.0 已推送 `origin`、规格 v6 基线、计数与时间语义及 RSS 口径；`scripts/stage2_smoke.py` / `scripts/bench_2_7_0/check_comfyui_extra.py` 描述与断言对齐。
5. **验证（单测与冒烟）**：全量单测 **417 项**（`tests/test_video_compare.py` 84 项含 5 项真实 ComfyUI 契约、`tests/test_media_preview.py` 88 项）；带 `PYTHONPATH` 指向 ComfyUI 根目录时 `test_video_compare.py` 84 项全部执行；`scripts/release_check.py` 全 PASS（含无头 Chrome 界面冒烟中英文各 57/57）。
6. **复验结果（2026-12-30）**：真实 ComfyUI 0.50.0 `comfyui_smoke_test.py` 12/12、`stage2_smoke.py` 15/15（WebM 估算计数新断言 6 帧 / `exact=false`）、`check_comfyui_extra.py` 2/2；真实浏览器 E2E 32/32（双路 4K 121、4K 300、损坏隔离、`VideoFromList`、无运行时异常）；4K 121 / 300 帧基准与 2.7.0 持平（4K 121 解码 2.04 s / +480.6 MiB、完整编码 7.77 s / +1093.7 MiB；4K 300 解码 4.25 s / +480.9 MiB、完整编码 17.76 s / +1094.2 MiB）；带 trim 真实文件快速验证（`smoke_frames9.mp4` `start_time=0.25, duration=0.25` → 有效时长 0.1254 s、估算 `total=3` / `exact=false` / 实际 3 帧；`start_time=0.1, duration=0.2` → 有效时长 0.2 s、估算 `total=5` / 实际 5 帧）。详见 `docs/reports/ComfyUI-AdaptiveTile-2.7.1-复验报告.md` 与 `docs/changelogs/ComfyUI-AdaptiveTile-变更说明-2.7.1.md`（工作区文档，不随仓库发布）。
