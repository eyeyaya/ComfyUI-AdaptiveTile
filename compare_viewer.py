"""图像对比查看节点（自适应分块插件附带工具节点）。

节点本身是 OUTPUT_NODE，同时把 image_a / image_b 原样透传到输出槽：
  - 输入同时兼容单图 / 多帧 batch 与 List 链路（逐块列表）：List 项会按帧
    展平用于节点内预览，两侧各自独立切换当前帧，最多预览前 MAX_BATCH_PREVIEWS 帧；
  - 输出槽保持输入容器形态（Batch 为单元素 list、List 原样），不缩放、不裁剪、
    不复制；未连接一侧按列表输出约定返回 [None]；
  - 作为上游节点：输出就是原始输入张量 / 列表，可以继续接到 Merge、Save Image、
    ImageBlend 等下游节点。
"""

import os
import uuid

import numpy as np
from PIL import Image

import folder_paths

UI_KEY = "adaptive_compare"
MAX_BATCH_PREVIEWS = 10
TEMP_PREFIX = "adaptive_compare"


def _empty_side():
    return {"images": [], "total": 0, "shown": 0}


def _normalize_image_input(raw_input):
    """把输入规范化为图像张量/数组列表（仅用于预览帧提取）。

    兼容：
      - None -> []
      - ComfyUI INPUT_IS_LIST 传来的单元素 list（batch 上游）或扁平 list（List 上游）
      - 防御性嵌套 list，以及 list 中的 None
      - 直接 Python 调用传入的裸张量 / ndarray
    """
    if raw_input is None:
        return []
    if isinstance(raw_input, (list, tuple)):
        flattened = []
        for item in raw_input:
            flattened.extend(_normalize_image_input(item))
        return flattened
    return [raw_input]


def _passthrough_output(value):
    """按 OUTPUT_IS_LIST 语义返回透传输出容器。

    - 未连接（None）-> ``[None]``：列表输出合并时对 None 执行 extend 会报错；
    - list / tuple -> 浅拷贝为 list，元素张量保持同一对象，不做拼接或复制；
    - 直接 Python 调用传入的裸张量 -> ``[value]``。
    """
    if value is None:
        return [None]
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _frame_to_uint8(frame):
    """把单帧 IMAGE 张量转换成可保存为 PNG 的 uint8 数组。"""
    if hasattr(frame, "detach"):
        frame = frame.detach().cpu().float().numpy()
    array = np.asarray(frame)
    if array.ndim == 2:
        array = array[..., None]
    if array.ndim != 3:
        raise ValueError("IMAGE 的每一帧必须是 [H, W, C] 三维数组。")

    array = np.nan_to_num(
        array.astype(np.float32, copy=False),
        nan=0.0,
        posinf=1.0,
        neginf=0.0,
    )
    array = np.clip(array * 255.0, 0, 255).astype(np.uint8)

    channels = array.shape[-1]
    if channels == 1:
        return array[..., 0]
    if channels == 2:
        return array[..., 0]
    if channels >= 4:
        return array[..., :4]
    return array[..., :3]


def _iter_preview_frames(tensors, max_frames):
    """统计总帧数，并只对前 max_frames 帧做 uint8 转码。

    每个元素可以是 3D 单帧 ``[H, W, C]`` 或 4D 批次 ``[B, H, W, C]``；
    列表项允许尺寸不同、也可以自带多帧。遍历所有元素只为读取 shape 统计总数，
    不对未预览帧做切片拷贝或像素转换。
    """
    total = 0
    previews = []
    for image in tensors:
        shape = getattr(image, "shape", None)
        if shape is None:
            image = np.asarray(image)
            shape = image.shape
        ndim = len(shape)
        if ndim == 3:
            count = 1
            get_frame = lambda _index, frame=image: frame
        elif ndim == 4:
            count = int(shape[0])
            get_frame = lambda index, batch=image: batch[index]
        else:
            raise ValueError("IMAGE 输入必须是 [B, H, W, C] 或 [H, W, C]。")
        if count <= 0:
            continue
        total += count
        remaining = max_frames - len(previews)
        if remaining > 0:
            for index in range(min(count, remaining)):
                previews.append(_frame_to_uint8(get_frame(index)))
    return total, previews


def _save_side(image, side):
    """把一侧输入的预览帧保存到 temp，并返回元数据。"""
    tensors = _normalize_image_input(image)
    if not tensors:
        return _empty_side()

    total, previews = _iter_preview_frames(tensors, MAX_BATCH_PREVIEWS)
    if total <= 0:
        return _empty_side()

    temp_dir = folder_paths.get_temp_directory()
    os.makedirs(temp_dir, exist_ok=True)

    token = uuid.uuid4().hex[:12]
    shown = len(previews)
    images = []
    for index, array in enumerate(previews):
        if total > 1:
            filename = f"{TEMP_PREFIX}_{side}_{index + 1:02d}_{token}.png"
        else:
            filename = f"{TEMP_PREFIX}_{side}_{token}.png"
        Image.fromarray(array).save(
            os.path.join(temp_dir, filename),
            format="PNG",
            compress_level=4,
        )
        images.append({
            "filename": filename,
            "subfolder": "",
            "type": "temp",
            "width": int(array.shape[1]),
            "height": int(array.shape[0]),
            "index": index,
        })

    return {"images": images, "total": total, "shown": shown}


class AdaptiveTileCompare:
    """节点内图像对比查看器；输出原样透传两侧图像（支持 batch 与列表）。"""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {},
            "optional": {
                "image_a": ("IMAGE", {
                    "tooltip": "左侧 / A 图，可选；支持单图、批次或逐块列表，在节点内显示为 image-a",
                }),
                "image_b": ("IMAGE", {
                    "tooltip": "右侧 / B 图，可选；支持单图、批次或逐块列表，在节点内显示为 image-b",
                }),
            },
        }

    RETURN_TYPES = ("IMAGE", "IMAGE")
    RETURN_NAMES = ("image_a", "image_b")
    FUNCTION = "compare"
    OUTPUT_NODE = True
    INPUT_IS_LIST = True
    OUTPUT_IS_LIST = (True, True)
    CATEGORY = "Adaptive Tile"
    DESCRIPTION = (
        "在节点内对比两张图像（滑动 / 左右 / 上下），支持单图、批次与逐块列表，"
        "可分别下载当前帧；输出槽原样透传 image_a 与 image_b。"
    )
    SEARCH_ALIASES = [
        "compare", "image compare", "comparer", "before after", "diff",
        "对比", "图像对比", "对比查看",
    ]

    def compare(self, image_a=None, image_b=None):
        payload = {
            "version": 1,
            "a": _save_side(image_a, "a"),
            "b": _save_side(image_b, "b"),
        }
        return {
            "ui": {UI_KEY: [payload]},
            "result": (_passthrough_output(image_a), _passthrough_output(image_b)),
        }
