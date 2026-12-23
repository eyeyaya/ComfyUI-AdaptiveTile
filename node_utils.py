"""节点输入适配与单值参数校验辅助函数（与几何、算法无关）。

`INPUT_IS_LIST = True` 的节点会收到 ComfyUI 的原始输入集合：
  - 连线输入：上游输出槽的 list（Batch 链路为 `[batch_tensor]`，
    List 链路为 `[tile1, tile2, ...]`）；
  - 字面量 / widget 输入：被包成单元素 list，如 `["sine"]`、`[1.0]`。

`unwrap_single_input()` 只用于后者这类单值输入；`tiles` 允许保留多元素
list，绝不能走这个函数。
`validate_option()` / `validate_unit_interval()` 是 Merge 与 ColorMatch
共用的单值参数校验，保证两个节点的非法输入判定与报错一致。
"""

_MISSING = object()


def unwrap_single_input(value, name, default=_MISSING, hint=None):
    """严格解包 ComfyUI 的单值输入。

    - `[v]` -> `v`
    - `[]`  -> 提供 `default` 时返回默认值，否则抛 `ValueError`
    - `[v1, v2, ...]` -> 抛 `ValueError`（不静默取第一个）；
      传入 `hint` 时追加到报错信息末尾，用于给出该字段专属的处理建议
    - 非 list / tuple -> 原样返回（直接 Python 调用，或 Tensor / str / dict 等）
    """
    if isinstance(value, (list, tuple)):
        if len(value) == 1:
            return value[0]
        if len(value) == 0:
            if default is not _MISSING:
                return default
            raise ValueError(f"{name} 需要一个输入值，但收到空列表。")
        message = f"{name} 只接受单个输入值，但收到 {len(value)} 个元素。"
        if hint:
            message = f"{message} {hint}"
        raise ValueError(message)
    return value


def validate_option(value, allowed, name):
    """校验枚举型参数；非法时抛出带候选列表的 ValueError。"""
    if value not in allowed:
        raise ValueError(f"{name} 必须是 {allowed} 之一，收到 {value!r}。")
    return value


def validate_unit_interval(value, name):
    """校验 0–1 之间的数值参数（拒绝 bool / 非数 / NaN / inf / 越界），返回 float。"""
    if isinstance(value, bool):
        raise ValueError(f"{name} 必须是 0–1 之间的数字，收到 {value!r}。")
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise ValueError(
            f"{name} 必须是 0–1 之间的数字，收到 {value!r}。"
        ) from None
    if not (0.0 <= result <= 1.0):
        raise ValueError(f"{name} 必须在 0–1 之间，收到 {value!r}。")
    return result
