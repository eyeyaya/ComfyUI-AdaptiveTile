"""连接正在运行的 ComfyUI 做真实链路冒烟测试（不参与 CI，不依赖 pytest）。

用法：
    python scripts/comfyui_smoke_test.py --url http://127.0.0.1:8188

脚本会自动生成一张合成测试图与一段合成测试视频并通过 /upload/image 上传，然后验证：
  1. 插件 8 个节点都出现在 /object_info，且节点接口（输入控件、输出槽位、
     Params 弃用占位、resample_method、统一 Merge 的 INPUT_IS_LIST、
     统一 ColorMatch 的列表输入/输出声明、Compare 的列表输入/输出声明、
     VIDEO Compare 的 VIDEO 输入/输出与无 fps 控件）与代码定义一致；
     已合并移除的 AdaptiveTileMergeList、AdaptiveTileColorMatchList 不再注册；
  2. AdaptiveTileMerge 同时接收 Batch 与 List 链路输入，结果逐像素一致，
     AdaptiveTileMergeList 已不再注册；
  3. 无参考图的 overlap 模式在两条链路上同样一致；
  4. Split → 2x 放大（ImageScaleBy）→ ColorMatch(auto) → Merge(auto) 在两条链路
     上都保留 2 倍分辨率（1280x960）且逐像素一致；
  5. AdaptiveTileCompare 接入 Batch / List 链路后原样透传并继续接 Merge：
     输出与不经过 Compare 的基线逐像素一致，节点 UI payload v3 为 A / B 两侧
     原始分辨率 PNG 帧序列（A 侧多帧、B 侧单帧，A / B 共用信封 run_id），
     逐帧文件名与 /view 读回的 PNG 尺寸一致；
  6. 无缩放 Split → Merge 往返结果与输入一致（最大误差 <= 1）；
  7. 旧工作流兼容：带 1.x 多余输入参数的 API prompt 仍可执行；
     旧 scaled_image（Split 槽位 3）连线会被校验拒绝而不是静默错接；
  8. AdaptiveTileVideoCompare：LoadVideo → 对比节点（preview_start 按源帧序号）→
     SaveVideo 透传，payload 为每侧源帧率 video（3 帧窗口）且透传输出 4 帧；
     损坏视频单侧预览失败时另一侧正常预览并继续透传；/view 对 VIDEO 预览 MP4
     支持 Range(206) 与 faststart（moov 前置）。

会向 ComfyUI/output 写入几张 adaptive_smoke 前缀的 PNG / MP4（不自动删除）。
需要 Pillow、numpy 与 PyAV（ComfyUI 环境自带）。
"""
import argparse
import io
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

try:
    import numpy as np
    from PIL import Image
except ModuleNotFoundError as error:  # pragma: no cover
    print(f"缺少依赖：{error}。请用 ComfyUI 环境的 Python 运行本脚本。")
    sys.exit(2)


NODE_NAMES = [
    "AdaptiveTileParams",
    "AdaptiveTileSplit",
    "AdaptiveTileSplitList",
    "AdaptiveTileMerge",
    "AdaptiveTileCompare",
    "AdaptiveTileVideoCompare",
    "AdaptiveTileColorMatch",
    "AdaptiveTileImageColorMatch",
]

SCALED_PARAMS = dict(
    base_tile=256, base_overlap=32, max_tiles=3,
    overlap_div_x=8, overlap_div_y=8,
)
# 2.0 起 Split 恒为纯切片（无对齐/缩放参数），两套参数保持一致。
EXACT_PARAMS = dict(SCALED_PARAMS)


def _request(url, data=None, headers=None, timeout=30):
    request = urllib.request.Request(url, data=data, headers=headers or {})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def _get_json(url, timeout=30):
    return json.loads(_request(url, timeout=timeout))


def _make_test_image(path, width=640, height=480):
    yy, xx = np.meshgrid(
        np.linspace(0.0, 1.0, height, dtype=np.float32),
        np.linspace(0.0, 1.0, width, dtype=np.float32),
        indexing="ij",
    )
    r = 0.12 + 0.72 * xx
    g = 0.10 + 0.70 * yy
    b = 0.18 + 0.38 * (xx + yy) / 2.0
    pixels = (np.stack([r, g, b], axis=-1).clip(0.0, 1.0) * 255.0 + 0.5).astype(np.uint8)
    Image.fromarray(pixels, mode="RGB").save(path)


def _make_test_video(path, levels=(30, 90, 150, 210), fps=12, width=64, height=48):
    """用插件同一编码链路生成一段合成测试视频（H.264 / yuv420p / MP4）。"""
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)
    try:
        import media_preview
    except ModuleNotFoundError as error:  # pragma: no cover
        raise RuntimeError(f"无法导入 media_preview 生成测试视频：{error}") from error
    frames = [
        np.full((height, width, 3), int(level), dtype=np.uint8)
        for level in levels
    ]
    # 2.8.0 阶段 1 起旧 encode_sequence 已移除，测试视频改走 VIDEO 流式编码入口。
    media_preview.encode_rgb24_sequence(iter(frames), path, fps, width, height, crf=10)


def _upload_file(base_url, path):
    boundary = "----adaptive-smoke-" + uuid.uuid4().hex
    filename = os.path.basename(path)
    with open(path, "rb") as handle:
        content = handle.read()
    body = b"".join([
        f"--{boundary}\r\n".encode(),
        f'Content-Disposition: form-data; name="image"; filename="{filename}"\r\n'.encode(),
        b"Content-Type: application/octet-stream\r\n\r\n",
        content,
        b"\r\n",
        f"--{boundary}\r\n".encode(),
        b'Content-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n',
        f"--{boundary}--\r\n".encode(),
    ])
    payload = _request(
        base_url + "/upload/image",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        timeout=60,
    )
    data = json.loads(payload)
    subfolder = data.get("subfolder") or ""
    return f"{subfolder}/{data['name']}" if subfolder else data["name"]


def _view_ref_bytes(base_url, ref):
    query = urllib.parse.urlencode({
        "filename": ref["filename"],
        "subfolder": ref.get("subfolder", ""),
        "type": ref.get("type", "temp"),
    })
    return _request(f"{base_url}/view?{query}", timeout=120)


def _video_frame_count(base_url, ref):
    import av

    raw = _view_ref_bytes(base_url, ref)
    handle, path = tempfile.mkstemp(suffix=".mp4", dir=tempfile.gettempdir())
    os.close(handle)
    try:
        with open(path, "wb") as output:
            output.write(raw)
        with av.open(path) as container:
            return sum(1 for _ in container.decode(video=0))
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def _submit_and_wait(base_url, prompt, timeout=240):
    payload = json.dumps({"prompt": prompt, "client_id": "adaptive-smoke"}).encode()
    response = json.loads(
        _request(
            base_url + "/prompt",
            data=payload,
            headers={"Content-Type": "application/json"},
        )
    )
    prompt_id = response["prompt_id"]
    deadline = time.time() + timeout
    while time.time() < deadline:
        history = _get_json(f"{base_url}/history/{prompt_id}")
        if prompt_id in history:
            result = history[prompt_id]
            status = result.get("status", {})
            if status.get("status_str") != "success":
                raise RuntimeError(
                    f"工作流执行失败：{status.get('status_str')} "
                    f"{json.dumps(status, ensure_ascii=False)[:800]}"
                )
            return result
        time.sleep(0.3)
    raise TimeoutError(f"等待 prompt {prompt_id} 超时")


def _node_output_image(base_url, result, node_id):
    images = result.get("outputs", {}).get(str(node_id), {}).get("images", [])
    if not images:
        raise RuntimeError(f"节点 {node_id} 没有输出图片：{result.get('outputs', {})}")
    info = images[0]
    query = urllib.parse.urlencode({
        "filename": info["filename"],
        "subfolder": info.get("subfolder", ""),
        "type": info.get("type", "output"),
    })
    raw = _request(f"{base_url}/view?{query}", timeout=60)
    return np.asarray(Image.open(io.BytesIO(raw)).convert("RGB"), dtype=np.int16), info["filename"]


def _build_chain(image_name, list_mode, method, reference, params, prefix):
    split_type = "AdaptiveTileSplitList" if list_mode else "AdaptiveTileSplit"
    match_type = "AdaptiveTileColorMatch"
    merge_type = "AdaptiveTileMerge"
    match_inputs = {
        "tiles": ["2", 0],
        "tile_info": ["2", 1],
        "method": method,
        "strength": 1.0,
        "output_scale": "split",
        "resample_method": "lanczos",
    }
    if reference:
        match_inputs["reference"] = ["1", 0]
    return {
        "1": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "2": {"class_type": split_type, "inputs": {"image": ["1", 0], **params}},
        "3": {"class_type": match_type, "inputs": match_inputs},
        "4": {
            "class_type": merge_type,
            "inputs": {
                "tiles": ["3", 0], "tile_info": ["2", 1],
                "blend_mode": "sine", "feather_strength": 1.0,
                "output_scale": "split", "resample_method": "lanczos",
            },
        },
        "5": {"class_type": "SaveImage", "inputs": {"images": ["4", 0], "filename_prefix": prefix}},
    }


def _run_pair(base_url, image_name, stamp, params, method, use_reference):
    outputs = {}
    for list_mode, label in ((False, "batch"), (True, "list")):
        prefix = f"adaptive_smoke_{stamp}_{label}"
        prompt = _build_chain(image_name, list_mode, method, use_reference, params, prefix)
        result = _submit_and_wait(base_url, prompt)
        outputs[label] = _node_output_image(base_url, result, 5)
    image_batch, name_batch = outputs["batch"]
    image_list, name_list = outputs["list"]
    if image_batch.shape != image_list.shape:
        raise AssertionError(f"batch {image_batch.shape} 与 list {image_list.shape} 尺寸不一致")
    max_diff = int(np.abs(image_batch - image_list).max())
    if max_diff != 0:
        raise AssertionError(f"batch 与 list 像素最大差异 {max_diff}")
    return image_batch, name_batch, name_list


def _build_compare_chain(image_name, list_mode, params, prefix):
    """Split → ColorMatch(auto + 参考图) → Compare(透传) → Merge → SaveImage。"""
    split_type = "AdaptiveTileSplitList" if list_mode else "AdaptiveTileSplit"
    match_type = "AdaptiveTileColorMatch"
    return {
        "1": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "2": {"class_type": split_type, "inputs": {"image": ["1", 0], **params}},
        "3": {"class_type": match_type, "inputs": {
            "tiles": ["2", 0], "tile_info": ["2", 1], "method": "auto",
            "strength": 1.0, "reference": ["1", 0],
            "output_scale": "split", "resample_method": "lanczos",
        }},
        "4": {"class_type": "AdaptiveTileCompare", "inputs": {
            "image_a": ["3", 0], "image_b": ["1", 0], "fps": 16,
        }},
        "5": {"class_type": "AdaptiveTileMerge", "inputs": {
            "tiles": ["4", 0], "tile_info": ["2", 1],
            "blend_mode": "sine", "feather_strength": 1.0,
            "output_scale": "split", "resample_method": "lanczos",
        }},
        "6": {"class_type": "SaveImage", "inputs": {
            "images": ["5", 0], "filename_prefix": prefix,
        }},
    }


def _compare_payload(result, node_id):
    """取出 Compare 节点在 history outputs 里的 UI payload。"""
    outputs = result.get("outputs", {}).get(str(node_id), {})
    payloads = outputs.get("adaptive_compare")
    if not isinstance(payloads, list) or not payloads:
        raise AssertionError(f"Compare 节点 {node_id} 没有 adaptive_compare payload：{outputs}")
    payload = payloads[0]
    if not isinstance(payload, dict) or "a" not in payload or "b" not in payload:
        raise AssertionError(f"Compare payload 结构不符：{payload}")
    return payload


def _build_upscale_chain(image_name, list_mode, params, prefix):
    """Split → ImageScaleBy(2x) → ColorMatch(auto) → Merge(auto)。"""
    split_type = "AdaptiveTileSplitList" if list_mode else "AdaptiveTileSplit"
    match_type = "AdaptiveTileColorMatch"
    merge_type = "AdaptiveTileMerge"
    return {
        "1": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "2": {"class_type": split_type, "inputs": {"image": ["1", 0], **params}},
        "3": {"class_type": "ImageScaleBy", "inputs": {
            "image": ["2", 0], "upscale_method": "bilinear", "scale_by": 2.0,
        }},
        "4": {"class_type": match_type, "inputs": {
            "tiles": ["3", 0], "tile_info": ["2", 1], "method": "auto",
            "strength": 1.0, "reference": ["1", 0],
            "output_scale": "auto", "resample_method": "bilinear",
        }},
        "5": {"class_type": merge_type, "inputs": {
            "tiles": ["4", 0], "tile_info": ["2", 1],
            "blend_mode": "sine", "feather_strength": 1.0,
            "output_scale": "auto", "resample_method": "bilinear",
        }},
        "6": {"class_type": "SaveImage", "inputs": {
            "images": ["5", 0], "filename_prefix": prefix,
        }},
    }


def _submit_expect_validation_error(base_url, prompt, timeout=60):
    """提交应被校验拒绝的 prompt，返回 (status_code, body_text)。"""
    payload = json.dumps({"prompt": prompt, "client_id": "adaptive-smoke"}).encode()
    request = urllib.request.Request(
        base_url + "/prompt",
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", "replace")


def main():
    parser = argparse.ArgumentParser(description="ComfyUI Adaptive Tile 真实链路冒烟测试")
    parser.add_argument("--url", default="http://127.0.0.1:8188", help="ComfyUI 地址")
    args = parser.parse_args()
    base_url = args.url.rstrip("/")

    failures = []

    def check(label, func):
        try:
            detail = func()
            print(f"PASS  {label}" + (f"  ({detail})" if detail else ""))
        except Exception as error:  # noqa: BLE001
            failures.append((label, error))
            print(f"FAIL  {label}: {error}")

    def check_interface():
        """核对 /object_info 暴露的 2.1 节点接口。"""
        infos = {}
        for name in NODE_NAMES:
            data = _get_json(f"{base_url}/object_info/{name}")
            if name not in data:
                raise AssertionError(f"未注册节点：{name}")
            infos[name] = data[name]

        split_cls = infos["AdaptiveTileSplit"]
        split_required = set(split_cls["input"]["required"])
        expected_split = {
            "image", "base_tile", "base_overlap", "max_tiles",
            "overlap_div_x", "overlap_div_y",
        }
        if split_required != expected_split:
            raise AssertionError(f"Split 输入不符合 2.0 纯切片：{sorted(split_required)}")
        if split_cls["output_name"] != ["tiles", "tile_info", "info"]:
            raise AssertionError(f"Split 输出槽不符合 2.0：{split_cls['output_name']}")
        if "scaled_image" in split_cls["output_name"]:
            raise AssertionError("Split 仍暴露 scaled_image")

        params_cls = infos["AdaptiveTileParams"]
        if len(params_cls["output_name"]) != 10:
            raise AssertionError(f"Params 输出槽不是 10 个：{params_cls['output_name']}")
        if params_cls["output_name"][3:5] != ["deprecated_proc_width", "deprecated_proc_height"]:
            raise AssertionError(f"Params 弃用占位槽名称不符：{params_cls['output_name']}")
        if params_cls["output_name"][5:9] != ["cols", "rows", "tile_count", "planned_grid_cells"]:
            raise AssertionError(f"Params 旧槽位顺序被改动：{params_cls['output_name']}")

        for name in (
            "AdaptiveTileMerge",
            "AdaptiveTileColorMatch",
        ):
            required = infos[name]["input"]["required"]
            if "resample_method" not in required:
                raise AssertionError(f"{name} 缺少 resample_method")
            default = required["resample_method"][1].get("default")
            if default != "lanczos":
                raise AssertionError(f"{name} resample_method 默认值应为 lanczos：{default}")

        for name in ("AdaptiveTileColorMatch",):
            optional = infos[name]["input"].get("optional", {})
            tooltip = optional.get("reference", [None, {}])[1].get("tooltip", "")
            if "scaled_image" not in tooltip:
                raise AssertionError(f"{name} reference 提示缺少不再提供 scaled_image 的说明")

        merge_cls = infos["AdaptiveTileMerge"]
        if merge_cls.get("is_input_list") is not True:
            raise AssertionError("AdaptiveTileMerge 应声明 INPUT_IS_LIST = True")
        if merge_cls.get("output_name") != ["image", "info"]:
            raise AssertionError(f"AdaptiveTileMerge 输出槽不符：{merge_cls.get('output_name')}")
        color_cls = infos["AdaptiveTileColorMatch"]
        if color_cls.get("is_input_list") is not True:
            raise AssertionError("AdaptiveTileColorMatch 应声明 INPUT_IS_LIST = True")
        if color_cls.get("output_is_list") != [True, False]:
            raise AssertionError(
                f"AdaptiveTileColorMatch 应声明 OUTPUT_IS_LIST=(True, False)：{color_cls.get('output_is_list')}"
            )

        compare_cls = infos["AdaptiveTileCompare"]
        if compare_cls.get("is_input_list") is not True:
            raise AssertionError("AdaptiveTileCompare 应声明 INPUT_IS_LIST = True")
        if compare_cls.get("output_is_list") != [True, True]:
            raise AssertionError(
                f"AdaptiveTileCompare 应声明 OUTPUT_IS_LIST=(True, True)：{compare_cls.get('output_is_list')}"
            )
        if compare_cls.get("output_name") != ["image_a", "image_b"]:
            raise AssertionError(f"AdaptiveTileCompare 输出槽不符：{compare_cls.get('output_name')}")
        if compare_cls.get("output_node") is not True:
            raise AssertionError("AdaptiveTileCompare 应保持 OUTPUT_NODE = True")
        compare_optional = compare_cls["input"].get("optional", {})
        if set(compare_optional) != {"image_a", "image_b", "fps", "preview_start"}:
            raise AssertionError(f"AdaptiveTileCompare 可选输入不符：{sorted(compare_optional)}")
        fps_entry = compare_optional["fps"]
        fps_config = fps_entry[1] if isinstance(fps_entry, list) and len(fps_entry) > 1 else {}
        if fps_config.get("default") != 24 or fps_config.get("min") != 1 or fps_config.get("max") != 60:
            raise AssertionError(f"AdaptiveTileCompare fps 配置不符：{fps_entry}")
        start_entry = compare_optional["preview_start"]
        start_config = start_entry[1] if isinstance(start_entry, list) and len(start_entry) > 1 else {}
        if (
            start_entry[0] != "INT"
            or start_config.get("default") != 1
            or start_config.get("min") != 1
            or start_config.get("max") != 1000000
            or start_config.get("step") != 1
        ):
            raise AssertionError(f"AdaptiveTileCompare preview_start 配置不符：{start_entry}")
        video_cls = infos["AdaptiveTileVideoCompare"]
        if video_cls.get("is_input_list") is not True:
            raise AssertionError("AdaptiveTileVideoCompare 应声明 INPUT_IS_LIST = True")
        if video_cls.get("output_is_list") != [True, True]:
            raise AssertionError(
                f"AdaptiveTileVideoCompare 应声明 OUTPUT_IS_LIST=(True, True)：{video_cls.get('output_is_list')}"
            )
        if video_cls.get("output") != ["VIDEO", "VIDEO"]:
            raise AssertionError(f"AdaptiveTileVideoCompare 输出类型不符：{video_cls.get('output')}")
        if video_cls.get("output_name") != ["video_a", "video_b"]:
            raise AssertionError(f"AdaptiveTileVideoCompare 输出槽不符：{video_cls.get('output_name')}")
        if video_cls.get("output_node") is not True:
            raise AssertionError("AdaptiveTileVideoCompare 应保持 OUTPUT_NODE = True")
        video_optional = video_cls["input"].get("optional", {})
        if set(video_optional) != {"video_a", "video_b", "preview_start"}:
            raise AssertionError(f"AdaptiveTileVideoCompare 可选输入不符：{sorted(video_optional)}")
        if video_optional["video_a"][0] != "VIDEO" or video_optional["video_b"][0] != "VIDEO":
            raise AssertionError(f"AdaptiveTileVideoCompare 两侧输入应只接受 VIDEO：{video_optional}")
        start_entry = video_optional["preview_start"]
        start_config = start_entry[1] if isinstance(start_entry, list) and len(start_entry) > 1 else {}
        if (
            start_entry[0] != "INT"
            or start_config.get("default") != 1
            or start_config.get("min") != 1
            or start_config.get("step") != 1
        ):
            raise AssertionError(f"AdaptiveTileVideoCompare preview_start 配置不符：{start_entry}")
        if "fps" in video_optional:
            raise AssertionError("AdaptiveTileVideoCompare 不应提供 fps 控件")
        if video_cls["input"].get("hidden", {}).get("unique_id") != "UNIQUE_ID":
            raise AssertionError("AdaptiveTileVideoCompare 缺少 hidden.unique_id")
        for removed_name in ("AdaptiveTileMergeList", "AdaptiveTileColorMatchList"):
            try:
                removed = _get_json(f"{base_url}/object_info/{removed_name}")
            except urllib.error.HTTPError as error:
                if error.code != 404:
                    raise
                removed = {}
            if isinstance(removed, dict) and removed_name in removed:
                raise AssertionError(f"{removed_name} 仍被注册")
        return "输入/输出/弃用槽位/resample_method/统一 Merge/统一 ColorMatch/Compare 列表声明/VIDEO Compare 接口"

    check("节点接口（/object_info，8 节点）", check_interface)

    def check_registration():
        missing = []
        for name in NODE_NAMES:
            try:
                info = _get_json(f"{base_url}/object_info/{name}")
            except Exception:  # noqa: BLE001
                missing.append(name)
                continue
            if name not in info:
                missing.append(name)
        if missing:
            raise AssertionError(f"未注册节点：{missing}")
        return f"{len(NODE_NAMES)} 个节点"

    check("节点注册（/object_info）", check_registration)

    stamp = time.strftime("%Y%m%d_%H%M%S") + f"_{os.getpid()}"
    temp_path = os.path.join(tempfile.gettempdir(), f"adaptive_smoke_{stamp}.png")
    state = {}

    def upload():
        _make_test_image(temp_path)
        state["name"] = _upload_file(base_url, temp_path)
        video_path = os.path.join(tempfile.gettempdir(), f"adaptive_smoke_{stamp}.mp4")
        broken_path = os.path.join(tempfile.gettempdir(), f"adaptive_smoke_{stamp}_broken.mp4")
        _make_test_video(video_path)
        with open(broken_path, "wb") as handle:
            handle.write(b"not a real video file, only for preview failure isolation\n")
        state["video_path"] = video_path
        state["broken_path"] = broken_path
        state["video_name"] = _upload_file(base_url, video_path)
        state["broken_name"] = _upload_file(base_url, broken_path)
        return f"{state['name']} / {state['video_name']} / {state['broken_name']}"

    check("上传合成测试图与测试视频", upload)
    if failures:
        print("上传失败，后续链路测试跳过。")
        return 1

    def run_reference_pair():
        image, name_batch, name_list = _run_pair(
            base_url, state["name"], stamp, SCALED_PARAMS, "auto", use_reference=True
        )
        state["reference_image"] = image
        return f"batch={name_batch} list={name_list}"

    check("Batch / List 链路（auto + 参考图）逐像素一致", run_reference_pair)

    def run_compare_passthrough():
        """Compare 接在 ColorMatch 与 Merge 之间：Batch / List 透传且结果一致。"""
        outputs = {}
        for list_mode, label in ((False, "batch"), (True, "list")):
            prefix = f"adaptive_smoke_{stamp}_cmp_{label}"
            prompt = _build_compare_chain(state["name"], list_mode, SCALED_PARAMS, prefix)
            result = _submit_and_wait(base_url, prompt)
            image, filename = _node_output_image(base_url, result, 6)
            payload = _compare_payload(result, 4)
            outputs[label] = (image, filename, payload)

        baseline = state.get("reference_image")
        if baseline is None:
            raise AssertionError("缺少未经过 Compare 的基线结果")
        details = []
        tile_totals = {}
        for label in ("batch", "list"):
            image, filename, payload = outputs[label]
            a_side, b_side = payload["a"], payload["b"]
            if payload.get("version") != 3:
                raise AssertionError(f"{label} 链路 Compare payload 版本不是 v3：{payload.get('version')}")
            run_id = payload.get("run_id")
            if not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{12}", run_id):
                raise AssertionError(f"{label} 链路 Compare 信封 run_id 非法：{payload.get('run_id')}")
            total_a = int(a_side.get("total", 0))
            if total_a < 2:
                raise AssertionError(f"{label} 链路 Compare 的 A 侧帧数应等于块数（>=2）：{total_a}")
            limit = min(300, int(30 * 16))
            expected_frames = min(total_a, limit)
            if a_side.get("kind") != "image" or a_side.get("format") != "png_sequence":
                raise AssertionError(f"{label} 链路 Compare A 侧多帧应为 PNG 帧序列：{a_side}")
            if a_side.get("fps") != 16:
                raise AssertionError(f"{label} 链路 Compare A 侧 fps 应透传 16：{a_side.get('fps')}")
            if int(a_side.get("frame_count", -1)) != expected_frames:
                raise AssertionError(
                    f"{label} 链路 Compare A 侧 frame_count 不符：{a_side} 期望 {expected_frames}"
                )
            if bool(a_side.get("truncated")) != (total_a > expected_frames):
                raise AssertionError(f"{label} 链路 Compare A 侧 truncated 标记不符：{a_side}")
            images_a = a_side.get("images") or []
            expected_names = [
                f"adaptive_compare_{run_id}_a_{index:04d}.png"
                for index in range(1, expected_frames + 1)
            ]
            if [ref.get("filename") for ref in images_a] != expected_names:
                raise AssertionError(
                    f"{label} 链路 Compare A 侧帧文件名不符：{a_side.get('images')} "
                    f"期望 {expected_names[:3]}…（共 {expected_frames} 帧）"
                )
            if a_side.get("filename") != expected_names[0]:
                raise AssertionError(f"{label} 链路 Compare A 侧 filename 应为首帧：{a_side}")
            if (a_side.get("subfolder"), a_side.get("type")) != ("", "temp"):
                raise AssertionError(f"{label} 链路 Compare A 侧 subfolder/type 不符：{a_side}")
            if a_side.get("fallback") is not None:
                raise AssertionError(f"{label} 链路 Compare A 侧不应带 fallback：{a_side}")
            for stale_key in ("downscaled", "source_width", "source_height"):
                if stale_key in a_side:
                    raise AssertionError(f"{label} 链路 Compare A 侧残留旧字段 {stale_key}：{a_side}")
            if int(a_side.get("width", 0)) <= 0 or int(a_side.get("height", 0)) <= 0:
                raise AssertionError(f"{label} 链路 Compare A 侧尺寸缺失：{a_side}")
            if abs(float(a_side.get("duration", 0)) - expected_frames / 16.0) > 1e-4:
                raise AssertionError(f"{label} 链路 Compare A 侧 duration 不符：{a_side}")
            for ref in (images_a[0], images_a[-1]):
                with Image.open(io.BytesIO(_view_ref_bytes(base_url, ref))) as frame_img:
                    if frame_img.format != "PNG":
                        raise AssertionError(
                            f"{label} 链路 Compare A 侧帧不是 PNG：{ref} ({frame_img.format})"
                        )
                    if frame_img.size != (int(ref["width"]), int(ref["height"])):
                        raise AssertionError(
                            f"{label} 链路 Compare A 侧帧尺寸与 payload 不符：{ref} / {frame_img.size}"
                        )
            if b_side.get("kind") != "image" or b_side.get("format") != "png_sequence":
                raise AssertionError(f"{label} 链路 Compare 的 B 侧应为 PNG 帧序列 image：{b_side}")
            if int(b_side.get("total", 0)) != 1 or int(b_side.get("frame_count", 0)) != 1:
                raise AssertionError(f"{label} 链路 Compare B 侧应为单帧序列：{b_side}")
            images_b = b_side.get("images") or []
            expected_b = f"adaptive_compare_{run_id}_b_0001.png"
            if len(images_b) != 1 or images_b[0].get("filename") != expected_b:
                raise AssertionError(
                    f"{label} 链路 Compare B 侧帧文件名不符：{b_side.get('images')} 期望 {expected_b}"
                )
            if b_side.get("filename") != expected_b:
                raise AssertionError(f"{label} 链路 Compare B 侧 filename 应为该帧：{b_side}")
            if (int(b_side.get("width", 0)), int(b_side.get("height", 0))) != (640, 480):
                raise AssertionError(f"{label} 链路 Compare B 侧尺寸不符：{b_side}")
            with Image.open(io.BytesIO(_view_ref_bytes(base_url, images_b[0]))) as b_img:
                if b_img.format != "PNG" or b_img.size != (640, 480):
                    raise AssertionError(
                        f"{label} 链路 Compare B 侧帧不是 640x480 PNG：{b_img.format} / {b_img.size}"
                    )
            tile_totals[label] = total_a
            if image.shape != baseline.shape:
                raise AssertionError(
                    f"经过 Compare 的 {label} 链路尺寸 {image.shape} 与基线 {baseline.shape} 不一致"
                )
            max_diff = int(np.abs(image - baseline).max())
            if max_diff != 0:
                raise AssertionError(f"经过 Compare 的 {label} 链路与基线像素最大差异 {max_diff}")
            details.append(f"{label}={filename}")
        if tile_totals["batch"] != tile_totals["list"]:
            raise AssertionError(
                f"Compare 两侧 A 帧数 Batch/List 不一致：{tile_totals}"
            )
        return f"{' '.join(details)} tiles={tile_totals['batch']} png_sequence"

    check("Compare 接入 Batch / List 链路后透传并继续接 Merge（与基线一致）", run_compare_passthrough)

    def run_overlap_pair():
        image, name_batch, name_list = _run_pair(
            base_url, state["name"], stamp + "_ov", SCALED_PARAMS, "overlap", use_reference=False
        )
        state["overlap_image"] = image
        return f"batch={name_batch} list={name_list}"

    check("Batch / List 链路（overlap 无参考图）逐像素一致", run_overlap_pair)

    def run_upscale_pair():
        outputs = {}
        for list_mode, label in ((False, "batch"), (True, "list")):
            prefix = f"adaptive_smoke_{stamp}_up_{label}"
            prompt = _build_upscale_chain(state["name"], list_mode, SCALED_PARAMS, prefix)
            result = _submit_and_wait(base_url, prompt)
            outputs[label] = _node_output_image(base_url, result, 6)
        image_batch, name_batch = outputs["batch"]
        image_list, name_list = outputs["list"]
        expected = (960, 1280, 3)
        if image_batch.shape != expected or image_list.shape != expected:
            raise AssertionError(
                f"2x 输出尺寸错误：batch {image_batch.shape} list {image_list.shape}，应为 {expected}"
            )
        max_diff = int(np.abs(image_batch - image_list).max())
        if max_diff != 0:
            raise AssertionError(f"batch 与 list 像素最大差异 {max_diff}")
        return f"1280x960 batch={name_batch} list={name_list}"

    check("Split → 2x 放大 → ColorMatch(auto) → Merge(auto) 保留分辨率且一致", run_upscale_pair)

    def run_legacy_extra_inputs():
        """1.x API prompt 里的多余输入（align 等）应被 ComfyUI 忽略，链路照常执行。"""
        prompt = {
            "1": {"class_type": "LoadImage", "inputs": {"image": state["name"]}},
            "2": {"class_type": "AdaptiveTileSplit", "inputs": {
                "image": ["1", 0], **EXACT_PARAMS,
                "align": 16, "min_tile_size": 64, "target_tile": 0,
                "target_megapixels": 0.0, "upscale_method": "lanczos",
            }},
            "3": {"class_type": "AdaptiveTileMerge", "inputs": {
                "tiles": ["2", 0], "tile_info": ["2", 1],
                "blend_mode": "sine", "feather_strength": 1.0,
                "output_scale": "split", "resample_method": "lanczos",
            }},
            "4": {"class_type": "SaveImage", "inputs": {
                "images": ["3", 0],
                "filename_prefix": f"adaptive_smoke_{stamp}_legacy",
            }},
        }
        result = _submit_and_wait(base_url, prompt)
        image, filename = _node_output_image(base_url, result, 4)
        original = np.asarray(Image.open(temp_path).convert("RGB"), dtype=np.int16)
        if image.shape != original.shape:
            raise AssertionError(f"尺寸不一致：{image.shape} vs {original.shape}")
        max_diff = int(np.abs(image - original).max())
        if max_diff > 1:
            raise AssertionError(f"旧 prompt 输入兼容往返最大误差 {max_diff}（应 <= 1）")
        return f"{filename} max_diff={max_diff}"

    check("旧 1.x 多余输入参数被忽略（链路仍可执行）", run_legacy_extra_inputs)

    def run_legacy_scaled_image_link():
        """旧工作流接在 Split 槽位 3（scaled_image）的连线应被校验拒绝。"""
        prompt = {
            "1": {"class_type": "LoadImage", "inputs": {"image": state["name"]}},
            "2": {"class_type": "AdaptiveTileSplit", "inputs": {
                "image": ["1", 0], **SCALED_PARAMS,
            }},
            "3": {"class_type": "AdaptiveTileColorMatch", "inputs": {
                "tiles": ["2", 0], "tile_info": ["2", 1], "method": "reference",
                "strength": 1.0, "reference": ["2", 3],
                "output_scale": "split", "resample_method": "lanczos",
            }},
            "4": {"class_type": "AdaptiveTileMerge", "inputs": {
                "tiles": ["3", 0], "tile_info": ["2", 1],
                "blend_mode": "sine", "feather_strength": 1.0,
                "output_scale": "split", "resample_method": "lanczos",
            }},
            "5": {"class_type": "SaveImage", "inputs": {
                "images": ["4", 0],
                "filename_prefix": f"adaptive_smoke_{stamp}_legacy_slot",
            }},
        }
        status, body = _submit_expect_validation_error(base_url, prompt)
        if status == 200 and '"prompt_id"' in body:
            raise AssertionError("旧 scaled_image（槽位 3）连线竟然被接受执行")
        if "3" not in body and "index" not in body.lower() and "tuple" not in body.lower():
            raise AssertionError(f"校验拒绝信息未指出槽位问题：{body[:400]}")
        return f"HTTP {status} 已拒绝（槽位 3 不存在）"

    check("旧 scaled_image 槽位 3 连线被校验拒绝", run_legacy_scaled_image_link)

    def run_exact_roundtrip():
        prompt = {
            "1": {"class_type": "LoadImage", "inputs": {"image": state["name"]}},
            "2": {"class_type": "AdaptiveTileSplit", "inputs": {"image": ["1", 0], **EXACT_PARAMS}},
            "3": {"class_type": "AdaptiveTileMerge", "inputs": {
                "tiles": ["2", 0], "tile_info": ["2", 1],
                "blend_mode": "sine", "feather_strength": 1.0,
                "output_scale": "split", "resample_method": "lanczos",
            }},
            "4": {"class_type": "SaveImage", "inputs": {
                "images": ["3", 0], "filename_prefix": f"adaptive_smoke_{stamp}_exact",
            }},
        }
        result = _submit_and_wait(base_url, prompt)
        merged, filename = _node_output_image(base_url, result, 4)
        original = np.asarray(Image.open(temp_path).convert("RGB"), dtype=np.int16)
        if merged.shape != original.shape:
            raise AssertionError(f"尺寸不一致：{merged.shape} vs {original.shape}")
        max_diff = int(np.abs(merged - original).max())
        if max_diff > 1:
            raise AssertionError(f"无缩放往返最大误差 {max_diff}（应 <= 1）")
        return f"{filename} max_diff={max_diff}"

    check("无缩放 Split → Merge 往返还原", run_exact_roundtrip)

    def run_video_compare():
        prompt = {
            "1": {"class_type": "LoadVideo", "inputs": {"file": state["video_name"]}},
            "2": {"class_type": "AdaptiveTileVideoCompare", "inputs": {
                "video_a": ["1", 0],
                "video_b": ["1", 0],
                "preview_start": 2,
            }},
            "4": {"class_type": "SaveVideo", "inputs": {
                "video": ["2", 0],
                "filename_prefix": f"adaptive_smoke_{stamp}_video",
                "format": "auto",
                "codec": "auto",
            }},
        }
        result = _submit_and_wait(base_url, prompt)
        outputs = result.get("outputs", {}).get("2", {})
        payloads = outputs.get("adaptive_video_compare")
        if not isinstance(payloads, list) or not payloads:
            raise AssertionError(f"节点 2 无 adaptive_video_compare payload：{list(outputs)}")
        payload = payloads[0]
        if payload.get("version") != 3:
            raise AssertionError(f"VIDEO payload version 应为 3：{payload.get('version')}")
        if "run_id" in payload:
            raise AssertionError(f"VIDEO 信封仅同步 version=3，不应带 run_id：{payload.get('run_id')}")
        for side in ("a", "b"):
            side_data = payload[side]
            if side_data.get("kind") != "video":
                raise AssertionError(f"{side.upper()} 侧应为 video payload：{side_data}")
            if side_data.get("source_fps") != {"numerator": 12, "denominator": 1}:
                raise AssertionError(f"{side.upper()} 侧 source_fps 不符：{side_data.get('source_fps')}")
            if abs(float(side_data.get("fps")) - 12.0) > 1e-9:
                raise AssertionError(f"{side.upper()} 侧兼容浮点 fps 不符：{side_data.get('fps')}")
            if (
                side_data.get("start") != 1
                or side_data.get("frame_count") != 3
                or side_data.get("total") != 4
                or side_data.get("expected_frame_count") != 3
                or side_data.get("truncated") is not True
            ):
                raise AssertionError(f"{side.upper()} 侧预览窗口字段不符：{side_data}")
            frames = _video_frame_count(base_url, side_data)
            if frames != 3:
                raise AssertionError(f"{side.upper()} 侧预览 MP4 应解码 3 帧：{frames}")
        # 验证 /view 对 VIDEO 预览 MP4 提供 Range/206 且 moov 位于文件前部（可拖动时间轴）。
        video_side = payload["a"]
        view_url = f"{base_url}/view?" + urllib.parse.urlencode({
            "filename": video_side["filename"],
            "subfolder": video_side.get("subfolder", ""),
            "type": video_side.get("type", "temp"),
        })
        request = urllib.request.Request(view_url, headers={"Range": "bytes=0-1023"})
        with urllib.request.urlopen(request, timeout=30) as response:
            status = response.status
            accept_ranges = response.headers.get("Accept-Ranges")
            content_range = response.headers.get("Content-Range") or ""
            partial = response.read()
        if status != 206 or "bytes" not in content_range:
            raise AssertionError(f"/view 未返回 206 Range 响应：status={status} range={content_range}")
        if accept_ranges != "bytes":
            raise AssertionError(f"/view 未声明 Accept-Ranges: bytes：{accept_ranges}")
        with urllib.request.urlopen(view_url, timeout=30) as response:
            full = response.read()
        # 解析顶层 MP4 box header（避免 payload 中出现 "moov"/"mdat" 字节造成误判）。
        def _top_level_boxes(data):
            pos = 0
            total = len(data)
            while pos + 8 <= total:
                box_size = int.from_bytes(data[pos:pos + 4], "big")
                box_type = data[pos + 4:pos + 8]
                header = 8
                if box_size == 1:
                    if pos + 16 > total:
                        break
                    box_size = int.from_bytes(data[pos + 8:pos + 16], "big")
                    header = 16
                elif box_size == 0:
                    box_size = total - pos
                if box_size < header or pos + box_size > total:
                    break
                yield box_type, pos
                pos += box_size

        boxes = list(_top_level_boxes(full))
        moov_at = next((pos for kind, pos in boxes if kind == b"moov"), None)
        mdat_at = next((pos for kind, pos in boxes if kind == b"mdat"), None)
        if moov_at is None or mdat_at is None or moov_at > mdat_at:
            raise AssertionError("VIDEO 预览 MP4 的 moov 不在 mdat 之前（faststart 未生效）")
        if not partial:
            raise AssertionError("/view Range 请求返回空数据")
        saved = result.get("outputs", {}).get("4", {}).get("images", [])
        if not saved:
            raise AssertionError(f"SaveVideo 无输出：{result.get('outputs', {}).get('4')}")
        passthrough_frames = _video_frame_count(base_url, saved[0])
        if passthrough_frames != 4:
            raise AssertionError(f"透传 VIDEO 应保留 4 帧：{passthrough_frames}")
        return (
            "A/B 预览 3 帧（start=1、源帧率 12fps），"
            f"透传 SaveVideo {passthrough_frames} 帧，range=206 moov=front"
        )

    check("AdaptiveTileVideoCompare 预览与 VIDEO 透传", run_video_compare)

    def run_video_error_isolation():
        prompt = {
            "1": {"class_type": "LoadVideo", "inputs": {"file": state["broken_name"]}},
            "2": {"class_type": "LoadVideo", "inputs": {"file": state["video_name"]}},
            "3": {"class_type": "AdaptiveTileVideoCompare", "inputs": {
                "video_a": ["1", 0],
                "video_b": ["2", 0],
                "preview_start": 1,
            }},
            "5": {"class_type": "SaveVideo", "inputs": {
                "video": ["3", 1],
                "filename_prefix": f"adaptive_smoke_{stamp}_video_isolation",
                "format": "auto",
                "codec": "auto",
            }},
        }
        result = _submit_and_wait(base_url, prompt)
        payloads = result.get("outputs", {}).get("3", {}).get("adaptive_video_compare")
        if not isinstance(payloads, list) or not payloads:
            raise AssertionError("隔离场景无 adaptive_video_compare payload")
        payload = payloads[0]
        side_a, side_b = payload["a"], payload["b"]
        expected_codes = {
            "metadata_failed", "decode_failed", "invalid_video",
            "preview_resource_limit", "streaming_unavailable",
        }
        if side_a.get("kind") != "error" or side_a.get("code") not in expected_codes:
            raise AssertionError(f"损坏 A 侧应为 error payload：{side_a}")
        if side_b.get("kind") != "video" or side_b.get("frame_count") != 4:
            raise AssertionError(f"正常 B 侧应为 4 帧 video payload：{side_b}")
        saved = result.get("outputs", {}).get("5", {}).get("images", [])
        if not saved:
            raise AssertionError("隔离场景 B 透传 SaveVideo 无输出")
        frames = _video_frame_count(base_url, saved[0])
        if frames != 4:
            raise AssertionError(f"隔离场景 B 透传应保留 4 帧：{frames}")
        return f"A=error({side_a.get('code')})，B=video 4 帧且透传 {frames} 帧"

    check("VIDEO Compare 单侧预览失败隔离", run_video_error_isolation)

    for cleanup_path in (
        temp_path,
        state.get("video_path"),
        state.get("broken_path"),
    ):
        if not cleanup_path:
            continue
        try:
            os.remove(cleanup_path)
        except OSError:
            pass

    if failures:
        print(f"\n{len(failures)} 项失败。")
        return 1
    print("\n全部通过。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
