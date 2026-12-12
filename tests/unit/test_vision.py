"""sams/vision.py：图片转 data URL、视觉识别结果清洗。"""

import base64
import json

import pytest

from sams import vision
from sams.prompts import VISION_PROMPT


@pytest.fixture
def image(tmp_path):
    path = tmp_path / "promo.jpg"
    path.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")
    return path


def patch_chat(monkeypatch, result):
    captured = {}

    def fake_chat(messages, max_tokens=None, purpose=None):
        captured.update(messages=messages, max_tokens=max_tokens, purpose=purpose)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(vision, "llm_chat", fake_chat)
    return captured


@pytest.mark.parametrize("suffix,mime", [
    (".jpg", "image/jpeg"),
    (".JPEG", "image/jpeg"),
    (".png", "image/png"),
    (".webp", "image/webp"),
    (".gif", "image/gif"),
    (".bmp", "image/bmp"),
    (".tiff", "image/jpeg"),
])
def test_image_to_data_url(tmp_path, suffix, mime):
    path = tmp_path / f"img{suffix}"
    path.write_bytes(b"binary-content")

    url = vision.image_to_data_url(path)

    assert url.startswith(f"data:{mime};base64,")
    assert base64.b64decode(url.split(",", 1)[1]) == b"binary-content"


def test_recognize_image_sends_image_and_prompt(monkeypatch, image):
    captured = patch_chat(monkeypatch, json.dumps({
        "is_collage": False,
        "items": [
            {"product_name": " 瑞士卷 ", "category": "烘焙", "subcategory": "蛋糕卷",
             "original_price": 99.9, "current_price": "49.9", "uncertain": False},
            {"product_name": "牛奶", "original_price": 30, "current_price": 25, "uncertain": False},
        ],
    }))

    items, error = vision.recognize_image(image)

    assert error is None
    assert items == [
        {"product_name": "瑞士卷", "original_price": 99.9, "current_price": 49.9, "uncertain": False},
        {"product_name": "牛奶", "original_price": 30.0, "current_price": 25.0, "uncertain": False},
    ]
    assert captured["max_tokens"] == 16384
    assert captured["purpose"] == "vision"
    content = captured["messages"][0]["content"]
    assert content[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert content[0]["image_url"]["detail"] == "high"
    assert content[1] == {"type": "text", "text": VISION_PROMPT}


def test_recognize_image_skips_collage(monkeypatch, image, capsys):
    patch_chat(monkeypatch, json.dumps({
        "is_collage": True,
        "items": [
            {"product_name": "拼图里的商品", "original_price": 100, "current_price": 50},
        ],
    }))

    items, error = vision.recognize_image(image)

    assert (items, error) == ([], None)
    assert "合集图" in capsys.readouterr().out


@pytest.mark.parametrize("flag", ["false", "", None, 0, "否"])
def test_recognize_image_keeps_items_when_collage_flag_not_true(monkeypatch, image, flag):
    patch_chat(monkeypatch, json.dumps({
        "is_collage": flag,
        "items": [{"product_name": "单品", "original_price": 100, "current_price": 50}],
    }))

    items, error = vision.recognize_image(image)

    assert error is None
    assert [item["product_name"] for item in items] == ["单品"]


def test_recognize_image_falls_back_to_category(monkeypatch, image):
    patch_chat(monkeypatch, json.dumps([{
        "product_name": None, "category": "衣服", "subcategory": "衬衫",
        "original_price": 299, "current_price": 149,
    }]))

    items, _ = vision.recognize_image(image)

    assert items[0]["product_name"] == "衣服-衬衫"


def test_recognize_image_fallback_appends_note(monkeypatch, image):
    patch_chat(monkeypatch, json.dumps([{
        "product_name": None, "category": "衣服", "subcategory": "衬衫", "note": "抓绒",
        "original_price": 299, "current_price": 149,
    }]))

    items, _ = vision.recognize_image(image)

    assert items[0]["product_name"] == "衣服-衬衫-抓绒"


def test_recognize_image_fallback_uses_category_alone(monkeypatch, image):
    patch_chat(monkeypatch, json.dumps([{
        "product_name": None, "category": "零食", "subcategory": None,
        "original_price": 60, "current_price": 40,
    }]))

    items, _ = vision.recognize_image(image)

    assert items[0]["product_name"] == "零食"


def test_recognize_image_name_is_none_when_nothing_recognized(monkeypatch, image):
    patch_chat(monkeypatch, json.dumps([{
        "product_name": None, "category": None, "subcategory": None,
        "original_price": 299, "current_price": 149,
    }]))

    items, _ = vision.recognize_image(image)

    assert items[0]["product_name"] is None


def test_recognize_image_prefers_real_name_over_category(monkeypatch, image):
    patch_chat(monkeypatch, json.dumps([{
        "product_name": "Member's Mark 抓绒衬衫", "category": "衣服", "subcategory": "衬衫",
        "original_price": 299, "current_price": 149,
    }]))

    items, _ = vision.recognize_image(image)

    assert items[0]["product_name"] == "Member's Mark 抓绒衬衫"


def test_recognize_image_marks_missing_price_as_uncertain(monkeypatch, image):
    patch_chat(monkeypatch, json.dumps([
        {"product_name": "只看到现价", "original_price": None, "current_price": 59},
        {"product_name": None, "original_price": 100, "current_price": None},
    ]))

    items, error = vision.recognize_image(image)

    assert error is None
    assert items[0]["uncertain"] is True
    assert items[0]["original_price"] is None
    assert items[1]["uncertain"] is True
    assert items[1]["product_name"] is None


def test_recognize_image_keeps_explicit_uncertain_flag(monkeypatch, image):
    patch_chat(monkeypatch, json.dumps([
        {"product_name": "看不清", "original_price": 100, "current_price": 50, "uncertain": True},
    ]))

    items, _ = vision.recognize_image(image)

    assert items[0]["uncertain"] is True


def test_recognize_image_skips_entries_without_prices(monkeypatch, image):
    patch_chat(monkeypatch, json.dumps([
        {"product_name": "没有价格标签", "original_price": None, "current_price": None},
        {"product_name": "有价格", "original_price": 10, "current_price": 5},
    ]))

    items, _ = vision.recognize_image(image)

    assert [item["product_name"] for item in items] == ["有价格"]


def test_recognize_image_accepts_single_object(monkeypatch, image):
    patch_chat(monkeypatch, json.dumps(
        {"product_name": "单品", "original_price": 10, "current_price": 5}))

    items, error = vision.recognize_image(image)

    assert error is None
    assert len(items) == 1


def test_recognize_image_skips_non_dict_entries(monkeypatch, image):
    patch_chat(monkeypatch, json.dumps(["字符串", 5, {"product_name": "x", "original_price": 2,
                                                     "current_price": 1}]))

    items, _ = vision.recognize_image(image)

    assert [item["product_name"] for item in items] == ["x"]


def test_recognize_image_caps_items_per_image(monkeypatch, image):
    monkeypatch.setattr(vision, "MAX_ITEMS_PER_IMAGE", 2)
    patch_chat(monkeypatch, json.dumps([
        {"product_name": f"商品{index}", "original_price": 10, "current_price": 5}
        for index in range(5)
    ]))

    items, _ = vision.recognize_image(image)

    assert len(items) == 2


def test_recognize_image_reports_invalid_json(monkeypatch, image):
    patch_chat(monkeypatch, "模型回复被截断了……")

    items, error = vision.recognize_image(image)

    assert items == []
    assert "不是合法 JSON" in error


def test_recognize_image_reports_llm_failure(monkeypatch, image):
    patch_chat(monkeypatch, RuntimeError("HTTP 500：quota"))

    items, error = vision.recognize_image(image)

    assert items == []
    assert error == "HTTP 500：quota"


def test_recognize_image_reports_os_error(monkeypatch, image):
    patch_chat(monkeypatch, OSError("图片读取失败"))

    items, error = vision.recognize_image(image)

    assert items == []
    assert error == "图片读取失败"


def test_recognize_image_handles_empty_array(monkeypatch, image):
    patch_chat(monkeypatch, "[]")

    assert vision.recognize_image(image) == ([], None)
