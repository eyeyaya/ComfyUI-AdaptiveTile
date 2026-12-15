from .adaptive_tile import (
    AdaptiveTileParams,
    AdaptiveTileSplit,
    AdaptiveTileSplitList,
    AdaptiveTileMerge,
    AdaptiveTileMergeList,
)

NODE_CLASS_MAPPINGS = {
    "AdaptiveTileParams": AdaptiveTileParams,
    "AdaptiveTileSplit": AdaptiveTileSplit,
    "AdaptiveTileSplitList": AdaptiveTileSplitList,
    "AdaptiveTileMerge": AdaptiveTileMerge,
    "AdaptiveTileMergeList": AdaptiveTileMergeList,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "AdaptiveTileParams": "自适应分块参数 (Auto Tile Params)",
    "AdaptiveTileSplit": "自适应分块切图 (Auto Tile Split)",
    "AdaptiveTileSplitList": "自适应分块切图-逐块省显存 (Auto Tile Split / List)",
    "AdaptiveTileMerge": "自适应分块拼图 (Auto Tile Merge)",
    "AdaptiveTileMergeList": "自适应分块拼图-逐块版 (Auto Tile Merge / List)",
}

__all__ = [
    "NODE_CLASS_MAPPINGS",
    "NODE_DISPLAY_NAME_MAPPINGS",
]
