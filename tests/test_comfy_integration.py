"""ComfyUI 调度语义的集成测试（真实 torch + 真实插件包，无需安装 ComfyUI）。

ComfyUI 的 List 机制（execution.py 的 map_node_over_list / merge_result_data）：
  - 字面量与 widget 输入先包成单元素 list；连线输入直接取上游输出槽（list）；
  - INPUT_IS_LIST=True 的节点只调用一次，收到完整 list；
  - 其它节点按最长输入 list 逐项切片调用（短输入重复最后一项）；
  - OUTPUT_IS_LIST 标记的输出槽把多次结果展平为一个 list，其余槽位是
    「每次调用结果」组成的 list（下游再按 index 切片 / 取最后一项）。

本文件用一个忠实的轻量执行器模拟上述规则，导入插件真实的 __init__.py
注册表并跑通 batch / list 两条工作流，覆盖：
  - 8 个节点注册、显示名、FUNCTION / RETURN_TYPES / List 声明一致性
  - Batch / List 完整工作流（含模拟采样节点）：List 链路逐块调用采样器，
    输出与 Batch 链路逐像素一致
  - SplitList 的标量输出（tile_info / info）被包装/解包后仍只向下游提供
    单个值；统一 ColorMatch 的 reference 来自 Split 输入端分支的原图
  - 示例工作流引用的节点、端口名、控件数量与注册信息一致

运行：python tests/test_comfy_integration.py
"""
import glob
import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

try:
    import torch
    import torch.nn.functional as F
    import numpy  # noqa: F401  导入插件包需要 compare_viewer 的 numpy / Pillow
    import PIL  # noqa: F401
except ModuleNotFoundError:  # 缺少依赖时不加载插件包
    torch = None
    F = None


def _common_upscale(samples, width, height, upscale_method, crop):
    """测试用 common_upscale 替身：按 upscale_method 做 4D 插值。"""
    mode = {
        "nearest": "nearest",
        "nearest-exact": "nearest",
        "bilinear": "bilinear",
        "bicubic": "bicubic",
        "area": "area",
        "lanczos": "bicubic",
    }.get(upscale_method, "bilinear")
    kwargs = {} if mode in ("nearest", "area") else {"align_corners": False}
    return F.interpolate(samples, size=(int(height), int(width)), mode=mode, **kwargs)


def _load_plugin_package():
    temp_dir = tempfile.mkdtemp(prefix="adaptive_integration_test_")
    stubs = {}
    comfy_stub = types.ModuleType("comfy")
    utils_stub = types.ModuleType("comfy.utils")
    utils_stub.common_upscale = _common_upscale
    folder_stub = types.ModuleType("folder_paths")
    folder_stub.get_temp_directory = lambda: temp_dir
    stubs["comfy"] = comfy_stub
    stubs["comfy.utils"] = utils_stub
    stubs["folder_paths"] = folder_stub

    missing = object()
    previous = {name: sys.modules.get(name, missing) for name in stubs}
    sys.modules.update(stubs)
    package_name = "adaptive_tile_plugin_integration_under_test"
    try:
        spec = importlib.util.spec_from_file_location(
            package_name,
            os.path.join(ROOT, "__init__.py"),
            submodule_search_locations=[ROOT],
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[package_name] = module
        spec.loader.exec_module(module)
        return module
    finally:
        for name, old in previous.items():
            if old is missing:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old


pkg = _load_plugin_package() if torch is not None else None


# ---------------------------------------------------------------------------
# ComfyUI execution.py 调度规则的最小复刻
# ---------------------------------------------------------------------------

def _merge_results(results, obj):
    """对应 ComfyUI execution.merge_result_data。"""
    output_is_list = getattr(obj, "OUTPUT_IS_LIST", (False,) * len(results[0]))
    outputs = []
    for index, is_list in enumerate(output_is_list):
        if is_list:
            value = []
            for result in results:
                value.extend(result[index])
            outputs.append(value)
        else:
            outputs.append([result[index] for result in results])
    return outputs


def _execute_node(node_cls, input_data):
    """对应 ComfyUI _async_map_node_over_list（经典 V1 节点）。"""
    obj = node_cls()
    func = getattr(obj, node_cls.FUNCTION)
    input_is_list = getattr(node_cls, "INPUT_IS_LIST", False)
    if input_is_list:
        results = [func(**{name: list(values) for name, values in input_data.items()})]
    else:
        max_len = max((len(values) for values in input_data.values()), default=0)
        results = []
        if max_len == 0:
            results.append(func(**{}))
        else:
            for index in range(max_len):
                kwargs = {
                    name: values[index if len(values) > index else -1]
                    for name, values in input_data.items()
                }
                results.append(func(**kwargs))
    return _merge_results(results, node_cls)


def _run(node_cls, **inputs):
    """按 ComfyUI get_input_data 规则组装输入：字面量/张量包成单元素 list。"""
    data = {
        name: value if isinstance(value, list) else [value]
        for name, value in inputs.items()
    }
    return _execute_node(node_cls, data)


class _FakeLoader:
    RETURN_TYPES = ("IMAGE",)
    FUNCTION = "load"

    def load(self, image):
        return (image,)


class _CountingSampler:
    """模拟 VAE Encode → Sampler → VAE Decode 的逐块/整批执行，只记录调用。"""

    RETURN_TYPES = ("IMAGE",)
    FUNCTION = "sample"
    calls = []

    def sample(self, image):
        type(self).calls.append(tuple(int(v) for v in image.shape))
        return (image,)


class _Upscale2xSampler:
    """模拟改变块分辨率的模型链（如 2x 放大模型）：块高宽各放大 2 倍。"""

    RETURN_TYPES = ("IMAGE",)
    FUNCTION = "sample"
    calls = []

    def sample(self, image):
        type(self).calls.append(tuple(int(v) for v in image.shape))
        _, height, width, _ = image.shape
        nchw = image.movedim(-1, 1)
        scaled = _common_upscale(nchw, width * 2, height * 2, "bilinear", "disabled")
        return (scaled.movedim(1, -1).contiguous(),)


TILE_PARAMS = dict(
    base_tile=64,
    base_overlap=8,
    max_tiles=3,
    overlap_div_x=8,
    overlap_div_y=8,
)


def _gradient(width=128, height=96, batch=2):
    yy, xx = torch.meshgrid(
        torch.linspace(0.0, 1.0, height),
        torch.linspace(0.0, 1.0, width),
        indexing="ij",
    )
    frame = torch.stack(
        [0.10 + 0.70 * xx, 0.10 + 0.70 * yy, 0.15 + 0.35 * (xx + yy) / 2.0],
        dim=-1,
    )
    frames = [frame * (1.0 + 0.03 * i) for i in range(batch)]
    return torch.stack(frames, dim=0).float()


# ---------------------------------------------------------------------------
# 测试
# ---------------------------------------------------------------------------

@unittest.skipIf(pkg is None, "需要 torch、numpy、Pillow 才能导入插件包")
class TestComfyIntegration(unittest.TestCase):

    def _run_batch_chain(self, image, reference=True):
        mappings = pkg.NODE_CLASS_MAPPINGS
        loaded = _run(_FakeLoader, image=image)
        split = _run(mappings["AdaptiveTileSplit"], image=loaded[0], **TILE_PARAMS)
        sampled = _run(_CountingSampler, image=split[0])
        match_inputs = dict(
            tiles=sampled[0], tile_info=split[1], method="auto", strength=1.0
        )
        if reference:
            match_inputs["reference"] = loaded[0]
        matched = _run(mappings["AdaptiveTileColorMatch"], **match_inputs)
        merged = _run(
            mappings["AdaptiveTileMerge"],
            tiles=matched[0],
            tile_info=split[1],
            blend_mode="sine",
            feather_strength=1.0,
        )
        return merged[0][0], split, matched

    def _run_list_chain(self, image, reference=True):
        mappings = pkg.NODE_CLASS_MAPPINGS
        loaded = _run(_FakeLoader, image=image)
        split = _run(mappings["AdaptiveTileSplitList"], image=loaded[0], **TILE_PARAMS)
        sampled = _run(_CountingSampler, image=split[0])
        match_inputs = dict(
            tiles=sampled[0], tile_info=split[1], method="auto", strength=1.0
        )
        if reference:
            match_inputs["reference"] = loaded[0]
        matched = _run(mappings["AdaptiveTileColorMatch"], **match_inputs)
        merged = _run(
            mappings["AdaptiveTileMerge"],
            tiles=matched[0],
            tile_info=split[1],
            blend_mode="sine",
            feather_strength=1.0,
        )
        return merged[0][0], split, matched

    # ---------- 注册与声明 ----------

    def test_package_registration_contract(self):
        mappings = pkg.NODE_CLASS_MAPPINGS
        self.assertEqual(len(mappings), 8)
        self.assertEqual(set(mappings), set(pkg.NODE_DISPLAY_NAME_MAPPINGS))
        self.assertEqual(pkg.WEB_DIRECTORY, "./web")
        for name, node_cls in mappings.items():
            with self.subTest(node=name):
                self.assertTrue(pkg.NODE_DISPLAY_NAME_MAPPINGS[name])
                self.assertTrue(callable(getattr(node_cls, node_cls.FUNCTION, None)))
                input_types = node_cls.INPUT_TYPES()
                self.assertIsInstance(input_types, dict)
                self.assertIn("required", input_types)
                return_names = getattr(node_cls, "RETURN_NAMES", node_cls.RETURN_TYPES)
                self.assertEqual(len(return_names), len(node_cls.RETURN_TYPES))
                if hasattr(node_cls, "OUTPUT_IS_LIST"):
                    self.assertEqual(
                        len(node_cls.OUTPUT_IS_LIST), len(node_cls.RETURN_TYPES)
                    )

        self.assertEqual(mappings["AdaptiveTileSplitList"].OUTPUT_IS_LIST, (True, False, False))
        self.assertEqual(mappings["AdaptiveTileColorMatch"].OUTPUT_IS_LIST, (True, False))
        self.assertTrue(mappings["AdaptiveTileColorMatch"].INPUT_IS_LIST)
        self.assertNotIn("AdaptiveTileColorMatchList", mappings)
        self.assertNotIn("AdaptiveTileColorMatchList", pkg.NODE_DISPLAY_NAME_MAPPINGS)
        self.assertNotIn("AdaptiveTileMergeList", mappings)
        self.assertNotIn("AdaptiveTileMergeList", pkg.NODE_DISPLAY_NAME_MAPPINGS)
        self.assertFalse(getattr(mappings["AdaptiveTileSplit"], "INPUT_IS_LIST", False))
        # 专用 VIDEO 对比节点：独立注册，仅接受/透传 VIDEO。
        video_node = mappings["AdaptiveTileVideoCompare"]
        self.assertEqual(video_node.RETURN_TYPES, ("VIDEO", "VIDEO"))
        self.assertEqual(video_node.RETURN_NAMES, ("video_a", "video_b"))
        self.assertTrue(video_node.INPUT_IS_LIST)
        self.assertEqual(video_node.OUTPUT_IS_LIST, (True, True))
        self.assertNotIn("fps", video_node.INPUT_TYPES()["optional"])
        # Merge 统一入口：INPUT_IS_LIST=True，输出仍是单张图像（不设 OUTPUT_IS_LIST）
        self.assertTrue(mappings["AdaptiveTileMerge"].INPUT_IS_LIST)
        self.assertFalse(hasattr(mappings["AdaptiveTileMerge"], "OUTPUT_IS_LIST"))

    # ---------- Batch / List 完整工作流 ----------

    def test_batch_chain_runs_sampler_once_with_all_tiles(self):
        image = _gradient()
        _CountingSampler.calls.clear()
        merged, split, matched = self._run_batch_chain(image)
        tile_info = split[1][0]
        total = tile_info["tile_count"] * tile_info["batch_size"]

        self.assertEqual(len(_CountingSampler.calls), 1)
        self.assertEqual(_CountingSampler.calls[0][0], total)
        self.assertEqual(tuple(merged.shape), tuple(image.shape))
        self.assertLess((merged - image).abs().max().item(), 1e-4)
        self.assertIn("参考图对齐", matched[1][0])

    def test_list_chain_runs_sampler_per_tile_and_matches_batch(self):
        image = _gradient()
        _CountingSampler.calls.clear()
        merged_l, split_l, matched_l = self._run_list_chain(image)
        list_calls = list(_CountingSampler.calls)
        tile_info = split_l[1][0]
        total = tile_info["tile_count"] * tile_info["batch_size"]

        self.assertEqual(len(list_calls), total)
        self.assertTrue(all(shape[0] == 1 for shape in list_calls), list_calls)

        _CountingSampler.calls.clear()
        merged_b, _, matched_b = self._run_batch_chain(image)
        self.assertEqual(len(_CountingSampler.calls), 1)
        self.assertEqual(_CountingSampler.calls[0][0], total)

        self.assertEqual(tuple(merged_l.shape), tuple(image.shape))
        self.assertEqual(matched_l[1][0], matched_b[1][0])
        self.assertTrue(
            torch.allclose(merged_l, merged_b, atol=1e-6, rtol=0),
            f"list vs batch max diff {(merged_l - merged_b).abs().max().item()}",
        )
        self.assertLess((merged_l - image).abs().max().item(), 1e-4)

    def test_list_chain_overlap_without_reference_matches_batch(self):
        image = _gradient(128, 96, batch=2)
        merged_l, _, matched_l = self._run_list_chain(image, reference=False)
        merged_b, _, matched_b = self._run_batch_chain(image, reference=False)
        self.assertIn("重叠区自洽", matched_l[1][0])
        self.assertEqual(matched_l[1][0], matched_b[1][0])
        self.assertTrue(
            torch.allclose(merged_l, merged_b, atol=1e-6, rtol=0),
            f"list vs batch max diff {(merged_l - merged_b).abs().max().item()}",
        )

    def test_split_list_keeps_scalar_outputs_as_single_values(self):
        """tile_info / info 未标 OUTPUT_IS_LIST，下游非 List 节点解包后应拿到单个值；
        tiles 才是逐块 list。2.0 起不再输出 scaled_image。"""
        image = _gradient(128, 96, batch=2)
        loaded = _run(_FakeLoader, image=image)
        split = _run(pkg.NODE_CLASS_MAPPINGS["AdaptiveTileSplitList"], image=loaded[0], **TILE_PARAMS)

        self.assertEqual(len(split), 3)
        self.assertIsInstance(split[0], list)
        self.assertGreater(len(split[0]), 1)
        self.assertTrue(all(isinstance(tile, torch.Tensor) for tile in split[0]))
        self.assertEqual(len(split[1]), 1)
        self.assertIsInstance(split[1][0], dict)
        self.assertEqual(len(split[2]), 1)
        self.assertIsInstance(split[2][0], str)

        # 非 List 下游节点（如 PreviewImage / SaveImage 的占位）只执行一次并拿到整图；
        # 原图需从 Split 输入端分支直接复用。
        _CountingSampler.calls.clear()
        preview = _run(_CountingSampler, image=loaded[0])
        self.assertEqual(_CountingSampler.calls, [tuple(image.shape)])
        self.assertTrue(torch.equal(preview[0][0], image))

    def test_upscaled_tiles_auto_mode_matches_between_batch_and_list(self):
        """模拟 2x 放大模型：Split → 2x → ColorMatch(auto, 参考图) → Merge(auto)。
        两条链路都保留放大后的分辨率，且输出逐像素一致。"""
        image = _gradient(128, 96, batch=2)
        mappings = pkg.NODE_CLASS_MAPPINGS
        results = {}
        for list_mode, split_name, match_name, merge_name in (
            (False, "AdaptiveTileSplit", "AdaptiveTileColorMatch", "AdaptiveTileMerge"),
            (True, "AdaptiveTileSplitList", "AdaptiveTileColorMatch", "AdaptiveTileMerge"),
        ):
            loaded = _run(_FakeLoader, image=image)
            split = _run(mappings[split_name], image=loaded[0], **TILE_PARAMS)
            sampled = _run(_Upscale2xSampler, image=split[0])
            matched = _run(
                mappings[match_name],
                tiles=sampled[0], tile_info=split[1], method="auto",
                strength=1.0, reference=loaded[0], output_scale="auto",
                resample_method="bilinear",
            )
            merged = _run(
                mappings[merge_name],
                tiles=matched[0], tile_info=split[1], blend_mode="sine",
                feather_strength=1.0, output_scale="auto",
                resample_method="bilinear",
            )
            results[list_mode] = (merged[0][0], matched[1][0])

        merged_b, info_b = results[False]
        merged_l, info_l = results[True]
        self.assertEqual(tuple(merged_b.shape), (2, 192, 256, 3))
        self.assertEqual(tuple(merged_l.shape), tuple(merged_b.shape))
        self.assertEqual(info_l, info_b)
        self.assertIn("保留放大模型块尺寸", info_b)
        self.assertTrue(
            torch.allclose(merged_l, merged_b, atol=1e-6, rtol=0),
            f"list vs batch max diff {(merged_l - merged_b).abs().max().item()}",
        )

    def test_upscaled_tiles_split_mode_resample_matches_between_batch_and_list(self):
        """2x 块在 split 模式下按 resample_method 缩回原始分辨率再拼接。"""
        image = _gradient(128, 96, batch=2)
        mappings = pkg.NODE_CLASS_MAPPINGS
        for method in ("bilinear", "nearest-exact"):
            with self.subTest(resample_method=method):
                outputs = {}
                for list_mode, split_name, match_name, merge_name in (
                    (False, "AdaptiveTileSplit", "AdaptiveTileColorMatch", "AdaptiveTileMerge"),
                    (True, "AdaptiveTileSplitList", "AdaptiveTileColorMatch", "AdaptiveTileMerge"),
                ):
                    loaded = _run(_FakeLoader, image=image)
                    split = _run(mappings[split_name], image=loaded[0], **TILE_PARAMS)
                    sampled = _run(_Upscale2xSampler, image=split[0])
                    matched = _run(
                        mappings[match_name],
                        tiles=sampled[0], tile_info=split[1], method="reference",
                        strength=1.0, reference=loaded[0], output_scale="split",
                        resample_method=method,
                    )
                    merged = _run(
                        mappings[merge_name],
                        tiles=matched[0], tile_info=split[1], blend_mode="sine",
                        feather_strength=1.0, output_scale="split",
                        resample_method=method,
                    )
                    outputs[list_mode] = merged[0][0]
                merged_b, merged_l = outputs[False], outputs[True]
                self.assertEqual(tuple(merged_b.shape), tuple(image.shape))
                self.assertEqual(tuple(merged_l.shape), tuple(image.shape))
                self.assertTrue(
                    torch.allclose(merged_l, merged_b, atol=1e-6, rtol=0),
                    f"list vs batch max diff {(merged_l - merged_b).abs().max().item()}",
                )

    def test_unified_merge_outputs_single_image_for_batch_and_list_chains(self):
        """统一 Merge 的 tiles 接收 Batch / List 两种输入，输出始终是单张 IMAGE。"""
        mappings = pkg.NODE_CLASS_MAPPINGS
        image = _gradient(96, 64)
        loaded = _run(_FakeLoader, image=image)
        for split_name in ("AdaptiveTileSplit", "AdaptiveTileSplitList"):
            with self.subTest(split=split_name):
                split = _run(mappings[split_name], image=loaded[0], **TILE_PARAMS)
                merged = _run(
                    mappings["AdaptiveTileMerge"],
                    tiles=split[0],
                    tile_info=split[1],
                    blend_mode="sine",
                    feather_strength=1.0,
                    output_scale="split",
                    resample_method="lanczos",
                )
                # 输出槽只有一次调用结果：下游普通节点只执行一次并收到整张 Tensor。
                self.assertEqual(len(merged[0]), 1)
                self.assertEqual(len(merged[1]), 1)
                self.assertIsInstance(merged[0][0], torch.Tensor)
                self.assertIsInstance(merged[1][0], str)
                self.assertEqual(tuple(merged[0][0].shape), tuple(image.shape))
                self.assertLess((merged[0][0] - image).abs().max().item(), 1e-4)
                # 下游普通节点（INPUT_IS_LIST=False）只调用一次。
                _CountingSampler.calls.clear()
                downstream = _run(_CountingSampler, image=merged[0][0])
                self.assertEqual(len(_CountingSampler.calls), 1)
                self.assertTrue(torch.equal(downstream[0][0], merged[0][0]))

    # ---------- 旧工作流兼容 ----------

    def test_legacy_params_and_split_port_positions(self):
        """2.0 保留旧输出槽位顺序：Params 10 槽不变（3/4 为占位 0），
        Split 0/1/2 语义不变；scaled_image（旧槽 3）已删除。"""
        mappings = pkg.NODE_CLASS_MAPPINGS
        params_cls = mappings["AdaptiveTileParams"]
        legacy_names = (
            "tile_width", "tile_height", "overlap",
            "proc_width", "proc_height",
            "cols", "rows", "tile_count", "planned_grid_cells", "info",
        )
        self.assertEqual(len(params_cls.RETURN_NAMES), 10)
        for index in (0, 1, 2, 5, 6, 7, 8, 9):
            self.assertEqual(params_cls.RETURN_NAMES[index], legacy_names[index])
        result = params_cls().calculate(512, 768, 64, 512, 16, 2, 2)
        self.assertEqual(len(result), 10)
        self.assertEqual(result[3:5], (0, 0))
        self.assertEqual(result[5:9], (1, 8, 8, 16))
        self.assertIsInstance(result[9], str)

        for name in ("AdaptiveTileSplit", "AdaptiveTileSplitList"):
            node_cls = mappings[name]
            self.assertEqual(node_cls.RETURN_NAMES, ("tiles", "tile_info", "info"))
            self.assertEqual(node_cls.RETURN_TYPES, ("IMAGE", "TILE_INFO", "STRING"))
            # 旧槽 2（info）仍是 STRING；旧槽 3（scaled_image）已越界
            self.assertEqual(node_cls.RETURN_TYPES[2], "STRING")
            with self.assertRaises(IndexError):
                node_cls.RETURN_TYPES[3]

    def test_legacy_widget_order_prefix_preserved(self):
        """删除/新增的控件都不影响旧控件前缀的位置：
        - Split 旧前 5 项即新全部 5 项（后续 align/min_tile_size/target_* 已删）
        - Params 旧前 7 项即新全部 7 项
        - Merge / ColorMatch 新增的 resample_method 追加在末尾，旧前缀顺序不变
        """
        mappings = pkg.NODE_CLASS_MAPPINGS
        self.assertEqual(
            list(mappings["AdaptiveTileSplit"].INPUT_TYPES()["required"]),
            ["image", "base_tile", "base_overlap", "max_tiles",
             "overlap_div_x", "overlap_div_y"],
        )
        self.assertEqual(
            list(mappings["AdaptiveTileParams"].INPUT_TYPES()["required"]),
            ["width", "height", "base_tile", "base_overlap", "max_tiles",
             "overlap_div_x", "overlap_div_y"],
        )
        merge_inputs = list(mappings["AdaptiveTileMerge"].INPUT_TYPES()["required"])
        self.assertEqual(
            merge_inputs,
            ["tiles", "tile_info", "blend_mode", "feather_strength",
             "output_scale", "resample_method"],
        )
        match_inputs = mappings["AdaptiveTileColorMatch"].INPUT_TYPES()["required"]
        self.assertEqual(
            list(match_inputs),
            ["tiles", "tile_info", "method", "strength",
             "output_scale", "resample_method"],
        )
        self.assertEqual(mappings["AdaptiveTileColorMatch"].INPUT_TYPES()["optional"], {
            "reference": ("IMAGE", {
                "tooltip": "参考图，可直接接原图（Split 只输出真实切片，不再提供 scaled_image）",
            }),
        })

    def test_old_positional_calls_use_default_resample_method(self):
        """旧调用（不传 resample_method）仍按默认 lanczos 工作，保持签名兼容。"""
        import inspect

        mappings = pkg.NODE_CLASS_MAPPINGS
        for name, function_name in (
            ("AdaptiveTileMerge", "merge"),
            ("AdaptiveTileColorMatch", "match"),
        ):
            signature = inspect.signature(getattr(mappings[name], function_name))
            self.assertEqual(
                signature.parameters["resample_method"].default, "lanczos",
                (name, function_name),
            )

    # ---------- 示例工作流一致性 ----------

    @staticmethod
    def _widget_count(node_cls):
        spec = node_cls.INPUT_TYPES()
        count = 0
        for section in ("required", "optional"):
            for cfg in spec.get(section, {}).items():
                kind = cfg[1][0]
                if isinstance(kind, list):
                    count += 1
                elif isinstance(kind, str) and kind in ("INT", "FLOAT", "STRING", "BOOLEAN"):
                    count += 1
        return count

    def test_example_workflows_reference_registered_nodes(self):
        mappings = pkg.NODE_CLASS_MAPPINGS
        paths = sorted(glob.glob(os.path.join(ROOT, "examples", "*.json")))
        self.assertGreaterEqual(len(paths), 6)
        for path in paths:
            with open(path, encoding="utf-8") as handle:
                workflow = json.load(handle)
            nodes = {node["id"]: node for node in workflow["nodes"]}
            links = {link[0]: link for link in workflow["links"]}
            name = os.path.basename(path)

            for link_id, link in links.items():
                _, source_id, source_slot, target_id, target_slot, link_type = link
                self.assertIn(source_id, nodes, (name, link_id))
                self.assertIn(target_id, nodes, (name, link_id))
                source_slot_def = nodes[source_id]["outputs"][source_slot]
                target_slot_def = nodes[target_id]["inputs"][target_slot]
                self.assertIn(link_id, source_slot_def["links"], (name, link_id))
                self.assertEqual(target_slot_def["link"], link_id, (name, link_id))
                self.assertEqual(source_slot_def["type"], link_type, (name, link_id))
                self.assertEqual(target_slot_def["type"], link_type, (name, link_id))

            for node in workflow["nodes"]:
                node_type = node["type"]
                if not node_type.startswith("AdaptiveTile"):
                    continue
                self.assertIn(node_type, mappings, (name, node_type))
                node_cls = mappings[node_type]
                spec = node_cls.INPUT_TYPES()
                valid_inputs = set(spec.get("required", {})) | set(spec.get("optional", {}))
                for slot in node.get("inputs", []):
                    self.assertIn(slot["name"], valid_inputs, (name, node_type, slot["name"]))
                self.assertEqual(
                    len(node.get("widgets_values", [])),
                    self._widget_count(node_cls),
                    (name, node_type, node.get("widgets_values")),
                )


if __name__ == "__main__":
    unittest.main(verbosity=2)
