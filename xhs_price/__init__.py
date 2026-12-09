"""山姆商品图片价格识别。

模块划分（依赖方向：commands -> product_analyzer / feishu_notifier -> llm / models）：
- models：数据结构（商品、价格对、单张图片结果）
- llm：混元模型的接入配置、请求与回复解析（视觉识别与商品名校准共用）
- tencent_vision：视觉识别，从图片读出商品和价格
- yuanbao_search：元宝搜索，为商品名校准提供联网资料
- product_analyzer：编排「视觉识别 -> 搜索校准商品名」，产出 PriceResult
- feishu_notifier：把价格汇总成卡片发到飞书群
- xhs_client：xiaohongshu-mcp 客户端，抓取笔记并下载图片
- cli / commands / __main__：命令行入口
"""
