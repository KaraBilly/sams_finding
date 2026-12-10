"""LLM 层：OpenAI 兼容的 chat/completions 客户端，用哪个服务由 LLM_PROVIDER 枚举决定。"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from enum import Enum

from .tracing import start_generation, trace_usage
from .usage import log_usage
from .utils import fmt_ts, http_post_json


class LLMProvider(str, Enum):
    """LLM 服务提供方：由 .env 的 LLM_PROVIDER 指定枚举名，不做任何回退。"""

    HUNYUAN = "hunyuan"
    OPENDESIGN = "opendesign"

    @property
    def name_value(self) -> str:
        return self.name.lower()


@dataclass(frozen=True)
class ProviderSpec:
    """一个提供方对应的 .env 变量名；base/model 无默认值时必须显式配置。"""

    key_env: str
    base_env: str
    model_env: str
    base_default: str = ""
    model_default: str = ""
    effort_env: str = ""


PROVIDER_SPECS = {
    LLMProvider.HUNYUAN: ProviderSpec(
        key_env="TOKENHUB_API_KEY",
        base_env="HUNYUAN_BASE_URL",
        model_env="HUNYUAN_MODEL",
        base_default="https://tokenhub.tencentmaas.com/v1",
        model_default="hy4-flash",
        effort_env="HUNYUAN_REASONING_EFFORT",
    ),
    LLMProvider.OPENDESIGN: ProviderSpec(
        key_env="OPENDESIGN_API_KEY",
        base_env="OPENDESIGN_BASE_URL",
        model_env="OPENDESIGN_MODEL",
        effort_env="OPENDESIGN_REASONING_EFFORT",
    ),
}


class LLMClient:
    """OpenAI 兼容的 chat/completions 客户端；用哪个服务完全由 LLM_PROVIDER 决定。"""

    def __init__(self, provider: LLMProvider, spec: ProviderSpec,
                 api_key: str, base_url: str, model: str, reasoning_effort: str = ""):
        self.provider = provider
        self.spec = spec
        self.api_key = api_key
        self.base_url = base_url
        self.model = model
        self.reasoning_effort = reasoning_effort

    @classmethod
    def from_env(cls) -> "LLMClient":
        """按 LLM_PROVIDER 取配置；枚举非法或 key/base/model 缺失都直接报错，不回退。"""
        raw = os.getenv("LLM_PROVIDER", "").strip().lower()
        try:
            provider = LLMProvider[raw.upper()]
        except KeyError:
            valid = " / ".join(p.name_value for p in LLMProvider)
            raise RuntimeError(
                f"LLM_PROVIDER 必须是 {valid} 之一，当前为 {raw or '（未配置）'}"
            ) from None
        spec = PROVIDER_SPECS[provider]
        values = {}
        for label, env_name, default in (
            ("key", spec.key_env, ""),
            ("base", spec.base_env, spec.base_default),
            ("model", spec.model_env, spec.model_default),
        ):
            value = (os.getenv(env_name) or default).strip().rstrip("/")
            if not value:
                raise RuntimeError(
                    f"未配置 {env_name}（LLM_PROVIDER={provider.name_value}）"
                )
            values[label] = value
        effort = os.getenv(spec.effort_env, "").strip() if spec.effort_env else ""
        return cls(provider, spec, values["key"], values["base"], values["model"], effort)

    def chat(self, messages: list[dict], max_tokens: int = 4096, retries: int = 2,
             purpose: str = "chat") -> str:
        """调用 chat/completions；空响应重试，reasoning 可能吃光 max_tokens。"""
        payload = {
            "model": self.model,
            "temperature": 0,
            "max_tokens": max_tokens,
            "messages": messages,
        }
        if self.reasoning_effort:
            payload["reasoning_effort"] = self.reasoning_effort
        finish_reason = ""
        for _ in range(retries + 1):
            generation = start_generation(
                purpose,
                self.model,
                messages,
                {key: value for key, value in payload.items() if key not in ("model", "messages")},
            )
            try:
                data = http_post_json(
                    f"{self.base_url}/chat/completions",
                    payload,
                    {"Authorization": f"Bearer {self.api_key}"},
                    timeout=240,
                )
            except RuntimeError as exc:
                if generation:
                    generation.update(level="ERROR", status_message=str(exc)[:300])
                    generation.end()
                log_usage({
                    "kind": "llm_error",
                    "time": fmt_ts(time.time(), "%Y-%m-%d %H:%M:%S"),
                    "provider": self.provider.name_value,
                    "model": self.model,
                    "purpose": purpose,
                    "error": str(exc)[:300],
                })
                raise
            usage = data.get("usage") or {}
            log_usage({
                "kind": "llm",
                "time": fmt_ts(time.time(), "%Y-%m-%d %H:%M:%S"),
                "provider": self.provider.name_value,
                "model": self.model,
                "purpose": purpose,
                "prompt_tokens": usage.get("prompt_tokens"),
                "completion_tokens": usage.get("completion_tokens"),
                "reasoning_tokens": (usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
                "total_tokens": usage.get("total_tokens"),
            })
            choices = data.get("choices") or []
            finish_reason = choices[0].get("finish_reason") or "" if choices else ""
            content = (choices[0].get("message") or {}).get("content") if choices else ""
            if isinstance(content, list):
                content = "".join(
                    part.get("text", "") if isinstance(part, dict) else str(part)
                    for part in content
                )
            if generation:
                generation.update(output=content, usage_details=trace_usage(usage))
                generation.end()
            if isinstance(content, str) and content.strip():
                return content
        hint = ""
        if finish_reason == "length":
            hint = ("：reasoning 吃光了 max_tokens，"
                    f"请调大 max_tokens 或配置 {self.spec.effort_env}（如 low）")
        raise RuntimeError(f"{self.provider.name_value} 响应缺少文本内容{hint}")


def llm_chat(messages: list[dict], max_tokens: int = 4096, retries: int = 2,
             purpose: str = "chat") -> str:
    return LLMClient.from_env().chat(
        messages, max_tokens=max_tokens, retries=retries, purpose=purpose
    )
