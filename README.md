# 山姆降价监控（sams-finding）

定时抓取小红书上的山姆特价笔记，识别图片里的原价 / 现价，输出 HTML 清单并推送飞书摘要与邮件。
LangGraph 编排，LLM 服务由 `LLM_PROVIDER` 显式指定（不做回退）。

流程：

0. 时间与增量：`date +%s` 取当前时间戳，checkpoint 决定窗口起点，无 checkpoint 则冷启动回看 24h
1. 数据源：`config/sources.json` 里的账号与关键词，经本机 xiaohongshu-mcp 服务抓取，按 `feed_id` 去重
2. 判定：标题 / 正文命中降价关键词或「原价 X → 现价 Y」；纯新品、常规标价排除
3. 图片分析：带 Referer 下载并转 jpg → 本地轻量模型预筛（价签数 ≥3 的合集图直接跳过）→ LLM 视觉识别（原价 / 现价 / 降幅 / 立省，看不清标"待核实"，不编造；模型判定整图是多宫格合集图时整图丢弃，作为预筛漏网的兜底；品名看不清时用「品类-子品类-备注」顶替）→ 元宝搜索校准商品名
4. 输出：`output/山姆降价清单_<YYYY-MM-DD_HHMM>.html`，按降幅排序 + 可视化横条
5. 通知：飞书与邮件各自独立发送（邮件正文直接渲染 HTML 清单），未配置则跳过

## 目录结构

```
sams_monitor.py            入口
sams/
  config.py                路径、阈值、降价关键词
  runner.py                参数解析、时间窗口、断点续跑
  graph.py                 LangGraph 节点与路由
  state.py                 图状态 MonitorState
  sources.py               数据源配置、抓取、降价判定、图片下载
  xhs_client.py            xiaohongshu-mcp HTTP 客户端
  llm.py                   LLM 抽象层（枚举选服务）
  triage.py                合集图预筛（本地轻量视觉模型数价签）
  vision.py                图片 → 商品与价格条目
  search.py                元宝搜索 + 商品名校准
  prompts.py               预筛 / 视觉识别 / 校准提示词
  report.py                HTML 清单渲染
  notify.py                飞书通知与摘要
  mail.py                  邮件通知（纯文本摘要 + HTML 清单正文）
  usage.py                 用量记账（JSONL）
  tracing.py               Langfuse 追踪（未配密钥时为空操作）
  utils.py                 时间、数值清洗、JSON 解析、HTTP、并发
config/sources.json        账号与关键词
data/                      checkpoint.json / usage.jsonl / state.sqlite（已 gitignore）
output/                    山姆降价清单_<时间>.html（已 gitignore）
```

## 快速开始

前置：本机已运行并登录 xiaohongshu-mcp 服务（默认 `http://localhost:18060`）；本机已运行 Ollama 并拉好
预筛模型（`ollama pull qwen2.5vl:3b`）。

```bash
uv venv
uv pip install langgraph langgraph-checkpoint-sqlite langfuse   # langfuse 可选，仅追踪用

cp .env.example .env        # 填 LLM_PROVIDER 及对应 key / base / model
vim config/sources.json     # 账号与关键词

.venv/bin/python sams_monitor.py                 # 完整执行
.venv/bin/python sams_monitor.py --no-notify     # 不发通知（飞书 / 邮件）
.venv/bin/python sams_monitor.py --no-refine     # 跳过元宝搜索校准
.venv/bin/python sams_monitor.py --max-images 8  # 命中帖最多分析的图片数（默认 6）
```

配置项见 [.env.example](.env.example)：`LLM_PROVIDER`（`opendesign` / `hunyuan`）+ 对应 key/base/model、
`TENCENTCLOUD_WSA_APIKEY`（元宝搜索，可选）、`FEISHU_*`（飞书通知，可选）、
`SMTP_*`（邮件通知，可选；收件人写在 `.env` 的 `SMTP_TO`，多个用逗号分隔）、`LANGFUSE_*`（追踪，可选）、
`OLLAMA_URL` / `OLLAMA_TRIAGE_MODEL`（预筛，默认 `http://localhost:11434` + `qwen2.5vl:3b`）、
`XHS_MCP_BASE_URL` 与 `SAMS_*` 路径覆盖（可选）。

数据源标签：账号按顺序标 `A`、`B`、`C`…，关键词标 `K1`、`K2`…。

## 测试

```bash
.venv/bin/python -m pytest                       # 全部
.venv/bin/python -m pytest -m "not integration"  # 只跑单元测试
.venv/bin/python -m pytest -m integration        # 只跑集成测试
```

- `tests/unit/`：逐模块单测，外部依赖全部替身。
- `tests/integration/`：`test_http_service.py` 用本地假服务走真实 HTTP 往返；`test_pipeline.py`、
  `test_runner.py` 跑真实 LangGraph 与 SqliteSaver，只替身抓取 / 下载 / 识别 / 搜索 / 飞书 / 邮件。
- 用例不读本机 `.env`，不写项目里的 `data/`、`output/`，也不发外部网络请求（路径由夹具重定向，
  非回环地址的请求直接报错）。

## 架构图

```mermaid
flowchart TB
    CLI["sams_monitor.py → sams/runner.py<br/>参数解析 · 时间窗口 · 断点续跑"]

    subgraph GRAPH["编排层 · sams/graph.py（LangGraph）"]
        direction LR
        INIT["init"] --> FETCH["fetch"] --> SELECT["select"] --> DOWNLOAD["download"]
        DOWNLOAD --> RECOGNIZE["recognize"] --> REFINE["refine"] --> RENDER["render"]
        RENDER --> NOTIFY["notify"] --> COMMIT["commit"]
    end

    subgraph CAP["能力层"]
        SOURCES["sources<br/>配置 · 判定 · 下载"]
        XHS["xhs_client<br/>MCP 客户端"]
        TRIAGE["triage<br/>数价签 · 跳过合集图"]
        VISION["vision<br/>图片 → 条目"]
        SEARCH["search<br/>元宝校准"]
        REPORT["report<br/>HTML 清单"]
        NOTIFYM["notify<br/>飞书摘要"]
        MAILM["mail<br/>摘要 + HTML 清单正文"]
        LLM["llm<br/>LLM 抽象层"]
        SIDE["usage · tracing<br/>记账与追踪"]
    end

    subgraph EXT["外部依赖"]
        MCP[("xiaohongshu-mcp<br/>localhost:18060")]
        OLLAMA[("Ollama<br/>qwen2.5vl:3b")]
        API[("OpenAI 兼容<br/>chat/completions")]
        WSA[("元宝 SearchPro")]
        FEISHU[("飞书开放平台")]
        SMTP[("SMTP 邮件服务")]
        STORE[("data/ · output/")]
    end

    CLI --> GRAPH
    FETCH --> SOURCES
    SOURCES --> XHS
    XHS --> MCP
    SOURCES --> MCP
    DOWNLOAD --> SOURCES
    RECOGNIZE --> TRIAGE
    TRIAGE --> OLLAMA
    RECOGNIZE --> VISION
    VISION --> LLM
    REFINE --> SEARCH
    SEARCH --> WSA
    SEARCH --> LLM
    LLM --> API
    RENDER --> REPORT
    NOTIFY --> NOTIFYM
    NOTIFYM --> FEISHU
    NOTIFY --> MAILM
    MAILM --> SMTP
    COMMIT --> STORE
    GRAPH -.-> SIDE
    LLM -.-> SIDE
```

## 时序图

```mermaid
sequenceDiagram
    autonumber
    participant T as 定时任务 / CLI
    participant R as runner
    participant G as LangGraph
    participant X as xhs_client
    participant M as xiaohongshu-mcp
    participant O as Ollama 预筛
    participant L as LLM 服务
    participant S as 元宝搜索
    participant F as 飞书
    participant E as 邮件

    T->>R: sams_monitor.py [--no-notify --no-refine --max-images]
    R->>R: load_env → LLMClient.from_env 校验（非法即 exit 1）
    R->>R: 读 checkpoint 定窗口起点（无则冷启动回看 24h）
    R->>G: invoke(initial, thread_id=sams-{window_start})
    G->>G: init：建 work 目录、load_sources
    loop 每个数据源（串行，单浏览器实例）
        G->>X: fetch_source(source, days, work)
        X->>M: search / user/profile / feeds/detail
        M-->>X: 笔记列表与详情（含图片 URL）
        X-->>G: 窗口内候选笔记
    end
    G->>G: select：时间过滤 + feed_id 去重 + 降价判定 + 图片预算
    G->>G: download：带 Referer 下载并转 jpg
    par 4 并发
        G->>O: is_collage（图片 + TRIAGE_PROMPT，数价签数量）
        O-->>G: 价签数（≥3 视为合集图，直接跳过）
    end
    par 4 并发
        G->>L: recognize_image（图片 + VISION_PROMPT，max_tokens 16384）
        L-->>G: JSON（is_collage 合集图标记 + 条目：商品名 / 品类 / 子品类 / 原价 / 现价）
    end
    opt 有降价条目且未 --no-refine
        G->>S: yuanbao_search（品牌 + 原价 / 特价）
        S-->>G: 搜索摘要
        G->>L: refine_item（只改商品名，价格不动）
        L-->>G: 完整商品名 + 简介
    end
    G->>G: render：降幅排序 + 横条 → output/山姆降价清单_YYYY-MM-DD_HHMM.html
    G->>F: notify：飞书文本摘要（未配置则跳过）
    G->>E: mail：纯文本摘要 + HTML 清单正文（未配置则跳过）
    G->>G: commit：写回 checkpoint
    G-->>R: final state
    R->>R: Langfuse flush；无 html_path 则 exit 1
```

## 类图

```mermaid
classDiagram
    direction LR

    class LLMProvider {
        <<enumeration>>
        HUNYUAN
        OPENDESIGN
        +name_value
    }

    class ProviderSpec {
        <<dataclass>>
        +str key_env
        +str base_env
        +str model_env
        +str base_default
        +str model_default
        +str effort_env
    }

    class LLMClient {
        +LLMProvider provider
        +ProviderSpec spec
        +str api_key
        +str base_url
        +str model
        +str reasoning_effort
        +from_env() LLMClient
        +chat(messages, max_tokens, retries, purpose) str
    }

    class MonitorState {
        <<TypedDict>>
        +int now
        +int window_start
        +str mode
        +str work
        +list sources
        +dict raw
        +list fetch_errors
        +list posts
        +int expected_images
        +dict images
        +list items
        +list pending
        +int vision_failed
        +list hit_posts
        +list source_stats
        +str html_path
        +str summary
        +bool notified
        +bool mailed
        +bool refine
        +bool notify
        +int max_images
    }

    class runner {
        <<module>>
        +main() int
    }

    class graph {
        <<module>>
        +node_init(state) dict
        +node_fetch(state) dict
        +node_select(state) dict
        +node_download(state) dict
        +node_recognize(state) dict
        +node_refine(state) dict
        +node_render(state) dict
        +node_notify(state) dict
        +node_commit(state) dict
        +route_after_fetch(state) str
        +route_after_download(state) str
        +route_after_recognize(state) str
        +build_graph(checkpointer)
    }

    class sources {
        <<module>>
        +load_sources() list
        +fetch_source(source, days, work) list
        +judge(rec) bool
        +download_images(posts, work) dict
    }

    class xhs_client {
        <<module>>
        +login_status() dict
        +search(keyword, sort_by) list
        +profile(user_id, xsec_token, tab) tuple
        +detail(feed_id, xsec_token) dict
        +resolve(red_id, user_id, xsec_token) dict
        +collect(recs, days, now, max_detail) list
    }

    class vision {
        <<module>>
        +image_to_data_url(path) str
        +fallback_name(raw) str
        +recognize_image(path) tuple
    }

    class triage {
        <<module>>
        +is_collage(path) bool
    }

    class search {
        <<module>>
        +yuanbao_search(query, max_chars) str
        +refine_item(item) dict
    }

    class report {
        <<module>>
        +build_html(now, window_start, source_stats, items, pending, hit_posts) str
    }

    class notify {
        <<module>>
        +feishu_send(text) bool
        +build_summary(now, window_start, source_stats, items) str
    }

    class mail {
        <<module>>
        +mail_send(subject, text, html_path) bool
    }

    class usage {
        <<module>>
        +log_usage(entry)
        +usage_totals() dict
        +usage_summary() str
    }

    class tracing {
        <<module>>
        +langfuse_enabled() bool
        +start_generation(purpose, model, messages, params)
        +trace_usage(usage) dict
    }

    LLMClient --> LLMProvider : provider
    LLMClient --> ProviderSpec : spec
    runner ..> graph : build_graph
    runner ..> LLMClient : 启动校验
    graph ..> MonitorState : 读写
    graph ..> sources
    graph ..> triage
    graph ..> vision
    graph ..> search
    graph ..> report
    graph ..> notify
    graph ..> mail
    graph ..> usage
    sources ..> xhs_client
    vision ..> LLMClient : llm_chat
    search ..> LLMClient : llm_chat
    LLMClient ..> tracing
    LLMClient ..> usage
```

## 增量、中止与续跑

- checkpoint 只在整条链路成功完成后写回（`data/checkpoint.json`）。
- 三条中止路径直接 END、**不写 checkpoint**、进程 exit 1：全部数据源抓取失败 / 图片全部下载失败 / 视觉识别全部失败。
- 线程号由窗口起点派生（`sams-{window_start}`）：checkpoint 未推进时重跑会命中同一线程，从断点续跑；上一轮已中止则换新线程，避免混入旧状态。
- 图状态由 SqliteSaver 落盘到 `data/state.sqlite`；用量明细追加到 `data/usage.jsonl`（`llm` / `llm_error` / `yuanbao_search`）。
