---
name: xiaohongshu-mcp
description: 通过本地 Docker 运行的 xiaohongshu-mcp HTTP API 抓取小红书数据（账号主页笔记、关键词搜索、笔记详情含发布时间与图片、登录状态、通知），用于"检查某账号/关键词最近N天是否有某类内容（如山姆降价）并做图片分析+通知"这类监控任务。当用户要求检查小红书账号新帖、搜索小红书关键词、分析小红书笔记图片、或复现山姆降价监控时使用本 skill。
agent_created: true
---

# 小红书数据抓取与监控（xiaohongshu-mcp）

## Overview

本机有一个 Docker 容器 `xiaohongshu-mcp`（镜像 `xpzouying/xiaohongshu-mcp`，v2.8.0），在 `http://localhost:18060` 提供 HTTP API，底层用已登录的小红书账号（Aureliano）通过浏览器自动化抓取数据。本 skill 记录如何直接调用这套 API 完成"账号/关键词监控 + 图片分析"任务，避免每次重新摸索。

## 关键约束（必读）

1. **单浏览器实例，所有请求必须串行**。并发调用会互相打断，导致 `context canceled` 或 500。
2. **首次请求慢**：约 15~25 秒（要启动浏览器），后续每次详情页约 20~25 秒。给 curl 设 `-m 120` 以上。
3. **登录状态**：先 `GET /api/v1/login/status` 确认。若返回空或 500，等 20 秒重试一次（首次浏览器启动期会 `context canceled`）。账号已登录，正常返回 `{"success":true,"data":{"is_logged_in":true,"username":"Aureliano","user_id":"..."}}`。
4. **小红书号 ≠ user_id**：用户给的"小红书号"（redId，如 `shanmu1666`）不是 API 要的 `user_id`（一串 hex）。**先用 redId 当关键词搜索**，从搜索结果的 `noteCard.user.userId` 拿到真 user_id，再用 `user/profile` 验证返回里的 `userBasicInfo.redId` 与用户给的一致。
5. **通知渠道现状**：agent-mail 未开通（GetMe 返回 `not_bound`），**不能发邮件**。改用报告文件（Markdown/HTML）+ 自动化 Overview 推送。开通后可走邮件。

## API 速查

Base: `http://localhost:18060`（无需鉴权）

| 能力 | 方法 & 路径 | 请求体 | 关键返回 |
|---|---|---|---|
| 健康检查 | GET `/health` | - | status/version |
| 登录状态 | GET `/api/v1/login/status` | - | `data.is_logged_in/username/user_id` |
| 关键词搜索 | POST `/api/v1/feeds/search` | `{"keyword":"...","filters":{...}}` | `data.feeds[]` |
| 用户主页笔记 | POST `/api/v1/user/profile` | `{"user_id":"...","xsec_token":"...","tab":"note"}` | `data.data.userBasicInfo/feeds[]` |
| 笔记详情 | POST `/api/v1/feeds/detail` | `{"feed_id":"...","xsec_token":"..."}` | `data.data.note`（含 `time`/`imageList`/`desc`） |

**数据结构嵌套层级（最大的坑，反复验证过）**：
- 搜索：`data.feeds[]`
- 主页：`data.data.userBasicInfo` + `data.data.feeds[]`（**多一层 data**）
- 详情：`data.data.note`，其中 `time` 是**毫秒**时间戳，`imageList[].urlDefault` 是图片直链

搜索 filters 可选：`sort_by`（综合/最新/最多点赞/最多评论/最多收藏）、`publish_time`、`note_type`、`search_scope`。不传默认"综合"。

## 完整工作流

### Step 1 — 定位目标

- **指定账号**（给了小红书号/redId）：把 redId 当 keyword 调 `/feeds/search`，从命中笔记里取 `noteCard.user.userId`（出现最多/最匹配的那个），记下任意一条命中的 `xsecToken`。再用 `/user/profile` 验证 `redId` 一致。
- **指定关键词 + 排名前N篇**：直接 `/feeds/search`，取 `data.feeds[]` 中 `index` 最小的 N 条（index 即排名）。

### Step 2 — 拉候选笔记

- 账号：`/user/profile`（tab=note），返回的 `feeds[]` 已按时间倒序，只需查前几条即可覆盖"最近N天"。
- 关键词：`/feeds/search` 返回的前N条。

**主页/搜索的 feed 没有 `time` 字段**，必须逐条调 `/feeds/detail` 取 `note.time` 来判断是否在时间窗口内。用 `tab` 分隔提取 id 和 token，避免解析污染：

```bash
python3 -c "
import json
d=json.load(open('profile.json'))
for f in d['data']['data']['feeds'][:5]:
    print(f['id']+'\t'+f.get('xsecToken',''))
" > /tmp/cand.txt
while IFS=$'\t' read -r fid token; do
  curl -s -m 120 -X POST http://localhost:18060/api/v1/feeds/detail \
    -H 'Content-Type: application/json' \
    -d "{\"feed_id\":\"$fid\",\"xsec_token\":\"$token\"}" -o "/tmp/d_$fid.json"
done < /tmp/cand.txt
```

时间过滤：`ts = note['time']/1000`，`ts >= now - N*86400` 即在窗口内。当前时间一律用 `date +%s` 取，不要手写。

### Step 3 — 下载并分析图片

详情 `imageList[].urlDefault` 是 webp 直链，下载需带 referer，再用 `sips` 转 jpg（本机无 ImageMagick/PIL，有 sips、ffmpeg、cwebp）：

```bash
curl -s -m 30 -e 'https://www.xiaohongshu.com/' -o x.webp "$IMG_URL"
sips -s format jpeg -s formatOptions 85 x.webp --out x.jpg && rm x.webp
```

然后用 `ViewImage` 逐张看，提取商品名/原价/现价/降幅。**促销帖的封面图（index 0）常是拼图，含多个价签，信息密度最高，优先看。**

### Step 4 — 生成通知

按 `references/report_template.md` 生成清单（按降幅排序、带降价幅度可视化）。agent-mail 未开通时，输出文件 + Overview 推送；开通后可用邮件发送。

## 已验证的监控目标（可直接复用）

| 小红书号 redId | user_id | 昵称 | 用途 |
|---|---|---|---|
| shanmu1666 | 5aa930ff4eacab489db14f84 | 山母特价指南【看主页】 | 山姆降价 |
| sam_804693926 | 640bfe27000000001001c092 | 逛Sam的特价虾 | 山姆特价 |

关键词目标：`上海山姆特价`（综合排序前6篇）。

## 可复用脚本

- `scripts/xhs_client.py`：封装 搜索/主页/详情/时间过滤/图片下载，输出结构化 JSON。直接命令行调用，无需读进上下文。
- `scripts/registry.json`：已验证账号与目标关键词的注册表，供脚本读取。

## Resources

- `references/api_reference.md`：完整 API 参数、返回结构、错误码与坑点。
- `references/report_template.md`：降价清单报告模板（含降幅可视化）。
