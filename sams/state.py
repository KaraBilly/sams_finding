"""图状态定义：每个节点只写自己负责的键。"""

from __future__ import annotations

from typing import TypedDict


class MonitorState(TypedDict):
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
    mailed: bool
    refine: bool
    notify: bool
    max_images: int
