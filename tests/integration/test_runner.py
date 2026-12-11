"""集成测试：runner.main() 的参数解析、时间窗口、续跑判定与退出码。

前半用假图验证 runner 自身逻辑，后半用真实 build_graph + SqliteSaver 跑完整入口。
"""

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from sams import graph, runner, sources, usage

pytestmark = pytest.mark.integration

NOW = 1_763_000_000
COLD_WINDOW = NOW - 86400
SOURCES_JSON = {"accounts": [{"red_id": "r1", "nickname": "山姆特价"}], "keywords": []}


class FakeGraph:
    """记录 runner 的调用方式；next / values 模拟 SqliteSaver 里的既有状态。"""

    def __init__(self, next_nodes=(), values=None, final=None):
        self.next_nodes = next_nodes
        self.values = values or {}
        self.final = {"html_path": "/tmp/清单.html"} if final is None else final
        self.invocations = []
        self.state_configs = []

    def get_state(self, config):
        self.state_configs.append(config)
        return SimpleNamespace(next=self.next_nodes, values=self.values)

    def invoke(self, payload, config):
        self.invocations.append((payload, config))
        return self.final


@pytest.fixture
def runner_env(monkeypatch, tmp_path, fake_llm_client):
    """runner 的路径、时钟与 LLM 校验全部落到 tmp。"""
    now_box = {"now": NOW}
    monkeypatch.setattr(runner, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(runner, "CHECKPOINT", tmp_path / "data" / "checkpoint.json")
    monkeypatch.setattr(runner, "STATE_DB", tmp_path / "data" / "state.sqlite")
    monkeypatch.setattr(runner, "now_ts", lambda: now_box["now"])
    monkeypatch.setattr(runner, "LLMClient", fake_llm_client)
    monkeypatch.setattr(runner, "langfuse_enabled", lambda: False)
    monkeypatch.setattr(sys, "argv", ["sams_monitor.py"])
    return SimpleNamespace(tmp_path=tmp_path, now_box=now_box,
                           checkpoint=tmp_path / "data" / "checkpoint.json")


def install_graph(monkeypatch, fake):
    monkeypatch.setattr(runner, "build_graph", lambda checkpointer: fake)
    return fake


def test_main_cold_start_looks_back_24h(monkeypatch, runner_env):
    fake = install_graph(monkeypatch, FakeGraph())

    assert runner.main() == 0

    payload, config = fake.invocations[0]
    assert payload == {
        "now": NOW,
        "window_start": COLD_WINDOW,
        "mode": "冷启动（回看 24 小时）",
        "refine": True,
        "notify": True,
        "max_images": 6,
    }
    assert config == {"configurable": {"thread_id": f"sams-{COLD_WINDOW}"}}


def test_main_incremental_window_starts_at_last_checkpoint(monkeypatch, runner_env):
    runner_env.checkpoint.parent.mkdir(parents=True, exist_ok=True)
    runner_env.checkpoint.write_text(json.dumps({"last_run_ts": NOW - 3600}), encoding="utf-8")
    fake = install_graph(monkeypatch, FakeGraph())

    assert runner.main() == 0

    payload, config = fake.invocations[0]
    assert payload["window_start"] == NOW - 3600
    assert payload["mode"] == "增量"
    assert config["configurable"]["thread_id"] == f"sams-{NOW - 3600}"


def test_main_parses_cli_flags(monkeypatch, runner_env):
    fake = install_graph(monkeypatch, FakeGraph())
    monkeypatch.setattr(sys, "argv", ["sams_monitor.py", "--no-notify", "--no-refine",
                                     "--max-images", "3"])

    assert runner.main() == 0

    payload, _ = fake.invocations[0]
    assert payload["refine"] is False
    assert payload["notify"] is False
    assert payload["max_images"] == 3


def test_main_loads_env_file_before_validating_llm(monkeypatch, runner_env):
    env = runner_env.tmp_path / ".env"
    env.write_text("LLM_PROVIDER=opendesign\n", encoding="utf-8")
    monkeypatch.setattr(runner, "ENV_FILE", env)
    seen = {}

    class Recorder:
        @classmethod
        def from_env(cls):
            seen["provider"] = os.environ.get("LLM_PROVIDER")
            return cls()

    monkeypatch.setattr(runner, "LLMClient", Recorder)
    install_graph(monkeypatch, FakeGraph())

    assert runner.main() == 0
    assert seen["provider"] == "opendesign"


def test_main_exits_1_when_llm_config_invalid(monkeypatch, runner_env, capsys):
    class Boom:
        @classmethod
        def from_env(cls):
            raise RuntimeError("未配置 OPENDESIGN_API_KEY")

    monkeypatch.setattr(runner, "LLMClient", Boom)
    fake = install_graph(monkeypatch, FakeGraph())

    assert runner.main() == 1
    assert fake.invocations == []
    assert "未配置 OPENDESIGN_API_KEY" in capsys.readouterr().err


def test_main_resumes_unfinished_thread(monkeypatch, runner_env):
    fake = install_graph(monkeypatch, FakeGraph(next_nodes=("recognize",)))

    assert runner.main() == 0

    payload, config = fake.invocations[0]
    assert payload is None  # 续跑不传初始状态
    assert config["configurable"]["thread_id"] == f"sams-{COLD_WINDOW}"


def test_main_switches_thread_after_aborted_run(monkeypatch, runner_env):
    fake = install_graph(monkeypatch, FakeGraph(next_nodes=(), values={"now": NOW}))

    assert runner.main() == 0

    payload, config = fake.invocations[0]
    assert payload is not None
    assert config["configurable"]["thread_id"] == f"sams-{COLD_WINDOW}-{NOW}"


def test_main_exits_1_when_run_did_not_finish(monkeypatch, runner_env, capsys):
    install_graph(monkeypatch, FakeGraph(final={"items": []}))

    assert runner.main() == 1
    assert "checkpoint 未更新" in capsys.readouterr().err


@pytest.fixture
def real_pipeline(monkeypatch, runner_env, tmp_path, fake_llm_client):
    """真实图 + 真实 SqliteSaver，只替身外部依赖。"""
    config = tmp_path / "sources.json"
    config.write_text(json.dumps(SOURCES_JSON, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(sources, "SOURCES_FILE", config)
    monkeypatch.setattr(graph, "WORK_DIR", tmp_path / "work")
    monkeypatch.setattr(graph, "OUT_DIR", tmp_path / "out")
    monkeypatch.setattr(graph, "CHECKPOINT", runner_env.checkpoint)
    monkeypatch.setattr(usage, "_totals", {key: 0 for key in usage._totals})
    monkeypatch.setattr(graph, "LLMClient", fake_llm_client)
    monkeypatch.setattr(graph, "feishu_send", lambda text: True)
    monkeypatch.setattr(graph, "mail_send", lambda subject, text, attachment: True)
    return SimpleNamespace(
        tmp_path=tmp_path,
        fetch=lambda source, days, work: [{
            "id": "p1", "token": "tk", "title": "山姆特价", "desc": "", "time": "2026-12-11 09:00",
            "ts": NOW - 10, "user": "山姆特价", "imgs": ["https://img/1.webp"],
        }],
        download=lambda posts, work: {post["id"]: [Path(work) / "imgs" / "p1_0.jpg"]
                                      for post in posts},
        recognize=lambda path: ([{"product_name": "瑞士卷", "original_price": 100.0,
                                  "current_price": 50.0, "uncertain": False}], None),
    )


def test_main_runs_real_graph_and_persists_state(monkeypatch, real_pipeline, runner_env):
    monkeypatch.setattr(graph, "fetch_source", real_pipeline.fetch)
    monkeypatch.setattr(graph, "download_images", real_pipeline.download)
    monkeypatch.setattr(graph, "recognize_image", real_pipeline.recognize)
    monkeypatch.setattr(graph, "refine_item", lambda item: item)
    monkeypatch.setattr(sys, "argv", ["sams_monitor.py", "--no-notify"])

    assert runner.main() == 0

    checkpoint = json.loads(runner_env.checkpoint.read_text(encoding="utf-8"))
    assert checkpoint["last_run_ts"] == NOW
    assert checkpoint["window_start"] == COLD_WINDOW
    assert checkpoint["items"] == 1
    assert checkpoint["notified"] is False
    assert (runner_env.tmp_path / "data" / "state.sqlite").exists()
    assert len(list((real_pipeline.tmp_path / "out").glob("山姆降价清单_*.html"))) == 1


def test_main_second_run_uses_previous_checkpoint(monkeypatch, real_pipeline, runner_env):
    monkeypatch.setattr(graph, "fetch_source", real_pipeline.fetch)
    monkeypatch.setattr(graph, "download_images", real_pipeline.download)
    monkeypatch.setattr(graph, "recognize_image", real_pipeline.recognize)
    monkeypatch.setattr(graph, "refine_item", lambda item: item)
    monkeypatch.setattr(sys, "argv", ["sams_monitor.py", "--no-notify"])

    assert runner.main() == 0
    runner_env.now_box["now"] = NOW + 3600
    assert runner.main() == 0

    checkpoint = json.loads(runner_env.checkpoint.read_text(encoding="utf-8"))
    assert checkpoint["last_run_ts"] == NOW + 3600
    assert checkpoint["window_start"] == NOW  # 第二轮从上一轮结束时刻开始


def test_main_exits_1_and_keeps_checkpoint_on_abort(monkeypatch, real_pipeline, runner_env):
    def boom(source, days, work):
        raise RuntimeError("mcp 未登录")

    monkeypatch.setattr(graph, "fetch_source", boom)
    monkeypatch.setattr(sys, "argv", ["sams_monitor.py", "--no-notify"])

    assert runner.main() == 1
    assert not runner_env.checkpoint.exists()
