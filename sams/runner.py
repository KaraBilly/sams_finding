"""运行入口：解析参数、决定时间窗口、续跑未完成的图、收尾 flush 追踪。"""

from __future__ import annotations

import argparse
import json
import os
import sys

from langgraph.checkpoint.sqlite import SqliteSaver

from .config import CHECKPOINT, COLD_START_SECONDS, ENV_FILE, STATE_DB, load_env, now_ts
from .graph import build_graph
from .llm import LLMClient
from .tracing import langfuse_enabled


def main() -> int:
    parser = argparse.ArgumentParser(description="山姆降价监控定时任务")
    parser.add_argument("--no-notify", action="store_true", help="不发通知（飞书 / 邮件）")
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
