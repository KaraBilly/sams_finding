#!/usr/bin/env python3
"""山姆降价监控定时任务（LangGraph 编排）。

0. 时间与增量：date +%s 取当前时间戳；checkpoint 决定窗口起点，不存在则冷启动回看 24h
1. 数据源：调用 xiaohongshu-mcp skill 的 scripts/xhs_client.py（账号见 registry.json）
2. 判定：标题/正文命中降价关键词或「原价 X → 现价 Y」；纯新品、无价格对比排除
3. 图片分析：带 referer 下载并转 jpg → LLM 视觉识别（LLM_PROVIDER 选服务）→ 元宝搜索校准商品名
4. 输出：output/山姆降价清单_<YYYY-MM-DD_HHMM>.html
5. 通知：飞书已开通则发送摘要，否则只打印清单路径

节点：init → fetch → select → download → recognize →（refine）→ render → notify → commit
状态用 SqliteSaver 落盘，中断后重跑会从最后一个完成的节点续跑（线程号由窗口起点决定）。
Langfuse 追踪：配置 LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY / LANGFUSE_BASE_URL 即可，
未配置时完全不依赖 langfuse 包。

用法（依赖装在项目 .venv）：
    .venv/bin/python sams_monitor.py                # 完整执行
    .venv/bin/python sams_monitor.py --no-notify    # 不发飞书
    .venv/bin/python sams_monitor.py --no-refine    # 跳过元宝搜索校准
"""

from __future__ import annotations

import argparse
import base64
import contextvars
import html
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph

PROJECT = Path(__file__).resolve().parent
SKILL_CLIENT = PROJECT / "xiaohongshu-mcp" / "scripts" / "xhs_client.py"
REGISTRY = PROJECT / "xiaohongshu-mcp" / "scripts" / "registry.json"
ENV_FILE = PROJECT / ".env"
AUTOMATION_DIR = Path(
    os.getenv("SAMS_AUTOMATION_DIR", "/Users/maple/WorkBuddy/automation-2026-12-09-22-35-33")
)
CHECKPOINT = AUTOMATION_DIR / ".workbuddy" / "xhs_monitor_checkpoint.json"
USAGE_LOG = AUTOMATION_DIR / ".workbuddy" / "xhs_monitor_usage.jsonl"
STATE_DB = AUTOMATION_DIR / ".workbuddy" / "xhs_monitor_state.sqlite"
OUT_DIR = AUTOMATION_DIR / "output"
WORK_DIR = Path("/tmp/sams_monitor")

WSA_URL = "https://api.wsa.cloud.tencent.com/SearchPro"
FEISHU_BASE = "https://open.feishu.cn/open-apis"
REFERER = "https://www.xiaohongshu.com/"

COLD_START_SECONDS = 86400
MAX_TOTAL_IMAGES = 40
MAX_ITEMS_PER_IMAGE = 12
MAX_REFINE = 20
VISION_WORKERS = 4

DROP_WORDS = (
    "降价", "特价", "骨折价", "直降", "discount", "立省", "半价", "清仓",
    "秒杀", "到手价", "补贴", "大促", "好价", "捡漏",
)
PRICE_COMPARE = re.compile(
    r"原价\s*\d|[\d.]+\s*(?:元|块)?\s*(?:→|->|➜|降至|降到|现价)\s*[\d.]+"
)

VISION_PROMPT = (
    "你是山姆促销图价格识别助手。请识别图片中所有带价格标签的商品，严格输出 JSON 数组。\n\n"
    "规则：\n"
    "1. 只抄录图片上明确可见的文字与数字，不猜测、不补全、不编造；\n"
    "2. 每个商品输出 product_name（图片可见的商品名文字，看不清填 null）、"
    "original_price（原价，数字）、current_price（现价/特价，数字）、"
    "uncertain（看不清或不确定时为 true）；\n"
    "3. 原价与现价必须来自同一个商品的价格标签；只看到一个价格时另一个填 null 并把 uncertain 设为 true；\n"
    "4. 没有任何价格标签的物品不要输出；\n"
    "5. 最多输出 12 个商品；\n"
    "6. 只输出合法 JSON 数组，不要 Markdown 代码块或解释文字。\n\n"
    '格式：[{"product_name": "商品名", "original_price": 99.9, "current_price": 49.9, "uncertain": false}]'
)

REFINE_PROMPT = (
    "你是一名山姆商品信息核对助手。下面是从商品图片看到的线索，以及联网搜索到的资料。\n"
    "请从搜索资料中找到与图片线索最匹配的、真实存在的山姆在售商品，"
    "给出它的完整商品名（product_name）和简介（description）。\n\n"
    "严格规则：\n"
    "1. product_name 必须是搜索资料中真实存在的完整商品名（含品牌、品名、规格），"
    "不能只返回品牌名或角色名；\n"
    "2. 完整商品名必须放进 product_name，description 只写一句品类简介（不超过 20 个汉字）；\n"
    "3. 图片线索里的价格数字是最强锚点，多个候选符合时优先选同时符合图片可见文字的那一个；\n"
    "4. 搜索资料里确实找不到匹配商品时，沿用图片线索里的名称，不要臆造；\n"
    "5. 不得修改价格，original_price 和 current_price 一律返回 null；\n"
    "6. 只返回合法 JSON，不要 Markdown 代码块或解释文字。\n\n"
    '格式：{"product_name": "商品名称", "description": "商品简介", '
    '"original_price": null, "current_price": null}'
)


# ---------------------------------------------------------------- 基础工具


def load_env(path: Path) -> None:
    """把 .env 里的键值读进环境变量（不覆盖已有值）。"""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def now_ts() -> int:
    """当前时间戳一律用 date +%s 取，不手写。"""
    out = subprocess.run(["date", "+%s"], capture_output=True, text=True, check=True)
    return int(out.stdout.strip())


def fmt_ts(ts: float, pattern: str = "%Y-%m-%d %H:%M") -> str:
    return datetime.fromtimestamp(ts).strftime(pattern)


def to_float(value: object) -> float | None:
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


def clean_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def parse_json(text: str):
    """从模型回复里取出 JSON（可能被代码块或说明文字包裹）。"""
    text = (text or "").strip()
    if not text:
        return None
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:].strip()
        text = text.rstrip("`").strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\[.*\]", text, re.DOTALL) or re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            return None
        try:
            return json.loads(match.group())
        except json.JSONDecodeError:
            return None


def http_post_json(url: str, payload: dict, headers: dict, timeout: float = 120) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", **headers},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"HTTP {exc.code}：{detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"网络错误：{exc.reason}") from exc


def parallel_map(func, items, workers: int):
    """并发执行并保持输入顺序；每个任务带一份当前上下文副本，Langfuse span 才能挂到同一节点下。"""
    parent = contextvars.copy_context()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(lambda item: parent.copy().run(func, item), items))


# ---------------------------------------------------------------- Langfuse 追踪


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


# ---------------------------------------------------------------- 用量记账

_usage_lock = threading.Lock()
_usage_totals = {
    "llm_calls": 0,
    "llm_errors": 0,
    "prompt_tokens": 0,
    "completion_tokens": 0,
    "reasoning_tokens": 0,
    "total_tokens": 0,
    "search_calls": 0,
}


def log_usage(entry: dict) -> None:
    """把一次 API 调用追加到 JSONL，并累加本次运行的用量。

    LLM 按返回的 usage 记 token（带 provider 字段）；元宝搜索按调用次数记（不返回 token）。
    """
    with _usage_lock:
        USAGE_LOG.parent.mkdir(parents=True, exist_ok=True)
        with USAGE_LOG.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        if entry["kind"] == "llm":
            _usage_totals["llm_calls"] += 1
            for key in ("prompt_tokens", "completion_tokens", "reasoning_tokens", "total_tokens"):
                _usage_totals[key] += entry.get(key) or 0
        elif entry["kind"] == "llm_error":
            _usage_totals["llm_errors"] += 1
        elif entry["kind"] == "yuanbao_search":
            _usage_totals["search_calls"] += 1


def usage_summary() -> str:
    total = _usage_totals
    return (
        f"LLM {total['llm_calls']} 次成功 / {total['llm_errors']} 次失败，"
        f"prompt {total['prompt_tokens']} / completion {total['completion_tokens']}"
        f"（其中 reasoning {total['reasoning_tokens']}）/ 合计 {total['total_tokens']} tokens；"
        f"元宝搜索 {total['search_calls']} 次"
    )


# ---------------------------------------------------------------- LLM 层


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


def image_to_data_url(path: Path) -> str:
    mime = {
        ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
        ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp",
    }.get(path.suffix.lower(), "image/jpeg")
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def recognize_image(path: Path) -> tuple[list[dict], str | None]:
    """视觉识别一张图，返回（商品条目列表, 错误信息）；成功时错误为 None。"""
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
        ], max_tokens=8192, purpose="vision")
    except (RuntimeError, OSError) as exc:
        print(f"  ⚠️  视觉识别失败 {path.name}：{exc}", file=sys.stderr)
        return [], str(exc)

    parsed = parse_json(text)
    if parsed is None:
        error = "模型回复不是合法 JSON（可能被截断）"
        print(f"  ⚠️  视觉识别失败 {path.name}：{error}", file=sys.stderr)
        return [], error
    raw_items = parsed if isinstance(parsed, list) else [parsed] if isinstance(parsed, dict) else []
    items = []
    for raw in raw_items[:MAX_ITEMS_PER_IMAGE]:
        if not isinstance(raw, dict):
            continue
        original = to_float(raw.get("original_price"))
        current = to_float(raw.get("current_price"))
        if original is None and current is None:
            continue
        items.append({
            "product_name": clean_str(raw.get("product_name")),
            "original_price": original,
            "current_price": current,
            "uncertain": bool(raw.get("uncertain")) or original is None or current is None,
        })
    return items, None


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


# ---------------------------------------------------------------- 抓取与判定


def load_sources() -> list[dict]:
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
    accounts = registry["accounts"]
    sources = [
        {
            "tag": "A",
            "label": f"账号 {accounts['shanmu1666'].get('nickname', 'shanmu1666')}",
            "kind": "account",
            "arg": "shanmu1666",
        },
        {
            "tag": "B",
            "label": f"账号 {accounts['sam_804693926'].get('nickname', 'sam_804693926')}",
            "kind": "account",
            "arg": "sam_804693926",
        },
    ]
    for keyword in registry["keywords"]:
        sources.append({
            "tag": "C",
            "label": f"关键词「{keyword['keyword']}」前{keyword['top']}篇",
            "kind": "keyword",
            "arg": keyword["keyword"],
            "top": keyword["top"],
        })
    return sources


def fetch_source(source: dict, days: int, work: Path) -> list[dict]:
    """调用 skill 的 xhs_client.py 拉候选笔记（含详情 time 与图片）。"""
    out = work / f"src_{source['tag']}.json"
    cmd = ["python3", str(SKILL_CLIENT), source["kind"], source["arg"],
           "--days", str(days), "--out", str(out)]
    if source["kind"] == "keyword":
        cmd += ["--top", str(source["top"])]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    if not out.exists():
        raise RuntimeError((result.stderr or result.stdout or "无输出")[:300])
    return json.loads(out.read_text(encoding="utf-8")).get("found", [])


def judge(rec: dict) -> bool:
    """标题/正文是否含降价信号。

    纯新品、常规标价、无价格对比的帖子既没有降价词也没有「原价 X → 现价 Y」，
    在这里直接排除；真正的价格对比由图片识别阶段核实。
    """
    text = f"{rec.get('title') or ''} {rec.get('desc') or ''}"
    lowered = text.lower()
    return any(word in lowered for word in DROP_WORDS) or bool(PRICE_COMPARE.search(text))


def download_images(posts: list[dict], work: Path) -> dict[str, list[Path]]:
    """用 skill 的 download 子命令下载图片（带 referer、转 jpg），返回 post_id → 图片路径。"""
    payload: dict[str, list[dict]] = {}
    for post in posts:
        tag = post["sources"][0]
        payload.setdefault(tag, []).append({
            "id": post["id"],
            "title": f"{post['id']}_{post.get('title') or ''}",
            "imgs": post["imgs"],
        })
    if not payload:
        return {}
    selected = work / "selected.json"
    selected.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    img_dir = work / "imgs"
    try:
        subprocess.run(
            ["python3", str(SKILL_CLIENT), "download", str(selected), "--max", "99", "--dir", str(img_dir)],
            capture_output=True, text=True, timeout=1800, check=True,
        )
        manifest = json.loads((img_dir / "manifest.json").read_text(encoding="utf-8"))
    except (subprocess.SubprocessError, OSError, ValueError) as exc:
        print(f"⚠️  图片下载失败：{exc}", file=sys.stderr)
        return {}
    by_post: dict[str, list[Path]] = {}
    for entry in manifest:
        by_post.setdefault(entry["post_id"], []).append(Path(entry["path"]))
    return by_post


# ---------------------------------------------------------------- 输出与通知


def fmt_price(value: float | None) -> str:
    if value is None:
        return "待核实"
    text = f"¥{value:,.2f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def bar_class(pct: float) -> str:
    """降幅分档配色：≥40% 深红，20~40% 橙红，<20% 浅橙。"""
    if pct >= 40:
        return "bar-high"
    return "bar-mid" if pct >= 20 else "bar-low"


def build_html(now: int, window_start: int, source_stats: list[dict], items: list[dict],
               pending: list[dict], hit_posts: list[dict]) -> str:
    ranked = sorted(items, key=lambda i: i["drop_pct"], reverse=True)
    cards = "".join(
        f'<div class="card"><div class="card-tag">{html.escape(s["tag"])}</div>'
        f'<div class="card-label">{html.escape(s["label"])}</div>'
        f'<div class="card-num">{s["hits"]}<span> 篇命中</span></div>'
        f'<div class="card-sub">窗口内新帖 {s["new_posts"]} 篇 · 降价商品 {s["items"]} 件</div></div>'
        for s in source_stats
    )

    if ranked:
        rows = "".join(
            f'<div class="item">'
            f'<div class="item-head"><span class="pct">↓{i["drop_pct"]:.0f}%</span>'
            f'<span class="name">{html.escape(i["product_name"] or "待核实")}</span></div>'
            f'<div class="bar"><div class="bar-fill {bar_class(i["drop_pct"])}" '
            f'style="width:{min(i["drop_pct"], 100):.1f}%"></div></div>'
            f'<div class="meta">原价 <s>{fmt_price(i["original_price"])}</s> → '
            f'现价 <b>{fmt_price(i["current_price"])}</b>'
            f'（降 {i["drop_pct"]:.0f}% / 省 <b class="save">{fmt_price(i["saved"])}</b>）</div>'
            f'<div class="src">{html.escape(i["source_label"])} · '
            f'<a href="{html.escape(i["url"])}">{html.escape(i["post_title"] or "(无标题)")}</a>'
            f' · {html.escape(i["post_time"])}</div>'
            f'</div>'
            for i in ranked
        )
    else:
        rows = '<div class="empty">本次无降价</div>'

    pending_html = ""
    if pending:
        entries = "".join(
            f'<li>{html.escape(i["product_name"] or "未识别商品名")} · '
            f'原价 {fmt_price(i["original_price"])} / 现价 {fmt_price(i["current_price"])} · '
            f'{html.escape(i["source_label"])} · '
            f'<a href="{html.escape(i["url"])}">{html.escape(i["post_title"] or "(无标题)")}</a></li>'
            for i in pending
        )
        pending_html = (
            '<h2>待核实 / 仅现价（价格不完整，未计入降幅排名）</h2>'
            f'<ul class="pending">{entries}</ul>'
        )

    groups = ""
    for stat in source_stats:
        posts = [p for p in hit_posts if stat["tag"] in p["sources"]]
        if not posts:
            continue
        entries = "".join(
            f'<li>{html.escape(p["time"])} · '
            f'<a href="{html.escape(p["url"])}">{html.escape(p["title"] or "(无标题)")}</a>'
            + (
                "".join(
                    f'<div class="sub">· {html.escape(i["product_name"] or "待核实")} '
                    f'{fmt_price(i["original_price"])} → {fmt_price(i["current_price"])}'
                    f'（降 {i["drop_pct"]:.0f}% / 省 {fmt_price(i["saved"])}）</div>'
                    for i in p["items"]
                )
                if p["items"]
                else '<div class="sub">· 命中降价信号但未提取到可核实价格</div>'
            )
            + "</li>"
            for p in posts
        )
        groups += (
            f'<div class="group"><h3>{html.escape(stat["tag"])} · {html.escape(stat["label"])}'
            f'（命中 {len(posts)} 篇）</h3><ul>{entries}</ul></div>'
        )
    groups_html = f"<h2>按来源分组明细</h2>{groups}" if groups else ""

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>山姆降价清单 {fmt_ts(now, "%Y-%m-%d %H:%M")}</title>
<style>
body{{font-family:-apple-system,"PingFang SC",sans-serif;max-width:920px;margin:0 auto;padding:28px;background:#f6f7f9;color:#1f2329}}
h1{{font-size:24px;margin:0 0 6px}}
.window{{color:#646a73;font-size:14px;margin-bottom:20px}}
.cards{{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:24px}}
.card{{flex:1;min-width:220px;background:#fff;border-radius:12px;padding:16px;box-shadow:0 1px 3px rgba(0,0,0,.08)}}
.card-tag{{display:inline-block;background:#1f2329;color:#fff;border-radius:6px;padding:1px 8px;font-size:12px}}
.card-label{{margin:8px 0 4px;font-size:14px;color:#646a73}}
.card-num{{font-size:30px;font-weight:700}}
.card-num span{{font-size:14px;font-weight:400;color:#646a73}}
.card-sub{{font-size:12px;color:#8f959e;margin-top:4px}}
.item{{background:#fff;border-radius:12px;padding:16px;margin-bottom:12px;box-shadow:0 1px 3px rgba(0,0,0,.08)}}
.item-head{{display:flex;align-items:baseline;gap:12px}}
.pct{{font-size:26px;font-weight:800;color:#e1251b}}
.name{{font-size:16px;font-weight:600}}
.bar{{height:10px;background:#eef0f3;border-radius:5px;margin:10px 0;overflow:hidden}}
.bar-fill{{height:100%;border-radius:5px}}
.bar-high{{background:#c4141a}}
.bar-mid{{background:#f97316}}
.bar-low{{background:#fdba74}}
.meta{{font-size:14px}}
.save{{color:#e1251b}}
.src{{font-size:12px;color:#8f959e;margin-top:8px}}
.src a,.hits a,.pending a{{color:#3370ff;text-decoration:none}}
.empty{{background:#fff;border-radius:12px;padding:40px;text-align:center;font-size:18px;color:#646a73}}
h2{{font-size:16px;margin:24px 0 8px}}
ul{{background:#fff;border-radius:12px;padding:16px 16px 16px 32px;margin:0}}
li{{font-size:13px;line-height:1.9;color:#4e5969}}
.group{{margin-bottom:14px}}
.group h3{{font-size:14px;margin:0 0 6px;color:#1f2329}}
.sub{{font-size:12px;color:#646a73;padding-left:8px}}
.note{{margin-top:20px;font-size:12px;color:#8f959e}}
</style></head><body>
<h1>山姆降价清单</h1>
<div class="window">生成时间 {fmt_ts(now, "%Y-%m-%d %H:%M")} · 窗口 {fmt_ts(window_start)} ~ {fmt_ts(now)} ·
共 {len(ranked)} 件降价商品</div>
<div class="cards">{cards}</div>
<h2>降价商品（按降幅从大到小）</h2>
{rows}
{pending_html}
{groups_html}
<div class="note">备注：价格来自图片识别，可能有偏差，以门店价签为准。</div>
</body></html>
"""


def feishu_send(text: str) -> bool:
    """飞书已开通则发送文本摘要，返回是否发送成功。"""
    app_id = os.getenv("FEISHU_APP_ID", "").strip()
    app_secret = os.getenv("FEISHU_APP_SECRET", "").strip()
    chat_id = os.getenv("FEISHU_CHAT_ID", "").strip()
    if not (app_id and app_secret and chat_id):
        print("ℹ️  飞书未配置，跳过通知")
        return False
    try:
        auth = http_post_json(
            f"{FEISHU_BASE}/auth/v3/tenant_access_token/internal",
            {"app_id": app_id, "app_secret": app_secret},
            {},
            timeout=30,
        )
        token = auth.get("tenant_access_token")
        if not token:
            raise RuntimeError(f"获取 tenant_access_token 失败：{auth.get('msg')}")
        http_post_json(
            f"{FEISHU_BASE}/im/v1/messages?receive_id_type=chat_id",
            {
                "receive_id": chat_id,
                "msg_type": "text",
                "content": json.dumps({"text": text}, ensure_ascii=False),
            },
            {"Authorization": f"Bearer {token}"},
            timeout=30,
        )
    except RuntimeError as exc:
        print(f"⚠️  飞书通知失败：{exc}", file=sys.stderr)
        return False
    return True


def build_summary(now: int, window_start: int, source_stats: list[dict], items: list[dict]) -> str:
    hits = " / ".join(f"{s['tag']} {s['hits']}篇" for s in source_stats)
    if not items:
        return f"山姆降价监控 {fmt_ts(now, '%m-%d %H:%M')}：本次无降价（窗口 {fmt_ts(window_start)} 起，{hits}）"
    ranked = sorted(items, key=lambda i: i["drop_pct"], reverse=True)
    lines = [
        f"山姆降价监控 {fmt_ts(now, '%m-%d %H:%M')}",
        f"窗口：{fmt_ts(window_start)} ~ {fmt_ts(now)}",
        f"命中：{hits}，共 {len(ranked)} 件降价商品",
        "",
    ]
    for index, item in enumerate(ranked[:10], start=1):
        lines.append(
            f"{index}. {item['product_name'] or '待核实'} "
            f"¥{item['original_price']:g}→¥{item['current_price']:g} "
            f"降 {item['drop_pct']:.0f}% 立省¥{item['saved']:g}"
        )
    if len(ranked) > 10:
        lines.append(f"… 另有 {len(ranked) - 10} 件见清单")
    return "\n".join(lines)


# ---------------------------------------------------------------- 图节点


class MonitorState(TypedDict):
    """图状态：每个节点只写自己负责的键。"""

    now: int
    window_start: int
    mode: str
    work: str
    sources: list[dict]
    raw: dict[str, list[dict]]
    fetch_errors: list[str]
    posts: list[dict]
    expected_images: int
    images: dict[str, list[str]]
    items: list[dict]
    pending: list[dict]
    vision_failed: int
    hit_posts: list[dict]
    source_stats: list[dict]
    html_path: str
    summary: str
    notified: bool
    refine: bool
    notify: bool
    max_images: int


def node_init(state: MonitorState) -> dict:
    work = WORK_DIR / fmt_ts(state["now"], "%Y%m%d_%H%M%S")
    work.mkdir(parents=True, exist_ok=True)
    client = LLMClient.from_env()
    print(f"🔑 LLM：{client.provider.name_value} → {client.base_url} / {client.model}"
          f"（{client.spec.key_env} {client.api_key[:6]}…）")
    print(f"⏱  now={state['now']} ({fmt_ts(state['now'])}) "
          f"窗口起点={state['window_start']} ({fmt_ts(state['window_start'])}) 模式={state['mode']}")
    return {"work": str(work), "sources": load_sources()}

def node_fetch(state: MonitorState) -> dict:
    """1. 数据源：三个来源串行抓取（单浏览器实例，并发会互相打断）。"""
    work = Path(state["work"])
    days = max(1, -(-(state["now"] - state["window_start"]) // 86400))
    raw: dict[str, list[dict]] = {}
    errors: list[str] = []
    for source in state["sources"]:
        try:
            found = fetch_source(source, days, work)
            raw[source["tag"]] = found
            print(f"📥 [{source['tag']}] {source['label']}：抓到 {len(found)} 篇")
        except Exception as exc:  # noqa: BLE001 - 单来源失败不影响其它来源
            raw[source["tag"]] = []
            errors.append(f"{source['tag']}: {exc}")
            print(f"⚠️  [{source['tag']}] 抓取失败：{exc}", file=sys.stderr)
    return {"raw": raw, "fetch_errors": errors}


def route_after_fetch(state: MonitorState) -> str:
    if len(state["fetch_errors"]) == len(state["sources"]):
        print("❌ 三个来源全部抓取失败，本次不写 checkpoint", file=sys.stderr)
        return "abort"
    return "select"


def node_select(state: MonitorState) -> dict:
    """2. 时间窗口过滤 + 按 feed_id 去重 + 降价判定 + 图片预算。"""
    posts: dict[str, dict] = {}
    for source in state["sources"]:
        for rec in state["raw"].get(source["tag"], []):
            if rec.get("ts", 0) < state["window_start"]:
                continue
            post = posts.get(rec["id"])
            if post is None:
                post = {
                    **rec,
                    "sources": [source["tag"]],
                    "source_label": source["label"],
                    "url": f"https://www.xiaohongshu.com/explore/{rec['id']}"
                           f"?xsec_token={rec.get('token', '')}",
                }
                posts[rec["id"]] = post
            elif source["tag"] not in post["sources"]:
                post["sources"].append(source["tag"])

    candidates = list(posts.values())
    budget = MAX_TOTAL_IMAGES
    for post in candidates:
        post["text_hit"] = judge(post)
        limit = state["max_images"] if post["text_hit"] else 1
        post["imgs"] = (post.get("imgs") or [])[:limit][:max(budget, 0)]
        budget -= len(post["imgs"])
    print(f"🔎 窗口内新帖 {len(candidates)} 篇，文本命中降价信号 "
          f"{sum(1 for p in candidates if p['text_hit'])} 篇，待分析图片 "
          f"{sum(len(p['imgs']) for p in candidates)} 张")
    return {"posts": candidates, "expected_images": sum(len(p["imgs"]) for p in candidates)}

def node_download(state: MonitorState) -> dict:
    """3a. 下载图片（带 referer、转 jpg）。"""
    by_post = download_images([p for p in state["posts"] if p["imgs"]], Path(state["work"]))
    return {"images": {post_id: [str(path) for path in paths] for post_id, paths in by_post.items()}}


def route_after_download(state: MonitorState) -> str:
    got = sum(len(paths) for paths in state["images"].values())
    if state["expected_images"] and not got:
        print("❌ 图片全部下载失败，本次不写 checkpoint", file=sys.stderr)
        return "abort"
    return "recognize"


def node_recognize(state: MonitorState) -> dict:
    """3b. LLM 视觉识别：每张图一次调用，4 并发。"""
    tasks = [
        (post, Path(path))
        for post in state["posts"]
        for path in state["images"].get(post["id"], [])
    ]
    results = parallel_map(lambda task: recognize_image(task[1]), tasks, VISION_WORKERS)

    items: list[dict] = []
    pending: list[dict] = []
    seen: set[tuple] = set()
    for (post, path), (recognized, _error) in zip(tasks, results):
        for raw_item in recognized:
            original, current = raw_item["original_price"], raw_item["current_price"]
            key = (post["id"], raw_item["product_name"], original, current)
            if key in seen:
                continue
            seen.add(key)
            entry = {
                **raw_item,
                "post_id": post["id"],
                "source_label": post["source_label"],
                "post_title": post.get("title") or "",
                "post_time": post.get("time") or "",
                "url": post["url"],
                "image": str(path),
            }
            if original and current and current < original:
                entry["saved"] = round(original - current, 2)
                entry["drop_pct"] = (original - current) / original * 100
                items.append(entry)
            else:
                pending.append(entry)
    failed = sum(1 for _, error in results if error)
    return {"items": items, "pending": pending, "vision_failed": failed}


def route_after_recognize(state: MonitorState) -> str:
    if state["vision_failed"] and not state["items"] and not state["pending"]:
        print("❌ 视觉识别全部失败（检查 LLM 配额 / 密钥），本次不写 checkpoint", file=sys.stderr)
        return "abort"
    return "refine" if state["items"] and state["refine"] else "render"


def node_refine(state: MonitorState) -> dict:
    """3c. 元宝搜索校准商品名（价格始终以图片识别为准）。"""
    targets = sorted(state["items"], key=lambda i: i["drop_pct"], reverse=True)[:MAX_REFINE]
    print(f"🌐 元宝搜索校准商品名（{len(targets)} 件）...")
    parallel_map(refine_item, targets, VISION_WORKERS)
    return {"items": state["items"]}

def node_render(state: MonitorState) -> dict:
    """4. 汇总各来源命中数 + 生成 HTML 清单。"""
    posts, items, pending = state["posts"], state["items"], state["pending"]
    hit_posts = []
    for post in posts:
        post["items"] = [i for i in items if i["post_id"] == post["id"]]
        if post["text_hit"] or post["items"]:
            hit_posts.append(post)

    source_stats = [
        {
            "tag": source["tag"],
            "label": source["label"],
            "new_posts": sum(1 for p in posts if source["tag"] in p["sources"]),
            "hits": sum(1 for p in hit_posts if source["tag"] in p["sources"]),
            "items": sum(1 for i in items if i["source_label"] == source["label"]),
        }
        for source in state["sources"]
    ]

    work = Path(state["work"])
    (work / "result.json").write_text(
        json.dumps(
            {
                "now": state["now"],
                "window_start": state["window_start"],
                "source_stats": source_stats,
                "items": items,
                "pending": pending,
                "hit_posts": [
                    {key: p.get(key) for key in ("id", "title", "time", "sources", "url", "text_hit")}
                    for p in hit_posts
                ],
            },
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    print(f"🗂  中间数据：{work}")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    html_path = OUT_DIR / f"山姆降价清单_{fmt_ts(state['now'], '%Y-%m-%d_%H%M')}.html"
    html_path.write_text(
        build_html(state["now"], state["window_start"], source_stats, items, pending, hit_posts),
        encoding="utf-8",
    )
    print(f"📄 清单：{html_path}")
    return {
        "hit_posts": hit_posts,
        "source_stats": source_stats,
        "html_path": str(html_path),
        "summary": build_summary(state["now"], state["window_start"], source_stats, items),
    }


def node_notify(state: MonitorState) -> dict:
    """5. 通知：飞书已开通则发送摘要。"""
    print("—" * 60)
    print(state["summary"])
    print("—" * 60)
    if not state["notify"]:
        print("ℹ️  已跳过通知（--no-notify）")
        return {"notified": False}
    notified = feishu_send(state["summary"])
    print("✅ 飞书摘要已发送" if notified else "ℹ️  未发送飞书，请直接查看清单文件")
    return {"notified": notified}


def node_commit(state: MonitorState) -> dict:
    """6. 仅在成功完成后写回 checkpoint。"""
    print(f"📊 本次用量：{usage_summary()}")
    print(f"📈 用量明细：{USAGE_LOG}")
    CHECKPOINT.parent.mkdir(parents=True, exist_ok=True)
    CHECKPOINT.write_text(
        json.dumps(
            {
                "last_run_ts": state["now"],
                "last_run_time": fmt_ts(state["now"], "%Y-%m-%d %H:%M:%S"),
                "window_start": state["window_start"],
                "hits": len(state["hit_posts"]),
                "items": len(state["items"]),
                "notified": state["notified"],
                "usage": dict(_usage_totals),
            },
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    print(f"💾 checkpoint 已更新：{CHECKPOINT}")
    return {}


def build_graph(checkpointer):
    builder = StateGraph(MonitorState)
    for name, node in (
        ("init", node_init),
        ("fetch", node_fetch),
        ("select", node_select),
        ("download", node_download),
        ("recognize", node_recognize),
        ("refine", node_refine),
        ("render", node_render),
        ("notify", node_notify),
        ("commit", node_commit),
    ):
        builder.add_node(name, node)

    builder.add_edge(START, "init")
    builder.add_edge("init", "fetch")
    builder.add_conditional_edges("fetch", route_after_fetch, {"abort": END, "select": "select"})
    builder.add_edge("select", "download")
    builder.add_conditional_edges(
        "download", route_after_download, {"abort": END, "recognize": "recognize"}
    )
    builder.add_conditional_edges(
        "recognize", route_after_recognize,
        {"abort": END, "refine": "refine", "render": "render"},
    )
    builder.add_edge("refine", "render")
    builder.add_edge("render", "notify")
    builder.add_edge("notify", "commit")
    builder.add_edge("commit", END)
    return builder.compile(checkpointer=checkpointer)


def main() -> int:
    parser = argparse.ArgumentParser(description="山姆降价监控定时任务")
    parser.add_argument("--no-notify", action="store_true", help="不发飞书通知")
    parser.add_argument("--no-refine", action="store_true", help="跳过元宝搜索校准商品名")
    parser.add_argument("--max-images", type=int, default=6, help="命中帖最多分析的图片数")
    args = parser.parse_args()

    load_env(ENV_FILE)
    try:
        LLMClient.from_env()
    except RuntimeError as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 1
    now = now_ts()
    if CHECKPOINT.exists():
        window_start = int(json.loads(CHECKPOINT.read_text(encoding="utf-8"))["last_run_ts"])
        mode = "增量"
    else:
        window_start = now - COLD_START_SECONDS
        mode = "冷启动（回看 24 小时）"

    initial = {
        "now": now,
        "window_start": window_start,
        "mode": mode,
        "refine": not args.no_refine,
        "notify": not args.no_notify,
        "max_images": args.max_images,
    }

    STATE_DB.parent.mkdir(parents=True, exist_ok=True)
    callbacks: dict = {}
    if langfuse_enabled():
        from langfuse.langchain import CallbackHandler

        callbacks = {"callbacks": [CallbackHandler()]}
        print(f"📊 Langfuse 追踪已开启 → {os.getenv('LANGFUSE_BASE_URL') or '默认地址'}")
    with SqliteSaver.from_conn_string(str(STATE_DB)) as checkpointer:
        graph = build_graph(checkpointer)
        # 线程号由窗口起点决定：checkpoint 未推进时重跑会命中同一线程，从断点续跑
        config = {"configurable": {"thread_id": f"sams-{window_start}"}, **callbacks}
        snapshot = graph.get_state(config)
        if snapshot.next:
            print(f"♻️  发现未完成运行（{config['configurable']['thread_id']}），从 {snapshot.next} 续跑")
            final = graph.invoke(None, config)
        else:
            if snapshot.values:
                # 上一轮已结束但没提交（中止路径），换新线程避免混入旧状态
                config = {"configurable": {"thread_id": f"sams-{window_start}-{now}"}, **callbacks}
            final = graph.invoke(initial, config)

    if callbacks:
        from langfuse import get_client

        get_client().flush()

    if not final.get("html_path"):
        print("❌ 本次未完成，checkpoint 未更新", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
