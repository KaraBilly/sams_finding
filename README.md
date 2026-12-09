# sams-finding

识别山姆商品图片里的**名称、简介、原价与特价**，可把价格汇总推送到飞书群。基于 **LangChain** 编排 **腾讯混元 hy4-flash 视觉识别 → 元宝搜索校准商品名**，识别与搜索全部走腾讯云 API。

> 当前可用功能：本地图片识别（`analyze`）与飞书推送（`notify-feishu`）。
> 小红书笔记抓取（`note`）依赖 xiaohongshu-mcp 服务，代码已预留，尚未联调。

## 处理流程

1. **合集图判断**：`hy4-flash` 先判断是否为拼图 / 九宫格 / 多宫格；是则返回 `{"is_collage": true}`，不校准商品名，只提取其中的价格。
2. **视觉识别**：单品图只提取图片上**明确可见**的商品文字线索（不猜测、不补全），并读取原价 / 特价。
3. **元宝搜索**：`yuanbao_search` 调用腾讯云 `SearchPro`（Bearer API Key），用「山姆 + 商品线索 + 图片价格」联网检索。
4. **真实商品名校准**：`product_analyzer` 要求模型从搜索资料中选出**真实存在的山姆商品完整名称**作为 `product_name`，禁止只返回品牌名或臆造；**价格始终以图片为唯一依据**。
5. **输出**：终端表格 + `--print-json` 的 JSON 数组；合集图与失败图片在表格里标注后跳过。

> 视觉识别 prompt 明确要求：只返回合法 JSON；价格无法识别时为 `null`，不得猜测。详见 `xhs_price/tencent_vision.py` 中的 `RECOGNIZE_PROMPT`。

## 目录结构

```
sams-finding/
├── xhs_price/
│   ├── __main__.py         # 命令行入口
│   ├── cli.py              # 参数定义
│   ├── commands.py         # 各子命令流程与终端输出
│   ├── product_analyzer.py # 编排：视觉识别 → 搜索校准商品名
│   ├── tencent_vision.py   # 混元视觉识别（读出商品与价格）
│   ├── yuanbao_search.py   # 元宝搜索（SearchPro，提供联网资料）
│   ├── llm.py              # 混元接入配置、请求重试、回复 JSON 解析
│   ├── feishu_notifier.py  # 飞书卡片推送
│   ├── xhs_client.py       # xiaohongshu-mcp 客户端（抓取笔记、下载图片）
│   └── models.py           # 数据结构
├── tests/                  # 单元测试 + 测试图片
├── xhs-mcp/                # xiaohongshu-mcp 的 docker-compose（独立服务）
├── pyproject.toml
├── uv.lock
└── Dockerfile
```

模块依赖方向：`commands` → `product_analyzer` / `feishu_notifier` → `llm` / `models`。`xhs_client` 只被 `note` 命令使用，识别与飞书推送不依赖小红书服务。

## 本地运行

### 前置条件

- Python 3.11～3.13
- [uv](https://docs.astral.sh/uv/) 包管理器

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

### 安装依赖与配置

```bash
uv sync
cp .env.example .env   # 填入 API Key
```

需要配置的环境变量：

| 变量 | 用途 | 必需 |
| --- | --- | --- |
| `TOKENHUB_API_KEY` | 混元 hy4-flash 视觉识别，[TokenHub 控制台](https://console.tencentcloud.com/tokenhub/apikey) | 是 |
| `TENCENTCLOUD_WSA_APIKEY` | 元宝搜索服务 API KEY（`sk-...`），[元宝搜索控制台](https://console.cloud.tencent.com/wsapi/index) → 概览 → 服务 API KEY 方式 | 否（未配置则跳过搜索校准） |
| `HUNYUAN_BASE_URL` | 混元接入点，默认 `https://tokenhub.tencentmaas.com/v1` | 否 |
| `HUNYUAN_MODEL` | 模型名，默认 `hy4-flash` | 否 |
| `FEISHU_APP_ID` / `FEISHU_APP_SECRET` / `FEISHU_CHAT_ID` | 飞书推送 | 否 |
| `XHS_MCP_URL` | xiaohongshu-mcp 地址，默认 `http://localhost:18060/mcp` | 否 |

程序本身不读取 `.env`，请用 `uv run --env-file .env ...` 传入，或在 shell 里 `set -a && source .env && set +a`。

### 测试

```bash
uv run python -m pytest tests -v
```

### 使用

三个子命令：`analyze`、`notify-feishu`（本地图片）和 `note`（需 xiaohongshu-mcp）。

**识别本地图片**：

```bash
uv run --env-file .env python -m xhs_price analyze images/002_xxx.webp
# 支持目录或多张图片；--print-json 在表格之后追加 JSON 数组
uv run --env-file .env python -m xhs_price analyze images --print-json
```

**识别并发送到飞书群**（需配置 `FEISHU_APP_ID` / `FEISHU_APP_SECRET` / `FEISHU_CHAT_ID`）：

```bash
uv run --env-file .env python -m xhs_price notify-feishu images --title "12月9日特价"
```

合集图（拼图 / 九宫格）作为卡片封面，不进入价格明细；没有合集图时用第一张有完整价格的图。

**从小红书笔记抓取并识别**（需要 xiaohongshu-mcp 运行在 `localhost:18060`）：

```bash
docker compose -f xhs-mcp/docker-compose.yml up -d
uv run --env-file .env python -m xhs_price note --feed-id 6b163aa6000000001203e0ac --xsec-token "ABAs..."
```

只下载不识别：加 `--skip-analysis`。抓取后的图片保存在 `--out`（默认 `images`）。

单条 JSON 输出格式：

```json
{
  "image": "images/002_xxx.webp",
  "elapsed": 17.42,
  "product_name": "上新了故宫 布茶鸡车载香薰套装",
  "description": "车载香薰套装",
  "original_price": 99.9,
  "current_price": 49.9
}
```

合集图、识别失败或无法确认商品时不会输出 JSON 条目；价格未出现在图片中则为 `null`。

### CLI 参数

全局参数放在子命令之前：`--out` 图片保存目录（默认 `images`）、`--mcp-url` MCP 服务地址（也可用 `XHS_MCP_URL`）。

| 子命令 | 参数 | 说明 |
| --- | --- | --- |
| `analyze` | `images` | 图片路径或目录，可多个 |
|  | `--print-json` | 表格之后追加 JSON 数组 |
| `note` | `--feed-id` / `--xsec-token` | 小红书笔记 ID 与访问令牌 |
|  | `--print-json` / `--skip-analysis` | 同上 / 只下载图片 |
| `notify-feishu` | `images` | 图片路径或目录，可多个 |
|  | `--title` | 卡片副标题，默认「山姆特价汇总」 |

### 输出示例

```
🌐  正在分析图片（混元视觉识别 + 元宝搜索）...

图片    商品                        原价        特价        耗时      说明
------------------------------------------------------------------------------------------
#01   —                         -         -         3.10s   合集图片（8 组价格），已跳过
#02   上新了故宫 布茶鸡车载香薰套装      ¥99.9     ¥49.9     17.42s  视觉识别
------------------------------------------------------------------------------------------
识别到价格：1/1 张，共 1 组原价/特价；识别商品 1 件；跳过合集 1 张
分析总耗时：20.52s，平均 10.26s/张
```

## Docker 部署

无需系统库，镜像只含 Python 与云端 API SDK。

```bash
# 海外服务器
docker build -t xhs-price:uv .

# 国内服务器（加速 PyPI 依赖下载）
docker build \
  --build-arg UV_DEFAULT_INDEX=https://mirrors.aliyun.com/pypi/simple \
  -t xhs-price:uv .
```

```bash
docker run --rm --network host \
  -e TOKENHUB_API_KEY=xxx \
  -e TENCENTCLOUD_WSA_APIKEY=sk-xxx \
  -v $PWD/images:/app/images xhs-price:uv \
  analyze images
```

`--network host` 让容器访问到主机上的 xiaohongshu-mcp（`localhost:18060`）。MCP 不在主机上时改用 `--add-host` 或 `-e XHS_MCP_URL=...`。

## 飞书通知

使用 `notify-feishu` 子命令，并配置 `FEISHU_APP_ID` / `FEISHU_APP_SECRET` / `FEISHU_CHAT_ID`（见 `.env.example`）。通过飞书自建应用获取 tenant token、上传封面图、发送卡片。容器内用 `-e` 传入环境变量。
