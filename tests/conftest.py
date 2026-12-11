"""测试公共夹具：环境变量隔离、路径重定向、状态与数据工厂。"""

from __future__ import annotations

import types
import urllib.parse
import urllib.request

import pytest

# 会被被测代码读取的环境变量：每个用例开始前清空，避免本机 .env / 导出变量干扰
ENV_VARS = (
    "LLM_PROVIDER",
    "TOKENHUB_API_KEY", "HUNYUAN_BASE_URL", "HUNYUAN_MODEL", "HUNYUAN_REASONING_EFFORT",
    "OPENDESIGN_API_KEY", "OPENDESIGN_BASE_URL", "OPENDESIGN_MODEL",
    "OPENDESIGN_REASONING_EFFORT",
    "TENCENTCLOUD_WSA_APIKEY", "WSA_SEARCH_URL",
    "FEISHU_APP_ID", "FEISHU_APP_SECRET", "FEISHU_CHAT_ID",
    "SMTP_HOST", "SMTP_PORT", "SMTP_SSL", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM", "SMTP_TO",
    "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL",
    "XHS_MCP_BASE_URL", "OLLAMA_URL", "OLLAMA_TRIAGE_MODEL",
    "SAMS_SOURCES_FILE", "SAMS_DATA_DIR", "SAMS_OUT_DIR", "SAMS_WORK_DIR",
)

NOW = 1_763_000_000  # 固定「现在」，避免时间相关断言漂移
WINDOW_START = NOW - 86400


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ENV_VARS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def block_external_network(monkeypatch):
    """只放行本机回环地址：集成测试用本地假服务，其余一律不许发真实请求。"""
    real_urlopen = urllib.request.urlopen

    def guarded(url, *args, **kwargs):
        target = url.full_url if isinstance(url, urllib.request.Request) else url
        if urllib.parse.urlsplit(target).hostname not in ("127.0.0.1", "localhost", "::1"):
            raise AssertionError(f"测试不应访问外部网络：{target}")
        return real_urlopen(url, *args, **kwargs)

    monkeypatch.setattr(urllib.request, "urlopen", guarded)


@pytest.fixture(autouse=True)
def isolate_usage_log(monkeypatch, tmp_path):
    """任何用例都不许写进项目里的 data/usage.jsonl。"""
    from sams import usage

    monkeypatch.setattr(usage, "USAGE_LOG", tmp_path / "usage.jsonl")


@pytest.fixture
def usage_module(monkeypatch):
    """真实的 usage 模块：日志已由 isolate_usage_log 重定向，这里只把计数归零。"""
    from sams import usage

    monkeypatch.setattr(usage, "_totals", {key: 0 for key in usage._totals})
    return usage


@pytest.fixture
def state_factory():
    """构造一份完整的 MonitorState，缺的键都补成空值。"""

    def make(**overrides):
        state = {
            "now": NOW,
            "window_start": WINDOW_START,
            "mode": "冷启动（回看 24 小时）",
            "work": "",
            "sources": [],
            "raw": {},
            "fetch_errors": [],
            "posts": [],
            "expected_images": 0,
            "images": {},
            "items": [],
            "pending": [],
            "vision_failed": 0,
            "hit_posts": [],
            "source_stats": [],
            "html_path": "",
            "summary": "",
            "notified": False,
            "mailed": False,
            "refine": True,
            "notify": True,
            "max_images": 6,
        }
        state.update(overrides)
        return state

    return make


@pytest.fixture
def rec_factory():
    """构造一条抓取结果（fetch_source / collect 的返回形态）。"""

    def make(post_id="p1", ts=NOW - 10, title="", desc="", imgs=None, token="tk"):
        return {
            "id": post_id,
            "token": token,
            "title": title,
            "desc": desc,
            "time": "2026-12-11 09:00",
            "ts": ts,
            "user": "山姆特价",
            "imgs": list(imgs or []),
        }

    return make


@pytest.fixture
def item_factory():
    """构造一条降价商品条目（node_recognize 的输出形态）。

    价格不全时不给 saved / drop_pct，与 recognize_image → pending 的真实形态一致。
    """

    def make(name="瑞士卷", original=100.0, current=50.0, **extra):
        item = {
            "product_name": name,
            "original_price": original,
            "current_price": current,
            "uncertain": False,
            "post_id": "p1",
            "source_label": "账号 A",
            "post_title": "山姆特价",
            "post_time": "2026-12-11 09:00",
            "url": "https://www.xiaohongshu.com/explore/p1?xsec_token=tk",
            "image": "/tmp/p1_0.jpg",
        }
        if original is not None and current is not None:
            item["saved"] = round(original - current, 2)
            item["drop_pct"] = (original - current) / original * 100
        item.update(extra)
        return item

    return make


class FakeLLMClient:
    """node_init / runner 只读这几个属性，不发请求。"""

    provider = types.SimpleNamespace(name_value="fake")
    spec = types.SimpleNamespace(key_env="FAKE_API_KEY")
    api_key = "fake-key"
    base_url = "http://fake/v1"
    model = "fake-model"

    @classmethod
    def from_env(cls):
        return cls()


@pytest.fixture
def fake_llm_client():
    return FakeLLMClient
