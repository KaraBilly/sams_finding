"""元宝搜索的测试：请求参数、响应解析、错误处理。HTTP 调用注入假实现，不联网。"""

from __future__ import annotations

import json
import unittest

from xhs_price.yuanbao_search import SearchError, YuanbaoSearcher, _parse_page


def _searcher(pages: list, error: dict | None = None):
    """注入假 http_post，返回官方格式的响应并捕获调用参数。"""
    calls: list[tuple[str, dict, str, float]] = []

    def fake_post(url, payload, api_key, timeout):
        calls.append((url, payload, api_key, timeout))
        response = {"Pages": pages}
        if error is not None:
            response["Error"] = error
        return {"Response": response}

    return YuanbaoSearcher(api_key="sk-test", http_post=fake_post), calls


class YuanbaoSearcherTest(unittest.TestCase):
    def test_format_context_parses_pages_and_sends_bearer_request(self):
        pages = [
            json.dumps({"title": "坚果", "passage": "168 元 / 118 元"}, ensure_ascii=False),
            {"title": "山姆", "content": "会员店商品"},
        ]
        searcher, calls = _searcher(pages)

        context = searcher.format_context("Member's Mark 坚果")

        self.assertIn("[1] 坚果\n168 元 / 118 元", context)
        self.assertIn("[2] 山姆\n会员店商品", context)
        url, payload, api_key, timeout = calls[0]
        self.assertEqual(url, "https://api.wsa.cloud.tencent.com/SearchPro")
        self.assertEqual(payload, {"Query": "Member's Mark 坚果", "Cnt": 10, "Switch": "open_summary"})
        self.assertEqual(api_key, "sk-test")
        self.assertEqual(timeout, 30.0)

    def test_context_is_truncated(self):
        searcher, _ = _searcher([{"title": f"T{i}", "passage": "x" * 1000} for i in range(10)])
        self.assertLessEqual(len(searcher.format_context("关键词")), 2400)

    def test_search_raises_on_api_error(self):
        searcher, _ = _searcher([], {"Code": "UnauthorizedOperation", "Message": "API KEY 不正确"})
        with self.assertRaisesRegex(SearchError, "UnauthorizedOperation"):
            searcher.search("关键词")

    def test_unavailable_without_api_key_skips_request(self):
        calls: list = []
        searcher = YuanbaoSearcher(api_key="", http_post=lambda *args: calls.append(args))
        self.assertFalse(searcher.available)
        self.assertEqual(searcher.search("关键词"), [])
        self.assertEqual(calls, [])

    def test_parse_page_handles_bad_input(self):
        self.assertIsNone(_parse_page(None))
        self.assertIsNone(_parse_page("not json"))
        self.assertIsNone(_parse_page(""))
        self.assertIsNone(_parse_page([1, 2]))
        page = _parse_page({"title": " T ", "content": "正文"})
        self.assertEqual((page.title, page.passage), ("T", "正文"))


if __name__ == "__main__":
    unittest.main()
