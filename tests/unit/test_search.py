"""sams/search.py：元宝搜索与商品名校准。"""

import json

import pytest

from sams import search
from sams.prompts import REFINE_PROMPT


@pytest.fixture
def wsa_key(monkeypatch):
    monkeypatch.setenv("TENCENTCLOUD_WSA_APIKEY", "sk-test")


def patch_wsa(monkeypatch, responses):
    calls, logged = [], []

    def fake_post(url, payload, headers, timeout):
        calls.append({"url": url, "payload": payload, "headers": headers, "timeout": timeout})
        result = responses.pop(0) if isinstance(responses, list) else responses
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(search, "http_post_json", fake_post)
    monkeypatch.setattr(search, "log_usage", logged.append)
    return calls, logged


def test_yuanbao_search_returns_empty_without_api_key(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("未配置 key 时不应发请求")

    monkeypatch.setattr(search, "http_post_json", fail)

    assert search.yuanbao_search("山姆 瑞士卷") == ""


def test_yuanbao_search_returns_empty_for_blank_query(monkeypatch, wsa_key):
    def fail(*args, **kwargs):
        raise AssertionError("空查询不应发请求")

    monkeypatch.setattr(search, "http_post_json", fail)

    assert search.yuanbao_search("   ") == ""


def test_yuanbao_search_builds_snippets_from_pages(monkeypatch, wsa_key):
    calls, logged = patch_wsa(monkeypatch, {"Response": {"Pages": [
        json.dumps({"title": "标题1", "passage": "正文1"}),
        {"title": "标题2", "content": "正文2"},
        json.dumps([1, 2]),  # 解析后不是字典，跳过
    ]}})

    text = search.yuanbao_search("  山姆 瑞士卷  ")

    assert text == "[1] 标题1\n正文1\n\n[2] 标题2\n正文2"
    assert calls[0]["payload"] == {"Query": "山姆 瑞士卷", "Cnt": 10, "Switch": "open_summary"}
    assert calls[0]["headers"] == {"Authorization": "Bearer sk-test"}
    assert calls[0]["timeout"] == 60
    assert logged[0]["kind"] == "yuanbao_search"
    assert logged[0]["query"] == "山姆 瑞士卷"
    assert logged[0]["pages"] == 3


def test_yuanbao_search_uses_url_override(monkeypatch, wsa_key):
    monkeypatch.setenv("WSA_SEARCH_URL", "http://127.0.0.1:9/SearchPro")
    calls, _ = patch_wsa(monkeypatch, {"Response": {"Pages": []}})

    search.yuanbao_search("山姆")

    assert calls[0]["url"] == "http://127.0.0.1:9/SearchPro"


def test_yuanbao_search_returns_empty_without_response(monkeypatch, wsa_key):
    patch_wsa(monkeypatch, {"Response": None})

    assert search.yuanbao_search("山姆") == ""


def test_yuanbao_search_raises_on_api_error(monkeypatch, wsa_key):
    patch_wsa(monkeypatch, {"Response": {"Error": {"Code": "AuthFailure"}}})

    with pytest.raises(RuntimeError, match="元宝搜索失败"):
        search.yuanbao_search("山姆")


def test_yuanbao_search_stops_at_max_chars(monkeypatch, wsa_key):
    pages = [json.dumps({"title": f"标题{index}", "passage": "长" * 50}) for index in range(5)]
    patch_wsa(monkeypatch, {"Response": {"Pages": pages}})

    text = search.yuanbao_search("山姆", max_chars=80)

    assert text.count("[") == 1  # 第一条无论如何保留，后续超长即停


def test_yuanbao_search_keeps_first_snippet_even_if_too_long(monkeypatch, wsa_key):
    patch_wsa(monkeypatch, {"Response": {"Pages": [json.dumps({"title": "T", "passage": "P" * 100})]}})

    assert search.yuanbao_search("山姆", max_chars=1).startswith("[1] T")


def test_refine_item_updates_name_and_keeps_prices(monkeypatch):
    monkeypatch.setattr(search, "yuanbao_search", lambda query: "搜索资料")
    captured = {}

    def fake_chat(messages, max_tokens=None, purpose=None):
        captured.update(messages=messages, max_tokens=max_tokens, purpose=purpose)
        return json.dumps({"product_name": "山姆 瑞士卷 1kg", "description": "瑞士卷",
                           "original_price": None, "current_price": None})

    monkeypatch.setattr(search, "llm_chat", fake_chat)
    item = {"product_name": "山姆 瑞士卷", "original_price": 99.9, "current_price": 49.9}

    result = search.refine_item(item)

    assert result is item
    assert item["product_name"] == "山姆 瑞士卷 1kg"
    assert item["description"] == "瑞士卷"
    assert item["original_price"] == 99.9
    assert item["current_price"] == 49.9
    assert captured["max_tokens"] == 8192
    assert captured["purpose"] == "refine"
    assert captured["messages"][0] == {"role": "system", "content": REFINE_PROMPT}
    user_content = captured["messages"][1]["content"]
    assert "【图片识别结果】" in user_content and "搜索资料" in user_content
    assert json.loads(user_content.split("【联网搜索资料】")[0].split("\n", 1)[1]) == {
        "product_name": "山姆 瑞士卷", "original_price": 99.9, "current_price": 49.9,
    }


def test_refine_item_builds_query_from_brand_and_prices(monkeypatch):
    queries = []
    monkeypatch.setattr(search, "yuanbao_search", lambda query: queries.append(query) or "")
    monkeypatch.setattr(search, "llm_chat", lambda *a, **k: pytest.fail("无搜索资料时不应调 LLM"))

    search.refine_item({"product_name": "山姆 瑞士卷 1kg 装", "original_price": 100.0,
                        "current_price": 50.0})

    assert queries == ["山姆 山姆 瑞士卷 原价100 特价50"]


@pytest.mark.parametrize("item", [
    {"product_name": None, "original_price": 100, "current_price": 50},
    {"product_name": "瑞士卷", "original_price": None, "current_price": 50},
    {"product_name": "瑞士卷", "original_price": 100, "current_price": None},
])
def test_refine_item_skips_incomplete_items(monkeypatch, item):
    monkeypatch.setattr(search, "yuanbao_search", lambda query: pytest.fail("不完整的条目不应搜索"))

    assert search.refine_item(item) == item


def test_refine_item_keeps_item_without_search_context(monkeypatch):
    monkeypatch.setattr(search, "yuanbao_search", lambda query: "")
    monkeypatch.setattr(search, "llm_chat", lambda *a, **k: pytest.fail("无搜索资料时不应调 LLM"))
    item = {"product_name": "瑞士卷", "original_price": 100, "current_price": 50}

    assert search.refine_item(item) == item
    assert item["product_name"] == "瑞士卷"


def test_refine_item_ignores_unusable_reply(monkeypatch):
    monkeypatch.setattr(search, "yuanbao_search", lambda query: "资料")
    monkeypatch.setattr(search, "llm_chat", lambda *a, **k: json.dumps([{"product_name": "数组"}]))
    item = {"product_name": "瑞士卷", "original_price": 100, "current_price": 50}

    search.refine_item(item)

    assert item["product_name"] == "瑞士卷"
    assert "description" not in item


def test_refine_item_keeps_item_when_llm_fails(monkeypatch):
    monkeypatch.setattr(search, "yuanbao_search", lambda query: "资料")

    def boom(*args, **kwargs):
        raise RuntimeError("HTTP 500")

    monkeypatch.setattr(search, "llm_chat", boom)
    item = {"product_name": "瑞士卷", "original_price": 100, "current_price": 50}

    assert search.refine_item(item) == item
    assert item["product_name"] == "瑞士卷"


def test_refine_item_keeps_item_when_search_fails(monkeypatch):
    def boom(query):
        raise RuntimeError("元宝搜索失败")

    monkeypatch.setattr(search, "yuanbao_search", boom)
    monkeypatch.setattr(search, "llm_chat", lambda *a, **k: pytest.fail("搜索失败时不应调 LLM"))
    item = {"product_name": "瑞士卷", "original_price": 100, "current_price": 50}

    assert search.refine_item(item) == item
