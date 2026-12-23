"""node_utils.py 的单元测试（纯逻辑，不依赖 torch / ComfyUI）。

运行：python tests/test_node_utils.py
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from node_utils import (  # noqa: E402
    unwrap_single_input,
    validate_option,
    validate_unit_interval,
)


class TestUnwrapSingleInput(unittest.TestCase):

    def test_single_element_list_is_unwrapped(self):
        self.assertEqual(unwrap_single_input(["sine"], "blend_mode"), "sine")
        self.assertEqual(unwrap_single_input([1.0], "feather_strength"), 1.0)
        self.assertEqual(unwrap_single_input([{"version": 2}], "tile_info"), {"version": 2})
        self.assertEqual(unwrap_single_input(({"a": 1},), "tile_info"), {"a": 1})

    def test_plain_values_are_returned_unchanged(self):
        tensor_like = object()
        for value in ("sine", 1.0, 3, None, {"version": 2}, tensor_like):
            with self.subTest(value=value):
                self.assertIs(unwrap_single_input(value, "field"), value)

    def test_empty_list_without_default_raises(self):
        with self.assertRaisesRegex(ValueError, "tile_info 需要一个输入值，但收到空列表"):
            unwrap_single_input([], "tile_info")
        with self.assertRaisesRegex(ValueError, "output_scale 需要一个输入值"):
            unwrap_single_input((), "output_scale")

    def test_empty_list_with_default_returns_default(self):
        self.assertEqual(unwrap_single_input([], "blend_mode", "sine"), "sine")
        self.assertEqual(unwrap_single_input((), "feather_strength", 1.0), 1.0)
        marker = object()
        self.assertIs(unwrap_single_input([], "field", marker), marker)

    def test_multi_element_list_raises_instead_of_picking_first(self):
        with self.assertRaisesRegex(ValueError, "blend_mode 只接受单个输入值.*2 个元素"):
            unwrap_single_input(["sine", "none"], "blend_mode")
        with self.assertRaisesRegex(ValueError, "tile_info 只接受单个输入值.*3 个元素"):
            unwrap_single_input([{"version": 2}] * 3, "tile_info")
        # 即使提供了默认值，多元素也必须报错而不是静默取默认值。
        with self.assertRaisesRegex(ValueError, "只接受单个输入值"):
            unwrap_single_input(["a", "b"], "mode", "default")

    def test_multi_element_error_appends_optional_hint(self):
        hint = "请先经 AdaptiveTileMerge 拼回整图。"
        with self.assertRaises(ValueError) as ctx:
            unwrap_single_input([object()] * 3, "reference", None, hint=hint)
        self.assertEqual(
            str(ctx.exception),
            "reference 只接受单个输入值，但收到 3 个元素。 " + hint,
        )
        # 未提供 hint 时保持原报错文案，不追加多余空格
        with self.assertRaises(ValueError) as plain:
            unwrap_single_input(["a", "b"], "mode")
        self.assertEqual(str(plain.exception), "mode 只接受单个输入值，但收到 2 个元素。")
        # hint 只影响多元素分支：空列表仍返回默认值、单元素仍照常解包
        self.assertIsNone(unwrap_single_input([], "reference", None, hint=hint))
        self.assertEqual(unwrap_single_input(["ref"], "reference", None, hint=hint), "ref")


class TestValidateOption(unittest.TestCase):

    def test_accepts_listed_values(self):
        allowed = ["split", "auto"]
        self.assertEqual(validate_option("split", allowed, "output_scale"), "split")
        self.assertEqual(validate_option("auto", allowed, "output_scale"), "auto")

    def test_rejects_unlisted_value_with_name_and_choices(self):
        with self.assertRaisesRegex(ValueError, "blend_mode 必须是 .* 之一，收到 'linear'"):
            validate_option("linear", ["sine", "none"], "blend_mode")
        with self.assertRaisesRegex(ValueError, "output_scale 必须是"):
            validate_option(None, ["split", "auto"], "output_scale")
        with self.assertRaisesRegex(ValueError, "method 必须是"):
            validate_option(1, ["auto", "reference", "overlap"], "method")


class TestValidateUnitInterval(unittest.TestCase):

    def test_accepts_numbers_in_range_and_returns_float(self):
        self.assertEqual(validate_unit_interval(0, "strength"), 0.0)
        self.assertEqual(validate_unit_interval(1.0, "strength"), 1.0)
        self.assertEqual(validate_unit_interval(0.25, "feather_strength"), 0.25)
        self.assertEqual(validate_unit_interval("0.5", "strength"), 0.5)
        self.assertIsInstance(validate_unit_interval(1, "strength"), float)

    def test_rejects_non_numbers_and_bool(self):
        for bad in (True, False, "x", None, object(), [1.0]):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, "strength 必须是 0–1 之间的数字"):
                    validate_unit_interval(bad, "strength")

    def test_rejects_out_of_range_and_non_finite(self):
        for bad in (-0.1, 1.5, float("nan"), float("inf"), float("-inf")):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, "strength 必须在 0–1 之间"):
                    validate_unit_interval(bad, "strength")


if __name__ == "__main__":
    unittest.main(verbosity=2)
