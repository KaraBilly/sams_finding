#!/usr/bin/env python3
"""小红书 MCP (localhost:18060) 抓取客户端。

所有请求串行执行（单浏览器实例，并发会失败）。
输出结构化 JSON，供上层做图片分析与报告生成。

用法：
  # 检查账号最近N天笔记
  python3 xhs_client.py account <redId> --days 1 --out /tmp/result.json

  # 检查关键词搜索前N篇
  python3 xhs_client.py keyword "上海山姆特价" --top 6 --days 1 --out /tmp/result.json

  # 仅定位账号（拿 user_id / xsec_token）
  python3 xhs_client.py resolve <redId>

  # 下载某结果里的图片
  python3 xhs_client.py download /tmp/result.json --max 8 --dir /tmp/imgs
"""
import argparse
import datetime
import json
import os
import subprocess
import sys
import time

BASE = "http://localhost:18060"
DEFAULT_REGISTRY = os.path.join(os.path.dirname(__file__), "registry.json")


def curl_json(method, path, body=None, timeout=120):
    cmd = ["curl", "-s", "-m", str(timeout), "-X", method, BASE + path,
           "-H", "Content-Type: application/json"]
    if body is not None:
        cmd += ["-d", json.dumps(body, ensure_ascii=False)]
    for attempt in range(2):
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 10)
        try:
            return json.loads(r.stdout)
        except Exception:
            if attempt == 0:
                time.sleep(3)
                continue
            return {"success": False, "error": "parse", "raw": r.stdout[:200]}
    return {"success": False, "error": "unreachable"}


def login_status():
    return curl_json("GET", "/api/v1/login/status")


def search(keyword, sort_by=None):
    body = {"keyword": keyword}
    if sort_by:
        body["filters"] = {"sort_by": sort_by}
    d = curl_json("POST", "/api/v1/feeds/search", body)
    return (d.get("data") or {}).get("feeds", []) if d.get("success") else []


def profile(user_id, xsec_token, tab="note"):
    d = curl_json("POST", "/api/v1/user/profile",
                  {"user_id": user_id, "xsec_token": xsec_token, "tab": tab})
    data = ((d.get("data") or {}).get("data") or {}) if d.get("success") else {}
    return data.get("userBasicInfo", {}), data.get("feeds", [])


def detail(feed_id, xsec_token):
    d = curl_json("POST", "/api/v1/feeds/detail",
                  {"feed_id": feed_id, "xsec_token": xsec_token})
    if not d.get("success"):
        return None
    return ((d.get("data") or {}).get("data") or {}).get("note")


def resolve(red_id, registry=None):
    """用 redId 搜索定位 user_id，再从命中笔记取 xsec_token。"""
    reg = {}
    if registry and os.path.exists(registry):
        reg = json.load(open(registry)).get("accounts", {})
    if red_id in reg and reg[red_id].get("user_id"):
        uid = reg[red_id]["user_id"]
        bi, feeds = profile(uid, reg[red_id].get("xsec_token", ""), "note")
        if bi.get("redId") == red_id:
            return {"red_id": red_id, "user_id": uid,
                    "xsec_token": feeds[0].get("xsecToken", "") if feeds else "",
                    "nickname": bi.get("nickname"), "feeds": feeds, "verified": True}
    # 未命中注册表：用 redId 当关键词搜索
    hits = search(red_id)
    uid = None
    token = ""
    for f in hits:
        u = (f.get("noteCard") or {}).get("user") or {}
        if u.get("userId"):
            uid = u["userId"]
            token = f.get("xsecToken", "")
            break
    if not uid:
        return {"red_id": red_id, "error": "未定位到 user_id"}
    bi, feeds = profile(uid, token, "note")
    return {"red_id": red_id, "user_id": uid,
            "xsec_token": (feeds[0].get("xsecToken", "") if feeds else token),
            "nickname": bi.get("nickname"), "feeds": feeds,
            "verified": bi.get("redId") == red_id}


def collect(recs, days, now_ts, max_detail=8):
    cutoff = now_ts - days * 86400
    out = []
    for rec in recs[:max_detail]:
        note = detail(rec["id"], rec.get("token", ""))
        if not note:
            continue
        ts = note.get("time", 0) / 1000
        if ts < cutoff:
            continue
        out.append({
            "id": rec["id"], "token": rec.get("token", ""),
            "title": note.get("title") or rec.get("title", ""),
            "desc": note.get("desc", ""),
            "time": datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M"),
            "ts": ts, "user": (note.get("user") or {}).get("nickname"),
            "imgs": [im.get("urlDefault", "") for im in note.get("imageList", [])],
        })
        time.sleep(0.3)
    return out


def download(result_path, max_imgs, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    data = json.load(open(result_path))
    manifest = []
    groups = []
    if isinstance(data, dict):
        for k, v in data.items():
            if isinstance(v, list):
                for r in v:
                    groups.append((k, r))
    elif isinstance(data, list):
        for r in data:
            groups.append(("xhs", r))
    for src, rec in groups:
        for i, url in enumerate(rec.get("imgs", [])[:max_imgs]):
            if not url:
                continue
            safe = "".join(c if c.isalnum() else "_" for c in rec.get("title", ""))[:18]
            base = os.path.join(out_dir, f"{src}_{safe}_{i}")
            webp = base + ".webp"
            jpg = base + ".jpg"
            r = subprocess.run(["curl", "-s", "-m", "30", "-e",
                                "https://www.xiaohongshu.com/", "-o", webp,
                                "-w", "%{http_code}", url], capture_output=True, text=True)
            if r.stdout.strip() != "200":
                if os.path.exists(webp):
                    os.remove(webp)
                continue
            subprocess.run(["sips", "-s", "format", "jpeg", "-s", "formatOptions",
                            "85", webp, "--out", jpg], capture_output=True, text=True)
            if os.path.exists(webp):
                os.remove(webp)
            if os.path.exists(jpg):
                manifest.append({"src": src, "title": rec.get("title"), "idx": i,
                                 "path": jpg, "img_url": url, "post_id": rec.get("id")})
    json.dump(manifest, open(os.path.join(out_dir, "manifest.json"), "w"),
              ensure_ascii=False, indent=1)
    print(f"下载 {len(manifest)} 张图片到 {out_dir}")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("account")
    p1.add_argument("red_id")
    p1.add_argument("--days", type=int, default=1)
    p1.add_argument("--out", default="/tmp/xhs_result.json")
    p1.add_argument("--registry", default=DEFAULT_REGISTRY)
    p1.add_argument("--max-detail", type=int, default=8)

    p2 = sub.add_parser("keyword")
    p2.add_argument("keyword")
    p2.add_argument("--top", type=int, default=6)
    p2.add_argument("--days", type=int, default=1)
    p2.add_argument("--out", default="/tmp/xhs_result.json")
    p2.add_argument("--max-detail", type=int, default=8)
    p2.add_argument("--sort", default=None)

    p3 = sub.add_parser("resolve")
    p3.add_argument("red_id")
    p3.add_argument("--registry", default=DEFAULT_REGISTRY)

    p4 = sub.add_parser("download")
    p4.add_argument("result_path")
    p4.add_argument("--max", type=int, default=8)
    p4.add_argument("--dir", default="/tmp/xhs_imgs")

    sub.add_parser("login")

    args = ap.parse_args()

    if args.cmd == "login":
        print(json.dumps(login_status(), ensure_ascii=False, indent=1))
        return
    if args.cmd == "resolve":
        print(json.dumps(resolve(args.red_id, args.registry), ensure_ascii=False, indent=1))
        return
    if args.cmd == "download":
        download(args.result_path, args.max, args.dir)
        return

    now_ts = int(time.time())
    if args.cmd == "account":
        loc = resolve(args.red_id, args.registry)
        if loc.get("error"):
            print(json.dumps(loc, ensure_ascii=False)); return
        recs = [{"id": f["id"], "token": f.get("xsecToken", ""),
                 "title": (f.get("noteCard") or {}).get("displayTitle", "")}
                for f in loc["feeds"]]
        found = collect(recs, args.days, now_ts, args.max_detail)
        result = {"source": args.red_id, "nickname": loc.get("nickname"),
                  "user_id": loc["user_id"], "days": args.days, "found": found}
    else:  # keyword
        feeds = search(args.keyword, args.sort)
        feeds = sorted(feeds, key=lambda f: f.get("index", 999))[:args.top]
        recs = [{"id": f["id"], "token": f.get("xsecToken", ""),
                 "title": (f.get("noteCard") or {}).get("displayTitle", "")}
                for f in feeds]
        found = collect(recs, args.days, now_ts, args.max_detail)
        result = {"source": args.keyword, "days": args.days, "found": found}

    json.dump(result, open(args.out, "w"), ensure_ascii=False, indent=1)
    print(f"[{result['source']}] 最近 {args.days} 天命中 {len(found)} 篇 -> {args.out}")
    for r in found:
        print(f"  {r['time']} | {r['title'][:40]} | 图{len(r['imgs'])}")


if __name__ == "__main__":
    main()
