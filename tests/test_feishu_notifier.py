"""飞书通知的单元测试，不访问真实飞书服务。"""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from xhs_price.feishu_notifier import (
    FeishuError,
    FeishuNotifier,
    build_card,
    format_price_change,
)
from xhs_price.models import PricePair, PriceResult


class FakeResponse:
    def __init__(self, payload: dict, status: int = 200) -> None:
        self._body = json.dumps(payload).encode()
        self.status = status

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self) -> bytes:
        return self._body


def _result(index: int, name: str | None = None, desc: str | None = None, *pairs) -> PriceResult:
    return PriceResult(
        image=f"images/{index:03d}.webp",
        index=index,
        pairs=[PricePair(*pair) for pair in pairs],
        product_name=name,
        product_desc=desc,
    )


def _notifier() -> FeishuNotifier:
    return FeishuNotifier("cli_test", "test_secret", "oc_test")


class PriceChangeTest(unittest.TestCase):
    def test_formats_drop_with_decimal_precision(self):
        self.assertEqual(
            format_price_change(PricePair(99.9, 49.9)),
            "降价 ¥50.00（50.05%）",
        )

    def test_formats_flat_and_increase(self):
        self.assertEqual(format_price_change(PricePair(100, 100)), "价格持平（0.00%）")
        self.assertEqual(format_price_change(PricePair(100, 120)), "上涨 ¥20.00（20.00%）")

    def test_rejects_missing_or_invalid_prices(self):
        for pair in (
            PricePair(None, 10),
            PricePair(10, None),
            PricePair(0, 0),
            PricePair(100, -1),
        ):
            with self.subTest(pair=pair):
                self.assertIsNone(format_price_change(pair))


class CompletePairsTest(unittest.TestCase):
    def test_complete_pairs_exclude_incomplete(self):
        result = PriceResult(
            image="001.webp",
            index=1,
            pairs=[PricePair(100, 80), PricePair(200, None), PricePair(200, 150), PricePair(0, 0)],
        )
        self.assertEqual([p.sale_price for p in result.complete_pairs], [80, 150])
        self.assertTrue(result.is_collage)

    def test_error_result_keeps_pairs_but_is_excluded_from_notification(self):
        """complete_pairs 只看价格是否齐全；出错的图片由调用方排除。"""
        result = PriceResult(image="001.webp", index=1, pairs=[PricePair(100, 80)], error="识别失败")
        self.assertEqual(len(result.complete_pairs), 1)
        self.assertFalse(bool(not result.error))


class CardTest(unittest.TestCase):
    def test_card_contains_all_products_and_cover(self):
        entries = [
            _result(2, "商品甲", "简介甲", (100, 80)),
            _result(3, "商品乙", None, (100, 100), (100, 120)),
        ]
        card = build_card("山姆特价笔记 · 测试作者", entries, "img_cover")

        self.assertEqual(card["schema"], "2.0")
        self.assertEqual(card["header"]["title"]["content"], "山姆特价汇总")
        self.assertEqual(card["header"]["subtitle"]["content"], "山姆特价笔记 · 测试作者")
        elements = card["body"]["elements"]
        # 封面图置顶
        self.assertEqual(elements[0]["tag"], "img")
        self.assertEqual(elements[0]["img_key"], "img_cover")
        self.assertEqual(elements[0]["scale_type"], "fit_horizontal")
        # 汇总文字：两件商品 + 全部价格变化都在同一张卡片里
        summary = elements[1]["content"]
        self.assertIn("共 2 件", summary)
        self.assertIn("商品甲", summary)
        self.assertIn("简介甲", summary)
        self.assertIn("商品乙", summary)
        self.assertIn("原价 ¥100.00 → 特价 ¥80.00", summary)
        self.assertIn("降价 ¥20.00（20.00%）", summary)
        self.assertIn("价格持平（0.00%）", summary)
        self.assertIn("上涨 ¥20.00（20.00%）", summary)

    def test_card_escapes_markdown(self):
        card = build_card("标题", [_result(1, "商品*甲_乙", None, (100, 80))])
        summary = card["body"]["elements"][0]["content"]
        self.assertIn("商品&#42;甲&#95;乙", summary)

    def test_card_without_cover_has_no_image_element(self):
        card = build_card("标题", [_result(1, None, None, (100, 80))])
        self.assertEqual(card["body"]["elements"][0]["tag"], "markdown")

    def test_card_falls_back_to_image_index_without_product_name(self):
        card = build_card("标题", [_result(7, None, None, (100, 80))])
        self.assertIn("#07", card["body"]["elements"][0]["content"])

    def test_card_truncates_long_description(self):
        card = build_card("标题", [_result(1, "商品", "简介" * 50, (100, 80))])
        self.assertIn("…", card["body"]["elements"][0]["content"])


class FeishuNotifierTest(unittest.TestCase):
    def test_from_env_requires_all_settings(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(FeishuError) as context:
                FeishuNotifier.from_env()

        message = str(context.exception)
        self.assertIn("FEISHU_APP_ID", message)
        self.assertIn("FEISHU_APP_SECRET", message)
        self.assertIn("FEISHU_CHAT_ID", message)

    def test_notify_returns_false_without_entries(self):
        self.assertFalse(_notifier().notify("标题", []))

    @patch("xhs_price.feishu_notifier.urllib.request.urlopen")
    def test_notify_uploads_cover_and_sends_one_summary_card(self, urlopen):
        urlopen.side_effect = [
            FakeResponse({"code": 0, "tenant_access_token": "tenant_token"}),
            FakeResponse({"code": 0, "data": {"image_key": "img_cover"}}),
            FakeResponse({"code": 0, "data": {"message_id": "om_1"}}),
        ]
        with tempfile.TemporaryDirectory() as directory:
            cover = Path(directory) / "001_collage.webp"
            cover.write_bytes(b"collage-image")
            entries = [_result(2, "商品甲", None, (100, 80)), _result(3, "商品乙", None, (100, 120))]

            sent = _notifier().notify("山姆特价笔记", entries, cover)

        self.assertTrue(sent)
        # 只发一条消息：token + 上传封面 + 发卡片，共 3 次请求
        self.assertEqual(urlopen.call_count, 3)
        requests = [call.args[0] for call in urlopen.call_args_list]
        self.assertTrue(requests[0].full_url.endswith("/auth/v3/tenant_access_token/internal"))
        token_body = json.loads(requests[0].data)
        self.assertEqual(token_body["app_id"], "cli_test")
        self.assertEqual(token_body["app_secret"], "test_secret")

        upload = requests[1]
        self.assertTrue(upload.full_url.endswith("/im/v1/images"))
        self.assertEqual(upload.headers["Authorization"], "Bearer tenant_token")
        self.assertIn("multipart/form-data; boundary=", upload.headers["Content-type"])
        self.assertIn(b'name="image_type"', upload.data)
        self.assertIn(b"collage-image", upload.data)
        self.assertIn(b"image/webp", upload.data)

        message = requests[2]
        self.assertTrue(message.full_url.endswith("/im/v1/messages?receive_id_type=chat_id"))
        message_body = json.loads(message.data)
        self.assertEqual(message_body["receive_id"], "oc_test")
        self.assertEqual(message_body["msg_type"], "interactive")
        card = json.loads(message_body["content"])
        self.assertEqual(card["header"]["subtitle"]["content"], "山姆特价笔记")
        self.assertEqual(card["body"]["elements"][0]["img_key"], "img_cover")
        summary = card["body"]["elements"][1]["content"]
        self.assertIn("共 2 件", summary)
        self.assertIn("商品甲", summary)
        self.assertIn("商品乙", summary)
        self.assertIn("降价 ¥20.00（20.00%）", summary)
        self.assertIn("上涨 ¥20.00（20.00%）", summary)

    @patch("xhs_price.feishu_notifier.urllib.request.urlopen")
    def test_notify_does_not_call_api_without_complete_pairs(self, urlopen):
        self.assertFalse(_notifier().notify("标题", []))
        urlopen.assert_not_called()

    @patch("xhs_price.feishu_notifier.urllib.request.urlopen")
    def test_notify_returns_false_when_cover_upload_fails(self, urlopen):
        urlopen.side_effect = [
            FakeResponse({"code": 0, "tenant_access_token": "tenant_token"}),
            FakeResponse({"code": 400, "msg": "invalid image"}),
        ]
        with tempfile.TemporaryDirectory() as directory:
            cover = Path(directory) / "001.webp"
            cover.write_bytes(b"cover")
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                sent = _notifier().notify("标题", [_result(2, None, None, (100, 80))], cover)

        self.assertFalse(sent)
        self.assertEqual(urlopen.call_count, 2)  # token + 上传封面失败，未发消息
        self.assertIn("invalid image", stderr.getvalue())

    @patch("xhs_price.feishu_notifier.urllib.request.urlopen")
    def test_http_error_is_wrapped(self, urlopen):
        urlopen.side_effect = urllib.error.HTTPError(
            "https://open.feishu.cn",
            500,
            "server error",
            {},
            io.BytesIO(b'{"msg":"unavailable"}'),
        )
        with self.assertRaisesRegex(FeishuError, "HTTP 500"):
            _notifier()._tenant_token()

    def test_upload_rejects_unsupported_image(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "price.txt"
            path.write_text("not an image")
            with self.assertRaisesRegex(FeishuError, "不支持的图片格式"):
                _notifier()._upload_image(path, "tenant_token")


if __name__ == "__main__":
    unittest.main()
