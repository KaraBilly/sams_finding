"""sams/graph.py：各节点与路由函数的单元测试（外部依赖全部替身）。"""

import json
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import MemorySaver

from sams import graph
from sams.utils import fmt_ts

NOW = 1_763_000_000
WINDOW_START = NOW - 86400
SOURCES = [
    {"tag": "A", "label": "账号 山姆特价", "kind": "account", "arg": "r1"},
    {"tag": "K1", "label": "关键词「山姆特价」前6篇", "kind": "keyword", "arg": "山姆特价"},
]


@pytest.fixture(autouse=True)
def no_triage(monkeypatch):
    """预筛默认全部放行，避免单测去打真实的 Ollama。"""
    monkeypatch.setattr(graph, "is_collage", lambda path: False)


def test_node_init_creates_work_dir_and_loads_sources(monkeypatch, tmp_path, state_factory,
                                                     fake_llm_client):
    monkeypatch.setattr(graph, "WORK_DIR", tmp_path)
    monkeypatch.setattr(graph, "LLMClient", fake_llm_client)
    monkeypatch.setattr(graph, "load_sources", lambda: SOURCES)

    result = graph.node_init(state_factory(now=NOW))

    work = Path(result["work"])
    assert work.parent == tmp_path
    assert work.name == fmt_ts(NOW, "%Y%m%d_%H%M%S")
    assert work.is_dir()
    assert result["sources"] == SOURCES


def test_node_fetch_collects_each_source_and_records_errors(monkeypatch, tmp_path, state_factory):
    seen = []

    def fake_fetch(source, days, work):
        seen.append((source["tag"], days, work))
        if source["tag"] == "K1":
            raise RuntimeError("mcp 未登录")
        return [{"id": "p1"}]

    monkeypatch.setattr(graph, "fetch_source", fake_fetch)

    result = graph.node_fetch(state_factory(sources=SOURCES, work=str(tmp_path)))

    assert result == {"raw": {"A": [{"id": "p1"}], "K1": []},
                      "fetch_errors": ["K1: mcp 未登录"]}
    assert [tag for tag, _, _ in seen] == ["A", "K1"]
    assert seen[0][2] == tmp_path


@pytest.mark.parametrize("span,expected_days", [
    (0, 1),
    (1, 1),
    (86400, 1),
    (86401, 2),
    (3 * 86400, 3),
])
def test_node_fetch_rounds_window_up_to_days(monkeypatch, tmp_path, state_factory, span,
                                            expected_days):
    days = []
    monkeypatch.setattr(graph, "fetch_source",
                        lambda source, d, work: days.append(d) or [])

    graph.node_fetch(state_factory(sources=SOURCES[:1], work=str(tmp_path),
                                   now=NOW, window_start=NOW - span))

    assert days == [expected_days]


def test_route_after_fetch_aborts_when_all_sources_fail(state_factory):
    state = state_factory(sources=SOURCES, fetch_errors=["A: x", "K1: y"])

    assert graph.route_after_fetch(state) == "abort"


def test_route_after_fetch_continues_when_one_source_succeeds(state_factory):
    state = state_factory(sources=SOURCES, fetch_errors=["K1: y"])

    assert graph.route_after_fetch(state) == "select"


def test_node_select_filters_dedupes_and_limits_images(state_factory, rec_factory):
    raw = {
        "A": [
            rec_factory(post_id="p1", title="山姆降价了", imgs=["a1", "a2", "a3"]),
            rec_factory(post_id="old", ts=WINDOW_START - 1, title="降价", imgs=["x"]),
        ],
        "K1": [
            rec_factory(post_id="p1", title="山姆降价了", imgs=["a1", "a2", "a3"]),
            rec_factory(post_id="p2", title="新品上市", imgs=["b1", "b2"]),
        ],
    }

    result = graph.node_select(state_factory(sources=SOURCES, raw=raw, max_images=2))

    posts = {post["id"]: post for post in result["posts"]}
    assert set(posts) == {"p1", "p2"}  # 窗口外的 old 被丢弃
    assert posts["p1"]["sources"] == ["A", "K1"]  # 同一 feed_id 合并来源
    assert posts["p1"]["source_label"] == "账号 山姆特价"
    assert posts["p1"]["url"] == "https://www.xiaohongshu.com/explore/p1?xsec_token=tk"
    assert posts["p1"]["text_hit"] is True
    assert posts["p1"]["imgs"] == ["a1", "a2"]  # 命中帖按 max_images 截断
    assert posts["p2"]["text_hit"] is False
    assert posts["p2"]["imgs"] == ["b1"]  # 未命中帖只看首图
    assert result["expected_images"] == 3


def test_node_select_respects_global_image_budget(monkeypatch, state_factory, rec_factory):
    monkeypatch.setattr(graph, "MAX_TOTAL_IMAGES", 2)
    raw = {"A": [
        rec_factory(post_id="p1", title="降价", imgs=["a1", "a2"]),
        rec_factory(post_id="p2", title="降价", imgs=["b1", "b2"]),
    ]}

    result = graph.node_select(state_factory(sources=SOURCES[:1], raw=raw, max_images=6))

    posts = {post["id"]: post for post in result["posts"]}
    assert posts["p1"]["imgs"] == ["a1", "a2"]
    assert posts["p2"]["imgs"] == []  # 预算耗尽
    assert result["expected_images"] == 2


def test_node_select_keeps_posts_without_images(state_factory, rec_factory):
    raw = {"A": [rec_factory(post_id="p1", title="特价", imgs=[])]}

    result = graph.node_select(state_factory(sources=SOURCES[:1], raw=raw))

    assert result["posts"][0]["imgs"] == []
    assert result["expected_images"] == 0


def test_node_download_only_sends_posts_with_images(monkeypatch, tmp_path, state_factory):
    captured = {}

    def fake_download(posts, work):
        captured.update(posts=posts, work=work)
        return {"p1": [Path("/tmp/p1_0.jpg")]}

    monkeypatch.setattr(graph, "download_images", fake_download)
    posts = [{"id": "p1", "imgs": ["u1"]}, {"id": "p2", "imgs": []}]

    result = graph.node_download(state_factory(posts=posts, work=str(tmp_path)))

    assert result == {"images": {"p1": ["/tmp/p1_0.jpg"]}}
    assert [post["id"] for post in captured["posts"]] == ["p1"]
    assert captured["work"] == tmp_path


def test_route_after_download_aborts_when_all_images_fail(state_factory):
    state = state_factory(expected_images=3, images={})

    assert graph.route_after_download(state) == "abort"


def test_route_after_download_continues_with_partial_images(state_factory):
    state = state_factory(expected_images=3, images={"p1": ["/tmp/a.jpg"]})

    assert graph.route_after_download(state) == "recognize"


def test_route_after_download_continues_when_nothing_expected(state_factory):
    state = state_factory(expected_images=0, images={})

    assert graph.route_after_download(state) == "recognize"


def make_posts():
    return [{
        "id": "p1", "source_label": "账号 山姆特价", "title": "特价帖",
        "time": "2026-12-11 09:00", "url": "https://x/p1", "imgs": [],
    }]


def test_node_recognize_splits_items_and_pending(monkeypatch, tmp_path, state_factory):
    results = {
        "a.jpg": ([
            {"product_name": "瑞士卷", "original_price": 100.0, "current_price": 50.0,
             "uncertain": False},
            {"product_name": "涨价了", "original_price": 100.0, "current_price": 120.0,
             "uncertain": False},
            {"product_name": "没降价", "original_price": 100.0, "current_price": 100.0,
             "uncertain": False},
        ], None),
        "b.jpg": ([
            {"product_name": "瑞士卷", "original_price": 100.0, "current_price": 50.0,
             "uncertain": False},  # 与 a.jpg 重复
            {"product_name": "牛奶", "original_price": 30.0, "current_price": None,
             "uncertain": True},
        ], None),
    }
    monkeypatch.setattr(graph, "recognize_image", lambda path: results[path.name])
    images = {"p1": [str(tmp_path / "a.jpg"), str(tmp_path / "b.jpg")]}

    result = graph.node_recognize(state_factory(posts=make_posts(), images=images))

    assert result["vision_failed"] == 0
    assert [item["product_name"] for item in result["items"]] == ["瑞士卷"]
    item = result["items"][0]
    assert item["saved"] == 50.0
    assert item["drop_pct"] == 50.0
    assert item["post_id"] == "p1"
    assert item["source_label"] == "账号 山姆特价"
    assert item["post_title"] == "特价帖"
    assert item["post_time"] == "2026-12-11 09:00"
    assert item["url"] == "https://x/p1"
    assert item["image"] == str(tmp_path / "a.jpg")
    assert [entry["product_name"] for entry in result["pending"]] == ["涨价了", "没降价", "牛奶"]


def test_node_recognize_skips_collage_images(monkeypatch, tmp_path, state_factory):
    monkeypatch.setattr(graph, "is_collage", lambda path: path.name == "collage.jpg")
    seen = []
    monkeypatch.setattr(graph, "recognize_image",
                        lambda path: seen.append(path.name) or ([], None))
    images = {"p1": [str(tmp_path / "collage.jpg"), str(tmp_path / "single.jpg")]}

    result = graph.node_recognize(state_factory(posts=make_posts(), images=images))

    assert seen == ["single.jpg"]
    assert result == {"items": [], "pending": [], "vision_failed": 0}


def test_node_recognize_counts_failures(monkeypatch, tmp_path, state_factory):
    monkeypatch.setattr(graph, "recognize_image", lambda path: ([], "HTTP 500"))
    images = {"p1": [str(tmp_path / "a.jpg"), str(tmp_path / "b.jpg")]}

    result = graph.node_recognize(state_factory(posts=make_posts(), images=images))

    assert result == {"items": [], "pending": [], "vision_failed": 2}


def test_node_recognize_without_images(state_factory):
    result = graph.node_recognize(state_factory(posts=make_posts(), images={}))

    assert result == {"items": [], "pending": [], "vision_failed": 0}


def test_route_after_recognize_aborts_when_vision_totally_fails(state_factory):
    state = state_factory(vision_failed=2, items=[], pending=[])

    assert graph.route_after_recognize(state) == "abort"


def test_route_after_recognize_refines_when_items_exist(state_factory, item_factory):
    state = state_factory(vision_failed=1, items=[item_factory()], pending=[], refine=True)

    assert graph.route_after_recognize(state) == "refine"


def test_route_after_recognize_skips_refine_when_disabled(state_factory, item_factory):
    state = state_factory(items=[item_factory()], refine=False)

    assert graph.route_after_recognize(state) == "render"


def test_route_after_recognize_renders_when_only_pending(state_factory, item_factory):
    state = state_factory(vision_failed=1, items=[], pending=[item_factory()])

    assert graph.route_after_recognize(state) == "render"


def test_node_refine_only_touches_top_items(monkeypatch, state_factory, item_factory):
    monkeypatch.setattr(graph, "MAX_REFINE", 2)
    refined = []

    def fake_refine(item):
        refined.append(item["product_name"])
        item["product_name"] = f"{item['product_name']}（已校准）"
        return item

    monkeypatch.setattr(graph, "refine_item", fake_refine)
    items = [
        item_factory(name="小降", original=100, current=90),
        item_factory(name="大降", original=100, current=40),
        item_factory(name="中降", original=100, current=70),
    ]

    result = graph.node_refine(state_factory(items=items))

    assert sorted(refined) == sorted(["大降", "中降"])
    assert result["items"] is items
    assert items[0]["product_name"] == "小降"  # 降幅最小的不校准


def test_node_render_writes_html_and_result_json(monkeypatch, tmp_path, state_factory,
                                                item_factory):
    monkeypatch.setattr(graph, "OUT_DIR", tmp_path / "out")
    work = tmp_path / "work"
    work.mkdir()
    posts = [
        {"id": "p1", "title": "特价帖", "time": "2026-12-11 09:00", "sources": ["A"],
         "url": "https://x/p1", "text_hit": True},
        {"id": "p2", "title": "新品", "time": "2026-12-11 08:00", "sources": ["K1"],
         "url": "https://x/p2", "text_hit": False},
    ]
    items = [item_factory(name="瑞士卷", source_label="账号 山姆特价", post_id="p1")]

    result = graph.node_render(state_factory(sources=SOURCES, posts=posts, items=items,
                                            pending=[], work=str(work)))

    assert result["source_stats"] == [
        {"tag": "A", "label": "账号 山姆特价", "new_posts": 1, "hits": 1, "items": 1},
        {"tag": "K1", "label": "关键词「山姆特价」前6篇", "new_posts": 1, "hits": 0, "items": 0},
    ]
    assert [post["id"] for post in result["hit_posts"]] == ["p1"]
    assert posts[0]["items"] == items  # 命中帖挂上自己的商品
    assert posts[1]["items"] == []

    html_path = Path(result["html_path"])
    assert html_path.parent == tmp_path / "out"
    assert html_path.name == f"山姆降价清单_{fmt_ts(NOW, '%Y-%m-%d_%H%M')}.html"
    assert "瑞士卷" in html_path.read_text(encoding="utf-8")
    assert "共 1 件降价商品" in result["summary"]

    saved = json.loads((work / "result.json").read_text(encoding="utf-8"))
    assert saved["now"] == NOW
    assert saved["window_start"] == WINDOW_START
    assert saved["items"] == items
    assert saved["hit_posts"] == [{
        "id": "p1", "title": "特价帖", "time": "2026-12-11 09:00", "sources": ["A"],
        "url": "https://x/p1", "text_hit": True,
    }]


def test_node_render_counts_post_with_items_as_hit(monkeypatch, tmp_path, state_factory,
                                                  item_factory):
    monkeypatch.setattr(graph, "OUT_DIR", tmp_path / "out")
    work = tmp_path / "work"
    work.mkdir()
    posts = [{"id": "p1", "title": "无降价词", "time": "", "sources": ["A"],
              "url": "https://x/p1", "text_hit": False}]
    items = [item_factory(post_id="p1")]

    result = graph.node_render(state_factory(sources=SOURCES[:1], posts=posts, items=items,
                                            work=str(work)))

    assert [post["id"] for post in result["hit_posts"]] == ["p1"]
    assert result["source_stats"][0]["hits"] == 1


def test_node_notify_skips_feishu_when_disabled(monkeypatch, state_factory):
    monkeypatch.setattr(graph, "feishu_send", lambda text: pytest.fail("不应发送"))
    monkeypatch.setattr(graph, "mail_send", lambda *args: pytest.fail("不应发送"))

    result = graph.node_notify(state_factory(notify=False, summary="摘要"))

    assert result == {"notified": False, "mailed": False}


def test_node_notify_sends_summary(monkeypatch, state_factory):
    sent = []
    monkeypatch.setattr(graph, "feishu_send", lambda text: sent.append(text) or True)
    monkeypatch.setattr(graph, "mail_send", lambda *args: False)

    result = graph.node_notify(state_factory(notify=True, summary="摘要"))

    assert result == {"notified": True, "mailed": False}
    assert sent == ["摘要"]


def test_node_notify_sends_mail_with_subject_and_report(monkeypatch, state_factory):
    calls = []
    monkeypatch.setattr(graph, "feishu_send", lambda text: False)
    monkeypatch.setattr(graph, "mail_send",
                        lambda subject, text, attachment: calls.append((subject, text, attachment)) or True)

    result = graph.node_notify(state_factory(notify=True, summary="摘要",
                                            html_path="/tmp/清单.html"))

    assert result == {"notified": False, "mailed": True}
    subject, text, attachment = calls[0]
    assert subject == f"山姆降价监控 {fmt_ts(NOW, '%m-%d %H:%M')}"
    assert text == "摘要"
    assert attachment == Path("/tmp/清单.html")


def test_node_notify_reports_failure(monkeypatch, state_factory):
    monkeypatch.setattr(graph, "feishu_send", lambda text: False)
    monkeypatch.setattr(graph, "mail_send", lambda *args: False)

    assert graph.node_notify(state_factory(notify=True, summary="摘要")) == {
        "notified": False, "mailed": False,
    }


def test_node_commit_writes_checkpoint(monkeypatch, tmp_path, state_factory, item_factory):
    checkpoint = tmp_path / "data" / "checkpoint.json"
    monkeypatch.setattr(graph, "CHECKPOINT", checkpoint)
    monkeypatch.setattr(graph, "usage_summary", lambda: "用量汇总")
    monkeypatch.setattr(graph, "usage_totals", lambda: {"llm_calls": 2})

    result = graph.node_commit(state_factory(hit_posts=[{"id": "p1"}], items=[item_factory()],
                                            notified=True))

    assert result == {}
    saved = json.loads(checkpoint.read_text(encoding="utf-8"))
    assert saved == {
        "last_run_ts": NOW,
        "last_run_time": fmt_ts(NOW, "%Y-%m-%d %H:%M:%S"),
        "window_start": WINDOW_START,
        "hits": 1,
        "items": 1,
        "notified": True,
        "mailed": False,
        "usage": {"llm_calls": 2},
    }


def test_build_graph_contains_all_nodes():
    compiled = graph.build_graph(MemorySaver())

    assert set(compiled.get_graph().nodes) >= {
        "init", "fetch", "select", "download", "recognize", "refine", "render", "notify", "commit",
    }
