"""Langfuse 追踪：密钥齐全才导入 langfuse，未配置时全部函数都是空操作。"""

from __future__ import annotations

import os


def langfuse_enabled() -> bool:
    """密钥齐全才追踪；未配置时脚本不导入 langfuse。"""
    return bool(os.getenv("LANGFUSE_PUBLIC_KEY") and os.getenv("LANGFUSE_SECRET_KEY"))


def scrub_base64(value):
    """追踪输入里把内联 base64 图片换成占位符，避免整张图上传到 Langfuse。"""
    if isinstance(value, str):
        return "<base64 图片>" if value.startswith("data:") else value
    if isinstance(value, dict):
        return {key: scrub_base64(item) for key, item in value.items()}
    if isinstance(value, list):
        return [scrub_base64(item) for item in value]
    return value


def start_generation(purpose: str, model: str, messages: list[dict], params: dict):
    """开一次 LLM 调用的 generation 观察；未启用追踪时返回 None。"""
    if not langfuse_enabled():
        return None
    from langfuse import get_client

    return get_client().start_observation(
        as_type="generation",
        name=purpose,
        model=model,
        input=scrub_base64(messages),
        model_parameters=params,
    )


def trace_usage(usage: dict) -> dict:
    """把 OpenAI 风格 usage 映射成 Langfuse 的 usage_details。"""
    details = {
        "input": usage.get("prompt_tokens") or 0,
        "output": usage.get("completion_tokens") or 0,
        "total": usage.get("total_tokens") or 0,
    }
    reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
    if reasoning:
        details["reasoning"] = reasoning
    return details
