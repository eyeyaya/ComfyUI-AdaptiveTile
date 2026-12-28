from .adaptive_tile import (
    AdaptiveTileParams,
    AdaptiveTileSplit,
    AdaptiveTileSplitList,
    AdaptiveTileMerge,
)
from .compare_viewer import AdaptiveTileCompare
from .video_compare_viewer import AdaptiveTileVideoCompare
from .tile_color_match import AdaptiveTileColorMatch
from .image_color_match import AdaptiveTileImageColorMatch

WEB_DIRECTORY = "./web"

NODE_CLASS_MAPPINGS = {
    "AdaptiveTileParams": AdaptiveTileParams,
    "AdaptiveTileSplit": AdaptiveTileSplit,
    "AdaptiveTileSplitList": AdaptiveTileSplitList,
    "AdaptiveTileMerge": AdaptiveTileMerge,
    "AdaptiveTileCompare": AdaptiveTileCompare,
    "AdaptiveTileVideoCompare": AdaptiveTileVideoCompare,
    "AdaptiveTileColorMatch": AdaptiveTileColorMatch,
    "AdaptiveTileImageColorMatch": AdaptiveTileImageColorMatch,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "AdaptiveTileParams": "自适应分块参数 (Auto Tile Params)",
    "AdaptiveTileSplit": "自适应分块切图 (Auto Tile Split)",
    "AdaptiveTileSplitList": "自适应分块切图-逐块省显存 (Auto Tile Split / List)",
    "AdaptiveTileMerge": "自适应分块拼图 (Auto Tile Merge)",
    "AdaptiveTileCompare": "图像对比查看 (Image Compare)",
    "AdaptiveTileVideoCompare": "视频对比查看 (Video Compare)",
    "AdaptiveTileColorMatch": "分块颜色匹配 (Auto Tile Color Match)",
    "AdaptiveTileImageColorMatch": "图像颜色匹配 (Image Color Match)",
}

__all__ = [
    "NODE_CLASS_MAPPINGS",
    "NODE_DISPLAY_NAME_MAPPINGS",
    "WEB_DIRECTORY",
]
