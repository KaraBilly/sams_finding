"""小红书内容抓取模块。

职责：
1. 通过本地 xiaohongshu-mcp 服务（JSON-RPC over HTTP）获取笔记详情；
2. 从 imageList 提取图片地址（优先 urlPre）并下载到本地。

本模块不涉及任何图片内容识别，保持职责单一。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_MCP_URL = "http://localhost:18060/mcp"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


class XhsError(RuntimeError):
    """抓取/解析小红书内容时的异常。"""


@dataclass(frozen=True)
class NoteImage:
    index: int  # 从 1 开始的图片序号
    url: str  # 实际下载地址（urlPre 优先，退回 urlDefault）


@dataclass(frozen=True)
class Note:
    title: str
    desc: str
    author: str
    images: list[NoteImage]


@dataclass(frozen=True)
class DownloadedImage:
    image: NoteImage
    path: Path


def parse_note(payload: dict[str, Any]) -> Note:
    """把接口 JSON（data.note）转换成 Note，图片地址优先取 urlPre。"""
    note = _find_note(payload)
    image_list = note.get("imageList") or []

    images: list[NoteImage] = []
    for raw in image_list:
        url = raw.get("urlPre") or raw.get("urlDefault")
        if not url:
            continue
        images.append(
            NoteImage(
                index=len(images) + 1,
                url=url,
            )
        )

    return Note(
        title=str(note.get("title") or ""),
        desc=str(note.get("desc") or ""),
        author=str((note.get("user") or {}).get("nickname") or ""),
        images=images,
    )


def download_images(
    images: list[NoteImage],
    out_dir: str | Path,
    timeout: float = 30,
) -> list[DownloadedImage]:
    """下载图片到 out_dir；文件名稳定，重复运行会跳过已下载文件。"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    downloaded: list[DownloadedImage] = []
    for image in images:
        target = out_dir / _build_filename(image)
        if not target.exists() or target.stat().st_size == 0:
            data, content_type = _http_get(image.url, timeout=timeout)
            temp = target.with_suffix(target.suffix + ".part")
            temp.write_bytes(data)
            temp.replace(target)
        downloaded.append(DownloadedImage(image=image, path=target))
    return downloaded


def _find_note(payload: dict[str, Any]) -> dict[str, Any]:
    data = payload.get("data")
    if isinstance(data, dict) and isinstance(data.get("note"), dict):
        return data["note"]
    if isinstance(payload.get("imageList"), list):
        return payload
    raise XhsError("无法识别的数据结构：缺少 data.note 或 imageList")


def _build_filename(image: NoteImage) -> str:
    path = urllib.parse.urlsplit(image.url).path
    stem = path.rsplit("/", 1)[-1].split("!")[0] or f"image_{image.index}"
    ext = ".webp" if "_webp" in path.lower() else ".jpg"
    return f"{image.index:03d}_{stem}{ext}"


def _http_get(url: str, timeout: float) -> tuple[bytes, str]:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Referer": "https://www.xiaohongshu.com/",
            "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read(), response.headers.get_content_type()
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403, 404):
            raise XhsError(
                f"图片下载失败（HTTP {exc.code}），签名 URL 可能已过期，请重新获取笔记详情"
            ) from exc
        raise XhsError(f"图片下载失败（HTTP {exc.code}）：{url}") from exc
    except urllib.error.URLError as exc:
        raise XhsError(f"图片下载失败（网络错误）：{exc.reason}") from exc


class XhsClient:
    """调用本地 xiaohongshu-mcp 的 MCP 接口获取笔记详情。"""

    def __init__(self, mcp_url: str = DEFAULT_MCP_URL, timeout: float = 120) -> None:
        self.mcp_url = mcp_url
        self.timeout = timeout
        self._session_id: str | None = None
        self._initialized = False

    def fetch_note(self, feed_id: str, xsec_token: str, load_all_comments: bool = False) -> Note:
        result = self.call_tool(
            "get_feed_detail",
            {
                "feed_id": feed_id,
                "xsec_token": xsec_token,
                "load_all_comments": load_all_comments,
            },
        )
        return parse_note(result)

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if not self._initialized:
            self._initialize()
        result = self._rpc("tools/call", {"name": name, "arguments": arguments})
        return _unwrap_tool_result(result)

    def _initialize(self) -> None:
        try:
            self._rpc(
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "xhs-price", "version": "1.0.0"},
                },
            )
        finally:
            self._initialized = True

    def _rpc(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(
            {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        ).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": USER_AGENT,
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id

        request = urllib.request.Request(self.mcp_url, data=body, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                session_id = response.headers.get("Mcp-Session-Id")
                if session_id:
                    self._session_id = session_id
                text = response.read().decode("utf-8")
        except urllib.error.URLError as exc:
            raise XhsError(
                f"无法连接 xiaohongshu-mcp（{self.mcp_url}）：{exc.reason}，请确认服务已启动"
            ) from exc

        message = _parse_rpc_body(text)
        if "error" in message:
            error = message["error"]
            raise XhsError(f"小红书接口错误：{error.get('message', error)}")
        result = message.get("result")
        if not isinstance(result, dict):
            raise XhsError(f"小红书接口返回异常：{text[:300]}")
        return result


def _parse_rpc_body(text: str) -> dict[str, Any]:
    """兼容普通 JSON 响应和 SSE（event/data）响应。"""
    text = text.strip()
    if text.startswith("{"):
        return json.loads(text)
    for line in text.splitlines():
        if line.startswith("data:"):
            chunk = line[len("data:"):].strip()
            if chunk.startswith("{"):
                return json.loads(chunk)
    raise XhsError(f"无法解析 MCP 响应：{text[:300]}")


def _unwrap_tool_result(result: dict[str, Any]) -> dict[str, Any]:
    if result.get("isError"):
        raise XhsError(f"工具调用失败：{_content_text(result)[:300] or '未知错误'}")

    structured = result.get("structuredContent")
    if isinstance(structured, dict) and ("data" in structured or "imageList" in structured):
        return structured

    text = _content_text(result)
    if not text:
        raise XhsError("工具调用未返回内容")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise XhsError(f"笔记内容不是合法 JSON：{text[:300]}") from exc
    if isinstance(payload, dict) and "result" in payload:
        return _unwrap_tool_result(payload["result"])
    return payload


def _content_text(result: dict[str, Any]) -> str:
    parts = []
    for item in result.get("content") or []:
        if isinstance(item, dict) and item.get("type") == "text":
            parts.append(str(item.get("text") or ""))
    return "\n".join(parts).strip()
