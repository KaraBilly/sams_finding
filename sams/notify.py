"""通知：飞书自建应用发文本摘要；未配置时只打印清单路径。"""

from __future__ import annotations

import json
import os
import sys

from .config import FEISHU_BASE
from .utils import fmt_ts, http_post_json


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
