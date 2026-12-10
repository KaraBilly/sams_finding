"""商品名校准：元宝 SearchPro 联网检索 + LLM 对齐商品名，价格始终以图片识别为准。"""

from __future__ import annotations

import json
import os
import sys
import time

from .config import WSA_URL
from .llm import llm_chat
from .prompts import REFINE_PROMPT
from .usage import log_usage
from .utils import clean_str, fmt_ts, http_post_json, parse_json


def yuanbao_search(query: str, max_chars: int = 2400) -> str:
    """元宝 SearchPro 联网检索，返回给模型用的文本上下文。"""
    api_key = os.getenv("TENCENTCLOUD_WSA_APIKEY", "").strip()
    if not api_key or not query.strip():
        return ""
    data = http_post_json(
        os.getenv("WSA_SEARCH_URL", WSA_URL),
        {"Query": query.strip(), "Cnt": 10, "Switch": "open_summary"},
        {"Authorization": f"Bearer {api_key}"},
        timeout=60,
    )
    response = data.get("Response")
    if not isinstance(response, dict):
        return ""
    if response.get("Error"):
        raise RuntimeError(f"元宝搜索失败：{response['Error']}")
    log_usage({
        "kind": "yuanbao_search",
        "time": fmt_ts(time.time(), "%Y-%m-%d %H:%M:%S"),
        "query": query.strip(),
        "pages": len(response.get("Pages") or []),
    })
    lines: list[str] = []
    used = 0
    for index, raw in enumerate(response.get("Pages") or [], start=1):
        page = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(page, dict):
            continue
        snippet = f"[{index}] {page.get('title') or ''}\n{page.get('passage') or page.get('content') or ''}"
        if used + len(snippet) > max_chars and lines:
            break
        lines.append(snippet)
        used += len(snippet) + 1
    return "\n\n".join(lines)


def refine_item(item: dict) -> dict:
    """用元宝搜索校准商品名；价格始终以图片识别为准。"""
    name = item.get("product_name")
    original, current = item["original_price"], item["current_price"]
    if not name or original is None or current is None:
        return item
    brand = " ".join(name.split()[:2])
    query = f"山姆 {brand} 原价{original:g} 特价{current:g}"
    try:
        context = yuanbao_search(query)
        if not context:
            return item
        vision_json = json.dumps(
            {
                "product_name": name,
                "original_price": original,
                "current_price": current,
            },
            ensure_ascii=False,
        )
        text = llm_chat(
            [
                {"role": "system", "content": REFINE_PROMPT},
                {
                    "role": "user",
                    "content": f"【图片识别结果】\n{vision_json}\n\n【联网搜索资料】\n{context}\n\n请按规则输出 JSON。",
                },
            ],
            max_tokens=8192,
            purpose="refine",
        )
    except (RuntimeError, OSError) as exc:
        print(f"  ⚠️  商品名校准失败（{name}）：{exc}", file=sys.stderr)
        return item

    parsed = parse_json(text)
    if isinstance(parsed, dict):
        refined = clean_str(parsed.get("product_name"))
        if refined:
            item["product_name"] = refined
            item["description"] = clean_str(parsed.get("description"))
    return item
