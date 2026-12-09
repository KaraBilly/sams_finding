"""命令行参数定义。"""

from __future__ import annotations

import argparse
import os


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m xhs_price",
        description="识别山姆商品图片里的名称、原价与特价，可推送飞书",
    )
    parser.add_argument("--out", default="images", help="图片保存目录，默认 images")
    parser.add_argument(
        "--mcp-url",
        default=os.getenv("XHS_MCP_URL", "http://localhost:18060/mcp"),
        help="xiaohongshu-mcp 地址，也可用环境变量 XHS_MCP_URL",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)
    analyze = subparsers.add_parser("analyze", help="识别本地图片并输出结果")
    analyze.add_argument("images", nargs="+", help="图片路径（支持多个）")

    note = subparsers.add_parser("note", help="抓取小红书笔记图片并识别")
    note.add_argument("--feed-id", required=True, help="小红书笔记 ID")
    note.add_argument("--xsec-token", required=True, help="笔记访问令牌 xsec_token")

    notify = subparsers.add_parser(
        "notify-feishu", help="识别本地图片并把价格汇总发送到飞书群"
    )
    notify.add_argument("images", nargs="+", help="图片路径（支持多个）")
    notify.add_argument("--title", default="山姆特价汇总", help="卡片副标题")

    for sub in (analyze, note, notify):
        sub.add_argument("--print-json", action="store_true", help="额外输出商品 JSON")
        sub.add_argument("--skip-analysis", action="store_true", help="只下载图片，不做识别")

    return parser
