"""数据源：读取 config/sources.json、抓取候选笔记、判定降价帖、下载图片。"""

from __future__ import annotations

import json
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

from .config import DROP_WORDS, PRICE_COMPARE, SOURCES_FILE, now_ts
from .xhs_client import collect, resolve, search

XHS_REFERER = "https://www.xiaohongshu.com/"


def load_sources() -> list[dict]:
    """账号按顺序标 A、B、C…，关键词标 K1、K2…。"""
    config = json.loads(SOURCES_FILE.read_text(encoding="utf-8"))
    sources: list[dict] = []
    for index, account in enumerate(config["accounts"]):
        sources.append({
            "tag": chr(ord("A") + index),
            "label": f"账号 {account.get('nickname') or account['red_id']}",
            "kind": "account",
            "arg": account["red_id"],
            "user_id": account.get("user_id", ""),
            "xsec_token": account.get("xsec_token", ""),
        })
    for index, keyword in enumerate(config["keywords"], start=1):
        sources.append({
            "tag": f"K{index}",
            "label": f"关键词「{keyword['keyword']}」前{keyword['top']}篇",
            "kind": "keyword",
            "arg": keyword["keyword"],
            "sort": keyword.get("sort"),
            "top": keyword["top"],
        })
    return sources


def fetch_source(source: dict, days: int, work: Path) -> list[dict]:
    """拉候选笔记（含详情 time 与图片），结果同时写到 work/src_<tag>.json 便于排查。"""
    if source["kind"] == "account":
        account = resolve(source["arg"], source.get("user_id", ""), source.get("xsec_token", ""))
        recs = [{"id": feed["id"], "token": feed.get("xsecToken", ""),
                 "title": (feed.get("noteCard") or {}).get("displayTitle", "")}
                for feed in account["feeds"]]
    else:
        feeds = sorted(search(source["arg"], source.get("sort")),
                       key=lambda feed: feed.get("index", 999))
        recs = [{"id": feed["id"], "token": feed.get("xsecToken", ""),
                 "title": (feed.get("noteCard") or {}).get("displayTitle", "")}
                for feed in feeds[:source["top"]]]
    found = collect(recs, days, now_ts())
    (work / f"src_{source['tag']}.json").write_text(
        json.dumps({"source": source["arg"], "found": found}, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )
    return found


def judge(rec: dict) -> bool:
    """标题/正文是否含降价信号。

    纯新品、常规标价、无价格对比的帖子既没有降价词也没有「原价 X → 现价 Y」，
    在这里直接排除；真正的价格对比由图片识别阶段核实。
    """
    text = f"{rec.get('title') or ''} {rec.get('desc') or ''}"
    lowered = text.lower()
    return any(word in lowered for word in DROP_WORDS) or bool(PRICE_COMPARE.search(text))


def download_images(posts: list[dict], work: Path) -> dict[str, list[Path]]:
    """下载帖子图片（带 referer，webp 转 jpg），返回 post_id → 本地路径。"""
    img_dir = work / "imgs"
    img_dir.mkdir(parents=True, exist_ok=True)
    by_post: dict[str, list[Path]] = {}
    for post in posts:
        paths = [
            path for index, url in enumerate(post.get("imgs") or [])
            if url and (path := _download_one(url, img_dir / f"{post['id']}_{index}"))
        ]
        if paths:
            by_post[post["id"]] = paths
    return by_post


def _download_one(url: str, base: Path) -> Path | None:
    request = urllib.request.Request(url, headers={"Referer": XHS_REFERER})
    raw = base.with_suffix(".webp")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            if response.status != 200:
                return None
            raw.write_bytes(response.read())
    except (urllib.error.URLError, OSError) as exc:
        print(f"⚠️  图片下载失败 {base.name}：{exc}", file=sys.stderr)
        return None
    jpg = base.with_suffix(".jpg")
    subprocess.run(
        ["sips", "-s", "format", "jpeg", "-s", "formatOptions", "85", str(raw), "--out", str(jpg)],
        capture_output=True, text=True,
    )
    if jpg.exists():
        raw.unlink(missing_ok=True)
        return jpg
    return raw  # 没有 sips（非 macOS）时保留 webp，视觉模型按 mime 识别
