"""sams/report.py：价格格式化、降幅配色、HTML 清单渲染。"""

import pytest

from sams.report import bar_class, build_html, fmt_price
from sams.utils import fmt_ts

NOW = 1_763_000_000
WINDOW_START = NOW - 86400


@pytest.mark.parametrize("value,expected", [
    (None, "待核实"),
    (12.5, "¥12.5"),
    (1000, "¥1,000"),
    (100.0, "¥100"),
    (0.5, "¥0.5"),
    (1000.10, "¥1,000.1"),
    (1234.567, "¥1,234.57"),
])
def test_fmt_price(value, expected):
    assert fmt_price(value) == expected


@pytest.mark.parametrize("pct,expected", [
    (100, "bar-high"),
    (40, "bar-high"),
    (39.99, "bar-mid"),
    (20, "bar-mid"),
    (19.99, "bar-low"),
    (0, "bar-low"),
])
def test_bar_class(pct, expected):
    assert bar_class(pct) == expected


def test_build_html_ranks_items_by_drop(item_factory):
    items = [
        item_factory(name="小降", original=100, current=90),
        item_factory(name="大降", original=100, current=40),
        item_factory(name="中降", original=100, current=70),
    ]

    html = build_html(NOW, WINDOW_START, [], items, [], [])

    assert html.index("大降") < html.index("中降") < html.index("小降")
    assert "共 3 件降价商品" in html
    assert f"生成时间 {fmt_ts(NOW, '%Y-%m-%d %H:%M')}" in html
    assert f"窗口 {fmt_ts(WINDOW_START)} ~ {fmt_ts(NOW)}" in html
    assert "↓60%" in html and "bar-high" in html
    assert "↓10%" in html and "bar-low" in html


def test_build_html_without_items():
    html = build_html(NOW, WINDOW_START, [], [], [], [])

    assert "本次无降价" in html
    assert "共 0 件降价商品" in html
    assert "待核实 / 仅现价" not in html
    assert "按来源分组明细" not in html


def test_build_html_escapes_untrusted_text(item_factory):
    items = [item_factory(name="<script>alert(1)</script>", original=100, current=50,
                          post_title='"><img src=x>', url="https://x/?a=1&b=2")]
    pending = [item_factory(name="<b>待核实</b>", original=None, current=50)]

    html = build_html(NOW, WINDOW_START, [], items, pending, [])

    assert "<script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "&quot;&gt;&lt;img src=x&gt;" in html
    assert "https://x/?a=1&amp;b=2" in html
    assert "&lt;b&gt;待核实&lt;/b&gt;" in html


def test_build_html_renders_pending_section(item_factory):
    pending = [item_factory(name=None, original=None, current=59)]

    html = build_html(NOW, WINDOW_START, [], [], pending, [])

    assert "待核实 / 仅现价（价格不完整，未计入降幅排名）" in html
    assert "未识别商品名" in html
    assert "原价 待核实 / 现价 ¥59" in html


def test_build_html_renders_source_cards_and_groups(item_factory):
    source_stats = [
        {"tag": "A", "label": "账号 山姆特价", "new_posts": 3, "hits": 2, "items": 1},
        {"tag": "K1", "label": "关键词「山姆特价」前6篇", "new_posts": 1, "hits": 0, "items": 0},
    ]
    items = [item_factory(name="瑞士卷", original=100, current=50, post_id="p1")]
    hit_posts = [
        {"id": "p1", "title": "特价帖", "time": "2026-12-11 09:00", "sources": ["A"],
         "url": "https://x/p1", "text_hit": True, "items": items},
        {"id": "p2", "title": "只命中关键词", "time": "2026-12-11 08:00", "sources": ["A"],
         "url": "https://x/p2", "text_hit": True, "items": []},
    ]

    html = build_html(NOW, WINDOW_START, source_stats, items, [], hit_posts)

    assert "账号 山姆特价" in html
    assert "窗口内新帖 3 篇 · 降价商品 1 件" in html
    assert "A · 账号 山姆特价（命中 2 篇）" in html
    assert "· 瑞士卷 ¥100 → ¥50（降 50% / 省 ¥50）" in html
    assert "命中降价信号但未提取到可核实价格" in html
    assert "K1 · 关键词" not in html  # 无命中帖的来源不出分组


def test_build_html_caps_bar_width(item_factory):
    items = [item_factory(name="异常", original=10, current=-5)]  # drop_pct = 150

    html = build_html(NOW, WINDOW_START, [], items, [], [])

    assert "width:100.0%" in html


def test_build_html_marks_missing_product_name(item_factory):
    items = [item_factory(name=None, original=100, current=50)]

    html = build_html(NOW, WINDOW_START, [], items, [], [])

    assert '<span class="name">待核实</span>' in html
