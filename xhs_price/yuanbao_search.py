"""腾讯元宝搜索（SearchPro）：联网检索山姆商品，为商品名校准提供资料。

接入方式（官方文档「服务 API KEY 方式」）：
    POST https://api.wsa.cloud.tencent.com/SearchPro
    Authorization: Bearer <TENCENTCLOUD_WSA_APIKEY>
    Content-Type: application/json; charset=utf-8
    {"Query": "...", "Cnt": 10, "Switch": "open_summary"}

响应形如 ``{"Response": {"Pages": ["<json 字符串>", ...]}}``；出错时 ``Response.Error``
带 Code / Message。Key 在元宝搜索控制台创建。

只用标准库发 HTTPS 请求，不依赖腾讯云 SDK。HTTP 调用可通过 ``http_post`` 注入，便于单测。
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

DEFAULT_URL = "https://api.wsa.cloud.tencent.com/SearchPro"
DEFAULT_CNT = 10
DEFAULT_SWITCH = "open_summary"  # 模型友好摘要，更适合喂给 LLM
DEFAULT_TIMEOUT = 30.0

HttpPost = Callable[[str, dict[str, Any], str, float], dict[str, Any]]


class SearchError(RuntimeError):
    """元宝搜索请求或解析错误。"""


@dataclass(frozen=True)
class SearchPage:
    """单条搜索结果。"""

    title: str
    passage: str


def _http_post(url: str, payload: dict[str, Any], api_key: str, timeout: float) -> dict[str, Any]:
    """发一次 Bearer 鉴权的 POST，返回解析后的响应 dict。"""
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json; charset=utf-8",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            text = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:200]
        raise SearchError(f"元宝搜索 HTTP {exc.code}：{detail}") from exc
    except urllib.error.URLError as exc:
        raise SearchError(f"元宝搜索网络错误：{exc.reason}") from exc

    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SearchError(f"元宝搜索响应不是合法 JSON：{text[:200]}") from exc
    if not isinstance(data, dict):
        raise SearchError("元宝搜索响应格式异常")
    return data


class YuanbaoSearcher:
    """元宝搜索客户端：联网查询并把结果格式化成 LLM 可用的文本上下文。"""

    def __init__(
        self,
        api_key: str | None = None,
        url: str | None = None,
        cnt: int = DEFAULT_CNT,
        switch: str = DEFAULT_SWITCH,
        timeout: float = DEFAULT_TIMEOUT,
        http_post: HttpPost | None = None,
    ) -> None:
        self.api_key = (api_key or os.getenv("TENCENTCLOUD_WSA_APIKEY") or "").strip()
        self.url = (url or os.getenv("WSA_SEARCH_URL") or DEFAULT_URL).strip()
        self.cnt = cnt
        self.switch = switch
        self.timeout = timeout
        self._http_post: HttpPost = http_post or _http_post

    @property
    def available(self) -> bool:
        """是否可调用（已配置 TENCENTCLOUD_WSA_APIKEY）。"""
        return bool(self.api_key)

    def search(self, query: str) -> list[SearchPage]:
        """执行一次搜索，返回解析后的结果列表；未配置 / 空词返回空列表。"""
        if not self.available or not query.strip():
            return []

        payload: dict[str, Any] = {"Query": query.strip()}
        if self.cnt:
            payload["Cnt"] = self.cnt
        if self.switch:
            payload["Switch"] = self.switch

        data = self._http_post(self.url, payload, self.api_key, self.timeout)
        response = data.get("Response")
        if not isinstance(response, dict):
            raise SearchError("元宝搜索响应缺少 Response 字段")

        error = response.get("Error")
        if error:
            if isinstance(error, dict):
                code = error.get("Code", "Unknown")
                message = error.get("Message", "")
            else:
                code, message = "Unknown", str(error)
            raise SearchError(f"元宝搜索失败：{code} {message}".strip())

        pages: list[SearchPage] = []
        for raw in response.get("Pages") or []:
            page = _parse_page(raw)
            if page is not None:
                pages.append(page)
        return pages

    def format_context(self, query: str, max_chars: int = 2400) -> str:
        """把搜索结果格式化成给 LLM 的文本上下文，超长截断。"""
        pages = self.search(query)
        lines: list[str] = []
        used = 0
        for index, page in enumerate(pages, start=1):
            snippet = f"[{index}] {page.title}\n{page.passage}"
            if used + len(snippet) > max_chars and lines:
                break
            lines.append(snippet)
            used += len(snippet) + 1
        return "\n\n".join(lines)


def _parse_page(raw: str | dict[str, Any] | None) -> SearchPage | None:
    """把 Pages 数组里的单个条目（JSON 字符串或 dict）解析成 SearchPage。"""
    if isinstance(raw, str):
        try:
            data: Any = json.loads(raw)
        except json.JSONDecodeError:
            return None
    else:
        data = raw
    if not isinstance(data, dict):
        return None
    return SearchPage(
        title=str(data.get("title") or "").strip(),
        passage=str(data.get("passage") or data.get("content") or "").strip(),
    )
