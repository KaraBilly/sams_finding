"""集成测试：utils / xhs_client / llm / vision / search / notify 走真实 HTTP 往返。

外部服务（xiaohongshu-mcp、OpenAI 兼容接口、元宝、飞书）都由本地假服务顶替。
"""

import json

import pytest

from sams import notify, search, vision, xhs_client
from sams.llm import LLMClient, LLMProvider, PROVIDER_SPECS
from sams.utils import http_json, parse_json

pytestmark = pytest.mark.integration


def test_http_json_round_trip(fake_service):
    fake_service.handle("POST", "/echo", lambda body, headers: (
        200, {"echo": body, "auth": headers.get("authorization"),
              "content_type": headers.get("content-type")}))

    result = http_json("POST", f"{fake_service.base}/echo", {"名称": "山姆"},
                       {"Authorization": "Bearer k"}, timeout=5)

    assert result == {"echo": {"名称": "山姆"}, "auth": "Bearer k",
                      "content_type": "application/json"}


def test_http_json_get(fake_service):
    fake_service.route("GET", "/ping", {"ok": True})

    assert http_json("GET", f"{fake_service.base}/ping", timeout=5) == {"ok": True}


def test_http_json_raises_with_status_and_body(fake_service):
    fake_service.route("GET", "/boom", {"msg": "配额用尽"}, status=500)

    with pytest.raises(RuntimeError) as excinfo:
        http_json("GET", f"{fake_service.base}/boom", timeout=5)

    assert "HTTP 500" in str(excinfo.value)
    assert "配额用尽" in str(excinfo.value)


def test_http_json_raises_on_refused_connection():
    with pytest.raises(RuntimeError, match="网络错误"):
        http_json("GET", "http://127.0.0.1:1/nothing", timeout=2)


def test_xhs_client_against_fake_mcp(monkeypatch, fake_service):
    monkeypatch.setattr(xhs_client, "XHS_MCP_BASE", fake_service.base)
    monkeypatch.setattr(xhs_client.time, "sleep", lambda seconds: None)
    fake_service.route("GET", "/api/v1/login/status",
                       {"success": True, "data": {"is_logged_in": True}})
    fake_service.route("POST", "/api/v1/feeds/search", {"success": True, "data": {"feeds": [
        {"id": "f1", "xsecToken": "tk1",
         "noteCard": {"displayTitle": "山姆特价", "user": {"userId": "u1"}}},
    ]}})
    fake_service.route("POST", "/api/v1/user/profile", {"success": True, "data": {"data": {
        "userBasicInfo": {"redId": "r1", "nickname": "山姆特价"},
        "feeds": [{"id": "f1", "xsecToken": "tk1", "noteCard": {"displayTitle": "山姆特价"}}],
    }}})
    fake_service.route("POST", "/api/v1/feeds/detail", {"success": True, "data": {"data": {"note": {
        "title": "山姆特价清单", "desc": "降价", "time": 1_763_000_000_000,
        "user": {"nickname": "山姆特价"},
        "imageList": [{"urlDefault": "https://img/1.webp"}, {"urlDefault": "https://img/2.webp"}],
    }}}})

    assert xhs_client.login_status()["data"]["is_logged_in"] is True
    assert [feed["id"] for feed in xhs_client.search("山姆特价", "综合")] == ["f1"]
    account = xhs_client.resolve("r1", "u1", "tk")
    assert account["nickname"] == "山姆特价"

    found = xhs_client.collect([{"id": "f1", "token": "tk1", "title": "山姆特价"}],
                               days=1, now=1_763_000_000)

    assert len(found) == 1
    assert found[0]["title"] == "山姆特价清单"
    assert found[0]["ts"] == 1_763_000_000
    assert found[0]["imgs"] == ["https://img/1.webp", "https://img/2.webp"]
    assert fake_service.calls("POST", "/api/v1/feeds/detail")[0]["body"] == {
        "feed_id": "f1", "xsec_token": "tk1",
    }
    assert fake_service.calls("POST", "/api/v1/feeds/search")[0]["body"] == {
        "keyword": "山姆特价", "filters": {"sort_by": "综合"},
    }


def test_llm_chat_against_openai_compatible_endpoint(fake_service, usage_module):
    fake_service.handle("POST", "/v1/chat/completions", lambda body, headers: (200, {
        "choices": [{"finish_reason": "stop",
                     "message": {"content": "识别完成"}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120,
                  "completion_tokens_details": {"reasoning_tokens": 8}},
    }))
    client = LLMClient(LLMProvider.OPENDESIGN, PROVIDER_SPECS[LLMProvider.OPENDESIGN],
                       api_key="sk-test", base_url=f"{fake_service.base}/v1", model="fake-model")

    content = client.chat([{"role": "user", "content": "x"}], max_tokens=64, purpose="vision")

    assert content == "识别完成"
    request = fake_service.calls("POST", "/v1/chat/completions")[0]
    assert request["headers"]["authorization"] == "Bearer sk-test"
    assert request["body"]["model"] == "fake-model"
    assert request["body"]["max_tokens"] == 64
    assert request["body"]["temperature"] == 0

    entry = json.loads(usage_module.USAGE_LOG.read_text(encoding="utf-8").splitlines()[0])
    assert entry["kind"] == "llm"
    assert entry["provider"] == "opendesign"
    assert entry["purpose"] == "vision"
    assert entry["total_tokens"] == 120
    assert entry["reasoning_tokens"] == 8
    assert usage_module.usage_totals()["llm_calls"] == 1


def test_llm_chat_retries_over_http(fake_service):
    attempts = []

    def handler(body, headers):
        attempts.append(body)
        if len(attempts) == 1:
            return 200, {"choices": [{"finish_reason": "length", "message": {"content": ""}}]}
        return 200, {"choices": [{"finish_reason": "stop", "message": {"content": "第二次"}}]}

    fake_service.handle("POST", "/v1/chat/completions", handler)
    client = LLMClient(LLMProvider.OPENDESIGN, PROVIDER_SPECS[LLMProvider.OPENDESIGN],
                       api_key="sk-test", base_url=f"{fake_service.base}/v1", model="fake-model")

    assert client.chat([{"role": "user", "content": "x"}], retries=1) == "第二次"
    assert len(attempts) == 2


def test_recognize_image_over_http(monkeypatch, tmp_path, fake_service, usage_module):
    """llm_chat 从环境变量建客户端 → 真实 HTTP → parse_json 清洗，全链路打通。"""
    monkeypatch.setenv("LLM_PROVIDER", "opendesign")
    monkeypatch.setenv("OPENDESIGN_API_KEY", "sk-test")
    monkeypatch.setenv("OPENDESIGN_BASE_URL", f"{fake_service.base}/v1")
    monkeypatch.setenv("OPENDESIGN_MODEL", "fake-model")
    fake_service.route("POST", "/v1/chat/completions", {"choices": [{
        "finish_reason": "stop",
        "message": {"content": json.dumps([
            {"product_name": "瑞士卷", "original_price": 99.9, "current_price": 49.9,
             "uncertain": False},
            {"product_name": "只看到现价", "original_price": None, "current_price": 59,
             "uncertain": True},
        ], ensure_ascii=False)},
    }], "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}})
    image = tmp_path / "promo.jpg"
    image.write_bytes(b"\xff\xd8\xff\xe0fake")

    items, error = vision.recognize_image(image)

    assert error is None
    assert items == [
        {"product_name": "瑞士卷", "original_price": 99.9, "current_price": 49.9,
         "uncertain": False},
        {"product_name": "只看到现价", "original_price": None, "current_price": 59.0,
         "uncertain": True},
    ]
    sent = fake_service.calls("POST", "/v1/chat/completions")[0]["body"]
    assert sent["max_tokens"] == 16384
    content = sent["messages"][0]["content"]
    assert content[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert usage_module.usage_totals()["llm_calls"] == 1


def test_refine_item_over_http(monkeypatch, fake_service, usage_module):
    monkeypatch.setenv("LLM_PROVIDER", "opendesign")
    monkeypatch.setenv("OPENDESIGN_API_KEY", "sk-test")
    monkeypatch.setenv("OPENDESIGN_BASE_URL", f"{fake_service.base}/v1")
    monkeypatch.setenv("OPENDESIGN_MODEL", "fake-model")
    monkeypatch.setenv("TENCENTCLOUD_WSA_APIKEY", "sk-wsa")
    monkeypatch.setenv("WSA_SEARCH_URL", f"{fake_service.base}/SearchPro")
    fake_service.route("POST", "/SearchPro", {"Response": {"Pages": [
        json.dumps({"title": "山姆瑞士卷 1kg", "passage": "原价 99.9 特价 49.9"},
                   ensure_ascii=False),
    ]}})
    fake_service.route("POST", "/v1/chat/completions", {"choices": [{
        "finish_reason": "stop",
        "message": {"content": json.dumps({
            "product_name": "山姆 瑞士卷 1kg", "description": "瑞士卷",
            "original_price": None, "current_price": None,
        }, ensure_ascii=False)},
    }], "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10}})
    item = {"product_name": "山姆 瑞士卷", "original_price": 99.9, "current_price": 49.9}

    result = search.refine_item(item)

    assert result["product_name"] == "山姆 瑞士卷 1kg"
    assert result["description"] == "瑞士卷"
    assert result["original_price"] == 99.9  # 价格不被搜索结果改写
    assert result["current_price"] == 49.9
    assert fake_service.calls("POST", "/SearchPro")[0]["headers"]["authorization"] == "Bearer sk-wsa"
    assert usage_module.usage_totals()["search_calls"] == 1
    assert usage_module.usage_totals()["llm_calls"] == 1


def test_feishu_send_against_fake_feishu(monkeypatch, fake_service):
    monkeypatch.setattr(notify, "FEISHU_BASE", f"{fake_service.base}/open-apis")
    monkeypatch.setenv("FEISHU_APP_ID", "cli_x")
    monkeypatch.setenv("FEISHU_APP_SECRET", "secret")
    monkeypatch.setenv("FEISHU_CHAT_ID", "oc_x")
    fake_service.route("POST", "/open-apis/auth/v3/tenant_access_token/internal",
                       {"tenant_access_token": "t-1"})
    fake_service.route("POST", "/open-apis/im/v1/messages", {"code": 0})

    assert notify.feishu_send("山姆降价摘要") is True

    auth = fake_service.calls("POST", "/open-apis/auth/v3/tenant_access_token/internal")[0]
    assert auth["body"] == {"app_id": "cli_x", "app_secret": "secret"}
    message = fake_service.calls("POST", "/open-apis/im/v1/messages")[0]
    assert message["query"] == "receive_id_type=chat_id"
    assert message["headers"]["authorization"] == "Bearer t-1"
    assert message["body"]["receive_id"] == "oc_x"
    assert json.loads(message["body"]["content"]) == {"text": "山姆降价摘要"}


def test_feishu_send_reports_auth_failure(monkeypatch, fake_service):
    monkeypatch.setattr(notify, "FEISHU_BASE", f"{fake_service.base}/open-apis")
    monkeypatch.setenv("FEISHU_APP_ID", "cli_x")
    monkeypatch.setenv("FEISHU_APP_SECRET", "secret")
    monkeypatch.setenv("FEISHU_CHAT_ID", "oc_x")
    fake_service.route("POST", "/open-apis/auth/v3/tenant_access_token/internal",
                       {"code": 999, "msg": "app not found"})

    assert notify.feishu_send("摘要") is False
    assert fake_service.calls("POST", "/open-apis/im/v1/messages") == []


def test_parse_json_of_model_reply_over_http(fake_service):
    fake_service.route("POST", "/v1/chat/completions", {"choices": [{
        "finish_reason": "stop",
        "message": {"content": "好的：\n```json\n[{\"product_name\": \"瑞士卷\"}]\n```"},
    }]})
    client = LLMClient(LLMProvider.OPENDESIGN, PROVIDER_SPECS[LLMProvider.OPENDESIGN],
                       api_key="sk-test", base_url=f"{fake_service.base}/v1", model="fake-model")

    assert parse_json(client.chat([{"role": "user", "content": "x"}])) == [
        {"product_name": "瑞士卷"},
    ]
