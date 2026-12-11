"""图片预筛：本地轻量视觉模型数图里的价签数量，多张价签的合集图直接跳过。

合集图里商品多、价签小，昂贵的视觉模型既费 token 又容易把商品名和价格配错；
先用几秒的本地小模型数价签，只把单品图交给后面的识别。
"""

from __future__ import annotations

import base64
import re
import sys
from pathlib import Path

from .config import COLLAGE_MIN_TAGS, OLLAMA_BASE, OLLAMA_TRIAGE_MODEL
from .prompts import TRIAGE_PROMPT
from .utils import http_json


def is_collage(path: Path) -> bool:
    """价签数达到阈值（默认 3 张）即视为合集图；数不出来或请求失败按非合集处理。"""
    try:
        data = http_json(
            "POST",
            f"{OLLAMA_BASE}/api/chat",
            {
                "model": OLLAMA_TRIAGE_MODEL,
                "stream": False,
                "options": {"temperature": 0, "num_predict": 8},
                "messages": [{
                    "role": "user",
                    "content": TRIAGE_PROMPT,
                    "images": [base64.b64encode(Path(path).read_bytes()).decode("ascii")],
                }],
            },
            timeout=45,
        )
    except (RuntimeError, OSError) as exc:
        print(f"  ⚠️  预筛失败 {Path(path).name}：{exc}", file=sys.stderr)
        return False
    answer = ((data.get("message") or {}).get("content") or "").strip()
    match = re.search(r"\d+", answer)
    return bool(match) and int(match.group()) >= COLLAGE_MIN_TAGS
