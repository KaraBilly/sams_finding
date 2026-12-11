"""sams/triage.py：合集图预筛。"""

import base64

import pytest

from sams import triage
from sams.prompts import TRIAGE_PROMPT


@pytest.fixture
def image(tmp_path):
    path = tmp_path / "promo.jpg"
    path.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")
    return path


def patch_http(monkeypatch, result):
    captured = {}

    def fake_http(method, url, payload=None, headers=None, timeout=None):
        captured.update(method=method, url=url, payload=payload, timeout=timeout)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(triage, "http_json", fake_http)
    return captured


@pytest.mark.parametrize("answer,expected", [
    ("1", False),
    ("2", False),
    ("3", True),
    ("10", True),
    ("共 6 张", True),
    ("", False),
    ("看不清", False),
])
def test_is_collage_counts_price_tags(monkeypatch, image, answer, expected):
    patch_http(monkeypatch, {"message": {"content": answer}})

    assert triage.is_collage(image) is expected


def test_is_collage_follows_threshold(monkeypatch, image):
    monkeypatch.setattr(triage, "COLLAGE_MIN_TAGS", 5)
    patch_http(monkeypatch, {"message": {"content": "4"}})

    assert triage.is_collage(image) is False


def test_is_collage_sends_image_and_prompt(monkeypatch, image):
    captured = patch_http(monkeypatch, {"message": {"content": "否"}})

    triage.is_collage(image)

    assert captured["method"] == "POST"
    assert captured["url"] == f"{triage.OLLAMA_BASE}/api/chat"
    payload = captured["payload"]
    assert payload["model"] == triage.OLLAMA_TRIAGE_MODEL
    assert payload["stream"] is False
    assert payload["options"]["temperature"] == 0
    message = payload["messages"][0]
    assert message["content"] == TRIAGE_PROMPT
    assert base64.b64decode(message["images"][0]) == b"\xff\xd8\xff\xe0fake-jpeg"


def test_is_collage_treats_request_failure_as_not_collage(monkeypatch, image, capsys):
    patch_http(monkeypatch, RuntimeError("网络错误：Connection refused"))

    assert triage.is_collage(image) is False
    assert "预筛失败" in capsys.readouterr().err


def test_is_collage_treats_os_error_as_not_collage(monkeypatch, image):
    patch_http(monkeypatch, OSError("图片读取失败"))

    assert triage.is_collage(image) is False


def test_is_collage_handles_missing_message(monkeypatch, image):
    patch_http(monkeypatch, {})

    assert triage.is_collage(image) is False
