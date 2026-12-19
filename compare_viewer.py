"""图像对比查看节点（自适应分块插件附带工具节点）。

节点本身是 OUTPUT_NODE，同时把 image_a / image_b 原样透传到输出槽：
  - 作为输出节点：把两侧图像写入 ComfyUI temp 目录，前端在节点内展示
    滑动 / 左右 / 上下三种对比视图，并支持按当前帧下载 PNG。
  - 作为上游节点：输出就是原始输入张量（不做任何缩放、裁剪或复制），
    可以继续接到 Save Image、ImageBlend 等下游节点。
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


def _save_side(image, side):
    """把一侧 IMAGE 的前 MAX_BATCH_PREVIEWS 帧保存到 temp，并返回元数据。"""
    if image is None:
        return _empty_side()

    shape = getattr(image, "shape", None)
    if shape is None:
        image = np.asarray(image)
        shape = image.shape

    if len(shape) == 3:
        total = 1
        get_frame = lambda _index: image
    elif len(shape) == 4:
        total = int(shape[0])
        get_frame = lambda index: image[index]
    else:
        raise ValueError("IMAGE 输入必须是 [B, H, W, C] 或 [H, W, C]。")

    if total <= 0:
        return _empty_side()

    temp_dir = folder_paths.get_temp_directory()
    os.makedirs(temp_dir, exist_ok=True)

    token = uuid.uuid4().hex[:12]
    shown = min(total, MAX_BATCH_PREVIEWS)
    images = []
    for index in range(shown):
        array = _frame_to_uint8(get_frame(index))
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
    """节点内图像对比查看器；输出原样透传两侧图像。"""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {},
            "optional": {
                "image_a": ("IMAGE", {
                    "tooltip": "左侧 / A 图，可选；在节点内显示为 image-a",
                }),
                "image_b": ("IMAGE", {
                    "tooltip": "右侧 / B 图，可选；在节点内显示为 image-b",
                }),
            },
        }

    RETURN_TYPES = ("IMAGE", "IMAGE")
    RETURN_NAMES = ("image_a", "image_b")
    FUNCTION = "compare"
    OUTPUT_NODE = True
    CATEGORY = "Adaptive Tile"
    DESCRIPTION = (
        "在节点内对比两张图像（滑动 / 左右 / 上下），可分别下载当前帧；"
        "输出槽原样透传 image_a 与 image_b。"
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
            "result": (image_a, image_b),
        }
