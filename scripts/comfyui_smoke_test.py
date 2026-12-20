"""连接正在运行的 ComfyUI 做真实链路冒烟测试（不参与 CI，不依赖 pytest）。

用法：
    python scripts/comfyui_smoke_test.py --url http://127.0.0.1:8188

脚本会自动生成一张合成测试图并通过 /upload/image 上传，然后验证：
  1. 插件 9 个节点都出现在 /object_info；
  2. Batch 链路（Split → ColorMatch(auto) → Merge）与 List 链路
     （SplitList → ColorMatchList → MergeList）都能执行成功，且结果逐像素一致；
  3. 无参考图的 overlap 模式在两条链路上同样一致；
  4. proc 尺寸等于真实块尺寸时，Split → Merge 通过真实 ComfyUI 的往返结果与输入一致。

会向 ComfyUI/output 写入几张 adaptive_smoke 前缀的 PNG（不自动删除）。
需要 Pillow 与 numpy（ComfyUI 环境自带）。
"""
import argparse
import io
import json
import os
import sys
import tempfile
import time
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
    "AdaptiveTileMergeList",
    "AdaptiveTileCompare",
    "AdaptiveTileColorMatch",
    "AdaptiveTileColorMatchList",
    "AdaptiveTileImageColorMatch",
]

SCALED_PARAMS = dict(
    base_tile=256, base_overlap=32, max_tiles=3,
    overlap_div_x=8, overlap_div_y=8, align=16, min_tile_size=64,
    target_megapixels=0.0, upscale_method="lanczos",
)
EXACT_PARAMS = dict(SCALED_PARAMS, align=1, min_tile_size=0)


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


def _upload_image(base_url, path):
    boundary = "----adaptive-smoke-" + uuid.uuid4().hex
    filename = os.path.basename(path)
    with open(path, "rb") as handle:
        content = handle.read()
    body = b"".join([
        f"--{boundary}\r\n".encode(),
        f'Content-Disposition: form-data; name="image"; filename="{filename}"\r\n'.encode(),
        b"Content-Type: image/png\r\n\r\n",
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
    match_type = "AdaptiveTileColorMatchList" if list_mode else "AdaptiveTileColorMatch"
    merge_type = "AdaptiveTileMergeList" if list_mode else "AdaptiveTileMerge"
    match_inputs = {
        "tiles": ["2", 0],
        "tile_info": ["2", 1],
        "method": method,
        "strength": 1.0,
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
        state["name"] = _upload_image(base_url, temp_path)
        return state["name"]

    check("上传合成测试图", upload)
    if failures:
        print("上传失败，后续链路测试跳过。")
        return 1

    def run_reference_pair():
        _, name_batch, name_list = _run_pair(
            base_url, state["name"], stamp, SCALED_PARAMS, "auto", use_reference=True
        )
        return f"batch={name_batch} list={name_list}"

    check("Batch / List 链路（auto + 参考图）逐像素一致", run_reference_pair)

    def run_overlap_pair():
        image, name_batch, name_list = _run_pair(
            base_url, state["name"], stamp + "_ov", SCALED_PARAMS, "overlap", use_reference=False
        )
        state["overlap_image"] = image
        return f"batch={name_batch} list={name_list}"

    check("Batch / List 链路（overlap 无参考图）逐像素一致", run_overlap_pair)

    def run_exact_roundtrip():
        prompt = {
            "1": {"class_type": "LoadImage", "inputs": {"image": state["name"]}},
            "2": {"class_type": "AdaptiveTileSplit", "inputs": {"image": ["1", 0], **EXACT_PARAMS}},
            "3": {"class_type": "AdaptiveTileMerge", "inputs": {
                "tiles": ["2", 0], "tile_info": ["2", 1],
                "blend_mode": "sine", "feather_strength": 1.0,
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

    try:
        os.remove(temp_path)
    except OSError:
        pass

    if failures:
        print(f"\n{len(failures)} 项失败。")
        return 1
    print("\n全部通过。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
