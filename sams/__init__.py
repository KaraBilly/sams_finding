"""山姆降价监控定时任务（LangGraph 编排）。

0. 时间与增量：date +%s 取当前时间戳；checkpoint 决定窗口起点，不存在则冷启动回看 24h
1. 数据源：config/sources.json 里的账号与关键词，经本机 xiaohongshu-mcp 服务（XHS_MCP_BASE_URL）抓取
2. 判定：标题/正文命中降价关键词或「原价 X → 现价 Y」；纯新品、无价格对比排除
3. 图片分析：带 referer 下载并转 jpg → 本地轻量模型预筛（合集图跳过）→ LLM 视觉识别（LLM_PROVIDER 选服务）→ 元宝搜索校准商品名
4. 输出：output/山姆降价清单_<YYYY-MM-DD_HHMM>.html
5. 通知：飞书与邮件各自独立发送（邮件正文直接渲染 HTML 清单），未配置则跳过

分层：
    config   路径、阈值、关键词
    prompts  视觉识别 / 商品名校准提示词
    utils    时间、数值清洗、JSON 解析、HTTP、并发
    usage    用量记账（JSONL）
    tracing  Langfuse 追踪（未配置密钥时完全不导入 langfuse）
    llm      LLM 抽象层：LLM_PROVIDER 枚举选服务，key/base/model 显式配置、不回退
    triage   合集图预筛（本地 Ollama 轻量视觉模型）
    vision   图片 → 商品与价格条目
    search   元宝搜索 + 商品名校准
    xhs_client  xiaohongshu-mcp 服务的 HTTP 客户端
    sources  数据源配置、抓取、降价判定、图片下载
    report   HTML 清单渲染
    notify   飞书通知与摘要
    mail     邮件通知（纯文本摘要 + HTML 清单正文）
    state    图状态
    graph    节点、路由、图装配
    runner   参数解析、窗口与断点续跑

用法（依赖装在项目 .venv）：
    .venv/bin/python sams_monitor.py                # 完整执行
    .venv/bin/python sams_monitor.py --no-notify    # 不发通知（飞书 / 邮件）
    .venv/bin/python sams_monitor.py --no-refine    # 跳过元宝搜索校准
"""
