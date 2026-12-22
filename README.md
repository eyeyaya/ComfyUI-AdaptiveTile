# ComfyUI-AdaptiveTile

从分块放大工作流中提取出来的自适应分块插件。输入一张图，自动推算分块网格、重叠与块尺寸，把图切成适合送模型的块，采样后再羽化拼回整图。

> Adaptive image tiling for ComfyUI: automatic grid/overlap calculation, aligned tiles, sine-feathered merge, tile / single-image color matching, batch and low-VRAM list modes, and an in-node A/B image compare viewer.

> 详细操作说明（Alt+滚轮缩放、左键平移、复位判定、颜色匹配选型与 FAQ）见 **[docs/USAGE.md](docs/USAGE.md)**。

[![ComfyUI Registry](https://img.shields.io/badge/Registry-eyeya--adaptive--tile-2f6fed)](https://registry.comfy.org/nodes/eyeya-adaptive-tile)
[![License](https://img.shields.io/badge/License-GPL--3.0-blue)](LICENSE)
[![Version](https://img.shields.io/badge/Version-1.3.1-2f6fed)](https://github.com/eyeyaya/ComfyUI-AdaptiveTile/releases)

## 更新日志

### v1.3.1（当前版本）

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

## 安装

已发布到 ComfyUI Registry，节点 ID：`eyeya-adaptive-tile`。

**方式一：ComfyUI-Manager**
打开 ComfyUI-Manager → Custom Nodes Manager，搜索 `eyeya-adaptive-tile` 或 `Adaptive Tile`，点击安装后重启 ComfyUI；也可在 Manager 中通过节点包 ID 安装。

**方式二：comfy-cli**

```bash
comfy node install eyeya-adaptive-tile
```

**方式三：手动安装**：把整个 `ComfyUI-AdaptiveTile` 目录放进 `ComfyUI/custom_nodes/`，或：

```bash
cd ComfyUI/custom_nodes
git clone https://github.com/eyeyaya/ComfyUI-AdaptiveTile
```

重启 ComfyUI。无需额外安装依赖（使用 ComfyUI 自带的 torch / numpy / Pillow 与 `common_upscale`）。

**关于 ComfyUI-Manager 识别**：本插件已发布到 ComfyUI Registry（`https://registry.comfy.org/nodes/eyeya-adaptive-tile`），Manager 可直接搜索安装并支持工作流缺失节点自动补装。仓库已配置 `PublisherId`、`Repository` 与 GitHub Actions 自动发布流程：更新代码后把 `pyproject.toml` 的 `version` 升级再推送，即会自动发布新版本。

节点位于 `Adaptive Tile` 分类下，共 9 个：

| 节点 | 显示名 | 作用 |
|---|---|---|
| `AdaptiveTileParams` | 自适应分块参数 | 只算参数，不接触图像 |
| `AdaptiveTileSplit` | 自适应分块切图 | batch 切图，块一次性输出 |
| `AdaptiveTileSplitList` | 自适应分块切图-逐块省显存 | list 切图，下游逐块推理 |
| `AdaptiveTileMerge` | 自适应分块拼图 | 拼回 batch 链路的结果 |
| `AdaptiveTileMergeList` | 自适应分块拼图-逐块版 | 拼回 list 链路的结果 |
| `AdaptiveTileColorMatch` | 分块颜色匹配 | 拼图前逐块校正色差（参考图对齐 / 重叠区自洽），batch 链路 |
| `AdaptiveTileColorMatchList` | 分块颜色匹配-逐块版 | 分块颜色匹配的 list 版本，配合 `AdaptiveTileMergeList` |
| `AdaptiveTileImageColorMatch` | 图像颜色匹配 | 单张 / 批量整图向参考图调色（不经过分块），支持均值/标准差与直方图匹配 |
| `AdaptiveTileCompare` | 图像对比查看 | 在节点内对比 image-a / image-b，支持下载当前帧，并原样透传输出 |

## 快速上手（Batch 链路，5 步）

1. 添加 `Load Image` 和 `AdaptiveTileSplit`，把 `Load Image` 的 `IMAGE` 接到 `AdaptiveTileSplit` 的 `image`。
2. `AdaptiveTileSplit` 的 4 个输出按顺序是 `tiles / tile_info / info / scaled_image`：
   - `tiles` → `VAE Encode` 的 `pixels`
   - `tile_info` 先留着，第 4 步接给拼图节点（`TILE_INFO` 是专用类型，不会误连到 IMAGE）
   - `info` 可接 `Preview Any`（或任意文本显示节点）查看参数摘要
   - `scaled_image` 先留着，做原图细节融合时用
3. 接 `VAE Encode → KSampler（或带 ControlNet 的采样链）→ VAE Decode`。
4. 添加 `AdaptiveTileMerge`：
   - `tiles` ← `VAE Decode` 的 `IMAGE`
   - `tile_info` ← 第 1 步那个 `AdaptiveTileSplit` 的 `tile_info`
   - `blend_mode`、`feather_strength` 保持默认（`sine` / `1.0`）
5. `AdaptiveTileMerge` 的 `image` → `Save Image` / `Preview Image`。

**原图细节/颜色融合**：把 `scaled_image` 与拼图结果一起接 `ImageBlend`（或 `ColorMatch`）。`target_megapixels=0` 时 `scaled_image` 就是原图，尺寸与拼图结果天然一致；`>0` 时它是缩放后的控制底图，也正好和拼图结果同尺寸。

**低显存链路**只换两个节点：`AdaptiveTileSplit` → `AdaptiveTileSplitList`，`AdaptiveTileMerge` → `AdaptiveTileMergeList`，参数完全相同。请成对连接，不要跨链路混接。List 模式降低的是**推理阶段**的峰值显存，拼图阶段仍需整图画布，详见下文 List 节点说明。

## 分块颜色匹配（AdaptiveTileColorMatch）

分块采样 + 拼图时每块由模型独立处理，块与块之间可能出现轻微的亮度 / 偏色 / 对比度差异，即使有 sine 羽化也会在接缝处留下色带。`AdaptiveTileColorMatch` 放在**采样之后、拼图之前**，对每块做逐通道仿射校正（`y = gain·x + bias`），把色差消除在拼合之前（拼完后再调只能改整体色调，救不回接缝）。

> 选型建议、参数调法、保护机制与 `info` 提示解读见 [docs/USAGE.md §2](docs/USAGE.md#2-分块颜色匹配adaptivetilecolormatch)。

**接入位置**

```text
AdaptiveTileSplit ─ tiles ─→ 采样链 ─→ AdaptiveTileColorMatch ─ tiles ─→ AdaptiveTileMerge
        └─ tile_info ──────────────────────────→ tile_info ────────────────↗
        └─ scaled_image ────────→ reference（可选，img2img 时推荐接上）
```

List 链路同理：`AdaptiveTileSplitList → 采样链 → AdaptiveTileColorMatchList → AdaptiveTileMergeList`。

**输入 / 输出**

- 输入：`tiles`（来自采样链的 IMAGE）、`tile_info`（来自同一次 split）、`reference`（可选 IMAGE，可直接接 split 的 `scaled_image` 或原图）。
- 参数：`method`（`auto` / `reference` / `overlap`，默认 `auto`）、`strength`（0–1，默认 1.0，0 即关闭）、`output_scale`（`split` / `auto`，默认 `split`）。
- 输出：`tiles`（与输入同结构、同数量的块）与 `info`（方法、增益 / 偏置范围、是否跳过等摘要）。
- 不改变块的数量、尺寸与顺序；模型链改变了块分辨率也会按实际尺寸处理，再交给拼图节点还原。

**两种校正方式**

| 方法 | 原理 | 适用场景 |
|---|---|---|
| `reference` 参考图对齐 | 每块按 `tile_info` 的 `coords` 在参考图上裁出对应区域（自动缩放到块尺寸），逐通道做均值 / 标准差匹配（Reinhard 式仿射） | 有原图 / 低降噪 img2img 放大时最稳，不受邻块影响、无累积误差 |
| `overlap` 重叠区自洽 | 用已知 `coords` / `overlap` 找相邻块重叠区，约束「校正后重叠区均值与标准差一致」，再以「整体均值 / 对比度不漂移」定标，全局最小二乘一次解出每块的 gain / bias | 没有参考图（纯 txt2img 或只有采样结果）时使用；与块顺序无关，3×3 及以上网格稳定 |

- `auto`：接入 `reference` 时用参考图对齐，否则用重叠区自洽。`method=reference` 但未接参考图时会自动回退到 `overlap` 并在 `info` 说明。
- 保护范围：增益限制在 `1/1.6–1.6`；纯色块只调偏置不加增益；`overlap` 单块或无有效重叠时原样输出并在 `info` 说明；校正后数值截断到 `[0,1]`（发生截断时 `info` 会提示）。
- `strength` 线性混合：`0` 原样输出，`0.5` 取一半校正量，可通过 `info` 里的增益 / 偏置范围判断是否需要调低。
- 参考图 batch 为 1 时自动广播到所有 batch；batch 不一致（既不是 1 也不等于分块 batch）时按序号循环取参考帧并在 `info` 说明。
- `output_scale`：配合放大模型时设为 `auto`，颜色匹配会保留放大模型放大后的块尺寸（并据此放大参考图裁切坐标）；默认 `split` 按原始分块坐标 / 分辨率裁切参考图。颜色匹配始终「输出尺寸 = 输入块尺寸」，不做缩放归位，归位交给拼图节点。

## 图像颜色匹配（AdaptiveTileImageColorMatch）

适用于**普通单图 / 单帧链路**（不经过 Split / Merge、没有 `tile_info`）的整体调色：输入一张源图和一张参考图，把源图的整体色调、亮度与对比度向参考图对齐。分块链路的块间色差校正请继续用上面的 `AdaptiveTileColorMatch`。

> 两种方法（`mean_std` / `histogram`）的效果差异、耗时与选型建议见 [docs/USAGE.md §3](docs/USAGE.md#3-图像颜色匹配adaptivetileimagecolormatch)。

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

`AdaptiveTileCompare` 是插件附带的查看器节点：把补边前后的图、采样前后的图或任意两张图放进同一个节点里对比，并可直接下载当前显示的帧。

> 缩放（Alt+滚轮）、左键平移、复位按钮点亮条件、键盘快捷键、批次与状态恢复等完整说明见 [docs/USAGE.md §1](docs/USAGE.md#1-图像对比查看adaptivetilecompare交互说明)。

**输入 / 输出**

- 输入（均可选，类型只接受 `IMAGE`）：API 名为 `image_a`、`image_b`，节点 socket 上显示为 **`image-a`** / **`image-b`**。
- 输出：API 名为 `image_a`、`image_b`，socket 显示名同样统一为 **`image-a`** / **`image-b`**；内容就是两个输入的原始张量，**不做缩放、裁剪或复制**，可以继续接 `Save Image`、`ImageBlend` 等下游节点。
- 节点同时是 `OUTPUT_NODE`：即使两个输出都不接线，运行工作流也会执行并刷新节点内预览（与原生 `Save Image` 同时带输出槽的行为一致）。
- 只接了单侧时，未连接一侧的输出为 `None`；请不要把该侧输出接到下游节点。

**界面与交互**

| 功能 | 说明 |
|---|---|
| 对比模式 | **滑动**（rgthree 风格：移动鼠标即跟随分割，细白差值混合线）、**左右**（固定双拼）、**上下**（固定双拼）三段式分段控件；**复位**是分段控件右侧独立的 24×24 图标按钮（`↺`），与模式按钮等高，只有存在缩放 / 平移或滑动分割线偏离中点时才点亮，点击恢复当前模式初始状态 |
| 图像标识 | 在每张图下方显示 `image-a 1238 × 1664` 形式的单行说明（标识 + 当前帧尺寸），不重复放置状态条或角标；尚未运行但已接线时显示 `已连接` |
| 界面配色 | 工具栏与预览区背景透明，直接透出节点底色，设置节点颜色后与光海节点一样自然融合；按钮使用中性半透明高光，不使用蓝色主色 |
| 画布滚轮 | 鼠标悬停在节点上时普通滚轮转发给画布，正常缩放 / 平移画布 |
| 图像缩放 / 平移 | **Alt + 滚轮**以指针为锚点只缩放图像显示窗口（1×–16×），画布不缩放；放大后**按住左键拖动**同步平移两侧图像，不移动画布；滑动、左右、上下模式均支持 |
| 当前帧下载 | 两个独立按钮分别下载 `image-a` / `image-b` 当前选中的帧，格式固定为 PNG；单帧命名 `image-a.png`，多帧带序号如 `image-a_02.png` |
| 批次选择 | 某一侧是 batch 时出现 `‹ 2/4 ›` 选择器，两侧独立切换；最多预览并下载前 10 帧，超出时在批次计数上悬停可查看总帧数 |
| 自动中英文 | 优先读取 ComfyUI 设置 `Comfy.Locale`，否则回退到浏览器语言；`zh*` 显示中文，其余显示英文，切换语言设置后实时更新 |
| 状态恢复 | 模式、分割线位置和上次运行预览保存在节点 properties 中，重新打开工作流即可恢复 |

**数据与临时文件**

- 预览帧写入 ComfyUI `temp` 目录（与原生 `Preview Image` 相同位置），不会写入 `output`。
- 每次运行使用带随机后缀的临时 PNG，不写入 prompt 等工作流元数据；上游重新执行时预览自动刷新。
- 滑动模式下 `image-a` 在左半、`image-b` 在右半，分割线随鼠标移动；左右 / 上下模式各自完整显示一张图，均按 `object-fit: contain` 不拉伸。缩放与平移对两侧图像同步生效，滑动模式下分割线始终固定在视口内。
- 键盘：焦点在预览区时，`←` / `→` 微调分割线 2%，按住 `Shift` 调整 10%，`Home` / `End` 跳到两端。

**推荐接法**

```text
LoadImage A ─┬─→ AdaptiveTileCompare.image_a ──→ image_a（可继续接下游）
LoadImage B ─┴─→ AdaptiveTileCompare.image_b ──→ image_b（可继续接下游）
```

典型场景：把补边前后、缩放前后、采样前后或原图与拼图结果接到两侧；运行后直接在节点内对比，不需要额外的 `Preview Image`。也可以把输出继续接给 `Save Image`，对比器作为一个带预览的透传节点使用。

## 示例工作流

`examples/` 目录提供 6 个可直接拖入 ComfyUI 的工作流：

| 文件 | 链路 | 说明 |
|---|---|---|
| `01_split_merge_roundtrip.json` | LoadImage → AdaptiveTileSplit → AdaptiveTileMerge → SaveImage | 不加载模型，直接验证切块/拼接几何，输出与输入同尺寸 |
| `02_tiling_img2img.json` | LoadImage → AdaptiveTileSplit → VAEEncode → KSampler → VAEDecode → AdaptiveTileMerge → SaveImage | 图生图分块放大（batch 链路） |
| `03_tiling_img2img_lowvram.json` | 同上，换成 AdaptiveTileSplitList / AdaptiveTileMergeList | 逐块推理省显存链路 |
| `04_image_compare.json` | 两张 LoadImage → AdaptiveTileCompare | 直接体验图像对比查看、三种对比模式、图像缩放/平移与当前帧下载（把两张图换成自己的即可） |
| `05_tile_color_match.json` | LoadImage → AdaptiveTileSplit → VAEEncode → KSampler → VAEDecode → **AdaptiveTileColorMatch**（`reference` 接 split 的 `scaled_image`）→ AdaptiveTileMerge → SaveImage | 分块图生图 + 拼前色差校正；默认 `method=auto` 走参考图对齐，断开 `reference` 并改 `overlap` 可体验无参考图自洽校正 |
| `06_image_color_match.json` | 两张 LoadImage → **AdaptiveTileImageColorMatch** → SaveImage，结果与参考图同时接 AdaptiveTileCompare | 单图整体调色；默认 `mean_std`，改 `histogram` 可对比直方图匹配效果 |

使用前只需：

1. 把 `Load Image` 里的占位文件名（`example.png`、`example_a.png` / `example_b.png`、`source.png` / `reference.png`）换成自己的图片；
2. 把 `CheckpointLoaderSimple` 里的模型名换成你机器上任意带 VAE 的 SD / SDXL 模型（示例 01 / 04 / 06 不需要模型）；
3. 图生图建议 `denoise` 保持 0.25–0.45：太低细节不变，太高会改变画面内容；提示词按需要修改。

示例的详细说明与颜色匹配参数调法见 [docs/USAGE.md §4](docs/USAGE.md#4-示例工作流说明)。

## 核心概念：真实块 vs 处理块

这是理解所有参数的钥匙：

- **真实块** `tile_width × tile_height`：按目标图宽高反推，恰好 `cols × rows` 块盖满整图。切块坐标和拼图还原都用它。
- **处理块** `proc_width × proc_height`：真实块按 `align` 和 `min_tile_size` 调整后、**实际送进 VAE 的尺寸**。它可能与真实块差几像素（例如 740 → 736），拼图前会缩放回真实块尺寸。

拼图用的坐标始终是真实块的坐标，所以处理块的缩放不会影响最终拼接几何。

推导公式（与参考工作流一致）：

```text
step        = max(1, base_tile - base_overlap)
cols        = min(max_tiles, ceil((W - base_overlap) / step))
rows        = min(max_tiles, ceil((H - base_overlap) / step))
overlap     = max((W // cols) // overlap_div_x, (H // rows) // overlap_div_y)
overlap     = min(overlap, min(W, H) - 1)          # 防止极端宽高比越界
tile_width  = ceil((W + overlap * (cols - 1)) / cols)
tile_height = ceil((H + overlap * (rows - 1)) / rows)
proc        = max(align, min_tile_size, round(tile / align) * align)
```

## 通用参数

`AdaptiveTileParams`、`AdaptiveTileSplit`、`AdaptiveTileSplitList` 共有以下 7 个参数：

| 参数 | 默认值（范围） | 说明 |
|---|---|---|
| `base_tile` | 1024（64–8192） | 只用于估算网格数，不决定最终块大小。步长 = `base_tile - base_overlap` |
| `base_overlap` | 128（0–4096） | 同上，只参与估算。调大 → 网格数变少 |
| `max_tiles` | 3（1–16） | 单边最大块数，是 `cols`/`rows` 的上限。3 表示最多 3×3=9 块 |
| `overlap_div_x` | 8（2–64） | 决定横向重叠：`overlap = (W//cols)//div_x`。8 ≈ 12.5% 重叠；显存吃紧改 12 ≈ 8.3% |
| `overlap_div_y` | 8（2–64） | 同上，纵向。注意 overlap 取横纵两者的 **max**，是共用值 |
| `align` | 16（1–128） | 送模型前把块边长对齐到它的倍数。16 对应潜空间 8× 下采样的 2 个像素，一般别动 |
| `min_tile_size` | 64（0–8192） | 处理块的最小边长，防止极小块触发 VAE 最小边长限制。只影响送模型的尺寸，拼图时会还原；0 表示只按 align 对齐 |

### 典型尺寸参考（默认参数）

| 输入尺寸 | 实际网格 | 真实块 | 处理块 | 重叠 | 块数 |
|---|---|---|---|---|---|
| 512×512 | 1×1 | 512×512 | 512×512 | 64 | 1（不切） |
| 1024×1024 | 1×1 | 1024×1024 | 1024×1024 | 128 | 1（不切） |
| 1280×720 | 2×1 | 685×720 | 688×720 | 90 | 2 |
| 2048×2048 | 3×3 | 740×740 | 736×736 | 85 | 9 |
| 3840×2160 | 3×3 | 1387×827 | 1392×832 | 160 | 9 |
| 4096×4096 | 3×3 | 1479×1479 | 1472×1472 | 170 | 9 |
| 7000×5000 | 3×3 | 2528×1861 | 2528×1856 | 291 | 9 |

7000×5000 调参对比：

| 改动 | 网格 | 真实块 | 块数 |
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
- 图很大但只想按 4MP 处理 → `target_megapixels=4`，拼完后按 `info` 提示再缩回原尺寸。

`AdaptiveTileSplit` / `AdaptiveTileSplitList` 另外还有：

| 参数 | 默认值（范围） | 说明 |
|---|---|---|
| `target_tile` | 0（0–8192） | 0=不缩放；>0 时把每块缩放到该边长再送模型（配合 Kandinsky ImageSR2 / VOSR2 等要求固定输入分辨率的放大模型） |
| `target_megapixels` | 0.0（0–256） | 0=不缩放；>0 时按 `mp × 1024 × 1024` 缩放控制图（对应原工作流 ResizeImageMaskNode）。缩放后的整图从 `scaled_image` 输出 |
| `upscale_method` | lanczos | `nearest-exact / bilinear / area / bicubic / lanczos` |

拼图节点（`AdaptiveTileMerge` / `AdaptiveTileMergeList`）的参数：

| 参数 | 默认值（范围） | 说明 |
|---|---|---|
| `blend_mode` | sine | `sine`（正弦羽化）或 `none`（直接平均） |
| `feather_strength` | 1.0（0–1） | 羽化强度插值。1=完整正弦权重，0=平坦平均（等效 none） |
| `output_scale` | split | `split`=输出原始分块分辨率；`auto`=从块实际尺寸自动推导放大比例，保留放大模型输出分辨率 |

### 配合放大模型（Kandinsky ImageSR2 / VOSR2 等）

当分块送入**放大模型**（而非图生图采样器）时，模型会把每块放大到更高的分辨率。默认的 `output_scale=split` 会在合并时把块缩回原始分块尺寸，从而丢失放大后的分辨率。正确做法：

1. **split 端**：若放大模型要求固定输入分辨率，设 `target_tile` 为模型要求的边长（如 ImageSR2 常用 768、VOSR2 常用 1024），让每块先缩放到该尺寸再送模型；不要求固定尺寸则保持 0。注意：实际块不是正方形时会被拉伸为 `target_tile × target_tile` 的正方形送入模型，`info` 输出会给出提示；merge 端 `output_scale=auto` 拼回时会恢复原宽高比，但拉伸对纹理 / 物体形状的影响需自行用实际图像验证。
2. **merge 端**：把 `output_scale` 设为 `auto`（推荐），合并节点会以「送模型的块尺寸」为基准推导放大比例，输出放大模型的真实分辨率。`auto` 要求横纵放大比例一致（允许模型输出取整造成的 2 像素以内误差）；若模型把块输出成不同宽高比，会明确报错而不是静默拼接出被拉伸的图。
3. **颜色匹配端（可选）**：若在放大模型之后还要做分块颜色匹配（消除块间色差），把颜色匹配节点的 `output_scale` 也设为 `auto`，它会保留放大后的块尺寸并据此裁切参考图，避免「缩回原始尺寸再放大」的插值损失。

`auto` 的推导基准是 `proc` 尺寸（真正送模型的块尺寸，含 `target_tile` 与 `align` 缩放），因此「先按 `target_tile=768` 缩到 768 送模型、模型再 2× 放大到 1536」时，`auto` 正确得到 2×，而非用真实块尺寸除出来的错误比例。

拼接在 FP32 精度下生成 sine 权重并累加画布，最后再转回输入 dtype（FP16 / BF16 输入也会得到 FP32 的融合结果再转回，避免低精度累加误差与角落权重下溢）；多个 batch 帧逐帧独立写入画布，互不影响。

## 节点详解

### AdaptiveTileParams

纯计算，**不接触图像**，用于预先看参数或接回原生节点。

输入：`width`、`height` + 7 个通用参数。

输出 10 个：

| 输出 | 说明 |
|---|---|
| `tile_width` / `tile_height` | 真实块尺寸 |
| `overlap` | 真实重叠像素（已钳制到短边以内） |
| `proc_width` / `proc_height` | 送模型的处理块尺寸 |
| `cols` / `rows` | **实际**网格行列数 |
| `tile_count` | **实际**块数 = `len(coords)` |
| `planned_grid_cells` | 规划网格数 `cols × rows`，可能因边缘贴边回退而与 `tile_count` 不同 |
| `info` | 可读摘要，含重叠、步长、对齐倍数及各类提示 |

### AdaptiveTileSplit

输入：`image` + 7 个通用参数 + `target_tile` + `target_megapixels` + `upscale_method`。

输出 4 个：

- `tiles`：`[N,H,W,C]` batch 张量，N 块一起输出
- `tile_info`：元数据字典（坐标、尺寸、batch 等，带 `version` 字段），**必须传给对应的 merge / 颜色匹配节点**；节点会校验版本与字段（缺失、类型错误、坐标越界都会报错并指出字段名）
- `info`：摘要
- `scaled_image`：缩放后的整图；`target_megapixels=0` 时原样透传，可直接接 ImageBlend / ColorMatch

### AdaptiveTileSplitList

输入参数与 `AdaptiveTileSplit` 完全相同，唯一区别是 `tiles` 输出为 **Image List**（N 个 `[1,H,W,C]`）。下游 VAE Encode / Sampler / VAE Decode 会被 ComfyUI 逐块自动迭代，**推理阶段**的显存峰值只取决于单块大小。

分块列表本身仍要占内存：无需缩放时各块是原图的切片视图，不额外分配；需要对齐缩放时才会为每块生成新张量（合计约一份整图）。

其余三个输出（`tile_info`、`info`、`scaled_image`）对下游仍是单个值，`scaled_image` 可直接接 ImageBlend。

**拼图必须接 `AdaptiveTileMergeList`**，原因见下方"不要接原生节点"。

### AdaptiveTileMerge

输入：`tiles`（接 `AdaptiveTileSplit`）、`tile_info`（同一次 split 的输出）、`blend_mode`、`feather_strength`、`output_scale`。

输出：`image`（拼好的单张图）、`info`（摘要）。

内部会校验块数量，不符时明确报错。块尺寸若被模型链改变（例如 Qwen Image 2.1 的 `TextEncodeQwenImage21` 会把参考图按 `resolution` 缩放，1728×1312 的块解码回来是 1184×896），会自动缩放回真实块尺寸再融合，并在 `info` 里说明。

`output_scale` 用于配合放大模型保留输出分辨率（见上文「配合放大模型」一节）：默认 `split` 输出原始分块分辨率；`auto` 自动推导放大比例。配合 Kandinsky ImageSR2 / VOSR2 等放大模型时用 `auto`，避免合并时把块缩回原始尺寸丢失放大后的分辨率。

sine 权重与画布 / 权重累加至少用 FP32（最后转回输入 dtype），避免 FP16 下四角权重下溢变黑和低精度累加误差；多 batch 时各帧独立写入各自槽位，不会串帧。

### AdaptiveTileMergeList

输入输出与 `AdaptiveTileMerge` 完全相同，区别是声明 `INPUT_IS_LIST = True`，ComfyUI 会把整批 tiles 一次性传入而非逐项调用。`tiles` 接 `AdaptiveTileSplitList` 的 `tiles`。

合并逻辑与 `AdaptiveTileMerge` 共用同一个 `_merge_impl`，按 `tile_info` 的真实坐标还原，不受处理块缩放影响；数值结果与 batch 链路等价。List 输入按块视图逐块累加，**不会先把整批块 `cat` 成一个大张量**，比 Batch 链路少一份整图大小的峰值副本；需要缩放时逐块缩放，画布外只多一块临时张量。拼图阶段仍需要整图画布（FP32，含 1 通道权重画布）。

## 推荐接法

```text
常规 / 吞吐优先:
  LoadImage → AdaptiveTileSplit → VAE Encode → Sampler → VAE Decode
            → AdaptiveTileMerge → Save Image
  如需保留原图色彩: scaled_image → ImageBlend（与拼图结果混合）

超大图 / 显存紧张:
  LoadImage → AdaptiveTileSplitList → VAE Encode → Sampler → VAE Decode
            → AdaptiveTileMergeList → Save Image
```

**在已有工作流里替换**：从原工作流中删掉那一长串 MathExpression / GetNode / SetNode、原生 `SplitImageToTileList` 和 `ImageMergeTileList`，在同样的位置换成 `AdaptiveTileSplit`（控制图进来）与 `AdaptiveTileMerge`（采样解码后出去）。`tile_info` 必须和 `tiles` 来自同一次 split。若原来把缩放后的控制图另存了一份给 `ImageBlend`，直接用 `AdaptiveTileSplit` 的 `scaled_image` 即可。

**查看 `info`**：`info` 是 STRING，接 ComfyUI 的 `Preview Any`（或任意文本显示节点）即可在运行后看到摘要、实际块数和各类提示。

## 不要接原生 ImageMergeTileList

原生 `ImageMergeTileList` 从**采样后第一块的实际尺寸**反推坐标网格。本插件的块被缩放到 `proc` 尺寸（如 740 → 736），而 `overlap` 按真实块尺寸计算，两者反推出的网格会不一致。

以 2048×2048、真实块 740、proc 块 736、overlap 85 为例：原生节点用 736 反推得到 `stride = 651`，整张图被切成 4×4=16 个坐标位，而 split 实际只切了 3×3=9 块 —— 数量与位置都会错位。请使用配套的 `AdaptiveTileMergeList`。

## 常见提示的含义

`info` 输出里可能出现以下提示，均为预期行为：

- `处理块/真实块存在缩放误差，按 align=N 计算 round(a/N)*N`：真实块不是 align 的整数倍，处理块被 round 到邻近倍数（复刻原工作流行为）。提示里的 N 是当前 align 值，改 align 后提示会跟着变。
- `overlap=0，羽化已禁用`：图像短边为 1 或 overlap 除数极大，没有重叠区域，直接平均。
- `处理块远大于真实块，内容可能插值失真`：`min_tile_size` 把极小的真实块放大了很多，内容会插值模糊。
- `宽高比极端，实际网格 AxB 偏离规划`：极端宽高比下 overlap 溢出到短轴，实际网格数远超规划，建议调整 `max_tiles` 或 `base_tile`。
- `输入块 AxB 已缩放回 CxD（模型链改变了块分辨率）`：采样链把块改成了别的尺寸（如 Qwen Image 2.1 按 `resolution` 缩放参考图），merge 自动缩回真实块尺寸后拼接。结果尺寸不受影响；如果模型输出分辨率明显低于真实块，细节会受模型本身限制。
- `如需还原缩放前尺寸，请在后续缩放到 XxY`：用了 `target_megapixels` 时，拼图结果是缩放后的尺寸。

## 易踩的坑

- **split 与 merge 必须成对**：`tile_info` 必须来自产生 `tiles` 的那次 split，采样不能改变 batch 大小，否则报错。
- **`tile_info` 字段校验**：split 生成的 `tile_info` 带 `version` 字段；拼图与颜色匹配共用同一套校验，缺少必填字段、类型不对、坐标超出最终图 / 块尺寸、或 `version` 高于当前插件支持的版本时直接报错并指出具体字段（不再抛出裸 `KeyError`）。没有 `version` 的旧字典按版本 1 兼容。
- **颜色匹配要接在采样链与拼图之间**：`tile_info` 同样要来自同一次 split；接在拼图之后再调色只能改变整体色调，无法消除接缝色差。List 链路请用 `AdaptiveTileColorMatchList`。
- **两条链路不能混接**：`Split → MergeList` 或 `SplitList → Merge` 都会因块形态不符报错。
- **`overlap_div` 调太大**（如 64）重叠接近 0，接缝可能可见。
- **改 `align` 后 `info` 的处理块尺寸不变**：可能是数值巧合。例如真实块 604×1020 在 align=16 和 32 下都算出 608×1024。现在 `info` 会显式标出 `(对齐 N)` 方便确认。

## 测试

全部测试文件统一放在 `tests/` 目录下，可单独运行，也可一次跑完：

```bash
python tests/test_adaptive_tile.py
python tests/test_compare_viewer.py
python tests/test_color_match.py
python tests/test_image_color_match.py
python tests/test_pixel_regression.py
python tests/test_comfy_integration.py
python tests/test_benchmark.py

# 或在一个进程里跑完全部测试（CI 使用此方式）
python -m unittest discover -s tests -p "test_*.py" -v
```

- `tests/test_adaptive_tile.py`：用 stub 模拟 torch / ComfyUI，验证公式、坐标、参数节点、List 节点解包、`tile_info` 的 `version` 字段与字段校验（缺字段 / 类型 / 几何 / 版本 / 参数范围）等 23 项逻辑，无需安装 ComfyUI。
- `tests/test_compare_viewer.py`：验证对比节点输入输出定义、双侧透传、临时 PNG 保存、批次截断、单通道 / RGBA 及注册信息；用 ComfyUI 环境的 Python 运行可执行全部 7 项，缺少 numpy / Pillow 时自动跳过。
- `tests/test_color_match.py`：用真实 torch 验证参考图对齐、重叠区自洽、强度混合、增益限幅、单块 / 无重叠跳过、多 batch 与参考图广播、模型改分辨率后的块尺寸保持、List / batch 数值等价、`tile_info` 缺字段 / 越界坐标 / 未来版本 / 非法 method 与 strength 的明确报错及注册信息，共 26 项；缺少 torch 时自动跳过。
- `tests/test_image_color_match.py`：用真实 torch 验证单图均值/标准差匹配、直方图分布匹配、参考图缩放、batch 广播与循环取帧、通道保持、强度线性混合、缺少参考图报错及注册信息，共 12 项；缺少 torch 时自动跳过。
- `tests/test_pixel_regression.py`：用真实 torch 验证 Split → Merge 的像素级往返（无缩放精确还原、proc 缩放误差上界）、多 batch、极端宽高比、overlap=0 与混合模式、Split / Merge / ColorMatch 的 Batch 与 List 两条链路逐元素一致、模型链改变块分辨率后的尺寸还原、错误块数 / 非法参数 / 非浮点输入报错、fp32 / fp16 / bf16 精度行为，以及 List 链路不做整批 `cat`、跳过块复用输入视图、无缩放分块为原图视图等内存特性，共 21 项；缺少 torch 时自动跳过。
- `tests/test_comfy_integration.py`：用模拟 ComfyUI `map_node_over_list` / `merge_result_data` 规则的轻量执行器导入插件真实 `__init__.py`，验证 9 个节点注册与 List 声明、Batch / List 完整工作流（List 链路逐块调用采样器且输出与 Batch 逐像素一致）、`SplitList` 标量输出的包装/解包，以及 6 个示例工作流的节点、端口与控件数量一致性，共 6 项；缺少 torch / numpy / Pillow 时自动跳过。
- `tests/test_benchmark.py`：验证基准脚本 `scripts/benchmark.py` 的用例表 Batch / List 成对、12 个用例都能在真实张量上跑通并产出指标、独立子进程 worker 返回合法 JSON、`main()` 输出 Markdown 表格与 List vs Batch 对比并可写 JSON、非法参数报错及内存读取 / 格式化辅助函数，共 9 项；缺少 torch 时自动跳过（含子进程用例，约耗时 10 秒）。

### 基准测试脚本（`scripts/benchmark.py`）

量化不同分辨率、精度下各阶段的显存峰值与耗时。每个用例在独立子进程中运行（避免进程常驻集高水位被前一个用例垫高）；CUDA 用 `torch.cuda.max_memory_allocated()` 取峰值，CPU 用进程常驻集高水位（Windows `PeakWorkingSetSize` / Linux `ru_maxrss`），输出 Markdown 表格、Batch → List 对比以及可选 JSON。脚本不随 Registry 包发布（`.comfyignore` 排除 `scripts/`）。

```bash
python scripts/benchmark.py                                     # 默认 2048x2048，fp32 + fp16，全部 12 个用例
python scripts/benchmark.py --resolutions 1024x1024,2048x2048,4096x4096
python scripts/benchmark.py --dtypes fp32,fp16,bf16 --repeats 3 --device cuda
python scripts/benchmark.py --cases infer_batch,infer_list --json bench.json
```

- 用例：`split_*`（只切块）、`infer_*`（切块 + 用 2× 块大小的临时工作区模拟模型前向，Batch 整批持有、List 逐块持有）、`merge_*`（切块 + 拼图）、`color_reference_*` / `color_overlap_*`（切块 + 偏色 + 颜色匹配）、`pipeline_*`（完整链路）。`*_batch` 与 `*_list` 成对，脚本会自动输出 List 相对 Batch 的峰值与耗时变化。
- 没有 ComfyUI 环境时，缩放用 `F.interpolate` 替身（`lanczos` 映射为 `bicubic`），输出会注明，数值仅作近似参考；在 ComfyUI 的 Python 环境中运行则使用真实的 `comfy.utils.common_upscale`。
- 本机 CUDA 环境 2048×2048、`repeats=1` 的示例量级（`stand-in` 缩放）：`infer_batch → infer_list` 峰值 fp32 271.8 → 172.0 MB（−36.7%）、fp16 135.9 → 87.0 MB（−36.0%）；`split_batch → split_list` 峰值 fp32 160.4 → 103.8 MB；`color_reference_batch → color_reference_list` 约 −5%。`merge_*` 与 `pipeline_*` 两者接近——拼图阶段仍然需要整批块 + 整图画布，`pipeline_*` 的模拟"采样"没有真实模型激活，List 的收益主要体现在 `infer_*` 所代表的推理阶段。

可选的真实 ComfyUI 冒烟测试（不参与 CI）：启动 ComfyUI 后运行 `python scripts/comfyui_smoke_test.py --url http://127.0.0.1:8188`，脚本会自动生成并上传测试图，验证节点注册、Batch / List 链路的 auto（参考图）与 overlap 模式逐像素一致，以及无缩放 Split → Merge 往返还原。

GitHub Actions 的 `Tests` 工作流会在 push 到 `main`、PR 时安装 CPU 版 torch 与 numpy / Pillow，用单进程 `unittest discover` 跑完全部测试；若有任何用例被跳过会直接判定失败（防止假 torch 导致测试静默失效）。

## 作者与许可

- **作者**：eyeya（GitHub: [@eyeyaya](https://github.com/eyeyaya)）
- **仓库**：https://github.com/eyeyaya/ComfyUI-AdaptiveTile
- **Registry**：https://registry.comfy.org/nodes/eyeya-adaptive-tile
- **许可**：[GNU General Public License v3.0](LICENSE)

本插件的分块公式、切块坐标与正弦羽化融合逻辑提取并复刻自 ComfyUI 原生 `SplitImageToTileList` / `ImageMergeTileList` 的行为，因此采用与 ComfyUI 一致的 GPL-3.0 许可证。感谢原工作流作者与 ComfyUI 社区的分享。
