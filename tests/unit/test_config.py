"""sams/config.py：.env 加载、时间戳、阈值与关键词。"""

import importlib
import os
import subprocess
import time

import pytest

from sams import config
from sams.config import load_env, now_ts


@pytest.fixture(autouse=True)
def _restore_config_module():
    """用例里 reload 过 config 的话，结束后恢复成默认路径。"""
    yield
    importlib.reload(config)


def test_load_env_reads_key_values(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text(
        "# 注释\n"
        "\n"
        "TEST_PLAIN=bar\n"
        'TEST_DOUBLE="带 空格"\n'
        "TEST_SINGLE='x'\n"
        "TEST_NO_EQUALS\n",
        encoding="utf-8",
    )
    for name in ("TEST_PLAIN", "TEST_DOUBLE", "TEST_SINGLE"):
        monkeypatch.delenv(name, raising=False)

    load_env(env)

    assert os.environ["TEST_PLAIN"] == "bar"
    assert os.environ["TEST_DOUBLE"] == "带 空格"
    assert os.environ["TEST_SINGLE"] == "x"
    assert "TEST_NO_EQUALS" not in os.environ


def test_load_env_does_not_override_existing_values(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("TEST_KEEP=new\n", encoding="utf-8")
    monkeypatch.setenv("TEST_KEEP", "old")

    load_env(env)

    assert os.environ["TEST_KEEP"] == "old"


def test_load_env_ignores_missing_file(tmp_path, monkeypatch):
    monkeypatch.delenv("TEST_ABSENT", raising=False)

    load_env(tmp_path / "nope.env")

    assert "TEST_ABSENT" not in os.environ


def test_now_ts_uses_date_command(monkeypatch):
    captured = {}

    def fake_run(cmd, capture_output=False, text=False, check=False):
        captured.update(cmd=cmd, capture_output=capture_output, text=text, check=check)
        return subprocess.CompletedProcess(cmd, 0, stdout="1763000000\n", stderr="")

    monkeypatch.setattr(config.subprocess, "run", fake_run)

    assert now_ts() == 1_763_000_000
    assert captured == {"cmd": ["date", "+%s"], "capture_output": True, "text": True, "check": True}


def test_now_ts_returns_current_time():
    assert abs(now_ts() - time.time()) < 5


def test_paths_follow_env_overrides(tmp_path, monkeypatch):
    monkeypatch.setenv("SAMS_DATA_DIR", str(tmp_path / "d"))
    monkeypatch.setenv("SAMS_OUT_DIR", str(tmp_path / "o"))
    monkeypatch.setenv("SAMS_WORK_DIR", str(tmp_path / "w"))
    monkeypatch.setenv("SAMS_SOURCES_FILE", str(tmp_path / "s.json"))
    monkeypatch.setenv("XHS_MCP_BASE_URL", "http://127.0.0.1:9999")

    importlib.reload(config)

    assert config.DATA_DIR == tmp_path / "d"
    assert config.CHECKPOINT == tmp_path / "d" / "checkpoint.json"
    assert config.USAGE_LOG == tmp_path / "d" / "usage.jsonl"
    assert config.STATE_DB == tmp_path / "d" / "state.sqlite"
    assert config.OUT_DIR == tmp_path / "o"
    assert config.WORK_DIR == tmp_path / "w"
    assert config.SOURCES_FILE == tmp_path / "s.json"
    assert config.XHS_MCP_BASE == "http://127.0.0.1:9999"


@pytest.mark.parametrize("text", [
    "原价 199",
    "原价199",
    "199→99",
    "199 -> 99",
    "199元降至99",
    "99块现价88",
    "199.9➜99.9",
])
def test_price_compare_matches_price_contrast(text):
    assert config.PRICE_COMPARE.search(text)


@pytest.mark.parametrize("text", ["新品上市", "常规标价 99", "山姆会员店", ""])
def test_price_compare_ignores_plain_text(text):
    assert not config.PRICE_COMPARE.search(text)


def test_thresholds():
    assert config.COLD_START_SECONDS == 86400
    assert config.MAX_TOTAL_IMAGES == 40
    assert config.MAX_ITEMS_PER_IMAGE == 12
    assert config.MAX_REFINE == 20
    assert config.VISION_WORKERS == 4
    assert "降价" in config.DROP_WORDS and "特价" in config.DROP_WORDS
