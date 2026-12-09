"""各子命令的执行流程。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from .feishu_notifier import FeishuError, FeishuNotifier
from .models import PriceResult
from .product_analyzer import ProductAnalyzer
from .xhs_client import XhsClient, XhsError, download_images

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}


def _collect_images(arguments: list[str]) -> list[Path]:
    """把命令行传入的路径展开成图片列表：目录取其中的图片文件，文件直接使用。"""
    paths: list[Path] = []
    for raw in arguments:
        path = Path(raw)
        if path.is_dir():
            paths.extend(
                sorted(p for p in path.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES)
            )
        elif path.is_file():
            paths.append(path)
        else:
            print(f"⚠️  跳过不存在的路径：{path}", file=sys.stderr)
    return paths


def _analyze(paths: list[Path]) -> list[PriceResult]:
    analyzer = ProductAnalyzer()
    if not analyzer.available:
        print("⚠️  未配置 TOKENHUB_API_KEY，视觉识别不可用，结果将全部失败", file=sys.stderr)
    if not analyzer.searcher.available:
        print("ℹ️  未配置 TENCENTCLOUD_WSA_APIKEY，跳过元宝搜索校准", file=sys.stderr)
    print("🌐  正在分析图片（混元视觉识别 + 元宝搜索）...\n")
    return analyzer.analyze_many(paths)


def _report(paths: list[Path], print_json: bool) -> int:
    """识别图片，输出终端表格和（可选）JSON。"""
    results = _analyze(paths)
    print_report(results)
    if print_json:
        print_json_results(results)
    return 0


def run_analyze(args) -> int:
    """analyze：识别本地图片，输出结果。"""
    paths = _collect_images(args.images)
    if not paths:
        print("找不到图片，请指定图片路径", file=sys.stderr)
        return 1
    return _report(paths, args.print_json)


def run_note(args) -> int:
    """note：通过 xiaohongshu-mcp 抓取笔记图片，下载后走与 analyze 相同的流程。"""
    try:
        note = XhsClient(mcp_url=args.mcp_url).fetch_note(args.feed_id, args.xsec_token)
        downloaded = download_images(note.images, args.out)
    except XhsError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    print(f"笔记：{note.title or '(无标题)'}")
    print(f"图片下载完成：{len(downloaded)} 张 -> {Path(args.out).resolve()}")
    if not downloaded or args.skip_analysis:
        return 0
    return _report([item.path for item in downloaded], args.print_json)


def run_notify_feishu(args) -> int:
    """notify-feishu：识别本地图片，汇总成一张卡片发到飞书群。"""
    paths = _collect_images(args.images)
    if not paths:
        print("找不到图片，请指定图片路径", file=sys.stderr)
        return 1
    results = _analyze(paths)
    print_report(results)
    return _send_to_feishu(args.title, results)


def _send_to_feishu(title: str, results: list[PriceResult]) -> int:
    entries = [
        r
        for r in results
        if not r.is_collage and not r.error and r.complete_pairs
    ]
    if not entries:
        print("没有完整价格对，不发送飞书消息", file=sys.stderr)
        return 1
    # 封面优先用第一张合集图；没有合集图时用第一张有完整价格的图
    cover = next((r for r in results if r.is_collage and not r.error), None)
    if cover is None:
        cover = entries[0]
    print(f"封面图：{Path(cover.image).name}")
    try:
        notifier = FeishuNotifier.from_env()
    except FeishuError as exc:
        print(f"飞书通知配置错误：{exc}", file=sys.stderr)
        return 1
    if not notifier.notify(title, entries, cover.image):
        return 1
    print(f"飞书通知完成：成功发送 1 条汇总消息（单品明细 {len(entries)} 条）")
    return 0


def print_report(results: list[PriceResult]) -> None:
    """终端表格 + 汇总行。"""
    print(f"{'图片':<6}{'商品':<26}{'原价':<10}{'特价':<10}{'耗时':<8}说明")
    print("-" * 90)
    for result in results:
        index = f"#{result.index:02d}"
        elapsed = _fmt_time(result.elapsed)
        if result.error:
            rows = [("-", "-", f"分析失败：{result.error[:32]}")]
        elif result.is_collage:
            rows = [("-", "-", f"合集图片（{len(result.pairs)} 组价格），已跳过")]
        elif not result.pairs:
            rows = [("-", "-", "未识别到价格")]
        else:
            rows = [
                (
                    _fmt(pair.original_price),
                    _fmt(pair.sale_price),
                    pair.evidence,
                )
                for pair in result.pairs
            ]
        for position, row in enumerate(rows):
            product = _fmt_product(result) if position == 0 else ""
            print(
                f"{index:<6}{product:<26}{row[0]:<10}{row[1]:<10}{elapsed:<8}{row[2]}"
            )

    skipped = sum(1 for r in results if r.is_collage and not r.error)
    analyzed = len(results) - skipped
    found = sum(1 for r in results if not r.error and not r.is_collage and r.has_price)
    failed = sum(1 for r in results if r.error)
    pair_count = sum(len(r.pairs) for r in results if not r.error and not r.is_collage)
    product_count = sum(
        1 for r in results if not r.error and not r.is_collage and r.product_name
    )
    total_time = sum(r.elapsed or 0 for r in results)

    print("-" * 90)
    summary = f"识别到价格：{found}/{analyzed} 张，共 {pair_count} 组原价/特价"
    if product_count:
        summary += f"；识别商品 {product_count} 件"
    if skipped:
        summary += f"；跳过合集 {skipped} 张"
    if failed:
        summary += f"；失败 {failed} 张"
    print(summary)
    if total_time:
        count = max(analyzed, 1)
        print(f"分析总耗时：{total_time:.2f}s，平均 {total_time / count:.2f}s/张")


def print_json_results(results: list[PriceResult]) -> None:
    """把识别出的单商品结果以 JSON 数组输出。"""
    items = []
    for result in results:
        data = result.to_dict()
        if data is not None:
            items.append({"image": result.index, **data})
    print("\nJSON 输出：")
    print(json.dumps(items, ensure_ascii=False, indent=2))


def _fmt_product(result: PriceResult) -> str:
    if result.is_collage:
        return "—"
    text = result.product_name or ""
    desc = result.product_desc or ""
    if desc:
        text = f"{text} · {desc}" if text else desc
    if len(text) > 24:
        text = text[:22] + "…"
    return text or "—"


def _fmt(value: float | None) -> str:
    if value is None:
        return "-"
    return f"¥{value:g}"


def _fmt_time(value: float | None) -> str:
    return f"{value:.2f}s" if value is not None else "-"
