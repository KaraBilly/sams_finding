"""xiaohongshu-mcp 服务（默认 http://localhost:18060）的 HTTP 客户端。

所有请求串行执行：服务是单浏览器实例，并发会互相打断。
"""

from __future__ import annotations

import time

from .config import XHS_MCP_BASE
from .utils import fmt_ts, http_json


def _request(method: str, path: str, body: dict | None = None, timeout: int = 120,
             retries: int = 1) -> dict:
    """请求服务；浏览器首次启动可能报错，失败后等 3 秒重试一次。"""
    last: RuntimeError | None = None
    for attempt in range(retries + 1):
        try:
            return http_json(method, f"{XHS_MCP_BASE}{path}", body, timeout=timeout)
        except RuntimeError as exc:
            last = exc
            if attempt < retries:
                time.sleep(3)
    raise last  # type: ignore[misc]


def login_status() -> dict:
    return _request("GET", "/api/v1/login/status")


def search(keyword: str, sort_by: str | None = None) -> list[dict]:
    body: dict = {"keyword": keyword}
    if sort_by:
        body["filters"] = {"sort_by": sort_by}
    data = _request("POST", "/api/v1/feeds/search", body)
    return (data.get("data") or {}).get("feeds", []) if data.get("success") else []


def profile(user_id: str, xsec_token: str, tab: str = "note") -> tuple[dict, list[dict]]:
    data = _request("POST", "/api/v1/user/profile",
                    {"user_id": user_id, "xsec_token": xsec_token, "tab": tab})
    inner = ((data.get("data") or {}).get("data") or {}) if data.get("success") else {}
    return inner.get("userBasicInfo", {}), inner.get("feeds", [])


def detail(feed_id: str, xsec_token: str) -> dict | None:
    data = _request("POST", "/api/v1/feeds/detail",
                    {"feed_id": feed_id, "xsec_token": xsec_token})
    if not data.get("success"):
        return None
    return ((data.get("data") or {}).get("data") or {}).get("note")


def resolve(red_id: str, user_id: str = "", xsec_token: str = "") -> dict:
    """定位账号主页：配置里的 user_id/token 失效时用 redId 搜索兜底。"""
    if user_id and xsec_token:
        info, feeds = profile(user_id, xsec_token, "note")
        if info.get("redId") == red_id:
            return {"red_id": red_id, "user_id": user_id,
                    "nickname": info.get("nickname"), "feeds": feeds}
    for hit in search(red_id):
        user = (hit.get("noteCard") or {}).get("user") or {}
        uid = user.get("userId")
        if not uid or (user_id and uid != user_id):
            continue
        info, feeds = profile(uid, hit.get("xsecToken", ""), "note")
        return {"red_id": red_id, "user_id": uid,
                "nickname": info.get("nickname"), "feeds": feeds}
    raise RuntimeError(f"未定位到账号 {red_id}")


def collect(recs: list[dict], days: int, now: int, max_detail: int = 8) -> list[dict]:
    """逐篇取详情并按时间窗口过滤，返回抓取结果。"""
    cutoff = now - days * 86400
    found: list[dict] = []
    for rec in recs[:max_detail]:
        note = detail(rec["id"], rec.get("token", ""))
        if not note:
            continue
        ts = note.get("time", 0) / 1000
        if ts < cutoff:
            continue
        found.append({
            "id": rec["id"],
            "token": rec.get("token", ""),
            "title": note.get("title") or rec.get("title", ""),
            "desc": note.get("desc", ""),
            "time": fmt_ts(ts, "%Y-%m-%d %H:%M"),
            "ts": ts,
            "user": (note.get("user") or {}).get("nickname"),
            "imgs": [image.get("urlDefault", "") for image in note.get("imageList", [])],
        })
        time.sleep(0.3)
    return found
