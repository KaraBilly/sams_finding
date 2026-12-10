"""用量记账：每次 LLM / 搜索调用追加到 JSONL，并累加本次运行总量。

LLM 按返回的 usage 记 token（带 provider 字段）；元宝搜索按调用次数记（不返回 token）。
"""

from __future__ import annotations

import json
import threading

from .config import USAGE_LOG

_lock = threading.Lock()
_totals = {
    "llm_calls": 0,
    "llm_errors": 0,
    "prompt_tokens": 0,
    "completion_tokens": 0,
    "reasoning_tokens": 0,
    "total_tokens": 0,
    "search_calls": 0,
}


def log_usage(entry: dict) -> None:
    with _lock:
        USAGE_LOG.parent.mkdir(parents=True, exist_ok=True)
        with USAGE_LOG.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        if entry["kind"] == "llm":
            _totals["llm_calls"] += 1
            for key in ("prompt_tokens", "completion_tokens", "reasoning_tokens", "total_tokens"):
                _totals[key] += entry.get(key) or 0
        elif entry["kind"] == "llm_error":
            _totals["llm_errors"] += 1
        elif entry["kind"] == "yuanbao_search":
            _totals["search_calls"] += 1


def usage_totals() -> dict:
    return dict(_totals)


def usage_summary() -> str:
    total = _totals
    return (
        f"LLM {total['llm_calls']} 次成功 / {total['llm_errors']} 次失败，"
        f"prompt {total['prompt_tokens']} / completion {total['completion_tokens']}"
        f"（其中 reasoning {total['reasoning_tokens']}）/ 合计 {total['total_tokens']} tokens；"
        f"元宝搜索 {total['search_calls']} 次"
    )
