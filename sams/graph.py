"""LangGraph 编排：init → fetch → select → download → recognize →（refine）→ render → notify → commit。

中止路径（全部抓取失败 / 图片全下不到 / 视觉识别全失败）直接 END，不写 checkpoint，
下次重跑会从断点续跑（状态由 SqliteSaver 落盘）。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from langgraph.graph import END, START, StateGraph

from .config import (
    CHECKPOINT, MAX_REFINE, MAX_TOTAL_IMAGES, OUT_DIR, USAGE_LOG, VISION_WORKERS, WORK_DIR,
)
from .llm import LLMClient
from .mail import mail_send
from .notify import build_summary, feishu_send
from .report import build_html
from .search import refine_item
from .sources import download_images, fetch_source, judge, load_sources
from .state import MonitorState
from .triage import is_collage
from .usage import usage_summary, usage_totals
from .utils import fmt_ts, parallel_map
from .vision import recognize_image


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
    """3b. 预筛掉合集图后做 LLM 视觉识别：每张图一次调用，4 并发。"""
    tasks = [
        (post, Path(path))
        for post in state["posts"]
        for path in state["images"].get(post["id"], [])
    ]
    if tasks:
        flags = parallel_map(lambda task: is_collage(task[1]), tasks, VISION_WORKERS)
        skipped = [path.name for (_, path), flag in zip(tasks, flags) if flag]
        if skipped:
            print(f"⏭️  跳过合集图 {len(skipped)} 张：{'、'.join(skipped)}")
        tasks = [task for task, flag in zip(tasks, flags) if not flag]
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
    """5. 通知：飞书与邮件各自独立发送，均未配置则只打印清单路径。"""
    print("—" * 60)
    print(state["summary"])
    print("—" * 60)
    if not state["notify"]:
        print("ℹ️  已跳过通知（--no-notify）")
        return {"notified": False, "mailed": False}
    notified = feishu_send(state["summary"])
    print("✅ 飞书摘要已发送" if notified else "ℹ️  未发送飞书，请直接查看清单文件")
    subject = f"山姆降价监控 {fmt_ts(state['now'], '%m-%d %H:%M')}"
    html_path = Path(state["html_path"]) if state["html_path"] else None
    mailed = mail_send(subject, state["summary"], html_path)
    print("✅ 邮件已发送" if mailed else "ℹ️  未发送邮件，请直接查看清单文件")
    return {"notified": notified, "mailed": mailed}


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
                "mailed": state["mailed"],
                "usage": usage_totals(),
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
