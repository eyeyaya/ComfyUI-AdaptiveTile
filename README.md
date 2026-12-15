# ComfyUI-AdaptiveTile

从分块放大工作流中提取出来的自适应分块插件。输入一张图，自动推算分块网格、重叠与块尺寸，把图切成适合送模型的块，采样后再羽化拼回整图。

> Adaptive image tiling for ComfyUI: automatic grid/overlap calculation, aligned tiles, sine-feathered merge, batch and low-VRAM list modes.

[![ComfyUI Registry](https://img.shields.io/badge/Registry-eyeya--adaptive--tile-2f6fed)](https://registry.comfy.org/nodes/eyeya-adaptive-tile)
[![License](https://img.shields.io/badge/License-GPL--3.0-blue)](LICENSE)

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

重启 ComfyUI。无需额外依赖（只用 torch 和 ComfyUI 自带的 `common_upscale`）。

**关于 ComfyUI-Manager 识别**：本插件已发布到 ComfyUI Registry（`https://registry.comfy.org/nodes/eyeya-adaptive-tile`），Manager 可直接搜索安装并支持工作流缺失节点自动补装。仓库已配置 `PublisherId`、`Repository` 与 GitHub Actions 自动发布流程：更新代码后把 `pyproject.toml` 的 `version` 升级再推送，即会自动发布新版本。

节点位于 `Adaptive Tile` 分类下，共 5 个：

| 节点 | 显示名 | 作用 |
|---|---|---|
| `AdaptiveTileParams` | 自适应分块参数 | 只算参数，不接触图像 |
| `AdaptiveTileSplit` | 自适应分块切图 | batch 切图，块一次性输出 |
| `AdaptiveTileSplitList` | 自适应分块切图-逐块省显存 | list 切图，下游逐块推理 |
| `AdaptiveTileMerge` | 自适应分块拼图 | 拼回 batch 链路的结果 |
| `AdaptiveTileMergeList` | 自适应分块拼图-逐块版 | 拼回 list 链路的结果 |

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

**低显存链路**只换两个节点：`AdaptiveTileSplit` → `AdaptiveTileSplitList`，`AdaptiveTileMerge` → `AdaptiveTileMergeList`，参数完全相同。请成对连接，不要跨链路混接。

## 示例工作流

`examples/` 目录提供 3 个可直接拖入 ComfyUI 的工作流：

| 文件 | 链路 | 说明 |
|---|---|---|
| `01_split_merge_roundtrip.json` | LoadImage → AdaptiveTileSplit → AdaptiveTileMerge → SaveImage | 不加载模型，直接验证切块/拼接几何，输出与输入同尺寸 |
| `02_tiling_img2img.json` | LoadImage → AdaptiveTileSplit → VAEEncode → KSampler → VAEDecode → AdaptiveTileMerge → SaveImage | 图生图分块放大（batch 链路） |
| `03_tiling_img2img_lowvram.json` | 同上，换成 AdaptiveTileSplitList / AdaptiveTileMergeList | 逐块推理省显存链路 |

使用前只需：

1. 把 `Load Image` 里的 `example.png` 换成自己的图片；
2. 把 `CheckpointLoaderSimple` 里的模型名换成你机器上任意带 VAE 的 SD / SDXL 模型；
3. 图生图建议 `denoise` 保持 0.25–0.45：太低细节不变，太高会改变画面内容；提示词按需要修改。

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
| `target_megapixels` | 0.0（0–256） | 0=不缩放；>0 时按 `mp × 1024 × 1024` 缩放控制图（对应原工作流 ResizeImageMaskNode）。缩放后的整图从 `scaled_image` 输出 |
| `upscale_method` | lanczos | `nearest-exact / bilinear / area / bicubic / lanczos` |

拼图节点（`AdaptiveTileMerge` / `AdaptiveTileMergeList`）的参数：

| 参数 | 默认值（范围） | 说明 |
|---|---|---|
| `blend_mode` | sine | `sine`（正弦羽化）或 `none`（直接平均） |
| `feather_strength` | 1.0（0–1） | 羽化强度插值。1=完整正弦权重，0=平坦平均（等效 none） |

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

输入：`image` + 7 个通用参数 + `target_megapixels` + `upscale_method`。

输出 4 个：

- `tiles`：`[N,H,W,C]` batch 张量，N 块一起输出
- `tile_info`：元数据字典（坐标、尺寸、batch 等），**必须传给对应的 merge 节点**
- `info`：摘要
- `scaled_image`：缩放后的整图；`target_megapixels=0` 时原样透传，可直接接 ImageBlend / ColorMatch

### AdaptiveTileSplitList

输入参数与 `AdaptiveTileSplit` 完全相同，唯一区别是 `tiles` 输出为 **Image List**（N 个 `[1,H,W,C]`）。下游 VAE Encode / Sampler / VAE Decode 会被 ComfyUI 逐块自动迭代，显存峰值只取决于单块。

其余三个输出（`tile_info`、`info`、`scaled_image`）对下游仍是单个值，`scaled_image` 可直接接 ImageBlend。

**拼图必须接 `AdaptiveTileMergeList`**，原因见下方"不要接原生节点"。

### AdaptiveTileMerge

输入：`tiles`（接 `AdaptiveTileSplit`）、`tile_info`（同一次 split 的输出）、`blend_mode`、`feather_strength`。

输出：`image`（拼好的单张图）、`info`（摘要）。

内部会校验块数量，不符时明确报错。块尺寸若被模型链改变（例如 Qwen Image 2.1 的 `TextEncodeQwenImage21` 会把参考图按 `resolution` 缩放，1728×1312 的块解码回来是 1184×896），会自动缩放回真实块尺寸再融合，并在 `info` 里说明。

### AdaptiveTileMergeList

输入输出与 `AdaptiveTileMerge` 完全相同，区别是声明 `INPUT_IS_LIST = True`，ComfyUI 会把整批 tiles 一次性传入而非逐项调用。`tiles` 接 `AdaptiveTileSplitList` 的 `tiles`。

合并逻辑与 `AdaptiveTileMerge` 共用同一个 `_merge_impl`，按 `tile_info` 的真实坐标还原，不受处理块缩放影响；数值结果与 batch 链路等价。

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
- **两条链路不能混接**：`Split → MergeList` 或 `SplitList → Merge` 都会因块形态不符报错。
- **`overlap_div` 调太大**（如 64）重叠接近 0，接缝可能可见。
- **改 `align` 后 `info` 的处理块尺寸不变**：可能是数值巧合。例如真实块 604×1020 在 align=16 和 32 下都算出 608×1024。现在 `info` 会显式标出 `(对齐 N)` 方便确认。

## 测试

```bash
python test_adaptive_tile.py
```

用 stub 模拟 torch / ComfyUI，验证公式、坐标、参数节点、List 节点解包等 14 项逻辑，无需安装 ComfyUI。

## 作者与许可

- **作者**：eyeya（GitHub: [@eyeyaya](https://github.com/eyeyaya)）
- **仓库**：https://github.com/eyeyaya/ComfyUI-AdaptiveTile
- **Registry**：https://registry.comfy.org/nodes/eyeya-adaptive-tile
- **许可**：[GNU General Public License v3.0](LICENSE)

本插件的分块公式、切块坐标与正弦羽化融合逻辑提取并复刻自 ComfyUI 原生 `SplitImageToTileList` / `ImageMergeTileList` 的行为，因此采用与 ComfyUI 一致的 GPL-3.0 许可证。感谢原工作流作者与 ComfyUI 社区的分享。
