"""sams/llm.py：LLM_PROVIDER 选服务、from_env 校验、chat 调用与重试。"""

import pytest

from sams import llm as llm_module
from sams.llm import LLMClient, LLMProvider, PROVIDER_SPECS, llm_chat


class FakeGeneration:
    def __init__(self):
        self.updates = []
        self.ended = False

    def update(self, **kwargs):
        self.updates.append(kwargs)

    def end(self):
        self.ended = True


def make_client(**overrides):
    kwargs = {
        "provider": LLMProvider.OPENDESIGN,
        "spec": PROVIDER_SPECS[LLMProvider.OPENDESIGN],
        "api_key": "k",
        "base_url": "https://api/v1",
        "model": "m",
    }
    kwargs.update(overrides)
    return LLMClient(**kwargs)


def reply(content="hi", finish_reason="stop", usage=None):
    return {
        "choices": [{"finish_reason": finish_reason, "message": {"content": content}}],
        "usage": usage or {},
    }


def patch_chat(monkeypatch, responses, generation=None):
    """把 http_post_json / start_generation / log_usage 换成记录器。"""
    calls, logged = [], []

    def fake_post(url, payload, headers, timeout):
        calls.append({"url": url, "payload": payload, "headers": headers, "timeout": timeout})
        result = responses.pop(0) if isinstance(responses, list) else responses
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(llm_module, "http_post_json", fake_post)
    monkeypatch.setattr(llm_module, "start_generation", lambda *args, **kwargs: generation)
    monkeypatch.setattr(llm_module, "log_usage", logged.append)
    return calls, logged


def test_provider_enum_values():
    assert LLMProvider.HUNYUAN.name_value == "hunyuan"
    assert LLMProvider.OPENDESIGN.name_value == "opendesign"
    assert set(PROVIDER_SPECS) == set(LLMProvider)


def test_from_env_uses_hunyuan_defaults(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "hunyuan")
    monkeypatch.setenv("TOKENHUB_API_KEY", "key")

    client = LLMClient.from_env()

    assert client.provider is LLMProvider.HUNYUAN
    assert client.api_key == "key"
    assert client.base_url == "https://tokenhub.tencentmaas.com/v1"
    assert client.model == "hy4-flash"
    assert client.reasoning_effort == ""


def test_from_env_reads_overrides_and_strips_trailing_slash(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "HunYuan")
    monkeypatch.setenv("TOKENHUB_API_KEY", "key")
    monkeypatch.setenv("HUNYUAN_BASE_URL", "https://intl/v1/")
    monkeypatch.setenv("HUNYUAN_MODEL", "hy4-pro")
    monkeypatch.setenv("HUNYUAN_REASONING_EFFORT", "low")

    client = LLMClient.from_env()

    assert client.provider is LLMProvider.HUNYUAN
    assert client.base_url == "https://intl/v1"
    assert client.model == "hy4-pro"
    assert client.reasoning_effort == "low"


def test_from_env_reads_opendesign_values(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "opendesign")
    monkeypatch.setenv("OPENDESIGN_API_KEY", "key")
    monkeypatch.setenv("OPENDESIGN_BASE_URL", "https://od/v1")
    monkeypatch.setenv("OPENDESIGN_MODEL", "gpt-x")

    client = LLMClient.from_env()

    assert client.provider is LLMProvider.OPENDESIGN
    assert (client.api_key, client.base_url, client.model) == ("key", "https://od/v1", "gpt-x")


def test_from_env_rejects_unknown_provider(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")

    with pytest.raises(RuntimeError, match="LLM_PROVIDER 必须是 hunyuan / opendesign 之一，当前为 openai"):
        LLMClient.from_env()


def test_from_env_rejects_missing_provider():
    with pytest.raises(RuntimeError, match="（未配置）"):
        LLMClient.from_env()


@pytest.mark.parametrize("missing", ["OPENDESIGN_API_KEY", "OPENDESIGN_BASE_URL", "OPENDESIGN_MODEL"])
def test_from_env_requires_every_opendesign_value(monkeypatch, missing):
    monkeypatch.setenv("LLM_PROVIDER", "opendesign")
    monkeypatch.setenv("OPENDESIGN_API_KEY", "key")
    monkeypatch.setenv("OPENDESIGN_BASE_URL", "https://od/v1")
    monkeypatch.setenv("OPENDESIGN_MODEL", "gpt-x")
    monkeypatch.delenv(missing)

    with pytest.raises(RuntimeError, match=f"未配置 {missing}（LLM_PROVIDER=opendesign）"):
        LLMClient.from_env()


def test_chat_posts_openai_payload_and_returns_content(monkeypatch):
    calls, logged = patch_chat(monkeypatch, reply(usage={"prompt_tokens": 3, "completion_tokens": 4,
                                                         "total_tokens": 7}))
    messages = [{"role": "user", "content": "x"}]

    assert make_client().chat(messages, max_tokens=64, purpose="vision") == "hi"

    assert calls[0]["url"] == "https://api/v1/chat/completions"
    assert calls[0]["payload"] == {"model": "m", "temperature": 0, "max_tokens": 64, "messages": messages}
    assert calls[0]["headers"] == {"Authorization": "Bearer k"}
    assert calls[0]["timeout"] == 240
    assert logged[0]["kind"] == "llm"
    assert logged[0]["provider"] == "opendesign"
    assert logged[0]["model"] == "m"
    assert logged[0]["purpose"] == "vision"
    assert logged[0]["prompt_tokens"] == 3
    assert logged[0]["total_tokens"] == 7


def test_chat_includes_reasoning_effort_only_when_configured(monkeypatch):
    calls, _ = patch_chat(monkeypatch, reply())

    make_client().chat([{"role": "user", "content": "x"}])
    assert "reasoning_effort" not in calls[0]["payload"]

    make_client(reasoning_effort="high").chat([{"role": "user", "content": "x"}])
    assert calls[1]["payload"]["reasoning_effort"] == "high"


def test_chat_joins_list_content(monkeypatch):
    patch_chat(monkeypatch, reply(content=[{"type": "text", "text": "a"},
                                           {"type": "text", "text": "b"}, "c"]))

    assert make_client().chat([{"role": "user", "content": "x"}]) == "abc"


def test_chat_retries_until_content_arrives(monkeypatch):
    calls, _ = patch_chat(monkeypatch, [reply(content=""), reply(content="ok")])

    assert make_client().chat([{"role": "user", "content": "x"}], retries=2) == "ok"
    assert len(calls) == 2


def test_chat_raises_after_exhausting_retries(monkeypatch):
    calls, _ = patch_chat(monkeypatch, reply(content="   "))

    with pytest.raises(RuntimeError, match="opendesign 响应缺少文本内容"):
        make_client().chat([{"role": "user", "content": "x"}], retries=2)
    assert len(calls) == 3


def test_chat_hints_when_reasoning_ate_max_tokens(monkeypatch):
    patch_chat(monkeypatch, reply(content="", finish_reason="length"))

    with pytest.raises(RuntimeError) as excinfo:
        make_client().chat([{"role": "user", "content": "x"}], retries=0)

    message = str(excinfo.value)
    assert "max_tokens" in message
    assert "OPENDESIGN_REASONING_EFFORT" in message


def test_chat_treats_missing_choices_as_empty(monkeypatch):
    patch_chat(monkeypatch, {"usage": {}})

    with pytest.raises(RuntimeError, match="响应缺少文本内容"):
        make_client().chat([{"role": "user", "content": "x"}], retries=0)


def test_chat_reports_generation_to_tracing(monkeypatch):
    generation = FakeGeneration()
    captured = {}

    def fake_start(purpose, model, messages, params):
        captured.update(purpose=purpose, model=model, messages=messages, params=params)
        return generation

    monkeypatch.setattr(llm_module, "start_generation", fake_start)
    monkeypatch.setattr(llm_module, "http_post_json",
                        lambda *a, **k: reply(usage={"prompt_tokens": 3, "completion_tokens": 4,
                                                     "total_tokens": 7}))
    monkeypatch.setattr(llm_module, "log_usage", lambda entry: None)
    messages = [{"role": "user", "content": "x"}]

    make_client().chat(messages, max_tokens=64, purpose="vision")

    assert captured["purpose"] == "vision"
    assert captured["model"] == "m"
    assert captured["messages"] == messages
    assert captured["params"] == {"temperature": 0, "max_tokens": 64}  # model / messages 不重复上报
    assert generation.updates == [{"output": "hi",
                                   "usage_details": {"input": 3, "output": 4, "total": 7}}]
    assert generation.ended


def test_chat_logs_error_and_closes_generation(monkeypatch):
    generation = FakeGeneration()
    calls, logged = patch_chat(monkeypatch, [RuntimeError("HTTP 500：oops")], generation=generation)

    with pytest.raises(RuntimeError, match="HTTP 500：oops"):
        make_client().chat([{"role": "user", "content": "x"}], retries=2)

    assert len(calls) == 1  # 网络/协议错误不重试
    assert logged[0]["kind"] == "llm_error"
    assert logged[0]["error"] == "HTTP 500：oops"
    assert generation.updates == [{"level": "ERROR", "status_message": "HTTP 500：oops"}]
    assert generation.ended


def test_llm_chat_builds_client_from_env(monkeypatch):
    captured = {}

    class Recorder:
        @classmethod
        def from_env(cls):
            captured["from_env"] = True
            return cls()

        def chat(self, messages, max_tokens=4096, retries=2, purpose="chat"):
            captured.update(messages=messages, max_tokens=max_tokens, retries=retries, purpose=purpose)
            return "ok"

    monkeypatch.setattr(llm_module, "LLMClient", Recorder)
    messages = [{"role": "user", "content": "x"}]

    assert llm_chat(messages, max_tokens=8, retries=1, purpose="refine") == "ok"
    assert captured == {"from_env": True, "messages": messages, "max_tokens": 8,
                        "retries": 1, "purpose": "refine"}
