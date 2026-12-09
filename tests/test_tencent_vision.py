"""视觉识别与模型公共工具的测试（不联网、不需要密钥）。

- llm：回复 JSON 解析、价格 / 文本归一化、空响应重试
- tencent_vision：消息结构（image_url + text）、合集图判断、失败时返回 None
"""

from __future__ import annotations

import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from xhs_price.llm import (
    LlmError,
    chat_text,
    clean_str,
    parse_json,
    parse_product,
    parse_products,
    response_text,
    to_float,
)
from xhs_price.models import VisionProduct
from xhs_price.tencent_vision import (
    RECOGNIZE_PROMPT,
    VisionRecognizer,
    VisionResult,
    image_to_data_url,
)

TEST_IMAGES = sorted((Path(__file__).parent / "images").glob("*.webp"))


def _fake_chat(content, attempts: int = 1) -> MagicMock:
    """返回一个假的模型客户端：前 attempts-1 次给空内容，之后给 content。"""
    chat = MagicMock()
    responses = [""] * (attempts - 1) + [content]
    chat.invoke.side_effect = [MagicMock(content=item) for item in responses]
    return chat


def _recognizer(content: str, attempts: int = 1) -> tuple[VisionRecognizer, MagicMock]:
    recognizer = VisionRecognizer(api_key="fake-key")
    chat = _fake_chat(content, attempts)
    recognizer._chat = chat
    return recognizer, chat


class ParseJsonTest(unittest.TestCase):
    def test_parses_plain_json(self):
        self.assertEqual(
            parse_json('{"product_name": "A", "current_price": 9.9}'),
            {"product_name": "A", "current_price": 9.9},
        )

    def test_strips_markdown_fence(self):
        self.assertEqual(
            parse_json("```json\n{\"product_name\": \"X\"}\n```"),
            {"product_name": "X"},
        )

    def test_strips_bare_fence_without_lang(self):
        self.assertEqual(
            parse_json("```\n{\"product_name\": \"Y\"}\n```"),
            {"product_name": "Y"},
        )

    def test_extracts_json_from_prose(self):
        text = "好的，结果如下：{\"product_name\": \"Z\", \"original_price\": 100}"
        self.assertEqual(parse_json(text)["product_name"], "Z")
        self.assertEqual(parse_json(text)["original_price"], 100)

    def test_returns_none_for_invalid(self):
        self.assertIsNone(parse_json(""))
        self.assertIsNone(parse_json("not json at all"))
        self.assertIsNone(parse_json("null"))
        self.assertIsNone(parse_json("42"))  # 非 dict / 非 list

    def test_parses_json_array(self):
        data = parse_json('[{"product_name": "A"}, {"product_name": "B"}]')
        self.assertIsInstance(data, list)
        self.assertEqual(len(data), 2)

    def test_extracts_array_from_prose(self):
        text = "结果：[{\"product_name\": \"A\"}, {\"product_name\": \"B\"}] 完毕"
        data = parse_json(text)
        self.assertIsInstance(data, list)
        self.assertEqual(len(data), 2)


class ParseProductsTest(unittest.TestCase):
    def test_normalizes_and_filters(self):
        self.assertEqual(parse_products(None), [])
        self.assertEqual(parse_products([1, "x", None]), [])
        products = parse_products(
            [
                {"product_name": "A", "original_price": 100, "current_price": 50},
                2,
                {"product_name": "B"},
            ]
        )
        self.assertEqual([p.product_name for p in products], ["A", "B"])
        self.assertEqual(products[0].original_price, 100.0)

    def test_single_object_is_one_product(self):
        products = parse_products({"product_name": "A"})
        self.assertEqual(len(products), 1)
        self.assertEqual(products[0].product_name, "A")


class ToFloatTest(unittest.TestCase):
    def test_numeric_types(self):
        self.assertEqual(to_float(99), 99.0)
        self.assertEqual(to_float(49.9), 49.9)

    def test_none_and_null_like(self):
        self.assertIsNone(to_float(None))
        self.assertIsNone(to_float("null"))
        self.assertIsNone(to_float("None"))
        self.assertIsNone(to_float(""))

    def test_string_numbers(self):
        self.assertEqual(to_float("132.9"), 132.9)
        self.assertEqual(to_float("  0.5 "), 0.5)

    def test_invalid_strings_and_bools(self):
        self.assertIsNone(to_float("abc"))
        self.assertIsNone(to_float(True))  # bool 不当作价格


class CleanStrTest(unittest.TestCase):
    def test_strips_and_drops_empty(self):
        self.assertEqual(clean_str("  商品  "), "商品")
        self.assertIsNone(clean_str("   "))
        self.assertIsNone(clean_str(None))


class ChatTextTest(unittest.TestCase):
    def test_joins_text_blocks(self):
        response = MagicMock(
            content=[{"type": "text", "text": '{"a":'}, {"type": "text", "text": " 1}"}]
        )
        self.assertEqual(response_text(response), '{"a": 1}')

    def test_retries_empty_response_then_succeeds(self):
        chat = _fake_chat('{"ok": true}', attempts=2)
        self.assertEqual(chat_text(chat, []), '{"ok": true}')
        self.assertEqual(chat.invoke.call_count, 2)

    def test_raises_after_repeated_empty_responses(self):
        chat = _fake_chat("", attempts=5)
        with self.assertRaises(LlmError):
            chat_text(chat, [])
        self.assertEqual(chat.invoke.call_count, 3)  # 1 次 + 2 次重试

    def test_wraps_invoke_error(self):
        chat = MagicMock()
        chat.invoke.side_effect = RuntimeError("network down")
        with self.assertRaisesRegex(LlmError, "network down"):
            chat_text(chat, [])


class ParseProductTest(unittest.TestCase):
    def test_coerces_fields(self):
        product = parse_product(
            {
                "product_name": " X ",
                "description": None,
                "original_price": "199.9",
                "current_price": True,
            }
        )
        self.assertEqual(product, VisionProduct("X", None, 199.9, None))


class DataUrlTest(unittest.TestCase):
    def test_encodes_image_to_data_url(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.webp"
            path.write_bytes(b"\x89PNG\r\n\x1a\n fake image bytes")
            data_url = image_to_data_url(path)
        self.assertTrue(data_url.startswith("data:image/webp;base64,"))
        self.assertEqual(
            base64.b64decode(data_url.split(",", 1)[1]),
            b"\x89PNG\r\n\x1a\n fake image bytes",
        )

    def test_unknown_extension_uses_octet_stream(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.xyz"
            path.write_bytes(b"abc")
            self.assertTrue(
                image_to_data_url(path).startswith("data:application/octet-stream;base64,")
            )


class RecognizePromptTest(unittest.TestCase):
    def test_prompt_contains_required_fields(self):
        for field in ("product_name", "description", "original_price", "current_price"):
            self.assertIn(field, RECOGNIZE_PROMPT)
        self.assertIn("只返回合法 JSON", RECOGNIZE_PROMPT)

    def test_prompt_handles_collage_and_requires_visible_text(self):
        self.assertIn("is_collage", RECOGNIZE_PROMPT)
        self.assertIn("多宫格", RECOGNIZE_PROMPT)
        self.assertIn("原样抄录", RECOGNIZE_PROMPT)
        self.assertIn("不得猜测或编造", RECOGNIZE_PROMPT)


class RecognizeTest(unittest.TestCase):
    def _image(self) -> Path:
        self.assertTrue(TEST_IMAGES, "缺少测试图片")
        return TEST_IMAGES[0]

    def test_recognize_single_product_builds_message_and_parses(self):
        payload = (
            '{"product_name": "测试商品 500g", "description": "简介",'
            ' "original_price": 99.9, "current_price": 49.9}'
        )
        recognizer, chat = _recognizer(payload)

        result = recognizer.recognize(self._image())

        self.assertEqual(
            result.products,
            [VisionProduct("测试商品 500g", "简介", 99.9, 49.9)],
        )
        self.assertFalse(result.is_collage)

        # 验证发给模型的消息：image_url + text 两个内容块
        content = chat.invoke.call_args[0][0][0].content
        types = [part["type"] for part in content]
        self.assertEqual(types, ["image_url", "text"])
        image_part = content[0]
        self.assertTrue(image_part["image_url"]["url"].startswith("data:image/webp;base64,"))
        self.assertEqual(image_part["image_url"]["detail"], "high")
        self.assertEqual(content[1]["text"], RECOGNIZE_PROMPT)

    def test_recognize_marks_collage(self):
        recognizer, _ = _recognizer('{"is_collage": true}')
        result = recognizer.recognize(self._image())
        self.assertTrue(result.is_collage)
        self.assertEqual(result.products, [])

    def test_recognize_collage_array_returns_multiple_products(self):
        payload = (
            '[{"product_name": "A", "description": "d1", "original_price": 100, "current_price": 50},'
            ' {"product_name": "B", "description": "d2", "original_price": 200, "current_price": 80}]'
        )
        recognizer, _ = _recognizer(payload)

        result = recognizer.recognize(self._image())

        self.assertEqual([p.product_name for p in result.products], ["A", "B"])
        self.assertEqual(result.products[1].current_price, 80.0)

    def test_recognize_retries_empty_response(self):
        recognizer, _ = _recognizer('{"product_name": "C", "current_price": 9.9}', attempts=2)
        result = recognizer.recognize(self._image())
        self.assertEqual(result.products[0].product_name, "C")

    def test_recognize_string_prices_are_coerced(self):
        recognizer, _ = _recognizer(
            '{"product_name": "X", "original_price": "199.9", "current_price": null}'
        )
        result = recognizer.recognize(self._image())
        self.assertEqual(result.products[0].original_price, 199.9)
        self.assertIsNone(result.products[0].current_price)

    def test_unavailable_without_key_returns_none_without_network(self):
        recognizer = VisionRecognizer(api_key="")
        self.assertFalse(recognizer.available)
        self.assertIsNone(recognizer.recognize(self._image()))

    def test_returns_none_when_content_not_json(self):
        recognizer, _ = _recognizer("我不返回 JSON")
        self.assertIsNone(recognizer.recognize(self._image()))

    def test_returns_none_for_missing_file(self):
        recognizer, _ = _recognizer("{}")
        self.assertIsNone(recognizer.recognize(Path("/no/such/file.webp")))

    def test_returns_none_when_invoke_raises(self):
        recognizer, chat = _recognizer("{}")
        chat.invoke.side_effect = RuntimeError("network down")
        self.assertIsNone(recognizer.recognize(self._image()))

    def test_returns_none_when_content_stays_empty(self):
        recognizer, _ = _recognizer("", attempts=5)
        self.assertIsNone(recognizer.recognize(self._image()))


if __name__ == "__main__":
    unittest.main()
