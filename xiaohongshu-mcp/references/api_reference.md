# xiaohongshu-mcp HTTP API 参考

服务：Docker 容器 `xiaohongshu-mcp`，镜像 `crpi-hocnvtkomt7w9v8t.cn-beijing.personal.cr.aliyuncs.com/xpzouying/xiaohongshu-mcp`，版本 v2.8.0。
Base URL：`http://localhost:18060`，无鉴权。项目源码在 `/Users/maple/WorkBuddy/2026-12-07-22-25-07/xiaohongshu-mcp`。

## 启动状态检查

```bash
docker ps | grep xiaohongshu-mcp          # 确认容器 Up
curl -s http://localhost:18060/health     # {"success":true,"data":{"service":"xiaohongshu-mcp","status":"healthy","version":"v2.8.0"}}
curl -s http://localhost:18060/api/v1/login/status
```

若报 `cannot connect to the docker API ... no such file or directory`，说明 Docker Desktop 没运行，先 `open -a Docker` 并等它起来（约 30~60 秒），再 `docker start xiaohongshu-mcp`。若容器本身停了但 Docker 在跑：`docker start xiaohongshu-mcp`。

## 端点明细

### GET /api/v1/login/status
返回 `{"success":true,"data":{"is_logged_in":true,"username":"Aureliano","user_id":"63290a63000000002303aec4"}}`。
首次调用可能耗时 16 秒并因浏览器启动返回 500 `context canceled`，等 20 秒重试即可。

### GET /api/v1/health
健康检查，快，不启动浏览器。

### POST /api/v1/feeds/search
```json
{"keyword": "上海山姆特价",
 "filters": {"sort_by": "综合", "publish_time": "不限", "note_type": "不限", "search_scope": "不限"}}
```
`filters` 可省略（默认综合）。`sort_by` 可选：综合/最新/最多点赞/最多评论/最多收藏。
返回：`data.feeds[]`，每条含 `id`、`xsecToken`、`index`（排名序号）、`noteCard`（`displayTitle`/`user.userId`/`user.nickname`/`cover`）。

### POST /api/v1/user/profile
```json
{"user_id": "5aa930ff4eacab489db14f84", "xsec_token": "ABm...", "tab": "note"}
```
`tab`：`note`(笔记)/`fav`(收藏)/`liked`(点赞)，默认 note。
返回结构（**注意多一层 data**）：
```
data.data.userBasicInfo  -> nickname, redId, desc, ipLocation
data.data.feeds[]        -> 按时间倒序，字段同 search 的 feed
data.data.interactions[] -> 关注/粉丝/获赞收藏数
```
用 `redId` 字段验证是否为用户指定的小红书号。

### POST /api/v1/feeds/detail
```json
{"feed_id": "6b18b303000000000e003212", "xsec_token": "ABm..."}
```
返回结构（**同样多一层 data**）：
```
data.data.note:
  noteId, title, desc, type, time(毫秒!), ipLocation,
  user{userId,nickname},
  interactInfo{likedCount,commentCount,collectedCount,sharedCount},
  imageList[] -> {width,height,urlDefault,urlPre,livePhoto}
  video (视频笔记才有)
```
`time` 是毫秒时间戳，除以 1000 后转日期。图片用 `urlDefault`（更大）。

### 其他端点（本次未用，备查）
- GET `/api/v1/notifications/unread` / POST `/api/v1/notifications/list` — 通知相关（赞/收藏/评论），**不是账号新帖**，别混用。
- POST `/api/v1/feeds/comment` / `/feeds/like` / `/feeds/favorite` — 互动操作，需谨慎。
- POST `/api/v1/publish` / `/publish_video` — 发布内容。

## 坑点与排查

| 现象 | 原因 | 处理 |
|---|---|---|
| 首次请求返回空或 500 `context canceled` | 浏览器首次启动未完成 | 等 20 秒重试一次 |
| 详情返回"笔记不可访问: 当前笔记暂时无法浏览" | xsec_token 过期或用错 | 改用主页/搜索里最新的 token；或从 redId 重新搜索拿新 token |
| 解析出的字段全是 None | 嵌套层级搞错（少写一层 `data`） | 主页/详情都是 `data.data.xxx` |
| token 被污染（带 `|` 前缀） | shell 字符串分割问题 | 用 `IFS=$'\t' read` + python 输出制表符分隔 |
| 并发请求失败 | 单浏览器实例 | 全部串行，脚本里 `sleep(0.3)` |
| 时间戳算错 | 手写时间戳不可靠 | 一律 `date +%s` 取当前秒 |

## 图片下载

图片直链是 `sns-webpic-qc.xhscdn.com` 上的 webp，需带 referer：

```bash
curl -s -m 30 -e 'https://www.xiaohongshu.com/' -o x.webp "$IMG_URL"
sips -s format jpeg -s formatOptions 85 x.webp --out x.jpg
```

本机工具：有 `sips`、`ffmpeg`、`cwebp`；**没有** ImageMagick convert/magick、**没有** Python PIL。
`file x.webp` 应显示 `RIFF ... Web/P`；下载失败通常是空文件或非 200。

## 时间窗口判定

```python
import time
now = int(time.time())
cutoff = now - days * 86400
in_window = (note['time']/1000) >= cutoff
```
注意"最近1天"是滚动窗口，不是自然日。跨日执行时以执行时刻为准。
