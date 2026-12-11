"""sams/notify.py：飞书发送与文本摘要。"""

import json

import pytest

from sams import notify
from sams.utils import fmt_ts

NOW = 1_763_000_000
WINDOW_START = NOW - 86400
SHORT = fmt_ts(NOW, "%m-%d %H:%M")
WINDOW = fmt_ts(WINDOW_START)
STATS = [
    {"tag": "A", "label": "账号 山姆特价", "new_posts": 3, "hits": 2, "items": 1},
    {"tag": "K1", "label": "关键词「山姆特价」前6篇", "new_posts": 1, "hits": 1, "items": 0},
]


@pytest.fixture
def feishu_env(monkeypatch):
    monkeypatch.setenv("FEISHU_APP_ID", "cli_x")
    monkeypatch.setenv("FEISHU_APP_SECRET", "secret")
    monkeypatch.setenv("FEISHU_CHAT_ID", "oc_x")


@pytest.fixture
def fake_feishu(monkeypatch):
    calls = []

    def fake_post(url, payload, headers, timeout):
        calls.append({"url": url, "payload": payload, "headers": headers, "timeout": timeout})
        if "tenant_access_token" in url:
            return {"tenant_access_token": "t-123"}
        return {"code": 0}

    monkeypatch.setattr(notify, "http_post_json", fake_post)
    return calls


@pytest.mark.parametrize("missing", ["FEISHU_APP_ID", "FEISHU_APP_SECRET", "FEISHU_CHAT_ID"])
def test_feishu_send_skips_when_unconfigured(monkeypatch, missing):
    monkeypatch.setenv("FEISHU_APP_ID", "cli_x")
    monkeypatch.setenv("FEISHU_APP_SECRET", "secret")
    monkeypatch.setenv("FEISHU_CHAT_ID", "oc_x")
    monkeypatch.delenv(missing)
    monkeypatch.setattr(notify, "http_post_json",
                        lambda *a, **k: pytest.fail("未配置完整时不应发请求"))

    assert notify.feishu_send("摘要") is False


def test_feishu_send_posts_text_message(feishu_env, fake_feishu):
    assert notify.feishu_send("山姆降价摘要") is True

    auth, message = fake_feishu
    assert auth["url"] == "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
    assert auth["payload"] == {"app_id": "cli_x", "app_secret": "secret"}
    assert auth["timeout"] == 30
    assert message["url"] == "https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type=chat_id"
    assert message["headers"] == {"Authorization": "Bearer t-123"}
    assert message["payload"]["receive_id"] == "oc_x"
    assert message["payload"]["msg_type"] == "text"
    assert json.loads(message["payload"]["content"]) == {"text": "山姆降价摘要"}


def test_feishu_send_returns_false_without_token(feishu_env, monkeypatch):
    monkeypatch.setattr(notify, "http_post_json",
                        lambda url, payload, headers, timeout: {"code": 999, "msg": "app not found"})

    assert notify.feishu_send("摘要") is False


def test_feishu_send_returns_false_on_request_error(feishu_env, monkeypatch):
    def boom(url, payload, headers, timeout):
        raise RuntimeError("HTTP 500：boom")

    monkeypatch.setattr(notify, "http_post_json", boom)

    assert notify.feishu_send("摘要") is False


def test_build_summary_without_items():
    summary = notify.build_summary(NOW, WINDOW_START, STATS, [])

    assert summary == f"山姆降价监控 {SHORT}：本次无降价（窗口 {WINDOW} 起，A 2篇 / K1 1篇）"


def test_build_summary_lists_ranked_items(item_factory):
    items = [
        item_factory(name="小降", original=100, current=90),
        item_factory(name="大降", original=100, current=40),
        item_factory(name=None, original=99.9, current=49.9),
    ]

    summary = notify.build_summary(NOW, WINDOW_START, STATS, items)
    lines = summary.splitlines()

    assert lines[0] == f"山姆降价监控 {SHORT}"
    assert lines[1] == f"窗口：{WINDOW} ~ {fmt_ts(NOW)}"
    assert lines[2] == "命中：A 2篇 / K1 1篇，共 3 件降价商品"
    assert lines[3] == ""
    assert lines[4] == "1. 大降 ¥100→¥40 降 60% 立省¥60"
    assert lines[5] == "2. 待核实 ¥99.9→¥49.9 降 50% 立省¥50"
    assert lines[6] == "3. 小降 ¥100→¥90 降 10% 立省¥10"


def test_build_summary_truncates_after_ten_items(item_factory):
    items = [item_factory(name=f"商品{index}", original=100, current=100 - index)
             for index in range(1, 13)]

    summary = notify.build_summary(NOW, WINDOW_START, STATS, items)
    lines = summary.splitlines()

    assert len([line for line in lines if line.startswith(("1.", "2.", "10."))]) == 3
    assert not any(line.startswith("11.") for line in lines)
    assert lines[-1] == "… 另有 2 件见清单"
