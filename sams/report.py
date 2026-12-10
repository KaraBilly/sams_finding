"""HTML 清单渲染：结论速览卡 + 按降幅排序的降价商品 + 待核实区 + 按来源分组明细。"""

from __future__ import annotations

import html

from .utils import fmt_ts


def fmt_price(value: float | None) -> str:
    if value is None:
        return "待核实"
    text = f"¥{value:,.2f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def bar_class(pct: float) -> str:
    """降幅分档配色：≥40% 深红，20~40% 橙红，<20% 浅橙。"""
    if pct >= 40:
        return "bar-high"
    return "bar-mid" if pct >= 20 else "bar-low"


def _cards(source_stats: list[dict]) -> str:
    return "".join(
        f'<div class="card"><div class="card-tag">{html.escape(s["tag"])}</div>'
        f'<div class="card-label">{html.escape(s["label"])}</div>'
        f'<div class="card-num">{s["hits"]}<span> 篇命中</span></div>'
        f'<div class="card-sub">窗口内新帖 {s["new_posts"]} 篇 · 降价商品 {s["items"]} 件</div></div>'
        for s in source_stats
    )


def _ranked_rows(ranked: list[dict]) -> str:
    if not ranked:
        return '<div class="empty">本次无降价</div>'
    return "".join(
        f'<div class="item">'
        f'<div class="item-head"><span class="pct">↓{i["drop_pct"]:.0f}%</span>'
        f'<span class="name">{html.escape(i["product_name"] or "待核实")}</span></div>'
        f'<div class="bar"><div class="bar-fill {bar_class(i["drop_pct"])}" '
        f'style="width:{min(i["drop_pct"], 100):.1f}%"></div></div>'
        f'<div class="meta">原价 <s>{fmt_price(i["original_price"])}</s> → '
        f'现价 <b>{fmt_price(i["current_price"])}</b>'
        f'（降 {i["drop_pct"]:.0f}% / 省 <b class="save">{fmt_price(i["saved"])}</b>）</div>'
        f'<div class="src">{html.escape(i["source_label"])} · '
        f'<a href="{html.escape(i["url"])}">{html.escape(i["post_title"] or "(无标题)")}</a>'
        f' · {html.escape(i["post_time"])}</div>'
        f'</div>'
        for i in ranked
    )


def _pending_html(pending: list[dict]) -> str:
    if not pending:
        return ""
    entries = "".join(
        f'<li>{html.escape(i["product_name"] or "未识别商品名")} · '
        f'原价 {fmt_price(i["original_price"])} / 现价 {fmt_price(i["current_price"])} · '
        f'{html.escape(i["source_label"])} · '
        f'<a href="{html.escape(i["url"])}">{html.escape(i["post_title"] or "(无标题)")}</a></li>'
        for i in pending
    )
    return (
        '<h2>待核实 / 仅现价（价格不完整，未计入降幅排名）</h2>'
        f'<ul class="pending">{entries}</ul>'
    )


def _groups_html(source_stats: list[dict], hit_posts: list[dict]) -> str:
    groups = ""
    for stat in source_stats:
        posts = [p for p in hit_posts if stat["tag"] in p["sources"]]
        if not posts:
            continue
        entries = "".join(
            f'<li>{html.escape(p["time"])} · '
            f'<a href="{html.escape(p["url"])}">{html.escape(p["title"] or "(无标题)")}</a>'
            + (
                "".join(
                    f'<div class="sub">· {html.escape(i["product_name"] or "待核实")} '
                    f'{fmt_price(i["original_price"])} → {fmt_price(i["current_price"])}'
                    f'（降 {i["drop_pct"]:.0f}% / 省 {fmt_price(i["saved"])}）</div>'
                    for i in p["items"]
                )
                if p["items"]
                else '<div class="sub">· 命中降价信号但未提取到可核实价格</div>'
            )
            + "</li>"
            for p in posts
        )
        groups += (
            f'<div class="group"><h3>{html.escape(stat["tag"])} · {html.escape(stat["label"])}'
            f'（命中 {len(posts)} 篇）</h3><ul>{entries}</ul></div>'
        )
    return f"<h2>按来源分组明细</h2>{groups}" if groups else ""


STYLE = """
body{font-family:-apple-system,"PingFang SC",sans-serif;max-width:920px;margin:0 auto;padding:28px;background:#f6f7f9;color:#1f2329}
h1{font-size:24px;margin:0 0 6px}
.window{color:#646a73;font-size:14px;margin-bottom:20px}
.cards{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:24px}
.card{flex:1;min-width:220px;background:#fff;border-radius:12px;padding:16px;box-shadow:0 1px 3px rgba(0,0,0,.08)}
.card-tag{display:inline-block;background:#1f2329;color:#fff;border-radius:6px;padding:1px 8px;font-size:12px}
.card-label{margin:8px 0 4px;font-size:14px;color:#646a73}
.card-num{font-size:30px;font-weight:700}
.card-num span{font-size:14px;font-weight:400;color:#646a73}
.card-sub{font-size:12px;color:#8f959e;margin-top:4px}
.item{background:#fff;border-radius:12px;padding:16px;margin-bottom:12px;box-shadow:0 1px 3px rgba(0,0,0,.08)}
.item-head{display:flex;align-items:baseline;gap:12px}
.pct{font-size:26px;font-weight:800;color:#e1251b}
.name{font-size:16px;font-weight:600}
.bar{height:10px;background:#eef0f3;border-radius:5px;margin:10px 0;overflow:hidden}
.bar-fill{height:100%;border-radius:5px}
.bar-high{background:#c4141a}
.bar-mid{background:#f97316}
.bar-low{background:#fdba74}
.meta{font-size:14px}
.save{color:#e1251b}
.src{font-size:12px;color:#8f959e;margin-top:8px}
.src a,.hits a,.pending a{color:#3370ff;text-decoration:none}
.empty{background:#fff;border-radius:12px;padding:40px;text-align:center;font-size:18px;color:#646a73}
h2{font-size:16px;margin:24px 0 8px}
ul{background:#fff;border-radius:12px;padding:16px 16px 16px 32px;margin:0}
li{font-size:13px;line-height:1.9;color:#4e5969}
.group{margin-bottom:14px}
.group h3{font-size:14px;margin:0 0 6px;color:#1f2329}
.sub{font-size:12px;color:#646a73;padding-left:8px}
.note{margin-top:20px;font-size:12px;color:#8f959e}
"""


def build_html(now: int, window_start: int, source_stats: list[dict], items: list[dict],
               pending: list[dict], hit_posts: list[dict]) -> str:
    ranked = sorted(items, key=lambda i: i["drop_pct"], reverse=True)
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>山姆降价清单 {fmt_ts(now, "%Y-%m-%d %H:%M")}</title>
<style>{STYLE}</style></head><body>
<h1>山姆降价清单</h1>
<div class="window">生成时间 {fmt_ts(now, "%Y-%m-%d %H:%M")} · 窗口 {fmt_ts(window_start)} ~ {fmt_ts(now)} ·
共 {len(ranked)} 件降价商品</div>
<div class="cards">{_cards(source_stats)}</div>
<h2>降价商品（按降幅从大到小）</h2>
{_ranked_rows(ranked)}
{_pending_html(pending)}
{_groups_html(source_stats, hit_posts)}
<div class="note">备注：价格来自图片识别，可能有偏差，以门店价签为准。</div>
</body></html>
"""
