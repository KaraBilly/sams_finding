"""集成测试：真实 LangGraph 编译与执行，只把外部依赖（抓取 / 下载 / 识别 / 搜索 / 飞书）替身掉。

覆盖：完整链路、三条中止路径、断点续跑、路由分支。
"""

import json
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import MemorySaver

from sams import graph, sources, usage

pytestmark = pytest.mark.integration

NOW = 1_763_000_000
WINDOW_START = NOW - 86400
SOURCES_JSON = {
    "accounts": [{"red_id": "r1", "nickname": "山姆特价"}],
    "keywords": [{"keyword": "山姆特价", "top": 6}],
}


def post(post_id, title, imgs, ts=NOW - 10):
    return {"id": post_id, "token": "tk", "title": title, "desc": "", "time": "2026-12-11 09:00",
            "ts": ts, "user": "山姆特价", "imgs": list(imgs)}


def raw_item(name, original, current):
    return {"product_name": name, "original_price": original, "current_price": current,
            "uncertain": False}


class Harness:
    """外部依赖的替身；测试通过改这些字段来造场景。"""

    def __init__(self, tmp_path):
        self.tmp_path = tmp_path
        self.checkpoint = tmp_path / "data" / "checkpoint.json"
        self.posts_by_tag: dict[str, list[dict]] = {}
        self.fetch_errors: set[str] = set()
        self.download_fails = False
        self.collages: set[str] = set()
        self.vision: dict[str, tuple[list[dict], str | None]] = {}
        self.fetch_calls: list[str] = []
        self.refined: list[str] = []
        self.sent: list[str] = []
        self.mailed: list[tuple] = []

    def fetch_source(self, source, days, work):
        self.fetch_calls.append(source["tag"])
        if source["tag"] in self.fetch_errors:
            raise RuntimeError("mcp 未登录")
        return self.posts_by_tag.get(source["tag"], [])

    def download_images(self, posts, work):
        if self.download_fails:
            return {}
        return {
            post["id"]: [Path(work) / "imgs" / f"{post['id']}_{index}.jpg"
                         for index in range(len(post["imgs"]))]
            for post in posts
        }

    def recognize_image(self, path):
        return self.vision.get(path.name, ([], None))

    def is_collage(self, path):
        return path.name in self.collages

    def refine_item(self, item):
        self.refined.append(item["product_name"])
        item["product_name"] = f"{item['product_name']}（校准）"
        return item

    def feishu_send(self, text):
        self.sent.append(text)
        return True

    def mail_send(self, subject, text, attachment):
        self.mailed.append((subject, text, attachment))
        return True


@pytest.fixture
def harness(monkeypatch, tmp_path, fake_llm_client):
    harness = Harness(tmp_path)
    config = tmp_path / "sources.json"
    config.write_text(json.dumps(SOURCES_JSON, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(sources, "SOURCES_FILE", config)
    monkeypatch.setattr(graph, "WORK_DIR", tmp_path / "work")
    monkeypatch.setattr(graph, "OUT_DIR", tmp_path / "out")
    monkeypatch.setattr(graph, "CHECKPOINT", harness.checkpoint)
    monkeypatch.setattr(usage, "_totals", {key: 0 for key in usage._totals})
    monkeypatch.setattr(graph, "LLMClient", fake_llm_client)
    monkeypatch.setattr(graph, "fetch_source", harness.fetch_source)
    monkeypatch.setattr(graph, "download_images", harness.download_images)
    monkeypatch.setattr(graph, "recognize_image", harness.recognize_image)
    monkeypatch.setattr(graph, "is_collage", harness.is_collage)
    monkeypatch.setattr(graph, "refine_item", harness.refine_item)
    monkeypatch.setattr(graph, "feishu_send", harness.feishu_send)
    monkeypatch.setattr(graph, "mail_send", harness.mail_send)
    return harness


def initial_state(state_factory, **overrides):
    return state_factory(now=NOW, window_start=WINDOW_START, mode="冷启动（回看 24 小时）",
                         **overrides)


def run_graph(state_factory, **overrides):
    compiled = graph.build_graph(MemorySaver())
    return compiled.invoke(initial_state(state_factory, **overrides),
                           {"configurable": {"thread_id": "sams-test"}})


def test_full_run_renders_html_notifies_and_commits(harness, state_factory):
    harness.posts_by_tag = {
        "A": [post("p1", "山姆降价了", ["a", "b"])],
        "K1": [post("p1", "山姆降价了", ["a", "b"]), post("p2", "新品上市", ["c"])],
    }
    harness.vision = {"p1_0.jpg": ([raw_item("瑞士卷", 100.0, 50.0),
                                    raw_item("牛奶", 30.0, 25.0)], None)}

    final = run_graph(state_factory)

    assert [item["product_name"] for item in final["items"]] == ["瑞士卷（校准）", "牛奶（校准）"]
    assert final["notified"] is True
    assert final["mailed"] is True
    assert harness.refined == ["瑞士卷", "牛奶"]
    assert "瑞士卷（校准）" in harness.sent[0]
    subject, mailed_text, attachment = harness.mailed[0]
    assert subject.startswith("山姆降价监控 ")
    assert mailed_text == harness.sent[0]
    assert attachment == Path(final["html_path"])
    assert final["source_stats"] == [
        {"tag": "A", "label": "账号 山姆特价", "new_posts": 1, "hits": 1, "items": 2},
        {"tag": "K1", "label": "关键词「山姆特价」前6篇", "new_posts": 2, "hits": 1, "items": 0},
    ]

    html_path = Path(final["html_path"])
    assert html_path.exists()
    assert html_path.name.startswith("山姆降价清单_")
    assert "瑞士卷（校准）" in html_path.read_text(encoding="utf-8")
    assert (Path(final["work"]) / "result.json").exists()

    checkpoint = json.loads(harness.checkpoint.read_text(encoding="utf-8"))
    assert checkpoint["last_run_ts"] == NOW
    assert checkpoint["window_start"] == WINDOW_START
    assert checkpoint["items"] == 2
    assert checkpoint["hits"] == 1
    assert checkpoint["notified"] is True
    assert checkpoint["mailed"] is True


def test_run_without_refine_skips_search(harness, state_factory):
    harness.posts_by_tag = {"A": [post("p1", "特价", ["a"])], "K1": []}
    harness.vision = {"p1_0.jpg": ([raw_item("瑞士卷", 100.0, 50.0)], None)}

    final = run_graph(state_factory, refine=False)

    assert harness.refined == []
    assert final["items"][0]["product_name"] == "瑞士卷"
    assert Path(final["html_path"]).exists()


def test_run_without_notify_skips_feishu(harness, state_factory):
    harness.posts_by_tag = {"A": [post("p1", "特价", ["a"])], "K1": []}
    harness.vision = {"p1_0.jpg": ([raw_item("瑞士卷", 100.0, 50.0)], None)}

    final = run_graph(state_factory, notify=False)

    assert harness.sent == []
    assert harness.mailed == []
    assert final["notified"] is False
    assert final["mailed"] is False
    saved = json.loads(harness.checkpoint.read_text(encoding="utf-8"))
    assert saved["notified"] is False
    assert saved["mailed"] is False


def test_run_with_no_discounts_still_renders(harness, state_factory):
    harness.posts_by_tag = {"A": [post("p1", "新品上市", ["a"])], "K1": []}
    harness.vision = {"p1_0.jpg": ([raw_item("牛奶", 30.0, 30.0)], None)}

    final = run_graph(state_factory)

    assert final["items"] == []
    assert len(final["pending"]) == 1
    assert "本次无降价" in Path(final["html_path"]).read_text(encoding="utf-8")
    assert harness.checkpoint.exists()


def test_run_survives_partial_vision_failure(harness, state_factory):
    harness.posts_by_tag = {"A": [post("p1", "特价", ["a", "b"])], "K1": []}
    harness.vision = {
        "p1_0.jpg": ([raw_item("瑞士卷", 100.0, 50.0)], None),
        "p1_1.jpg": ([], "HTTP 500：quota"),
    }

    final = run_graph(state_factory)

    assert final["vision_failed"] == 1
    assert len(final["items"]) == 1
    assert Path(final["html_path"]).exists()


def test_run_skips_collage_images(harness, state_factory):
    harness.posts_by_tag = {"A": [post("p1", "特价", ["a", "b"])], "K1": []}
    harness.collages = {"p1_0.jpg"}
    harness.vision = {
        "p1_0.jpg": ([raw_item("合集里的商品", 100.0, 10.0)], None),
        "p1_1.jpg": ([raw_item("瑞士卷", 100.0, 50.0)], None),
    }

    final = run_graph(state_factory)

    assert [item["product_name"] for item in final["items"]] == ["瑞士卷（校准）"]


def test_run_aborts_when_all_sources_fail(harness, state_factory):
    harness.fetch_errors = {"A", "K1"}

    final = run_graph(state_factory)

    assert not final.get("html_path")
    assert len(final["fetch_errors"]) == 2
    assert not harness.checkpoint.exists()
    assert harness.refined == []
    assert harness.sent == []


def test_run_aborts_when_all_images_fail(harness, state_factory):
    harness.posts_by_tag = {"A": [post("p1", "特价", ["a"])], "K1": []}
    harness.download_fails = True

    final = run_graph(state_factory)

    assert not final.get("html_path")
    assert not harness.checkpoint.exists()


def test_run_aborts_when_vision_totally_fails(harness, state_factory):
    harness.posts_by_tag = {"A": [post("p1", "特价", ["a"])], "K1": []}
    harness.vision = {"p1_0.jpg": ([], "HTTP 500：quota")}

    final = run_graph(state_factory)

    assert final["vision_failed"] == 1
    assert not final.get("html_path")
    assert not harness.checkpoint.exists()


def test_run_resumes_from_checkpoint_after_crash(monkeypatch, harness, state_factory):
    harness.posts_by_tag = {"A": [post("p1", "特价", ["a"])], "K1": []}
    harness.vision = {"p1_0.jpg": ([raw_item("瑞士卷", 100.0, 50.0)], None)}
    compiled = graph.build_graph(MemorySaver())
    config = {"configurable": {"thread_id": "sams-resume"}}

    def crash(path):
        raise RuntimeError("LLM 进程挂了")

    monkeypatch.setattr(graph, "recognize_image", crash)
    with pytest.raises(RuntimeError, match="LLM 进程挂了"):
        compiled.invoke(initial_state(state_factory), config)

    assert compiled.get_state(config).next == ("recognize",)
    assert not harness.checkpoint.exists()

    monkeypatch.setattr(graph, "recognize_image", harness.recognize_image)
    final = compiled.invoke(None, config)

    assert Path(final["html_path"]).exists()
    assert harness.fetch_calls == ["A", "K1"]  # 抓取阶段没有重跑
    assert harness.checkpoint.exists()
