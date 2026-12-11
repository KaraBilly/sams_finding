"""sams/utils.py：时间格式化、数值清洗、JSON 解析、HTTP、并发。"""

import contextvars
import io
import json
import threading
import urllib.error
from datetime import datetime

import pytest

from sams import utils
from sams.utils import clean_str, fmt_ts, http_json, http_post_json, parallel_map, parse_json, to_float


class FakeResponse:
    def __init__(self, payload, status=200):
        self._data = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_fmt_ts_uses_local_time_and_pattern():
    moment = datetime(2026, 12, 11, 9, 30, 15)
    assert fmt_ts(moment.timestamp()) == "2026-12-11 09:30"
    assert fmt_ts(moment.timestamp(), "%Y%m%d_%H%M%S") == "20261211_093015"


@pytest.mark.parametrize("value,expected", [
    (None, None),
    (True, None),
    (False, None),
    (3, 3.0),
    (3.5, 3.5),
    ("12.5", 12.5),
    ("  7  ", 7.0),
    ("", None),
    ("null", None),
    ("NONE", None),
    ("nan", None),
    ("abc", None),
    ([1], None),
    ({}, None),
])
def test_to_float(value, expected):
    assert to_float(value) == expected


@pytest.mark.parametrize("value,expected", [
    (None, None),
    ("", None),
    ("   ", None),
    (" 瑞士卷 ", "瑞士卷"),
    (0, "0"),
    (False, "False"),
])
def test_clean_str(value, expected):
    assert clean_str(value) == expected


@pytest.mark.parametrize("text,expected", [
    ('[{"a": 1}]', [{"a": 1}]),
    ('{"a": 1}', {"a": 1}),
    ('```json\n[{"a": 1}]\n```', [{"a": 1}]),
    ('```\n{"b": 2}\n```', {"b": 2}),
    ('好的，结果如下：\n[{"a": 1}]\n以上', [{"a": 1}]),
    ('{"x": 1} trailing', {"x": 1}),
    ("随便一段话", None),
    ("", None),
    ("   ", None),
    ("[1, 2", None),
])
def test_parse_json(text, expected):
    assert parse_json(text) == expected


def test_http_json_sends_json_payload_and_headers(monkeypatch):
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["request"] = request
        captured["timeout"] = timeout
        return FakeResponse({"ok": True})

    monkeypatch.setattr(utils.urllib.request, "urlopen", fake_urlopen)

    result = http_json("POST", "http://x/y", {"名称": "山姆"},
                       {"Authorization": "Bearer k"}, timeout=7)

    assert result == {"ok": True}
    request = captured["request"]
    assert request.get_method() == "POST"
    assert request.full_url == "http://x/y"
    assert json.loads(request.data.decode("utf-8")) == {"名称": "山姆"}
    assert "山姆".encode("utf-8") in request.data  # ensure_ascii=False
    assert request.headers["Content-type"] == "application/json"
    assert request.headers["Authorization"] == "Bearer k"
    assert captured["timeout"] == 7


def test_http_json_without_payload_sends_no_body(monkeypatch):
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["request"] = request
        return FakeResponse({"status": "ok"})

    monkeypatch.setattr(utils.urllib.request, "urlopen", fake_urlopen)

    assert http_json("GET", "http://x/y") == {"status": "ok"}
    assert captured["request"].data is None
    assert captured["request"].get_method() == "GET"


def test_http_json_raises_runtime_error_on_http_error(monkeypatch):
    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 500, "Server Error", {},
                                     io.BytesIO("boom".encode("utf-8")))

    monkeypatch.setattr(utils.urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(RuntimeError, match="HTTP 500：boom"):
        http_json("GET", "http://x/y")


def test_http_json_raises_runtime_error_on_network_error(monkeypatch):
    def fake_urlopen(request, timeout=None):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(utils.urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(RuntimeError, match="网络错误：connection refused"):
        http_json("GET", "http://x/y")


def test_http_post_json_delegates_to_http_json(monkeypatch):
    captured = {}

    def fake_http_json(method, url, payload=None, headers=None, timeout=120):
        captured.update(method=method, url=url, payload=payload, headers=headers, timeout=timeout)
        return {"ok": 1}

    monkeypatch.setattr(utils, "http_json", fake_http_json)

    assert http_post_json("http://x", {"a": 1}, {"H": "v"}, timeout=3) == {"ok": 1}
    assert captured == {"method": "POST", "url": "http://x", "payload": {"a": 1},
                        "headers": {"H": "v"}, "timeout": 3}


def test_parallel_map_keeps_input_order():
    assert parallel_map(lambda x: x * 2, [1, 2, 3, 4, 5], 3) == [2, 4, 6, 8, 10]


def test_parallel_map_runs_tasks_concurrently():
    barrier = threading.Barrier(4, timeout=5)

    def task(index):
        barrier.wait()  # 串行执行会直接超时
        return index

    assert parallel_map(task, range(4), 4) == [0, 1, 2, 3]


def test_parallel_map_copies_context_into_workers():
    marker = contextvars.ContextVar("marker", default="unset")
    marker.set("parent")

    assert parallel_map(lambda _: marker.get(), [1, 2], 2) == ["parent", "parent"]


def test_parallel_map_propagates_exceptions():
    def task(value):
        if value == 2:
            raise ValueError("bad")
        return value

    with pytest.raises(ValueError, match="bad"):
        parallel_map(task, [1, 2, 3], 2)


def test_parallel_map_with_no_items():
    assert parallel_map(lambda x: x, [], 4) == []
