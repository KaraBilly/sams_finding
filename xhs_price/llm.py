"""混元模型调用的公共部分：接入配置、请求、空响应重试、回复 JSON 解析。

视觉识别（tencent_vision）和商品名校准（product_analyzer）共用同一套
TokenHub 接入点 / 模型 / API Key，以及「从回复文本里取出 JSON」的解析逻辑。

接入点为 OpenAI 兼容接口（默认 ``https://tokenhub.tencentmaas.com/v1``），
鉴权：``Authorization: Bearer <TOKENHUB_API_KEY>``。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any

from langchain_openai import ChatOpenAI

from .models import VisionProduct

# 广州（中国大陆）接入点；新加坡为 https://tokenhub-intl.tencentmaas.com/v1
DEFAULT_BASE_URL = "https://tokenhub.tencentmaas.com/v1"
DEFAULT_MODEL = "hy4-flash"
# hy4-flash 是推理模型：reasoning 可能吃掉上千 token，content 为空时的重试次数
EMPTY_RETRIES = 2


class LlmError(RuntimeError):
    """模型调用失败或始终返回空内容。"""


@dataclass(frozen=True)
class LlmConfig:
    api_key: str
    base_url: str
    model: str

    @property
    def available(self) -> bool:
        return bool(self.api_key)


def load_config(
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
) -> LlmConfig:
    """读取接入配置：显式参数优先，其次环境变量，最后默认值。"""
    return LlmConfig(
        api_key=(api_key or os.getenv("TOKENHUB_API_KEY") or "").strip(),
        base_url=(base_url or os.getenv("HUNYUAN_BASE_URL") or DEFAULT_BASE_URL).strip(),
        model=(model or os.getenv("HUNYUAN_MODEL") or DEFAULT_MODEL).strip(),
    )


def build_chat(
    config: LlmConfig, *, max_tokens: int, timeout: float = 60
) -> ChatOpenAI | None:
    """创建模型客户端；未配置 API Key 时返回 None，由调用方决定如何降级。"""
    if not config.available:
        return None
    return ChatOpenAI(
        model=config.model,
        api_key=config.api_key,
        base_url=config.base_url,
        timeout=timeout,
        temperature=0.0,
        max_tokens=max_tokens,
    )


def chat_text(chat: ChatOpenAI, messages: list[Any]) -> str:
    """调用模型并返回非空文本。

    空响应最多重试 EMPTY_RETRIES 次；调用异常或始终为空时抛出 LlmError。
    """
    for _ in range(EMPTY_RETRIES + 1):
        try:
            text = response_text(chat.invoke(messages))
        except Exception as exc:  # noqa: BLE001 - 网络 / SDK 异常统一包装
            raise LlmError(f"混元接口调用失败：{exc}") from exc
        if text.strip():
            return text
    raise LlmError("混元响应缺少文本内容（reasoning 可能耗尽 max_tokens）")


def response_text(response: Any) -> str:
    """取出模型回复中的文本；内容块列表则拼接其中的文本。"""
    content = getattr(response, "content", None)
    if isinstance(content, list):
        return "".join(
            part.get("text", "") if isinstance(part, dict) else str(part)
            for part in content
        )
    return content if isinstance(content, str) else ""


def parse_json(text: str) -> dict | list | None:
    """从模型回复里取出 JSON（对象或数组，可能被 Markdown 代码块或说明文字包裹）。"""
    text = (text or "").strip()
    if not text:
        return None
    # 去掉可能的 ```json ... ``` 包裹
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:].strip()
        text = text.rstrip("`").strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        # 回复里夹带说明文字时，先取 [ ... ]，再退回 { ... }
        match = re.search(r"\[.*\]", text, re.DOTALL) or re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            return None
        try:
            data = json.loads(match.group())
        except json.JSONDecodeError:
            return None
    return data if isinstance(data, (dict, list)) else None


def parse_products(parsed: dict | list | None) -> list[VisionProduct]:
    """把解析出的 JSON 归一化成商品列表（单个对象视为单商品，忽略非对象项）。"""
    if isinstance(parsed, dict):
        items: list[Any] = [parsed]
    elif isinstance(parsed, list):
        items = parsed
    else:
        return []
    return [parse_product(item) for item in items if isinstance(item, dict)]


def parse_product(item: dict) -> VisionProduct:
    return VisionProduct(
        product_name=clean_str(item.get("product_name")),
        description=clean_str(item.get("description")),
        original_price=to_float(item.get("original_price")),
        current_price=to_float(item.get("current_price")),
    )


def clean_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def to_float(value: object) -> float | None:
    """把模型返回的价格转成 float；null / 非数字 / 布尔值一律视为未识别。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text or text.lower() in {"null", "none", "nan"}:
            return None
        try:
            return float(text)
        except ValueError:
            return None
    return None
