"""数据结构：模型识别出的商品，以及单张图片的最终价格结果。"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class VisionProduct:
    """模型从一张图片中识别出的单个商品（价格只来自图片）。"""

    product_name: str | None
    description: str | None
    original_price: float | None
    current_price: float | None


@dataclass
class PricePair:
    """一组原价/特价。"""

    original_price: float | None
    sale_price: float | None
    evidence: str = ""

    @property
    def is_complete(self) -> bool:
        """原价、特价齐全且为有效金额，才能计算降价幅度。"""
        if self.original_price is None or self.sale_price is None:
            return False
        return self.original_price > 0 and self.sale_price >= 0


@dataclass
class PriceResult:
    """一张图片的识别结果。"""

    image: str  # 本地图片路径
    index: int  # 图片序号，从 1 开始，仅用于展示
    pairs: list[PricePair] = field(default_factory=list)
    error: str | None = None
    elapsed: float | None = None
    # 商品名线索 / 简介；经过搜索校准后为最终展示用的名称
    product_name: str | None = None
    product_desc: str | None = None
    collage: bool = False

    @property
    def is_collage(self) -> bool:
        """视觉模型明确判定为合集图，或同一张图出现多组原价/特价。"""
        return self.collage or len(self.pairs) >= 2

    @property
    def has_price(self) -> bool:
        return any(
            pair.original_price is not None or pair.sale_price is not None
            for pair in self.pairs
        )

    @property
    def complete_pairs(self) -> list[PricePair]:
        """原价、特价齐全的价格对。"""
        return [pair for pair in self.pairs if pair.is_complete]

    def to_dict(self) -> dict | None:
        """转成单商品 JSON；合集图、识别失败或没有任何商品信息时返回 None。"""
        if self.error or self.is_collage:
            return None
        pair = self.pairs[0] if self.pairs else None
        original = pair.original_price if pair else None
        current = pair.sale_price if pair else None
        if not self.product_name and original is None and current is None:
            return None
        return {
            "image": self.image,
            "elapsed": round(self.elapsed, 2) if self.elapsed is not None else None,
            "product_name": self.product_name,
            "description": self.product_desc,
            "original_price": original,
            "current_price": current,
        }
