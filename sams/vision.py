"""视觉识别：把一张促销图交给 LLM，提取商品名与原价 / 现价。"""

from __future__ import annotations

import base64
import sys
from pathlib import Path

from .config import MAX_ITEMS_PER_IMAGE
from .llm import llm_chat
from .prompts import VISION_PROMPT
from .utils import clean_str, parse_json, to_float


def image_to_data_url(path: Path) -> str:
    mime = {
        ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
        ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp",
    }.get(path.suffix.lower(), "image/jpeg")
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def fallback_name(raw: dict) -> str | None:
    """品名辨认失败时，用「品类-子品类-备注」顶上，避免清单里只显示待核实。"""
    parts = (clean_str(raw.get(key)) for key in ("category", "subcategory", "note"))
    return "-".join(part for part in parts if part) or None


def is_collage_answer(value: object) -> bool:
    """模型只在明确说 true / 是 时才按合集图丢弃，避免把「false」字符串误判成合集。"""
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"true", "1", "yes", "是"}


def recognize_image(path: Path) -> tuple[list[dict], str | None]:
    """视觉识别一张图，返回（商品条目列表, 错误信息）；成功时错误为 None。

    模型判定整图是多宫格合集图时返回空列表，合集内容不进清单。
    """
    try:
        # 推理模型会把大部分预算用在 reasoning 上，预算太小正文会被截断成空
        text = llm_chat([
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {"url": image_to_data_url(path), "detail": "high"},
                    },
                    {"type": "text", "text": VISION_PROMPT},
                ],
            }
        ], max_tokens=16384, purpose="vision")
    except (RuntimeError, OSError) as exc:
        print(f"  ⚠️  视觉识别失败 {path.name}：{exc}", file=sys.stderr)
        return [], str(exc)

    parsed = parse_json(text)
    if parsed is None:
        error = "模型回复不是合法 JSON（可能被截断）"
        print(f"  ⚠️  视觉识别失败 {path.name}：{error}", file=sys.stderr)
        return [], error
    if isinstance(parsed, dict):
        if is_collage_answer(parsed.get("is_collage")):
            print(f"  ⏭️  视觉判定为合集图，跳过 {path.name}")
            return [], None
        nested = parsed.get("items")
        raw_items = nested if isinstance(nested, list) else [parsed]
    else:
        raw_items = parsed if isinstance(parsed, list) else []
    items = []
    for raw in raw_items[:MAX_ITEMS_PER_IMAGE]:
        if not isinstance(raw, dict):
            continue
        original = to_float(raw.get("original_price"))
        current = to_float(raw.get("current_price"))
        if original is None and current is None:
            continue
        items.append({
            "product_name": clean_str(raw.get("product_name")) or fallback_name(raw),
            "original_price": original,
            "current_price": current,
            "uncertain": bool(raw.get("uncertain")) or original is None or current is None,
        })
    return items, None
