"""提示词：图片预筛、视觉识别与商品名校准。"""

from __future__ import annotations

TRIAGE_PROMPT = "数一数这张图里有几张价签（货架上的价格标签/价格牌）。只回答一个数字。"

VISION_PROMPT = (
    "你是山姆促销图价格识别助手。请识别图片中所有带价格标签的商品，严格输出 JSON 对象。\n\n"
    "规则：\n"
    "1. 只抄录图片上明确可见的文字与数字，不猜测、不补全、不编造；\n"
    "2. 整图是多宫格拼图（一张图里拼了多张独立的商品小图）时 is_collage 为 true，items 返回空数组；"
    "货架上同时摆着多件同款商品不算合集图；\n"
    "3. 每个商品输出 product_name（图片可见的商品名文字，看不清填 null）、"
    "category（品类，如 衣服，看不清填 null）、subcategory（子品类，如 衬衫，看不清填 null）、"
    "note（补充备注，看不清就省略）、"
    "original_price（原价，数字）、current_price（现价/特价，数字）、"
    "uncertain（看不清或不确定时为 true）；\n"
    "4. 原价与现价必须来自同一个商品的价格标签；只看到一个价格时另一个填 null 并把 uncertain 设为 true；\n"
    "5. 没有任何价格标签的物品不要输出；\n"
    "6. 最多输出 12 个商品；\n"
    "7. 只输出合法 JSON 对象，不要 Markdown 代码块或解释文字。\n\n"
    '格式：{"is_collage": false, "items": [{"product_name": "商品名", "category": "衣服", '
    '"subcategory": "衬衫", "note": "抓绒", "original_price": 99.9, "current_price": 49.9, '
    '"uncertain": false}]}'
)

REFINE_PROMPT = (
    "你是一名山姆商品信息核对助手。下面是从商品图片看到的线索，以及联网搜索到的资料。\n"
    "请从搜索资料中找到与图片线索最匹配的、真实存在的山姆在售商品，"
    "给出它的完整商品名（product_name）和简介（description）。\n\n"
    "严格规则：\n"
    "1. product_name 必须是搜索资料中真实存在的完整商品名（含品牌、品名、规格），"
    "不能只返回品牌名或角色名；\n"
    "2. 完整商品名必须放进 product_name，description 只写一句品类简介（不超过 20 个汉字）；\n"
    "3. 图片线索里的价格数字是最强锚点，多个候选符合时优先选同时符合图片可见文字的那一个；\n"
    "4. 搜索资料里确实找不到匹配商品时，沿用图片线索里的名称，不要臆造；\n"
    "5. 不得修改价格，original_price 和 current_price 一律返回 null；\n"
    "6. 只返回合法 JSON，不要 Markdown 代码块或解释文字。\n\n"
    '格式：{"product_name": "商品名称", "description": "商品简介", '
    '"original_price": null, "current_price": null}'
)
