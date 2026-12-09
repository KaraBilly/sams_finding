"""通过飞书自建应用发送价格对比卡片和图片。"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any
from uuid import uuid4

from .models import PricePair, PriceResult

BASE_URL = "https://open.feishu.cn/open-apis"
MAX_IMAGE_SIZE = 10 * 1024 * 1024
MAX_DESCRIPTION_LENGTH = 60
IMAGE_TYPES = {
    ".gif": "image/gif",
    ".jpeg": "image/jpeg",
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}
TWO_PLACES = Decimal("0.01")


class FeishuError(RuntimeError):
    """飞书配置、请求或响应错误。"""


class FeishuNotifier:
    """飞书自建应用客户端：上传图片、发送卡片。"""

    def __init__(self, app_id: str, app_secret: str, chat_id: str, timeout: float = 15) -> None:
        self._app_id = app_id
        self._app_secret = app_secret
        self._chat_id = chat_id
        self._timeout = timeout
        self._tenant_access_token: str | None = None

    @classmethod
    def from_env(cls) -> FeishuNotifier:
        names = ("FEISHU_APP_ID", "FEISHU_APP_SECRET", "FEISHU_CHAT_ID")
        values = {name: os.getenv(name, "").strip() for name in names}
        missing = [name for name, value in values.items() if not value]
        if missing:
            raise FeishuError("缺少环境变量：" + "、".join(missing))
        return cls(
            app_id=values["FEISHU_APP_ID"],
            app_secret=values["FEISHU_APP_SECRET"],
            chat_id=values["FEISHU_CHAT_ID"],
        )

    def notify(
        self,
        title: str,
        entries: list[PriceResult],
        cover_path: str | Path | None = None,
    ) -> bool:
        """把单品价格汇总成一张卡片发送到群，返回是否发送成功。

        entries: 有完整价格对的单品结果；cover_path: 卡片顶部配图（可省略）。
        """
        if not entries:
            return False
        try:
            token = self._tenant_token()
            image_key = self._upload_image(Path(cover_path), token) if cover_path else None
            self._send_card(build_card(title, entries, image_key), token)
        except (FeishuError, OSError) as exc:
            print(f"飞书通知失败：{exc}", file=sys.stderr)
            return False
        return True

    def _tenant_token(self) -> str:
        if self._tenant_access_token:
            return self._tenant_access_token
        payload = self._post(
            "/auth/v3/tenant_access_token/internal",
            json_payload={
                "app_id": self._app_id,
                "app_secret": self._app_secret,
            },
        )
        token = payload.get("tenant_access_token")
        if not token:
            raise FeishuError("获取 tenant_access_token 的响应缺少 token")
        self._tenant_access_token = str(token)
        return self._tenant_access_token

    def _upload_image(self, path: Path, token: str) -> str:
        content_type = IMAGE_TYPES.get(path.suffix.lower())
        if content_type is None:
            raise FeishuError(f"不支持的图片格式：{path.suffix or '(无后缀)'}")
        image = path.read_bytes()
        if not image:
            raise FeishuError(f"图片为空：{path.name}")
        if len(image) > MAX_IMAGE_SIZE:
            raise FeishuError(f"图片超过 10MB：{path.name}")

        boundary = uuid4().hex
        body = b"".join(
            (
                (
                    f"--{boundary}\r\n"
                    'Content-Disposition: form-data; name="image_type"\r\n\r\n'
                    "message\r\n"
                ).encode(),
                (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="image"; '
                    f'filename="{path.name}"\r\n'
                    f"Content-Type: {content_type}\r\n\r\n"
                ).encode(),
                image,
                b"\r\n",
                f"--{boundary}--\r\n".encode(),
            )
        )
        payload = self._post(
            "/im/v1/images",
            token=token,
            body=body,
            content_type=f"multipart/form-data; boundary={boundary}",
        )
        image_key = (payload.get("data") or {}).get("image_key")
        if not image_key:
            raise FeishuError("上传图片的响应缺少 image_key")
        return str(image_key)

    def _send_card(self, card: dict[str, Any], token: str) -> None:
        self._post(
            "/im/v1/messages?receive_id_type=chat_id",
            token=token,
            json_payload={
                "receive_id": self._chat_id,
                "msg_type": "interactive",
                "content": json.dumps(card, ensure_ascii=False),
            },
        )

    def _post(
        self,
        path: str,
        *,
        token: str | None = None,
        json_payload: dict[str, Any] | None = None,
        body: bytes | None = None,
        content_type: str | None = None,
    ) -> dict[str, Any]:
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if json_payload is not None:
            body = json.dumps(json_payload, ensure_ascii=False).encode()
            content_type = "application/json; charset=utf-8"
        if content_type:
            headers["Content-Type"] = content_type

        request = urllib.request.Request(
            BASE_URL + path,
            data=body,
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                raw = response.read()
                status = getattr(response, "status", 200)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:500]
            exc.close()
            raise FeishuError(f"飞书接口 HTTP {exc.code}：{detail}") from exc
        except OSError as exc:
            reason = getattr(exc, "reason", exc)
            raise FeishuError(f"飞书接口网络错误：{reason}") from exc

        if status >= 400:
            raise FeishuError(
                f"飞书接口 HTTP {status}：{raw.decode(errors='replace')[:500]}"
            )
        try:
            payload = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise FeishuError("飞书接口返回了无效 JSON") from exc
        if not isinstance(payload, dict):
            raise FeishuError("飞书接口返回了无效响应")
        if payload.get("code") != 0:
            raise FeishuError(
                f"飞书接口错误 {payload.get('code')}：{payload.get('msg') or '未知错误'}"
            )
        return payload


def build_card(
    title: str,
    entries: list[PriceResult],
    image_key: str | None = None,
) -> dict[str, Any]:
    """把所有单品条目构建成一张汇总卡片。

    entries: 有完整价格对的单品结果；image_key: 封面图的 key（无图时省略图片元素）。
    """
    elements: list[dict[str, Any]] = []
    if image_key:
        elements.append(
            {
                "tag": "img",
                "img_key": image_key,
                "alt": {"tag": "plain_text", "content": "封面图"},
                "scale_type": "fit_horizontal",
            }
        )

    lines: list[str] = [f"**山姆特价汇总 · 共 {len(entries)} 件**", ""]
    for order, result in enumerate(entries, start=1):
        # 商品名 + 简介
        product_text = ""
        if result.product_name:
            product_text += f"**{_escape_markdown(result.product_name)}**"
        if result.product_desc:
            desc = result.product_desc
            if len(desc) > MAX_DESCRIPTION_LENGTH:
                desc = desc[: MAX_DESCRIPTION_LENGTH - 2] + "…"
            if product_text:
                product_text += "\n"
            product_text += _escape_markdown(desc)
        label = f"🛍️ {product_text}" if product_text else f"🖼️ 图片 #{result.index:02d}"
        lines.append(f"{order}. {label}")
        # 该商品的全部价格对
        for pair in result.complete_pairs:
            lines.append(
                f"   原价 ¥{format_price(pair.original_price)} → 特价 ¥{format_price(pair.sale_price)}"
            )
            lines.append(f"   {format_price_change(pair)}")
        if order != len(entries):
            lines.append("")

    elements.append({"tag": "markdown", "content": "\n".join(lines)})

    return {
        "schema": "2.0",
        "config": {"width_mode": "default"},
        "header": {
            "template": "blue",
            "title": {"tag": "plain_text", "content": "山姆特价汇总"},
            "subtitle": {"tag": "plain_text", "content": title},
        },
        "body": {
            "vertical_spacing": "12px",
            "padding": "12px 12px 20px 12px",
            "elements": elements,
        },
    }


def format_price(value: float | None) -> str:
    return format(Decimal(str(value)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP), ".2f")


def format_price_change(pair: PricePair) -> str | None:
    """生成降价 / 上涨 / 持平说明；价格对不完整或无效时返回 None。"""
    if not pair.is_complete:
        return None
    difference = Decimal(str(pair.original_price)) - Decimal(str(pair.sale_price))
    percentage = difference / Decimal(str(pair.original_price)) * 100
    if difference > 0:
        return f"降价 ¥{format_price(abs(difference))}（{format_price(abs(percentage))}%）"
    if difference < 0:
        return f"上涨 ¥{format_price(abs(difference))}（{format_price(abs(percentage))}%）"
    return "价格持平（0.00%）"


_MARKDOWN_ENTITIES = {
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    "*": "&#42;",
    "~": "&#126;",
    "[": "&#91;",
    "]": "&#93;",
    "#": "&#35;",
    "_": "&#95;",
}
_MARKDOWN_SPECIAL = re.compile("[" + re.escape("".join(_MARKDOWN_ENTITIES)) + "]")


def _escape_markdown(value: str) -> str:
    """把 HTML 与 Markdown 特殊字符替换成实体；单次替换，避免实体本身被再次转义。"""
    return _MARKDOWN_SPECIAL.sub(lambda match: _MARKDOWN_ENTITIES[match.group()], value)
    return escaped
