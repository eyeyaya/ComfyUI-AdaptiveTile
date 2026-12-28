"""图像对比查看节点（自适应分块插件附带工具节点）。

节点本身是 OUTPUT_NODE，同时把 image_a / image_b 原样透传到输出槽：
  - 输入同时兼容单图 / 多帧 batch 与 List 链路（逐块列表）：List 项会按帧
    展平用于预览；单帧生成 PNG，2 帧及以上按 fps 编码为 MP4 序列预览
    （编码不可用时降级为预览窗口首帧 PNG）；``preview_start``（1 起）只改变
    预览窗口起点，不改变透传输出；超大画布（长边超过
    ``media_preview.MAX_PREVIEW_EDGE``）仅在预览视频中按长边等比缩小；
  - 输出槽保持输入容器形态（Batch 为单元素 list、List 原样），不缩放、不裁剪、
    不复制；未连接一侧按列表输出约定返回 [None]；
  - 作为上游节点：输出就是原始输入张量 / 列表，可以继续接到 Merge、Save Image、
    ImageBlend 等下游节点；
  - 预览 payload 只在当前会话有效（v2），不写入节点 properties。
"""

import folder_paths

try:
    from . import media_preview
    from .node_utils import unwrap_single_input as _unwrap_single_input
except ImportError:  # 兼容测试中以顶层模块方式加载本文件
    import media_preview
    from node_utils import unwrap_single_input as _unwrap_single_input

UI_KEY = "adaptive_compare"
TEMP_PREFIX = media_preview.TEMP_PREFIX
MAX_PREVIEW_FRAMES = media_preview.MAX_PREVIEW_FRAMES
MAX_PREVIEW_SECONDS = media_preview.MAX_PREVIEW_SECONDS
DEFAULT_FPS = media_preview.DEFAULT_FPS
DEFAULT_PREVIEW_START = media_preview.MIN_PREVIEW_START

_frame_to_uint8 = media_preview.frame_to_uint8


def _normalize_image_input(raw_input):
    """把输入规范化为帧容器列表（仅用于预览帧提取，不含 None）。

    兼容：
      - None -> []
      - ComfyUI INPUT_IS_LIST 传来的单元素 list（batch 上游）或扁平 list（List 上游）
      - 防御性嵌套 list，以及 list 中的 None
      - 直接 Python 调用传入的裸张量 / ndarray

    每个元素保持为 3D 单帧 ``[H, W, C]`` 或 4D 批次 ``[B, H, W, C]``，
    具体解析交给 ``media_preview``。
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


def _build_side(raw_input, side, fps, temp_dir, start=0, progress=None):
    """规范化输入并生成一侧媒体 payload（空输入返回空侧）。"""
    frames = _normalize_image_input(raw_input)
    if not frames:
        return {"kind": "empty"}
    return media_preview.build_side_media(
        frames,
        side,
        fps,
        temp_dir=temp_dir,
        crf=media_preview.DEFAULT_CRF,
        start=start,
        progress=progress,
    )


PROGRESS_UPDATE_INTERVAL_SECONDS = 0.1


def _side_display_label(side):
    """进度文本里的侧别简称（与界面的 A / B 角标一致）。"""
    return "A" if side == "a" else "B"


def _build_progress_reporter(unique_id):
    """创建编码进度上报回调：``report(side, done, total)`` -> None。

    通过 ComfyUI ``PromptServer.instance.send_progress_text`` 把「编码 A 侧：x/y 帧」
    显示在节点进度区域；运行环境没有 server / 进度文本接口时返回 None（静默跳过）。
    发送做 0.1s 节流，首帧与最后一帧总是发送。
    """
    node_id = _unwrap_single_input(unique_id, "unique_id", default=None)
    if node_id is None:
        return None
    try:
        from server import PromptServer
    except Exception:
        return None
    server = getattr(PromptServer, "instance", None)
    send = getattr(server, "send_progress_text", None)
    if not callable(send):
        return None

    last = {"at": 0.0}

    def report(side, done, total):
        import time

        try:
            done = int(done)
            total = int(total)
        except (TypeError, ValueError):
            return
        if total <= 0 or done <= 0:
            return
        now = time.monotonic()
        if 1 < done < total and now - last["at"] < PROGRESS_UPDATE_INTERVAL_SECONDS:
            return
        last["at"] = now
        text = f"编码 {_side_display_label(side)} 侧：{done}/{total} 帧"
        try:
            send(text, node_id)
        except Exception:
            # 进度文本仅用于界面提示，发送失败不影响预览生成。
            pass

    return report


class AdaptiveTileCompare:
    """节点内图像对比查看器；输出原样透传两侧图像（支持 batch 与列表）。"""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {},
            "optional": {
                "image_a": ("IMAGE", {
                    "tooltip": "左侧 / A 图，可选；支持单图、批次或逐块列表，节点内角标显示为 A",
                }),
                "image_b": ("IMAGE", {
                    "tooltip": "右侧 / B 图，可选；支持单图、批次或逐块列表，节点内角标显示为 B",
                }),
                "fps": ("INT", {
                    "default": DEFAULT_FPS,
                    "min": media_preview.MIN_FPS,
                    "max": media_preview.MAX_FPS,
                    "step": 1,
                    "tooltip": "多帧序列播放预览的帧率（仅影响预览，不改变透传输出）",
                }),
                "preview_start": ("INT", {
                    "default": DEFAULT_PREVIEW_START,
                    "min": media_preview.MIN_PREVIEW_START,
                    "max": media_preview.MAX_PREVIEW_START,
                    "step": 1,
                    "tooltip": (
                        "预览起始帧（从 1 开始，默认 1）；多帧序列从该帧起最多预览 "
                        "min(300, floor(30×fps)) 帧，超出末尾时停在最后一帧；"
                        "仅影响预览，不改变透传输出，修改后需重新运行工作流"
                    ),
                }),
            },
            # 仅用于读取节点 ID 以在界面进度区显示编码进度，不进入 API prompt。
            "hidden": {"unique_id": "UNIQUE_ID"},
        }

    RETURN_TYPES = ("IMAGE", "IMAGE")
    RETURN_NAMES = ("image_a", "image_b")
    FUNCTION = "compare"
    OUTPUT_NODE = True
    INPUT_IS_LIST = True
    OUTPUT_IS_LIST = (True, True)
    CATEGORY = "Adaptive Tile"
    DESCRIPTION = (
        "在节点内对比两张图像 / 帧序列（滑动 / 左右 / 上下），支持单图、批次与逐块列表，"
        "多帧序列按 fps 生成视频预览（preview_start 可指定预览起始帧），可下载当前帧；"
        "输出槽原样透传 A / B 两侧输入（API 名仍为 image_a 与 image_b）。"
    )
    SEARCH_ALIASES = [
        "compare", "image compare", "comparer", "before after", "diff",
        "video compare", "对比", "图像对比", "对比查看",
    ]

    def compare(self, image_a=None, image_b=None, fps=None, preview_start=None, unique_id=None):
        fps_value = media_preview.validate_fps(
            _unwrap_single_input(fps, "fps", default=DEFAULT_FPS)
        )
        start_value = media_preview.validate_preview_start(
            _unwrap_single_input(
                preview_start, "preview_start", default=DEFAULT_PREVIEW_START
            )
        )
        start_offset = start_value - 1
        temp_dir = folder_paths.get_temp_directory()
        reporter = _build_progress_reporter(unique_id)
        payload = {
            "version": media_preview.MEDIA_PAYLOAD_VERSION,
            "a": _build_side(
                image_a, "a", fps_value, temp_dir, start_offset,
                progress=(lambda done, total: reporter("a", done, total)) if reporter else None,
            ),
            "b": _build_side(
                image_b, "b", fps_value, temp_dir, start_offset,
                progress=(lambda done, total: reporter("b", done, total)) if reporter else None,
            ),
        }
        return {
            "ui": {UI_KEY: [payload]},
            "result": (_passthrough_output(image_a), _passthrough_output(image_b)),
        }
