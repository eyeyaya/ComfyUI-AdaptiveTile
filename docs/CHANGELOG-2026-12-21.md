# 变更说明：测试目录整理与 List 链路防 `torch.cat` 回归测试补强

| 项目 | 内容 |
|---|---|
| 日期 | 2026-12-21 |
| 提交 | `4a37f5a`（`test: move tests into tests/ directory and strengthen list cat guards`） |
| 基线版本 | v1.2.1（`c517df5`，`pyproject.toml` 未改动，版本仍为 1.2.1） |
| 影响范围 | 仅测试代码、CI 配置、打包忽略配置与 README 文档；**不涉及节点实现、节点接口、工作流格式与 `tile_info` 结构** |
| 改动规模 | 10 个文件，+78 / -49 |
| CI 结果 | GitHub Actions `Tests #6`：success（104 项通过，0 项跳过） |

## 一、变更背景

1. 仓库根目录原先直接散放 7 个 `test_*.py` 测试文件，插件源码、示例、脚本和测试混在一起，不便维护。
2. 代码检查确认 `AdaptiveTileMergeList` / `_merge_impl()` 的 List 合并路径确实没有调用 `torch.cat()`，但原有回归测试只拦截了 `_as_image_tensor`。如果后续有人在 `_merge_impl()` 中直接写 `torch.cat(frames, dim=0)`，测试不会失败，存在回归漏检风险。

本次改动针对以上两点进行整理与补强，不改变任何运行时行为。

## 二、变更内容

### 1. 全部测试文件统一移入 `tests/`

- 使用 `git mv` 将根目录 7 个测试文件移入 `tests/`（Git 历史保留为 rename）：
  - `test_adaptive_tile.py`
  - `test_benchmark.py`
  - `test_color_match.py`
  - `test_comfy_integration.py`
  - `test_compare_viewer.py`
  - `test_image_color_match.py`
  - `test_pixel_regression.py`
- 各测试文件内的路径基准从“测试文件所在目录”改为仓库根 `ROOT = dirname(dirname(__file__))`，加载以下资源时统一指向仓库根：
  - 插件源码：`adaptive_tile.py`、`tile_color_match.py`、`compare_viewer.py`、`__init__.py`
  - 资源与脚本：`web/`、`examples/*.json`、`scripts/benchmark.py`
  - `sys.path` 注入与示例工作流扫描路径
- 各测试文件头部的运行示例更新为 `python tests/test_*.py`。
- `scripts/benchmark.py`、`scripts/comfyui_smoke_test.py` 仍留在 `scripts/`，它们属于开发工具脚本而非单元测试。

### 2. 补强 List 链路防 `torch.cat` 回归防护

仅修改 `tests/test_pixel_regression.py`：

- 新增 `_forbid_image_cat` 拦截器，直接替换 `torch.cat`：
  - 只要传入的张量中包含 4D 图像张量，立即抛出 `AssertionError`（`List 链路不应把整批分块 cat 成一个张量`）；
  - 1D / 2D 统计量（颜色匹配的增益、偏置等）正常放行，避免误伤合法的微小统计量拼接。
- 在原有 `_as_image_tensor` 拦截之外，为以下 3 个用例同时加上 `torch.cat` 直接拦截：
  - `test_list_merge_does_not_concatenate_tiles`：List 合并全程不得拼接整批分块；
  - `test_list_merge_resizes_per_tile_without_cat`：模型链改变块分辨率后逐块缩放再合并，同样不得拼接；
  - `test_list_color_match_does_not_concatenate_tiles`：List 颜色匹配的 `auto`（参考图）/ `overlap` 两条路径，以及 `strength=0` 原样复用输入视图路径。
- 自检确认：两个 `[1,4,4,3]` 张量调用 `torch.cat` 会被拦截，1D 统计量拼接可正常通过。

### 3. CI、打包忽略与文档适配

| 文件 | 变更 |
|---|---|
| `.github/workflows/test.yml` | 测试发现路径由 `discover -s .` 改为 `discover -s tests`；“存在 skipped 即失败”的规则保持不变 |
| `.comfyignore` | 新增 `tests/`，确保测试目录不进入 ComfyUI Registry 发布包 |
| `README.md` | 「测试」章节命令更新为 `python tests/test_*.py` 与 `discover -s tests`，补充 `test_benchmark.py` 运行命令，测试说明条目统一改为 `tests/...` 路径 |

## 三、兼容性与发布说明

- **向后兼容**：节点接口、工作流 JSON、`tile_info` 字段与校验逻辑、默认参数、注册节点数量均未变化；用户升级不受影响。
- **版本号**：`pyproject.toml` 保持 `1.2.1`，本次提交未触发 Registry 发布流程。
- **Registry 包内容**：`tests/` 与既有 `scripts/` 均被 `.comfyignore` 排除，发布包体积与运行时文件不受影响。
- **本地节点副本**：`custom_nodes/eyeya-adaptive-tile` 已同步 `tests/` 目录结构与 `README.md`，哈希与仓库一致，根目录无残留 `test_*.py`。

## 四、验证记录

### 逐个测试文件运行

| 测试文件 | 用例数 | 结果 |
|---|---:|---|
| `tests/test_adaptive_tile.py` | 23 | 通过 |
| `tests/test_benchmark.py` | 9 | 通过 |
| `tests/test_color_match.py` | 26 | 通过 |
| `tests/test_comfy_integration.py` | 6 | 通过 |
| `tests/test_compare_viewer.py` | 7 | 通过 |
| `tests/test_image_color_match.py` | 12 | 通过 |
| `tests/test_pixel_regression.py` | 21 | 通过 |

### 全量测试与持续集成

- 本地全量：`python -m unittest discover -s tests -p "test_*.py" -v` → **104 项通过，0 项跳过**（约 9.6 秒）。
- GitHub Actions：`Tests #6`（对应 `4a37f5a`）→ **success**。

## 五、后续可选事项

- 本次仅整理测试与文档，未变更版本。如希望 ComfyUI-Manager 用户获取含本次测试整理的发布包，可将版本升至 `1.2.2` 后推送触发 Registry 发布；不过本次不包含运行时改动，不升版本对用户功能无影响。
- 可考虑将 `README.md` 中的「更新日志」或独立 `CHANGELOG.md` 作为后续每次变更的统一记录位置。
