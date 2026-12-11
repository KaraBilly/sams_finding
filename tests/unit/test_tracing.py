"""sams/tracing.py：是否启用追踪、base64 脱敏、usage 映射。"""

import sys
import types

from sams.tracing import langfuse_enabled, scrub_base64, start_generation, trace_usage


def test_langfuse_disabled_without_keys():
    assert langfuse_enabled() is False


def test_langfuse_disabled_with_partial_keys(monkeypatch):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk")

    assert langfuse_enabled() is False


def test_langfuse_enabled_with_both_keys(monkeypatch):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk")

    assert langfuse_enabled() is True


def test_scrub_base64_replaces_inline_images():
    messages = [{
        "role": "user",
        "content": [
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAAA", "detail": "high"}},
            {"type": "text", "text": "识别价格"},
        ],
    }]

    scrubbed = scrub_base64(messages)

    assert scrubbed == [{
        "role": "user",
        "content": [
            {"type": "image_url", "image_url": {"url": "<base64 图片>", "detail": "high"}},
            {"type": "text", "text": "识别价格"},
        ],
    }]
    assert messages[0]["content"][0]["image_url"]["url"].startswith("data:")  # 原对象不改


def test_scrub_base64_keeps_other_values():
    assert scrub_base64("普通文本") == "普通文本"
    assert scrub_base64(5) == 5
    assert scrub_base64(None) is None
    assert scrub_base64(True) is True


def test_trace_usage_maps_openai_usage():
    usage = {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30,
             "completion_tokens_details": {"reasoning_tokens": 12}}

    assert trace_usage(usage) == {"input": 10, "output": 20, "total": 30, "reasoning": 12}


def test_trace_usage_defaults_missing_fields_to_zero():
    assert trace_usage({}) == {"input": 0, "output": 0, "total": 0}
    assert trace_usage({"completion_tokens_details": None}) == {"input": 0, "output": 0, "total": 0}


def test_trace_usage_omits_zero_reasoning():
    usage = {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3,
             "completion_tokens_details": {"reasoning_tokens": 0}}

    assert "reasoning" not in trace_usage(usage)


def test_start_generation_is_noop_when_disabled():
    assert start_generation("vision", "m", [{"role": "user", "content": "x"}], {}) is None


def test_start_generation_uses_langfuse_client(monkeypatch):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk")
    captured = {}

    class FakeClient:
        def start_observation(self, **kwargs):
            captured.update(kwargs)
            return "generation"

    monkeypatch.setitem(sys.modules, "langfuse", types.SimpleNamespace(get_client=lambda: FakeClient()))

    result = start_generation(
        "vision", "m",
        [{"role": "user", "content": "data:image/png;base64,xx"}],
        {"max_tokens": 16384},
    )

    assert result == "generation"
    assert captured["as_type"] == "generation"
    assert captured["name"] == "vision"
    assert captured["model"] == "m"
    assert captured["input"] == [{"role": "user", "content": "<base64 图片>"}]
    assert captured["model_parameters"] == {"max_tokens": 16384}
