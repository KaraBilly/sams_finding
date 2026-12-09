"""商品分析：视觉识别 → 元宝搜索校准商品名 → 输出每张图的价格结果。

1. ``VisionRecognizer`` 用混元识别图片，得到商品 JSON
   （product_name / description / original_price / current_price）；
2. 单品图再用「山姆 + 品牌 + 图片价格」联网搜索，让模型从搜索资料中选出
   真实存在的山姆商品完整名称；
3. 映射成 ``PriceResult``，供终端表格和飞书通知使用。

价格以视觉识别结果为唯一依据；搜索校准只影响商品名与简介，不会改动价格。
合集图（拼图 / 九宫格）不校准，只提取其中的价格。
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from .llm import (
    LlmError,
    build_chat,
    chat_text,
    load_config,
    parse_json,
    parse_product,
)
from .models import PricePair, PriceResult, VisionProduct
from .tencent_vision import VisionRecognizer
from .yuanbao_search import YuanbaoSearcher

PRICE_EVIDENCE = "视觉识别"

DEFAULT_MAX_TOKENS = 2048

# 商品名校准 prompt：视觉识别只给图片线索；商品名必须从搜索资料里找真实存在的山姆商品。
# 价格用 null 占位，避免模型凭搜索结果编造价格（校准结果里的价格一律不采用）。
REFINE_PROMPT = (
    "你是一名山姆商品信息核对助手。下面是从商品图片看到的线索，以及联网搜索到的资料。\n"
    "请从搜索资料中找到与图片线索最匹配的、真实存在的山姆在售商品，"
    "给出它的完整商品名（product_name）和简介（description）。\n\n"
    "严格规则：\n"
    "1. product_name 必须是搜索资料中真实存在的完整商品名，优先采用山姆 / Member's Mark / "
    "品牌官方口径（含品牌、品名、规格、联名方）；\n"
    "2. 必须把完整商品名放进 product_name 字段，description 只能写一句品类简介（不超过 20 个汉字）。"
    "严禁把完整商品名写进 description、而 product_name 只留一个品牌名或角色名（如「TOY STORY」"
    "「巴斯光年」「上新了故宫」）—— 这是最严重的错误；\n"
    "3. **匹配优先级**：图片线索里的价格数字是最强锚点。当搜索资料里有多个商品都符合价格时，"
    "优先选同时符合图片可见文字（品牌 / 角色 / 联名）的那一个；若仍平局，选在资料中出现次数最多、"
    "信息最完整的那一个。不要每次换一个候选；\n"
    "4. 从搜索资料原文中找出与图片线索最匹配的商品名，尽量原样采用，不要自己拼凑；\n"
    "5. 如果搜索资料里确实找不到匹配的商品，就沿用图片线索里的名称，不要臆造；\n"
    "6. 不得把其它商品（如非山姆渠道、不同品类）的名称套用过来；\n"
    "7. 只能修改 product_name 和 description，不得新增、删除或猜测价格；\n"
    "8. original_price 和 current_price 字段必须返回 null；\n"
    "9. 只返回合法 JSON，不要包含 Markdown 代码块或解释文字。\n\n"
    "示例（价格 199.9 / 99.9、图片可见 TOY STORY）：\n"
    '正确 {"product_name": "玩具总动员主题宝箱玩具套装", "description": "玩具总动员主题玩具套装"}\n'
    '错误 {"product_name": "TOY STORY", "description": "玩具总动员主题宝箱玩具套装"}\n\n'
    "JSON 格式：\n"
    '{"product_name": "商品名称", "description": "商品简介", "original_price": null, "current_price": null}'
)

# 完整商品名通常带品类词；纯品牌 / 角色名（TOY STORY / 巴斯光年 / 上新了故宫）判为弱名称。
# 搜索资料里常同时出现多个符合价格的候选，模型偶尔只回品牌名，需要兜底纠正。
_NAME_CATEGORY_HINTS = (
    "礼盒", "套装", "摆件", "公仔", "香薰", "纸巾盒", "茶具", "杯", "碗", "盘",
    "袋", "盒", "桶", "箱", "架", "椅", "桌", "灯", "锅", "壶", "刀", "剪",
    "毯", "巾", "鞋", "包", "表", "笔", "本", "酒", "肉", "果", "奶", "米",
    "油", "水", "器", "机", "床", "垫", "枕", "被", "铲", "勺", "叉", "筷",
)


def _is_weak_product_name(name: str | None) -> bool:
    """判断是否为纯品牌 / 角色名（不合格的商品名）。"""
    if not name:
        return True
    # 纯拉丁字母短词：TOY STORY / Member's Mark / Disney
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9\s'&.\-]*", name) and len(name.split()) <= 3:
        return True
    # 短中文且无品类词：巴斯光年 / 上新了故宫 / 马里奥
    return len(name) <= 8 and not any(hint in name for hint in _NAME_CATEGORY_HINTS)


class ProductAnalyzer:
    """编排视觉识别 + 元宝搜索，产出每张图片的 PriceResult。"""

    def __init__(
        self,
        recognizer: VisionRecognizer | None = None,
        searcher: YuanbaoSearcher | None = None,
        refiner: Any = None,
    ) -> None:
        self.recognizer = recognizer or VisionRecognizer()
        self.searcher = searcher or YuanbaoSearcher()
        # 商品名校准用的模型：与视觉识别共用接入配置；未配置 Key 则跳过校准
        self.refiner = refiner if refiner is not None else self._build_refiner()

    @property
    def available(self) -> bool:
        """视觉识别是否可用（需要 TOKENHUB_API_KEY）。"""
        return self.recognizer.available

    def _build_refiner(self) -> Any:
        config = getattr(self.recognizer, "config", None) or load_config()
        return build_chat(config, max_tokens=DEFAULT_MAX_TOKENS)

    def analyze(self, image_path: str | Path, index: int = 1) -> PriceResult:
        """分析一张图片；单张失败不抛异常，结果里带 error。"""
        path = Path(image_path)
        started = time.perf_counter()
        base: dict[str, Any] = {"image": str(path), "index": index}

        if not self.recognizer.available:
            return PriceResult(**base, error="未配置 TOKENHUB_API_KEY，无法调用混元视觉识别", elapsed=0.0)
        try:
            vision = self.recognizer.recognize(path)
            if vision is None:
                raise LlmError("视觉识别失败（图片无法读取、调用出错或返回无效内容）")
            # 合集图：模型明确标记，或识别出 ≥2 个商品 -> 不校准商品名，只提取价格
            if vision.is_collage or len(vision.products) >= 2:
                return PriceResult(
                    **base,
                    pairs=_build_pairs(vision.products),
                    collage=True,
                    elapsed=time.perf_counter() - started,
                )
            if not vision.products:
                raise LlmError("视觉识别失败（未识别到商品）")

            product = self._refine(vision.products[0])
            return PriceResult(
                **base,
                pairs=_build_pairs([product]),
                product_name=product.product_name,
                product_desc=product.description,
                elapsed=time.perf_counter() - started,
            )
        except LlmError as exc:
            return PriceResult(**base, error=str(exc), elapsed=time.perf_counter() - started)
        except OSError as exc:
            return PriceResult(**base, error=f"读取图片失败：{exc}", elapsed=time.perf_counter() - started)

    def analyze_many(self, image_paths: list[str | Path]) -> list[PriceResult]:
        return [self.analyze(path, index) for index, path in enumerate(image_paths, start=1)]

    def analyze_to_json(self, image_path: str | Path) -> dict | None:
        """分析一张图片并返回单商品 JSON；合集图、失败或无商品信息时返回 None。"""
        return self.analyze(image_path).to_dict()

    # -- 内部：搜索校准 ---------------------------------------------------

    def _refine(self, product: VisionProduct) -> VisionProduct:
        """用元宝搜索结果校准商品名 / 简介；价格始终来自视觉识别。"""
        if self.refiner is None or not self.searcher.available or not product.product_name:
            return product
        # 图片上的品名往往看不清，视觉模型每次“读”出的词会漂移（纸巾盒/香囊…）；
        # 只用稳定的「山姆 + 品牌 + 图片价格」当搜索锚点，让搜索自己找真实商品。
        # 兼容 "Member's Mark" 这种两段品牌：取前两个词
        words = product.product_name.split()
        brand = " ".join(words[:2])
        price_hint = (
            f" 原价{product.original_price:g}" if product.original_price is not None else ""
        ) + (f" 特价{product.current_price:g}" if product.current_price is not None else "")
        try:
            context = self.searcher.format_context(f"山姆 {brand}{price_hint}".strip())
        except Exception:  # noqa: BLE001 - 搜索失败不影响主流程
            return product
        if not context:
            return product

        vision_json = json.dumps(
            {
                "product_name": product.product_name,
                "description": product.description,
                "original_price": product.original_price,
                "current_price": product.current_price,
            },
            ensure_ascii=False,
        )
        messages = [
            SystemMessage(content=REFINE_PROMPT),
            HumanMessage(
                content=(
                    f"【图片识别结果】\n{vision_json}\n\n"
                    f"【联网搜索资料】\n{context}\n\n请按规则输出优化后的 JSON。"
                )
            ),
        ]
        try:
            parsed = parse_json(chat_text(self.refiner, messages))
        except LlmError:
            parsed = None
        refined = parse_product(parsed) if isinstance(parsed, dict) else None

        # 模型偶尔把完整名塞进 description、product_name 只留品牌/角色名：
        # 此时把 description 提升为商品名，简介退回图片线索。
        name = refined.product_name if refined else None
        desc = refined.description if refined else None
        if _is_weak_product_name(name) and desc and not _is_weak_product_name(desc):
            name, desc = desc, product.description or ""
        return VisionProduct(
            product_name=name or product.product_name,
            description=desc or product.description,
            original_price=product.original_price,
            current_price=product.current_price,
        )


def _build_pairs(products: list[VisionProduct]) -> list[PricePair]:
    return [
        PricePair(product.original_price, product.current_price, PRICE_EVIDENCE)
        for product in products
        if product.original_price is not None or product.current_price is not None
    ]
