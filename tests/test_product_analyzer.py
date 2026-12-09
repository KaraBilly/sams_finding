"""商品分析编排的测试：视觉识别 -> 元宝搜索校准商品名 -> PriceResult。

外部 API 全部用假对象注入，不联网、不需要密钥。
"""

from __future__ import annotations

import json
import unittest
from unittest.mock import MagicMock

from xhs_price.models import PricePair, PriceResult, VisionProduct
from xhs_price.product_analyzer import REFINE_PROMPT, ProductAnalyzer, _is_weak_product_name
from xhs_price.tencent_vision import VisionResult


class _FakeRecognizer:
    available = True

    def __init__(self, *products: VisionProduct, collage: bool = False) -> None:
        self.products = list(products)
        self.collage = collage
        self.calls: list[str] = []

    def recognize(self, path) -> VisionResult:
        self.calls.append(str(path))
        return VisionResult(products=self.products, is_collage=self.collage)


class _FakeSearcher:
    def __init__(self, context: str = "", available: bool = True) -> None:
        self.context = context
        self.available = available
        self.queries: list[str] = []

    def format_context(self, query: str) -> str:
        self.queries.append(query)
        return self.context


def _fake_refiner(content: str) -> MagicMock:
    refiner = MagicMock()
    refiner.invoke.return_value = MagicMock(content=content)
    return refiner


def _vision_product() -> VisionProduct:
    return VisionProduct(
        product_name="Member's Mark 坚果 1.13kg",
        description="混合坚果",
        original_price=168.0,
        current_price=118.0,
    )


class AnalyzeTest(unittest.TestCase):
    def test_search_refines_names_but_prices_stay_from_image(self):
        recognizer = _FakeRecognizer(_vision_product())
        searcher = _FakeSearcher(context="资料：Member's Mark 经典缤纷坚果")
        refiner = _fake_refiner(
            json.dumps(
                {
                    "product_name": "Member's Mark 进口经典缤纷坚果 1.13kg",
                    "description": "进口混合坚果礼盒",
                    "original_price": 1.0,  # 校准结果里的价格必须被忽略
                    "current_price": 2.0,
                },
                ensure_ascii=False,
            )
        )
        analyzer = ProductAnalyzer(recognizer, searcher, refiner)

        result = analyzer.analyze("images/002.webp", index=2)

        self.assertIsNone(result.error)
        self.assertEqual(result.product_name, "Member's Mark 进口经典缤纷坚果 1.13kg")
        self.assertEqual(result.product_desc, "进口混合坚果礼盒")
        self.assertEqual(result.pairs, [PricePair(168.0, 118.0, "视觉识别")])
        self.assertEqual(result.index, 2)
        self.assertEqual(searcher.queries, ["山姆 Member's Mark 原价168 特价118"])

    def test_refine_prompt_only_allows_changing_names(self):
        self.assertIn("价格始终", "价格始终以视觉识别结果为唯一依据")
        self.assertIn("original_price 和 current_price 字段必须返回 null", REFINE_PROMPT)

    def test_refine_request_contains_vision_result_and_search_context(self):
        analyzer = ProductAnalyzer(
            _FakeRecognizer(_vision_product()),
            _FakeSearcher(context="搜索资料内容"),
            _fake_refiner('{"product_name": "坚果", "description": "简介"}'),
        )

        analyzer.analyze("images/002.webp")

        messages = analyzer.refiner.invoke.call_args[0][0]
        self.assertEqual(messages[0].content, REFINE_PROMPT)
        user_text = messages[1].content
        self.assertIn("Member's Mark 坚果 1.13kg", user_text)
        self.assertIn('"original_price": 168.0', user_text)
        self.assertIn("搜索资料内容", user_text)

    def test_no_search_keeps_vision_result(self):
        analyzer = ProductAnalyzer(_FakeRecognizer(_vision_product()), _FakeSearcher(available=False), MagicMock())

        result = analyzer.analyze("images/002.webp")

        self.assertEqual(result.product_name, "Member's Mark 坚果 1.13kg")
        self.assertEqual(result.complete_pairs[0].sale_price, 118.0)
        self.assertEqual(analyzer.searcher.queries, [])
        analyzer.refiner.invoke.assert_not_called()

    def test_null_prices_are_preserved(self):
        analyzer = ProductAnalyzer(
            _FakeRecognizer(VisionProduct("山姆瑞士卷", "蛋糕点心", None, None)),
            _FakeSearcher(available=False),
            MagicMock(),
        )

        result = analyzer.analyze("images/003.webp")

        self.assertEqual(result.pairs, [])
        self.assertFalse(result.has_price)
        self.assertEqual(result.to_dict()["product_name"], "山姆瑞士卷")

    def test_collage_keeps_prices_without_refining(self):
        recognizer = _FakeRecognizer(
            VisionProduct("A", "a", 10, 5), VisionProduct("B", "b", 20, 8)
        )
        analyzer = ProductAnalyzer(recognizer, _FakeSearcher(), MagicMock())

        result = analyzer.analyze("images/001.webp")

        self.assertTrue(result.is_collage)
        self.assertEqual(len(result.pairs), 2)
        self.assertIsNone(result.product_name)
        self.assertIsNone(result.to_dict())
        self.assertEqual(analyzer.searcher.queries, [])

    def test_collage_flag_with_no_products(self):
        analyzer = ProductAnalyzer(_FakeRecognizer(collage=True), _FakeSearcher(), MagicMock())
        result = analyzer.analyze("images/001.webp")
        self.assertTrue(result.is_collage)
        self.assertEqual(result.pairs, [])

    def test_analyze_many_returns_one_result_per_image_with_indexes(self):
        recognizer = _FakeRecognizer(_vision_product())
        analyzer = ProductAnalyzer(recognizer, _FakeSearcher(available=False), MagicMock())

        results = analyzer.analyze_many(["images/002.webp", "images/003.webp"])

        self.assertEqual([r.index for r in results], [1, 2])
        self.assertEqual(recognizer.calls, ["images/002.webp", "images/003.webp"])
        self.assertTrue(all(not r.error for r in results))

    def test_recognition_failure_becomes_error_result(self):
        analyzer = ProductAnalyzer(_FakeRecognizer(), _FakeSearcher(available=False), MagicMock())

        result = analyzer.analyze("images/002.webp")

        self.assertIsNotNone(result.error)
        self.assertIsNone(result.to_dict())

    def test_unavailable_recognizer_reports_missing_key(self):
        analyzer = ProductAnalyzer(_FakeRecognizer(), _FakeSearcher(available=False), MagicMock())
        analyzer.recognizer.available = False

        result = analyzer.analyze("images/002.webp")

        self.assertIn("TOKENHUB_API_KEY", result.error)

    def test_search_error_keeps_vision_result(self):
        searcher = _FakeSearcher()
        searcher.format_context = MagicMock(side_effect=RuntimeError("search down"))
        analyzer = ProductAnalyzer(_FakeRecognizer(_vision_product()), searcher, MagicMock())

        result = analyzer.analyze("images/002.webp")

        self.assertIsNone(result.error)
        self.assertEqual(result.product_name, "Member's Mark 坚果 1.13kg")

    def test_empty_search_context_skips_refiner(self):
        analyzer = ProductAnalyzer(_FakeRecognizer(_vision_product()), _FakeSearcher(context=""), MagicMock())
        analyzer.analyze("images/002.webp")
        analyzer.refiner.invoke.assert_not_called()


class WeakProductNameTest(unittest.TestCase):
    def test_brand_only_names_are_detected(self):
        for name in ("TOY STORY", "Member's Mark", "Disney", "巴斯光年", "上新了故宫", "马里奥", "", None):
            with self.subTest(name=name):
                self.assertTrue(_is_weak_product_name(name))

    def test_full_product_names_are_accepted(self):
        for name in (
            "玩具总动员主题宝箱玩具套装",
            "Member's Mark 进口混合坚果 1.13kg",
            "山姆迪士尼巴斯光年摆件",
        ):
            with self.subTest(name=name):
                self.assertFalse(_is_weak_product_name(name))

    def test_weak_name_with_full_description_is_corrected(self):
        """模型把完整名塞进 description 时，提升为 product_name。"""
        refiner = _fake_refiner(
            json.dumps(
                {
                    "product_name": "TOY STORY",
                    "description": "玩具总动员主题宝箱玩具套装",
                    "original_price": None,
                    "current_price": None,
                },
                ensure_ascii=False,
            )
        )
        analyzer = ProductAnalyzer(
            _FakeRecognizer(_vision_product()),
            _FakeSearcher(context="资料：玩具总动员主题宝箱玩具套装 199.9"),
            refiner,
        )

        result = analyzer.analyze("images/003.webp")

        self.assertEqual(result.product_name, "玩具总动员主题宝箱玩具套装")
        self.assertEqual(result.product_desc, "混合坚果")  # 简介退回图片线索
        self.assertEqual(result.pairs, [PricePair(168.0, 118.0, "视觉识别")])

    def test_empty_refiner_response_keeps_vision_result(self):
        analyzer = ProductAnalyzer(
            _FakeRecognizer(_vision_product()),
            _FakeSearcher(context="资料"),
            _fake_refiner(""),
        )

        result = analyzer.analyze("images/003.webp")

        self.assertEqual(result.product_name, "Member's Mark 坚果 1.13kg")
        self.assertIsNone(result.error)


if __name__ == "__main__":
    unittest.main()
