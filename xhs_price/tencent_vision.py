"""视觉识别：用混元 hy4-flash 读出图片里的山姆商品、原价与特价。

把本地图片编码成 Base64 data URL，连同识别 prompt 一起发给模型
（OpenAI Chat Completions 协议的 ``image_url`` 内容块，detail=high 适合识别价签小字），
模型直接返回商品 JSON。

规则：商品名只抄录图片上明确可见的文字，价格只以图片为依据，不得猜测或编造。
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from langchain_core.messages import HumanMessage

from .llm import (
    LlmError,
    build_chat,
    chat_text,
    load_config,
    parse_json,
    parse_products,
)
from .models import VisionProduct

DEFAULT_MAX_TOKENS = 4096  # 预算太小会被 reasoning 吃光，导致 content 为空
DEFAULT_DETAIL = "high"

_MIME_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
}

RECOGNIZE_PROMPT = (
    "请识别图片中的山姆商品，并严格按照以下 JSON 格式返回结果。\n\n"
    "【第一步：判断是否为合集图】\n"
    "如果图片是拼图 / 九宫格 / 多宫格，包含多个不同商品或多组价格标签，"
    "直接返回 {\"is_collage\": true}，不要逐个识别商品。\n\n"
    "【第二步：单品图识别】\n"
    "只有图片只展示一个商品时，才返回商品信息。要求：\n"
    "1. product_name：只提取图片中明确印刷/显示的商品名称文字，原样抄录，"
    "不要根据外观猜测、补全或编造。图片上看不清就返回 null；后续会用搜索结果校准。\n"
    "2. description：商品简介，不超过20个汉字，简要描述商品的品类和特点。\n"
    "3. original_price：商品原价，数字类型；无法识别时返回 null。\n"
    "4. current_price：商品现价，数字类型；无法识别时返回 null。\n"
    "5. 价格必须以图片中明确展示的信息为依据，不得猜测或编造。\n"
    "6. 如果图片没有显示价格，对应价格字段返回 null。\n"
    "7. 只返回合法 JSON，不要包含 Markdown 代码块或其他解释文字。\n\n"
    "单品图 JSON 格式：\n"
    "{\n"
    '  "product_name": "图片中可见的商品名称线索",\n'
    '  "description": "商品简介",\n'
    '  "original_price": 99.00,\n'
    '  "current_price": 79.90\n'
    "}\n\n"
    "合集图 JSON 格式：\n"
    '{"is_collage": true}'
)


@dataclass(frozen=True)
class VisionResult:
    """一次视觉识别的结果：商品列表 + 是否合集图。"""

    products: list[VisionProduct]
    is_collage: bool = False


class VisionRecognizer:
    """调用混元识别商品图，返回结构化商品列表。"""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        detail: str = DEFAULT_DETAIL,
        chat: Any = None,
    ) -> None:
        self.config = load_config(api_key, base_url, model)
        self.detail = detail
        # 未配置 Key 时不立刻抛错，由 available 反映状态，调用方决定是否降级
        self._chat = chat if chat is not None else build_chat(self.config, max_tokens=DEFAULT_MAX_TOKENS)

    @property
    def available(self) -> bool:
        """是否可调用（已配置 TOKENHUB_API_KEY）。"""
        return self._chat is not None

    def recognize(self, image_path: str | Path) -> VisionResult | None:
        """识别一张图片；未配置、文件缺失、调用失败或返回无效内容时返回 None。"""
        if not self.available:
            return None
        path = Path(image_path)
        if not path.is_file():
            return None

        try:
            message = HumanMessage(
                content=[
                    {
                        "type": "image_url",
                        "image_url": {"url": image_to_data_url(path), "detail": self.detail},
                    },
                    {"type": "text", "text": RECOGNIZE_PROMPT},
                ]
            )
            text = chat_text(self._chat, [message])
        except (LlmError, OSError):
            return None

        parsed = parse_json(text)
        if isinstance(parsed, dict) and parsed.get("is_collage") is True:
            return VisionResult(products=[], is_collage=True)
        products = parse_products(parsed)
        return VisionResult(products=products) if products else None


def image_to_data_url(path: Path) -> str:
    """把本地图片读成 data URL：data:<mime>;base64,<编码>。"""
    mime = _MIME_TYPES.get(path.suffix.lower(), "application/octet-stream")
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"
